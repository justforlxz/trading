"""设置域：读取、写入并应用唯一的一份配置文档。

## 凭据

`okx_api_key` 只写不读：`SettingsRecord` 里的 `api_key` 只供进程内应用使用，
HTTP 层拿到的只有 `api_configured` 与全掩码字符串。Secret 与 Passphrase 不在本域
保存，仍由环境变量注入。

## 分组

v6 只经 HTTP 暴露五类：显示偏好、风险默认值、自动执行开关、数据源状态与通知通道
（通道开关、Telegram chat_id、Webhook 接收地址），另有只读的密钥状态。`risk`（执行
风控限额）、`costs` 与 `backtest` 仍是服务端内部参数，保留在设置文档里，但不进入
`GET` / `PATCH /api/settings` 的响应与请求。

## 生效方式

写入后立即把 API Key 应用到进程配置；进程启动时再由装配根调用一次
`apply_saved_settings()`，因此重启后仍然生效。执行开关与其余分组持久化在本表，
由各自的使用方读取，本域不替它们做业务判断。
"""

from __future__ import annotations

import json
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from types import MappingProxyType
from typing import Any

from sqlalchemy.orm import Session

from app.config import get_settings
from app.core import Clock, InvariantViolation, SystemClock, ValidationError
from app.db import session_scope
from app.settings.model import SettingsRow

__all__ = [
    "DEFAULT_AGENT",
    "DEFAULT_BACKTEST",
    "DEFAULT_COSTS",
    "DEFAULT_DATA_SOURCES",
    "DEFAULT_DISPLAY",
    "DEFAULT_EXECUTION",
    "DEFAULT_NOTIFICATIONS",
    "DEFAULT_NOTIFY_RULES",
    "DEFAULT_RISK",
    "DEFAULT_RISK_DEFAULTS",
    "HOMEPAGE_PINNED_LIMIT",
    "MASKED_API_KEY",
    "SettingsRecord",
    "apply_saved_settings",
    "load_settings",
    "normalize_homepage_pinned",
    "read_settings",
    "save_settings",
]

SETTINGS_ID = 1
MASKED_API_KEY = "********"

DEFAULT_EXECUTION: dict[str, Any] = {"auto_trading_enabled": False}
DEFAULT_RISK: dict[str, Any] = {
    "max_order_notional": "1000",
    "max_position_notional": "3000",
    "max_total_notional": "10000",
    "max_positions": 5,
    "max_leverage": "3",
    # B3 风险与敞口阈值：单标的占组合总名义价值的上限，以及保证金使用率上限。
    "max_single_instrument_weight_pct": "35",
    "max_margin_usage_pct": "70",
    # 止损距离过近的判定倍数：标记价到止损价不足这么多倍 ATR 就提醒。
    "stop_distance_atr_multiple": "1.0",
    # 风控通知的开关。阈值不在这里另存一份：它就是上面那几个 `max_*` 键，
    # 两个真源会让「界面改了阈值、判定还在用旧值」变成常态。渠道也不在这里：
    # 走哪些通道由 `notifications.subscriptions` 一处决定。
    "risk_notify": {
        "stop_missing": {"enabled": True},
        "stop_distance": {"enabled": True},
        "high_leverage": {"enabled": True},
        "single_instrument_weight": {"enabled": True},
        "margin_usage": {"enabled": False},
    },
    "max_daily_loss": "300",
    "liquidation_buffer_pct": "10",
    "stop_loss_mandatory": True,
}
DEFAULT_COSTS: dict[str, Any] = {
    "maker_fee_bps": "2",
    "taker_fee_bps": "5",
    "slippage_bps": "3",
    "spread_bps": "2",
}
DEFAULT_BACKTEST: dict[str, Any] = {
    "funding_enabled": True,
    "default_initial_capital": "10000",
    "default_bar": "1h",
}
#: 首页「关注列表」卡片置顶的标的个数上限；契约固定为 5，不做成用户可配。
HOMEPAGE_PINNED_LIMIT = 5
#: 单个标的标识的长度上限，只用来挡住明显坏掉的值，与交易所的标识规则无关。
_HOMEPAGE_PINNED_MAX_LENGTH = 64

# `homepage_pinned` 是 v7 新增的显示偏好：加一个键不需要数据库迁移——`_merged()`
# 以默认值为底、只保留默认值里出现的键，读旧行时自然补成空清单。
DEFAULT_DISPLAY: dict[str, Any] = {
    "color_scheme": "system",
    "default_bar": "1d",
    "price_precision": 2,
    "home_layout": "cockpit",
    "homepage_pinned": [],
    # 详情页图表的指标参数：按指标名分组，缺项按指标注册表的默认值算。
    # `_merged` 只保留声明过的键，这里漏了就会被写库时静默丢掉。
    "indicator_params": {},
}
DEFAULT_RISK_DEFAULTS: dict[str, Any] = {
    "default_leverage": "3",
    "risk_budget_per_trade": "100",
    "warning_threshold": "80",
    "stop_rule": "fixed_pct",
}
#: 宏观数据源的默认配置：序列 → 粒度 → provider，以及调度周期。
#: 上游地址不在设置文档里，它跟 OKX 一样只从 `app/config.py`（环境变量）读取。
#:
#: 美股分组同理：`provider` 决定用哪个实现（`yahoo` / `stooq`），`symbols` 是首页
#: 「市场概况」要显示的美股标的。周期由 provider 声明，不在这里配置。
DEFAULT_DATA_SOURCES: dict[str, Any] = {
    "subscribed_instruments": [],
    "macro": {
        "series": {
            "us10y": {"minute": "yahoo", "daily": "treasury"},
            "us2y": {"daily": "treasury"},
            "vix": {"minute": "yahoo", "daily": "cboe"},
        },
        "scheduler": {"minute": "1m"},
    },
    "equity": {
        "provider": "yahoo",
        "symbols": ["SPY", "QQQ"],
        "scheduler": {"minute": "1m"},
    },
    #: 新闻分组的 searxng 地址不在设置文档里，它跟 OKX、宏观、美股一样只从
    #: `app/config.py`（环境变量）读取。这里只有采集节奏、退避策略、保留窗口与
    #: 「标的 → 额外搜索关键词」；同一篇文章被同一标的的多个关键词命中时关联表会有多行。
    #: `retention_days` 是存储策略：抓取时间早于窗口的新闻在每轮采集之后清理。
    "news": {
        "scheduler": {"minute": "10m"},
        "backoff": {"empty_rounds": 3, "minute": "30m"},
        "retention_days": 7,
        "aliases": {},
    },
}
# 通知通道默认只开浏览器：浏览器通知是内置能力，不需要任何凭据。
# `telegram.chat_id` 与 `webhook.url` 是非敏感的接收方信息，可以落库；对应的 bot token
# 与签名密钥只经环境变量注入，不在这份文档里，也不经 HTTP 回读。
DEFAULT_NOTIFICATIONS: dict[str, Any] = {
    "channels": ["browser"],
    # 通知里链接的站点地址；空串表示通知不带链接（Telegram 不传按钮，浏览器点击回首页）。
    # 它是用户自己填的地址，不从请求头 `Host` 推断：反代后面的进程看到的 `Host` 未必是
    # 用户浏览器里的那个地址。
    "base_url": "",
    "telegram": {"chat_id": ""},
    "webhook": {"url": ""},
}
# 自选异动规则（MKACG-1028）：全局模板 → 个股覆盖 → ATR 自动阈值。
# 本域只负责存与读，形状校验、阈值换算与判定都在 `app.alerts`；默认值是一份空规则表，
# 因此「一条规则都没配」时扫描什么也不做，不会凭空产生提醒。
DEFAULT_NOTIFY_RULES: dict[str, Any] = {
    "auto_threshold": True,
    "atr_period": 20,
    "atr_multiple": "1.5",
    "templates": [],
    "overrides": {},
}
# Agent 模型端点（MKACG-1040）：地址、模型、并发上限、超时、重试次数与退避底数。
# 地址与模型留空表示「用环境变量里的值」——`AGENT_BASE_URL` / `AGENT_MODEL` 由部署侧
# 注入，代码里不写死某个供应商的模型名。密钥不在这份文档里，只在环境变量。
DEFAULT_AGENT: dict[str, Any] = {
    "base_url": "",
    "model": "",
    "max_concurrency": 8,
    "timeout_seconds": 60.0,
    "max_retries": 2,
    "retry_backoff_seconds": 0.5,
    # 提示词模板表（MKACG-1041）：用户在设置页维护的 system / user 模板与行情根数。
    # 本域只负责原样存取，占位变量白名单与渲染都是 `app.agent` 的纯函数；空表表示
    # 「用内置默认模板」，由 `app.agent` 在读取时补上，不在这里复制一份模板正文。
    "templates": [],
    # 单批次生成决策的根数上限（MKACG-1042）：超出在前置校验就拒绝，不许跑到一半才失败。
    "batch_bar_limit": 500,
}

# Agent 分组的数值区间：写入校验（接口契约）与读取收紧共用这一份，避免两处各写一遍。
AGENT_MAX_CONCURRENCY_RANGE = (1, 32)
AGENT_TIMEOUT_SECONDS_RANGE = (1.0, 600.0)
AGENT_MAX_RETRIES_RANGE = (0, 5)
AGENT_RETRY_BACKOFF_SECONDS_RANGE = (0.1, 30.0)
AGENT_BATCH_BAR_LIMIT_RANGE = (1, 5000)


@dataclass(frozen=True, slots=True)
class SettingsRecord:
    """一份设置文档的只读视图。

    `api_key` 是明文，只允许进程内使用；HTTP 层只能读 `api_key_masked` 与
    `api_configured`。
    """

    execution: Mapping[str, Any]
    risk: Mapping[str, Any]
    costs: Mapping[str, Any]
    backtest: Mapping[str, Any]
    display: Mapping[str, Any]
    risk_defaults: Mapping[str, Any]
    data_sources: Mapping[str, Any]
    notifications: Mapping[str, Any]
    notify_rules: Mapping[str, Any]
    agent: Mapping[str, Any]
    api_configured: bool
    api_key_masked: str | None
    api_key: str | None
    updated_at: datetime

    def __post_init__(self) -> None:
        for name in (
            "execution",
            "risk",
            "costs",
            "backtest",
            "display",
            "risk_defaults",
            "data_sources",
            "notifications",
            "notify_rules",
            "agent",
        ):
            object.__setattr__(self, name, MappingProxyType(dict(getattr(self, name))))
        if self.updated_at.tzinfo is None:
            raise InvariantViolation("设置文档的 updated_at 必须带时区")


def normalize_homepage_pinned(value: object, *, available: Collection[str]) -> list[str]:
    """校验首页置顶清单并去掉首尾空白；违规抛 `ValidationError`（HTTP 400）。

    规则按契约固定：必须是数组、元素必须是非空字符串、最多 5 个、不许重复、
    每个标的都要在自选里。校验放在写入路径上：非法清单存进设置文档后，首页会
    渲染出不存在的标的，用户无从看出是数据坏了还是行情没同步。
    """

    if not isinstance(value, list):
        raise ValidationError("首页置顶清单必须是字符串数组")

    pinned: list[str] = []
    for item in value:
        if not isinstance(item, str):
            raise ValidationError("首页置顶清单的元素必须是字符串")
        inst_id = item.strip()
        if not inst_id:
            raise ValidationError("首页置顶清单里不能有空标的")
        if len(inst_id) > _HOMEPAGE_PINNED_MAX_LENGTH:
            raise ValidationError(f"首页置顶标的名过长: {inst_id!r}")
        if inst_id in pinned:
            raise ValidationError(f"首页置顶清单里有重复标的: {inst_id}")
        pinned.append(inst_id)

    if len(pinned) > HOMEPAGE_PINNED_LIMIT:
        raise ValidationError(f"首页置顶最多 {HOMEPAGE_PINNED_LIMIT} 个标的，收到 {len(pinned)} 个")
    missing = [inst_id for inst_id in pinned if inst_id not in available]
    if missing:
        raise ValidationError(f"首页置顶标的必须在自选里: {', '.join(missing)}")
    return pinned


def _parse(name: str, value: str) -> dict[str, Any]:
    parsed = json.loads(value)
    if not isinstance(parsed, dict):
        raise InvariantViolation(f"设置分组 {name} 不是 JSON 对象")
    return parsed


def _dump(value: Mapping[str, Any]) -> str:
    return json.dumps(dict(value), ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def _merged(defaults: Mapping[str, Any], value: Mapping[str, Any]) -> dict[str, Any]:
    merged = dict(defaults)
    merged.update({key: item for key, item in value.items() if key in defaults})
    return merged


def _execution_view(value: Mapping[str, Any]) -> dict[str, Any]:
    """只保留 v6 仍展示的自动执行开关；旧行里的模式与紧急停止直接忽略。"""

    enabled = value.get("auto_trading_enabled", False)
    return {"auto_trading_enabled": enabled if isinstance(enabled, bool) else False}


def _data_sources_view(value: Mapping[str, Any]) -> dict[str, Any]:
    subscribed = value.get("subscribed_instruments", [])
    if not isinstance(subscribed, list):
        subscribed = []
    return {
        "subscribed_instruments": [
            item for item in subscribed if isinstance(item, str) and item.strip()
        ],
        "macro": _macro_view(value.get("macro")),
        "equity": _equity_view(value.get("equity")),
        "news": _news_view(value.get("news")),
    }


def _macro_series_view(value: Any) -> dict[str, dict[str, str]]:
    """`{序列: {粒度: provider}}` 的形状收紧：只留非空字符串。"""

    if not isinstance(value, Mapping):
        return {}
    cleaned: dict[str, dict[str, str]] = {}
    for series_id, entry in value.items():
        if not isinstance(series_id, str) or not isinstance(entry, Mapping):
            continue
        granularities = {
            key: item.strip()
            for key, item in entry.items()
            if isinstance(key, str) and isinstance(item, str) and item.strip()
        }
        if granularities:
            cleaned[series_id] = granularities
    return cleaned


def _merge_series(base: Any, incoming: Any) -> dict[str, dict[str, str]]:
    merged = _macro_series_view(base)
    for series_id, entry in _macro_series_view(incoming).items():
        merged[series_id] = {**merged.get(series_id, {}), **entry}
    return merged


def _merge_scheduler(base: Any, incoming: Any) -> dict[str, str]:
    merged: dict[str, str] = {}
    for source in (base, incoming):
        if not isinstance(source, Mapping):
            continue
        merged.update(
            {
                key: item.strip()
                for key, item in source.items()
                if isinstance(key, str) and isinstance(item, str) and item.strip()
            }
        )
    return merged


def _macro_view(value: Any) -> dict[str, Any]:
    """宏观分组：缺项用默认值补齐，已保存的值优先。"""

    defaults = DEFAULT_DATA_SOURCES["macro"]
    macro = value if isinstance(value, Mapping) else {}
    return {
        "series": _merge_series(defaults.get("series"), macro.get("series")),
        "scheduler": _merge_scheduler(defaults.get("scheduler"), macro.get("scheduler")),
    }


def _equity_view(value: Any) -> dict[str, Any]:
    """美股分组：缺项用默认值补齐，已保存的值优先。"""

    defaults = DEFAULT_DATA_SOURCES["equity"]
    equity = value if isinstance(value, Mapping) else {}
    provider = equity.get("provider")
    symbols = equity.get("symbols")
    return {
        "provider": provider.strip()
        if isinstance(provider, str) and provider.strip()
        else defaults["provider"],
        "symbols": (
            [item.strip() for item in symbols if isinstance(item, str) and item.strip()]
            if isinstance(symbols, list)
            else list(defaults["symbols"])
        ),
        "scheduler": _merge_scheduler(defaults.get("scheduler"), equity.get("scheduler")),
    }


def _clean_aliases(value: Any) -> dict[str, list[str]]:
    """`{标的: [关键词, ...]}` 的形状收紧：去空白、去空项、保持提交顺序。"""

    if not isinstance(value, Mapping):
        return {}
    cleaned: dict[str, list[str]] = {}
    for inst_id, texts in value.items():
        if not isinstance(inst_id, str) or not inst_id.strip() or not isinstance(texts, list):
            continue
        items = [item.strip() for item in texts if isinstance(item, str) and item.strip()]
        if items:
            cleaned[inst_id.strip()] = items
    return cleaned


def _news_view(value: Any) -> dict[str, Any]:
    """新闻分组：缺项用默认值补齐，已保存的值优先。

    每个子项都按项合并：只改 `scheduler.minute` 时不能把 `aliases` 清空，否则「改一次
    周期」会静默丢掉所有标的的关键词。别名表整体替换（提交的是完整清单），与美股的
    标的清单同一约定。
    """

    defaults = DEFAULT_DATA_SOURCES["news"]
    news = value if isinstance(value, Mapping) else {}
    backoff = news.get("backoff")
    backoff = backoff if isinstance(backoff, Mapping) else {}
    empty_rounds = backoff.get("empty_rounds")
    retention_days = news.get("retention_days")
    aliases = news.get("aliases")
    return {
        "scheduler": _merge_scheduler(defaults.get("scheduler"), news.get("scheduler")),
        "backoff": {
            "empty_rounds": empty_rounds
            if isinstance(empty_rounds, int) and not isinstance(empty_rounds, bool)
            else defaults["backoff"]["empty_rounds"],
            "minute": _merge_scheduler({"minute": defaults["backoff"]["minute"]}, backoff).get(
                "minute", defaults["backoff"]["minute"]
            ),
        },
        "retention_days": retention_days
        if isinstance(retention_days, int) and not isinstance(retention_days, bool)
        else defaults["retention_days"],
        "aliases": _clean_aliases(aliases) if aliases is not None else dict(defaults["aliases"]),
    }


def _merge_data_sources(
    current: Mapping[str, Any],
    incoming: Mapping[str, Any],
) -> dict[str, Any]:
    """按分组合并数据源设置；`macro`、`equity` 与 `news` 再下探一层。

    直接 `{**current, **incoming}` 会让「只改 vix.minute」把其它序列与调度周期一起覆盖
    掉。设置页只提交改动的字段，因此合并必须下探到 `series`、`scheduler` 与 `providers`。
    美股的标的清单整体替换（提交的是完整清单），provider 与调度周期按提交项覆盖；新闻的
    别名表同样整体替换，地址、周期与退避轮次按提交项覆盖。
    """

    merged = dict(current)
    macro = incoming.get("macro")
    equity = incoming.get("equity")
    news = incoming.get("news")
    for key, value in incoming.items():
        if key not in {"macro", "equity", "news"}:
            merged[key] = value
    if isinstance(macro, Mapping):
        base = current.get("macro")
        base = base if isinstance(base, Mapping) else {}
        merged["macro"] = {
            "series": _merge_series(base.get("series"), macro.get("series")),
            "scheduler": _merge_scheduler(base.get("scheduler"), macro.get("scheduler")),
        }
    if isinstance(equity, Mapping):
        base = current.get("equity")
        base = base if isinstance(base, Mapping) else {}
        merged_equity: dict[str, Any] = dict(base)
        if isinstance(equity.get("provider"), str) and equity["provider"].strip():
            merged_equity["provider"] = equity["provider"].strip()
        if isinstance(equity.get("symbols"), list):
            merged_equity["symbols"] = [
                item.strip() for item in equity["symbols"] if isinstance(item, str) and item.strip()
            ]
        if isinstance(equity.get("scheduler"), Mapping):
            merged_equity["scheduler"] = _merge_scheduler(
                base.get("scheduler"), equity.get("scheduler")
            )
        merged["equity"] = merged_equity
    if isinstance(news, Mapping):
        base = current.get("news")
        base = base if isinstance(base, Mapping) else {}
        merged_news: dict[str, Any] = dict(base)
        retention_days = news.get("retention_days")
        if isinstance(retention_days, int) and not isinstance(retention_days, bool):
            merged_news["retention_days"] = retention_days
        if isinstance(news.get("scheduler"), Mapping):
            merged_news["scheduler"] = _merge_scheduler(
                base.get("scheduler"), news.get("scheduler")
            )
        if isinstance(news.get("backoff"), Mapping):
            merged_news["backoff"] = {
                **_merge_scheduler(base.get("backoff"), news.get("backoff")),
                "empty_rounds": news["backoff"].get(
                    "empty_rounds", (base.get("backoff") or {}).get("empty_rounds")
                ),
            }
        if isinstance(news.get("aliases"), Mapping):
            merged_news["aliases"] = {
                inst_id.strip(): [item.strip() for item in texts if isinstance(item, str)]
                for inst_id, texts in news["aliases"].items()
                if isinstance(inst_id, str) and inst_id.strip() and isinstance(texts, list)
            }
        merged["news"] = merged_news
    return _data_sources_view(merged)


def _notifications_view(value: Mapping[str, Any]) -> dict[str, Any]:
    """收紧通知分组：通道名去重、去空白（空列表表示一个通道都不开），接收方信息去空白。

    订阅分组只做纯结构清洗（通道名、类型清单去重去空白、最低严重度去空白），不在这里
    补默认值也不判断类型是否有效：默认值属于投递语义，由事件层在投递时补齐；类型清单
    的合法性由接口契约校验。
    """

    channels = value.get("channels", [])
    if not isinstance(channels, list):
        channels = []
    return {
        "channels": list(
            dict.fromkeys(
                item.strip() for item in channels if isinstance(item, str) and item.strip()
            )
        ),
        "subscriptions": _subscriptions_view(value.get("subscriptions")),
        # 尾部斜杠在这里统一去掉：写路径与读路径都经过本函数，存进去与读回来的值一致，
        # 拼链接时不会出现 `//watchlist`。
        "base_url": _nested_text(value, "base_url").rstrip("/"),
        "telegram": {"chat_id": _nested_text(value.get("telegram"), "chat_id")},
        "webhook": {"url": _nested_text(value.get("webhook"), "url")},
    }


def _subscriptions_view(value: Any) -> dict[str, Any]:
    """`{通道: {types, min_severity}}` 的形状收紧；缺失的项不补，交给投递侧的默认值。"""

    if not isinstance(value, Mapping):
        return {}
    cleaned: dict[str, Any] = {}
    for channel, entry in value.items():
        if not isinstance(channel, str) or not isinstance(entry, Mapping):
            continue
        name = channel.strip()
        if not name:
            continue
        item: dict[str, Any] = {}
        types = entry.get("types")
        if isinstance(types, list):
            item["types"] = list(
                dict.fromkeys(
                    text
                    for text in (t.strip() if isinstance(t, str) else "" for t in types)
                    if text
                )
            )
        severity = entry.get("min_severity")
        if isinstance(severity, str) and severity.strip():
            item["min_severity"] = severity.strip()
        if item:
            cleaned[name] = item
    return cleaned


def _merge_subscriptions(current: Any, incoming: Any) -> dict[str, Any]:
    """按通道、按字段合并订阅：请求里没出现的通道与字段保持库中原值。

    不做整块替换：只改一个通道时，其余通道的订阅不能跟着变成默认值；只改最低严重度
    时，该通道的类型清单也必须保留。
    """

    merged = _subscriptions_view(current)
    for channel, entry in _subscriptions_view(incoming).items():
        merged[channel] = {**merged.get(channel, {}), **entry}
    return merged


def _notify_rules_view(value: Mapping[str, Any]) -> dict[str, Any]:
    """收紧规则文档的顶层：模板与覆盖原样保留，形状与合法值由 `app.alerts` 校验。

    本域不重复实现规则的业务校验：同一条规则有两个校验点，迟早会出现「这里放了行、
    那里挡住」的分歧。写入前已由接口调用 `app.alerts` 校验过，读回来只需保证顶层
    五个键在、类型对得上。
    """

    auto_threshold = value.get("auto_threshold", True)
    atr_period = value.get("atr_period", 20)
    atr_multiple = value.get("atr_multiple", "1.5")
    templates = value.get("templates", [])
    overrides = value.get("overrides", {})
    return {
        "auto_threshold": auto_threshold if isinstance(auto_threshold, bool) else True,
        "atr_period": atr_period if isinstance(atr_period, int) else 20,
        "atr_multiple": atr_multiple if isinstance(atr_multiple, str) else "1.5",
        "templates": templates if isinstance(templates, list) else [],
        "overrides": overrides if isinstance(overrides, Mapping) else {},
    }


def _nested_text(group: Any, key: str) -> str:
    """子分组里的一个文本字段；缺失或类型不对时给空字符串。"""

    if not isinstance(group, Mapping):
        return ""
    value = group.get(key)
    return value.strip() if isinstance(value, str) else ""


def _bounded_int(value: Any, default: int, bounds: tuple[int, int]) -> int:
    """整数取值收紧到区间内；类型不对（含 `bool`）时给默认值。"""

    if isinstance(value, bool) or not isinstance(value, int):
        return default
    return min(max(value, bounds[0]), bounds[1])


def _bounded_float(value: Any, default: float, bounds: tuple[float, float]) -> float:
    """浮点取值收紧到区间内；类型不对（含 `bool`）时给默认值。"""

    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return default
    return min(max(float(value), bounds[0]), bounds[1])


def _template_list(value: Any) -> list[dict[str, Any]]:
    """提示词模板表原样保留，只保证形状是「字典的列表」。

    与 `notify_rules` 同一口径：变量白名单、根数区间与版本号由 `app.agent` 校验，
    本域不重复实现一份，否则「这里放了行、那里挡住」的分歧迟早出现。
    """

    if not isinstance(value, list):
        return []
    return [dict(item) for item in value if isinstance(item, Mapping)]


def _agent_view(value: Mapping[str, Any]) -> dict[str, Any]:
    """收紧 Agent 分组：文本去空白、地址去尾部斜杠、数值越界退回默认值。

    写入路径已按接口契约校验过类型与区间（`app.api.schemas.agent`）；这里再兜一次是
    为了容忍旧行与手工改库留下的坏值——「并发 0」「超时 -1」读出来是没法用的配置，
    前端只能显示，不该由它猜该用多少。地址留空表示用环境变量里的值。
    """

    return {
        "base_url": _nested_text(value, "base_url").rstrip("/"),
        "model": _nested_text(value, "model"),
        "max_concurrency": _bounded_int(
            value.get("max_concurrency"),
            DEFAULT_AGENT["max_concurrency"],
            AGENT_MAX_CONCURRENCY_RANGE,
        ),
        "timeout_seconds": _bounded_float(
            value.get("timeout_seconds"),
            DEFAULT_AGENT["timeout_seconds"],
            AGENT_TIMEOUT_SECONDS_RANGE,
        ),
        "max_retries": _bounded_int(
            value.get("max_retries"),
            DEFAULT_AGENT["max_retries"],
            AGENT_MAX_RETRIES_RANGE,
        ),
        "retry_backoff_seconds": _bounded_float(
            value.get("retry_backoff_seconds"),
            DEFAULT_AGENT["retry_backoff_seconds"],
            AGENT_RETRY_BACKOFF_SECONDS_RANGE,
        ),
        "batch_bar_limit": _bounded_int(
            value.get("batch_bar_limit"),
            DEFAULT_AGENT["batch_bar_limit"],
            AGENT_BATCH_BAR_LIMIT_RANGE,
        ),
        "templates": _template_list(value.get("templates")),
    }


def _default_row(moment: datetime) -> SettingsRow:
    return SettingsRow(
        id=SETTINGS_ID,
        execution=_dump(DEFAULT_EXECUTION),
        risk=_dump(DEFAULT_RISK),
        costs=_dump(DEFAULT_COSTS),
        backtest=_dump(DEFAULT_BACKTEST),
        display=_dump(DEFAULT_DISPLAY),
        risk_defaults=_dump(DEFAULT_RISK_DEFAULTS),
        data_sources=_dump(DEFAULT_DATA_SOURCES),
        notifications=_dump(DEFAULT_NOTIFICATIONS),
        notify_rules=_dump(DEFAULT_NOTIFY_RULES),
        agent=_dump(DEFAULT_AGENT),
        okx_api_key=None,
        updated_at=moment,
    )


def _record(row: SettingsRow) -> SettingsRecord:
    runtime = get_settings()
    api_key = row.okx_api_key or runtime.okx_api_key or None
    return SettingsRecord(
        execution=_execution_view(_parse("execution", row.execution)),
        risk=_merged(DEFAULT_RISK, _parse("risk", row.risk)),
        costs=_merged(DEFAULT_COSTS, _parse("costs", row.costs)),
        backtest=_merged(DEFAULT_BACKTEST, _parse("backtest", row.backtest)),
        display=_merged(DEFAULT_DISPLAY, _parse("display", row.display)),
        risk_defaults=_merged(DEFAULT_RISK_DEFAULTS, _parse("risk_defaults", row.risk_defaults)),
        data_sources=_data_sources_view(_parse("data_sources", row.data_sources)),
        notifications=_notifications_view(_parse("notifications", row.notifications)),
        notify_rules=_notify_rules_view(_parse("notify_rules", row.notify_rules)),
        agent=_agent_view(_parse("agent", row.agent)),
        api_configured=bool(api_key),
        api_key_masked=MASKED_API_KEY if api_key else None,
        api_key=api_key,
        updated_at=row.updated_at,
    )


def _row_for_update(session: Session, now: datetime) -> SettingsRow:
    row = session.get(SettingsRow, SETTINGS_ID)
    if row is None:
        row = _default_row(now)
        session.add(row)
    return row


def load_settings(*, clock: Clock | None = None) -> SettingsRecord:
    """读取设置；首次读取时写入默认文档，保证 `updated_at` 在后续读取中稳定。"""

    moment = (clock or SystemClock()).now()
    with session_scope() as session:
        row = _row_for_update(session, moment)
        session.flush()
        return _record(row)


def read_settings(*, clock: Clock | None = None) -> SettingsRecord:
    """只读地取设置：表里还没有记录时返回默认文档，**不插入**。

    与 `load_settings` 的区别只在这一处。预览这类「不许落库」的读路径要能读到默认
    模板，又不能为了让 `updated_at` 稳定而先写一行——那会让「本次没有写数据库」的
    自证变成假话。
    """

    moment = (clock or SystemClock()).now()
    with session_scope() as session:
        row = session.get(SettingsRow, SETTINGS_ID)
        return _record(row) if row is not None else _record(_default_row(moment))


def save_settings(
    *,
    execution: Mapping[str, Any] | None = None,
    risk: Mapping[str, Any] | None = None,
    costs: Mapping[str, Any] | None = None,
    backtest: Mapping[str, Any] | None = None,
    display: Mapping[str, Any] | None = None,
    risk_defaults: Mapping[str, Any] | None = None,
    data_sources: Mapping[str, Any] | None = None,
    notifications: Mapping[str, Any] | None = None,
    notify_rules: Mapping[str, Any] | None = None,
    agent: Mapping[str, Any] | None = None,
    subscribed_instruments: Sequence[str] | None = None,
    api_key: str | None = None,
    clock: Clock | None = None,
) -> SettingsRecord:
    """按分组部分更新设置；未提交的分组保持原值。

    `api_key` 只在非空时覆盖；空字符串表示「本次不修改」，不会把已有密钥清空。
    `subscribed_instruments` 单独给出时只替换订阅清单。
    `notifications` 按子项合并：只提交 `channels` 时，已有的 chat_id 与接收地址保持原值。
    """

    moment = (clock or SystemClock()).now()
    with session_scope() as session:
        row = _row_for_update(session, moment)
        if execution is not None:
            row.execution = _dump(_execution_view(execution))
        if risk is not None:
            row.risk = _dump(_merged(DEFAULT_RISK, risk))
        if costs is not None:
            row.costs = _dump(_merged(DEFAULT_COSTS, costs))
        if backtest is not None:
            row.backtest = _dump(_merged(DEFAULT_BACKTEST, backtest))
        if display is not None:
            row.display = _dump(_merged(DEFAULT_DISPLAY, display))
        if risk_defaults is not None:
            row.risk_defaults = _dump(_merged(DEFAULT_RISK_DEFAULTS, risk_defaults))
        if data_sources is not None:
            current_sources = _data_sources_view(_parse("data_sources", row.data_sources))
            row.data_sources = _dump(_merge_data_sources(current_sources, data_sources))
        if subscribed_instruments is not None:
            current = _data_sources_view(_parse("data_sources", row.data_sources))
            current["subscribed_instruments"] = [
                item for item in subscribed_instruments if isinstance(item, str) and item.strip()
            ]
            row.data_sources = _dump(current)
        if notify_rules is not None:
            row.notify_rules = _dump(_notify_rules_view(notify_rules))
        if agent is not None:
            current_agent = _agent_view(_parse("agent", row.agent))
            row.agent = _dump(_agent_view({**current_agent, **agent}))
        if notifications is not None:
            current = _notifications_view(_parse("notifications", row.notifications))
            merged = {**current, **notifications}
            merged["subscriptions"] = _merge_subscriptions(
                current.get("subscriptions"), notifications.get("subscriptions")
            )
            row.notifications = _dump(_notifications_view(merged))
        if api_key is not None and api_key.strip():
            row.okx_api_key = api_key.strip()
        row.updated_at = moment
        session.flush()
        record = _record(row)

    if record.api_key:
        get_settings().okx_api_key = record.api_key
    return record


def apply_saved_settings() -> None:
    """把已保存的 API Key 应用到进程配置；没有保存过时保留环境变量里的值。"""

    record = load_settings()
    if record.api_key:
        get_settings().okx_api_key = record.api_key
