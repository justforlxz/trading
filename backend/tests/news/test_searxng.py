"""searxng 客户端：`categories=news` 是硬要求，「引擎全挂」与「没有新闻」必须分开。

上游用 `httpx.MockTransport` 驱动，不连真实 searxng；真实上游的形状另有手工实测
（见 issue 的 AC 证据）。
"""

from __future__ import annotations

from datetime import UTC, datetime

import httpx
import pytest

from app.core import UpstreamError
from app.news.searxng import CATEGORY, parse_page, search

BASE_URL = "https://searxng.example"


def _client(handler: httpx.MockTransport) -> httpx.Client:
    return httpx.Client(transport=handler, follow_redirects=True)


def _payload(*, results: list[dict[str, object]], unresponsive: list[object]) -> dict[str, object]:
    return {"query": "AST SpaceMobile", "results": results, "unresponsive_engines": unresponsive}


def test_parse_page_maps_every_documented_field() -> None:
    page = parse_page(
        _payload(
            results=[
                {
                    "title": "AST SpaceMobile Q3 Revenue $42.3M",
                    "url": "https://shattered.io/ast-q3/",
                    "content": "BlueBird launch plan",
                    "engine": "brave.news",
                    "publishedDate": "2026-11-30T12:00:00+00:00",
                }
            ],
            unresponsive=[["reuters", "HTTP error"]],
        )
    )

    assert page.unresponsive_engines == ("reuters",)
    hit = page.hits[0]
    assert hit.title == "AST SpaceMobile Q3 Revenue $42.3M"
    assert hit.url == "https://shattered.io/ast-q3/"
    assert hit.summary == "BlueBird launch plan"
    assert hit.engine == "brave.news"
    assert hit.domain == "shattered.io"
    assert hit.published_at == datetime(2026, 11, 30, 12, 0, tzinfo=UTC)


def test_parse_page_tolerates_missing_published_date() -> None:
    """searxng 不保证每条结果都有发布时间；缺就留空，不拿抓取时间顶替。"""

    page = parse_page(
        _payload(
            results=[{"title": "x", "url": "https://example.com/x", "content": ""}],
            unresponsive=[],
        )
    )

    assert page.hits[0].published_at is None
    assert page.hits[0].summary is None


def test_parse_page_drops_hits_without_title_or_url() -> None:
    page = parse_page(
        _payload(
            results=[
                {"title": "", "url": "https://example.com/a"},
                {"title": "no url", "url": ""},
                {"title": "ok", "url": "https://example.com/b"},
            ],
            unresponsive=[],
        )
    )

    assert [item.title for item in page.hits] == ["ok"]


def test_parse_page_accepts_flat_unresponsive_names() -> None:
    page = parse_page(_payload(results=[], unresponsive=["brave.news", "google news"]))

    assert page.unresponsive_engines == ("brave.news", "google news")


@pytest.mark.parametrize("payload", [[], {"results": None}, "not a dict"])
def test_parse_page_rejects_unexpected_shapes(payload: object) -> None:
    """结构不认识就报错，不当成空结果。"""

    with pytest.raises(UpstreamError):
        parse_page(payload)


def _recording(handler: object) -> tuple[httpx.MockTransport, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def record(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)  # type: ignore[operator]

    return httpx.MockTransport(record), seen


def test_search_always_sends_news_category() -> None:
    """`categories=news` 是硬要求：不带它走 general，实测几乎抓不到结果。"""

    transport, seen = _recording(
        lambda _: httpx.Response(
            200, json=_payload(results=[{"title": "t", "url": "https://e.com/t"}], unresponsive=[])
        )
    )

    with _client(transport) as client:
        search(client, BASE_URL, "AST SpaceMobile")

    assert seen[0].url.path == "/search"
    assert seen[0].url.params["categories"] == CATEGORY == "news"
    assert seen[0].url.params["q"] == "AST SpaceMobile"
    assert seen[0].url.params["format"] == "json"


def test_search_treats_empty_results_with_dead_engines_as_failure() -> None:
    """引擎全挂 + 无结果 = 采集失败，不能静默成「今天没新闻」。"""

    transport = httpx.MockTransport(
        lambda _: httpx.Response(
            200, json=_payload(results=[], unresponsive=[["brave.news", "timeout"]])
        )
    )

    with _client(transport) as client, pytest.raises(UpstreamError, match=r"brave\.news"):
        search(client, BASE_URL, "Nvidia")


def test_search_returns_empty_page_when_engines_are_healthy() -> None:
    """引擎都正常但没有命中：这才是「今天没新闻」。"""

    transport = httpx.MockTransport(
        lambda _: httpx.Response(200, json=_payload(results=[], unresponsive=[]))
    )

    with _client(transport) as client:
        page = search(client, BASE_URL, "Nvidia")

    assert page.hits == ()
    assert page.unresponsive_engines == ()


def test_search_keeps_results_when_some_engines_are_dead() -> None:
    """只要 results 有值，部分引擎不可用是常态，不影响这批结果。"""

    transport = httpx.MockTransport(
        lambda _: httpx.Response(
            200,
            json=_payload(
                results=[{"title": "t", "url": "https://e.com/t", "engine": "brave.news"}],
                unresponsive=[["duckduckgo news", "timeout"]],
            ),
        )
    )

    with _client(transport) as client:
        page = search(client, BASE_URL, "Nvidia")

    assert len(page.hits) == 1
    assert page.unresponsive_engines == ("duckduckgo news",)


def test_search_maps_network_error_to_upstream_error() -> None:
    transport = httpx.MockTransport(lambda _: httpx.Response(503))

    with _client(transport) as client, pytest.raises(UpstreamError, match="HTTP 503"):
        search(client, BASE_URL, "Nvidia")


def test_search_maps_connection_error_to_upstream_error() -> None:
    """地址不可达：上游错误，由服务层记成这一条查询失败。"""

    def boom(_: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused")

    transport = httpx.MockTransport(boom)

    with _client(transport) as client, pytest.raises(UpstreamError, match="请求失败"):
        search(client, BASE_URL, "Nvidia")


def test_search_maps_invalid_json_to_upstream_error() -> None:
    transport = httpx.MockTransport(lambda _: httpx.Response(200, text="<html>nope</html>"))

    with _client(transport) as client, pytest.raises(UpstreamError, match="JSON"):
        search(client, BASE_URL, "Nvidia")
