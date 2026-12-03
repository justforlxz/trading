"""`settings.data_sources.news` 的解析：searxng 地址、轮询周期、退避策略与标的别名。

配置形状（缺项用 `DEFAULT_*` 补齐，见 `app/settings` 的 `DEFAULT_DATA_SOURCES`）：

```json
{
  "scheduler": {"minute": "10m"},
  "backoff": {"empty_rounds": 3, "minute": "30m"},
  "retention_days": 7,
  "aliases": {"XAAPL-USDT": ["Apple"]}
}
```

**地址只从 `app/config.py`（环境变量 `NEWS_SEARXNG_URL`）读取**，与 OKX、宏观、美股的
上游地址同一约定：searxng 是自建实例，换域名时改环境变量即可。抓取实现里不写地址，
生产代码里也不出现字面量地址（由架构门禁把关）。

**周期不是 cron**：只支持 `10m` / `30m` 两档，靠名称表达「轮询间隔」，不引入定点
时刻语义。`10m` 是正常节奏，`30m` 是退避节奏——连续 `empty_rounds` 轮全部落空时从
前者切到后者，恢复后切回（见 `app/news/service.py`）。

**保留窗口按「抓取时间」算，不按发布时间**：`retention_days` 是存储策略，回答「我们
把收进来的新闻留多久」。`published_at` 可空、且由上游决定（searxng 会返回几个月前的
旧文），拿它做判据会让旧文一到货就被删掉，等于没有保留窗口。清理在每一轮采集之后执行
（见 `app/news/service.py`），挂在既有调度器轮次里，不新增定时器。

配置不合法（地址为空、周期不在允许值内、退避轮次不是正数）时抛 `ValidationError`：
这是用户可以改配置修好的失败，不是上游故障，不能降级成「今天没新闻」糊过去。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from app.config import get_settings
from app.core import ValidationError

__all__ = [
    "ALLOWED_INTERVALS",
    "DEFAULT_BACKOFF_INTERVAL",
    "DEFAULT_EMPTY_ROUNDS",
    "DEFAULT_INTERVAL",
    "DEFAULT_RETENTION_DAYS",
    "NewsConfig",
    "clean_aliases",
    "resolve_config",
]

#: 允许的调度周期：正常节奏与退避节奏各一档。
ALLOWED_INTERVALS: dict[str, int] = {"10m": 600, "30m": 1800}
DEFAULT_INTERVAL = "10m"
DEFAULT_BACKOFF_INTERVAL = "30m"
#: 连续多少轮全部落空后切到退避节奏。brave 已经在限流，高频打只会更快被墙。
DEFAULT_EMPTY_ROUNDS = 3
#: `news_items` 的保留窗口（天）。每轮 200~600 条原始结果、每天 144 轮，不设窗口
#: 一个月就到百万行量级；7 天足够详情页与 AI 分析回看，也把表压在可控规模。
DEFAULT_RETENTION_DAYS = 7
#: 允许的地址协议。写成集合而不是 `startswith(("http://", ...))`：生产代码里不得出现
#: 字面量 URL 片段（架构门禁按字符串常量检查，`http://` 也算）。
_ALLOWED_SCHEMES = frozenset({"http", "https"})


@dataclass(frozen=True, slots=True)
class NewsConfig:
    """一轮采集需要的全部配置：上游地址、正常周期、退避策略与标的别名。"""

    base_url: str
    interval: str
    interval_seconds: int
    backoff_interval: str
    backoff_seconds: int
    empty_rounds: int
    #: `news_items` 的保留窗口（天）：抓取时间早于 `now - retention_days` 的行会被清理。
    retention_days: int
    aliases: Mapping[str, tuple[str, ...]]


def _group(data_sources: Mapping[str, Any]) -> Mapping[str, Any]:
    news = data_sources.get("news")
    return news if isinstance(news, Mapping) else {}


def _text(group: Any, key: str) -> str:
    if not isinstance(group, Mapping):
        return ""
    value = group.get(key)
    return value.strip() if isinstance(value, str) else ""


def _interval(group: Any, key: str, default: str, label: str) -> tuple[str, int]:
    interval = _text(group, key) or default
    seconds = ALLOWED_INTERVALS.get(interval)
    if seconds is None:
        raise ValidationError(
            f"新闻{label}周期 {interval!r} 不支持; 可选: {', '.join(ALLOWED_INTERVALS)}"
        )
    return interval, seconds


def clean_aliases(value: Any) -> dict[str, tuple[str, ...]]:
    """别名表：`{inst_id: [查询文本, ...]}`，去空白、去重、保持提交顺序。

    非字符串项直接丢弃——写侧的类型约束在接口层，这里只做结构收紧，读旧行时不因为
    一条坏数据让整轮采集停摆。
    """

    if not isinstance(value, Mapping):
        return {}
    cleaned: dict[str, tuple[str, ...]] = {}
    for inst_id, entry in value.items():
        if not isinstance(inst_id, str) or not inst_id.strip():
            continue
        texts = entry if isinstance(entry, Sequence) and not isinstance(entry, str) else ()
        items = tuple(
            dict.fromkeys(
                " ".join(item.split()) for item in texts if isinstance(item, str) and item.strip()
            )
        )
        if items:
            cleaned[inst_id.strip()] = items
    return cleaned


def _empty_rounds(value: Any) -> int:
    if value is None:
        return DEFAULT_EMPTY_ROUNDS
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValidationError(f"新闻退避轮次必须是正整数，收到 {value!r}")
    return value


def _retention_days(value: Any) -> int:
    """保留窗口：正整数天。给 0 或负数等于「一入库就删」，不是「不清理」，因此拒绝。"""

    if value is None:
        return DEFAULT_RETENTION_DAYS
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValidationError(f"新闻保留天数必须是正整数，收到 {value!r}")
    return value


def resolve_config(data_sources: Mapping[str, Any]) -> NewsConfig:
    """把设置文档里的新闻分组解析成可执行的配置；不合法直接报错。"""

    news = _group(data_sources)
    base_url = get_settings().news_searxng_url.strip().rstrip("/")
    if urlsplit(base_url).scheme not in _ALLOWED_SCHEMES:
        raise ValidationError(f"新闻数据源地址必须是 http(s) 地址，收到 {base_url!r}")

    interval, interval_seconds = _interval(news.get("scheduler"), "minute", DEFAULT_INTERVAL, "")
    backoff = news.get("backoff")
    backoff_interval, backoff_seconds = _interval(
        backoff, "minute", DEFAULT_BACKOFF_INTERVAL, "退避"
    )
    configured_rounds = backoff.get("empty_rounds") if isinstance(backoff, Mapping) else None
    return NewsConfig(
        base_url=base_url,
        interval=interval,
        interval_seconds=interval_seconds,
        backoff_interval=backoff_interval,
        backoff_seconds=backoff_seconds,
        empty_rounds=_empty_rounds(configured_rounds),
        retention_days=_retention_days(news.get("retention_days")),
        aliases=clean_aliases(news.get("aliases")),
    )
