"""searxng 搜索接口的最小客户端：发一条 `categories=news` 查询，解析成候选列表。

上游形状（`GET {base_url}/search?q=...&format=json&categories=news`）：

```json
{
  "results": [{"title": "...", "url": "...", "content": "...",
               "engine": "brave.news", "publishedDate": "2026-11-30T12:00:00+00:00"}],
  "unresponsive_engines": [["duckduckgo news", "timeout"], ["reuters", "HTTP error"]]
}
```

**`categories=news` 是硬要求**：不带它走 general 分类，实测几乎抓不到东西（brave 限流、
duckduckgo 验证码、google 拒绝访问）。查询串在这里统一拼，调用方传不了别的分类。

**「引擎全挂」与「没有新闻」必须分开**：`unresponsive_engines` 非空**且** `results` 为空
时，这一条查询是**采集失败**，抛 `UpstreamError`——它不是「今天没新闻」，静默当成空
结果会让整条新闻渠道在我们完全抓不到东西时显示成正常。反过来只要 `results` 有值，
`unresponsive_engines` 非空是常态（`brave.news` / `google news` / `reuters` 长期不可
用），不影响这批结果照常入库。

地址只从配置读，实现里不写 URL；`httpx.Client` 由调用方注入，方便测试换成
`MockTransport`，也让同一轮的多条查询复用一条连接。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

import httpx

from app.core import UpstreamError

__all__ = [
    "CATEGORY",
    "HTTP_TIMEOUT",
    "USER_AGENT",
    "SearchHit",
    "SearchPage",
    "parse_page",
    "search",
]

#: 必须带的分类：不带它走 general，实测基本抓不到结果。
CATEGORY = "news"
#: 单条查询的超时。searxng 会串行等它配置的多个引擎，10 秒实测经常不够。
HTTP_TIMEOUT = httpx.Timeout(30.0)
USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/120.0.0.0 Safari/537.36"
)

_TITLE_LIMIT = 512
_SUMMARY_LIMIT = 4000
_ENGINE_LIMIT = 64
_DOMAIN_LIMIT = 128


@dataclass(frozen=True, slots=True)
class SearchHit:
    """一条搜索结果：标题、链接、摘要、来源引擎与发布时间（可能为空）。"""

    title: str
    url: str
    summary: str | None
    engine: str
    domain: str
    published_at: datetime | None


@dataclass(frozen=True, slots=True)
class SearchPage:
    """一条查询的结果：候选列表 + 这一轮不可用的引擎名（用于日志与失败判定）。"""

    hits: tuple[SearchHit, ...]
    unresponsive_engines: tuple[str, ...]


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _published_at(value: Any) -> datetime | None:
    """`publishedDate` → 带时区的时刻；缺省或格式不认识时给 `None`，不猜时间。"""

    text = _text(value)
    if not text:
        return None
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment.astimezone(UTC)


def _unresponsive(payload: Any) -> tuple[str, ...]:
    """`unresponsive_engines` 的两种形状：`[[名字, 原因]]` 或 `[名字]`。"""

    if not isinstance(payload, list):
        return ()
    names: list[str] = []
    for item in payload:
        name = _text(item[0]) if isinstance(item, (list, tuple)) and item else _text(item)
        if name and name not in names:
            names.append(name)
    return tuple(names)


def _hit(item: Any) -> SearchHit | None:
    """一条上游结果 → 候选；缺标题或链接的项丢弃（没有它们无法去重，也无法引用）。"""

    if not isinstance(item, dict):
        return None
    title = _text(item.get("title"))
    url = _text(item.get("url"))
    if not title or not url:
        return None
    summary = _text(item.get("content"))
    return SearchHit(
        title=title[:_TITLE_LIMIT],
        url=url,
        summary=(summary[:_SUMMARY_LIMIT] or None),
        engine=_text(item.get("engine"))[:_ENGINE_LIMIT] or "unknown",
        domain=urlsplit(url).netloc.lower()[:_DOMAIN_LIMIT] or "unknown",
        published_at=_published_at(item.get("publishedDate")),
    )


def parse_page(payload: Any) -> SearchPage:
    """解析 searxng 的响应体；结构不认识就抛 `UpstreamError`，不当成空结果。"""

    if not isinstance(payload, dict):
        raise UpstreamError("searxng 返回的不是 JSON 对象")
    results = payload.get("results")
    if not isinstance(results, list):
        raise UpstreamError("searxng 响应里没有 results 列表")
    hits = tuple(hit for item in results if (hit := _hit(item)) is not None)
    engines = _unresponsive(payload.get("unresponsive_engines"))
    return SearchPage(hits=hits, unresponsive_engines=engines)


def search(client: httpx.Client, base_url: str, query: str) -> SearchPage:
    """发一条 `categories=news` 查询。

    `results` 为空且 `unresponsive_engines` 非空 → `UpstreamError`（采集失败，不是
    「今天没新闻」）。网络错误与非 200 同样转成 `UpstreamError`，由服务层记为这一条
    查询失败并继续跑下一条。
    """

    url = f"{base_url.rstrip('/')}/search"
    try:
        response = client.get(
            url,
            params={"q": query, "format": "json", "categories": CATEGORY},
            headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
            timeout=HTTP_TIMEOUT,
        )
    except httpx.HTTPError as exc:
        raise UpstreamError(f"searxng 查询 {query!r} 请求失败: {exc}") from exc
    if response.status_code != 200:
        raise UpstreamError(f"searxng 查询 {query!r} 返回 HTTP {response.status_code}")
    try:
        payload = response.json()
    except ValueError as exc:
        raise UpstreamError(f"searxng 查询 {query!r} 返回的不是合法 JSON: {exc}") from exc
    page = parse_page(payload)
    if not page.hits and page.unresponsive_engines:
        # 引擎全挂与「没有新闻」是两件不同的事实：前者要记失败，后者才是空结果。
        raise UpstreamError(
            f"searxng 查询 {query!r} 无结果且引擎不可用: {', '.join(page.unresponsive_engines)}"
        )
    return page
