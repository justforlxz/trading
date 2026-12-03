"""新闻采集的行为：一轮写完、重复抓取幂等、跨查询去重、失败可见、落空退避。

上游用 `app.news.service.search` 的替身驱动（与 `tests/equity` 换 `build_provider`
同一做法），落库、去重与退避全部走真实实现。真实 searxng 的一轮实测见 issue 的
AC 证据。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.config import get_settings
from app.core import UpstreamError
from app.db import session_scope
from app.news import NewsRoundResult, reset_runtime, runtime, sync
from app.news import service as service_module
from app.news.dedup import fingerprint
from app.news.queries import MACRO_QUERY, MARKET_QUERIES
from app.news.searxng import SearchHit, SearchPage
from app.news.store import NewsCandidate, NewsMatch, count_items, item_count_for, save_candidates
from app.settings import save_settings
from app.watchlist import WatchlistItemRow
from tests.factories.instruments import make_ref
from tests.news.conftest import WATCHED, seed_watchlist

NOW = datetime(2026, 12, 3, 16, 0, tzinfo=UTC)


class _FixedClock:
    def __init__(self, moment: datetime) -> None:
        self._moment = moment

    def now(self) -> datetime:
        return self._moment


@pytest.fixture(autouse=True)
def _clean_runtime():
    """进程内状态是单例：用例之间必须清空，否则退避会跨用例生效。"""

    reset_runtime()
    yield
    reset_runtime()


def _hit(title: str, url: str, *, engine: str = "brave.news") -> SearchHit:
    return SearchHit(
        title=title,
        url=url,
        summary="摘要",
        engine=engine,
        domain=url.split("/")[2],
        published_at=datetime(2026, 12, 3, 12, 0, tzinfo=UTC),
    )


def _page(*hits: SearchHit) -> SearchPage:
    return SearchPage(hits=tuple(hits), unresponsive_engines=("reuters",))


def _install(
    monkeypatch: pytest.MonkeyPatch,
    pages: dict[str, SearchPage | Exception],
) -> list[tuple[str, str]]:
    """把 `search` 换成按查询文本查表的替身；返回被调用过的 (地址, 查询)。"""

    calls: list[tuple[str, str]] = []

    def fake(client: object, base_url: str, query: str) -> SearchPage:
        calls.append((base_url, query))
        page = pages.get(query, SearchPage(hits=(), unresponsive_engines=()))
        if isinstance(page, Exception):
            raise page
        return page

    monkeypatch.setattr(service_module, "search", fake)
    return calls


def _associations() -> list[tuple[str, str]]:
    """`(inst_id, matched_query)`，按插入顺序；用来断言「被哪些查询命中」。"""

    from app.news.model import NewsInstrumentRow

    with session_scope() as session:
        return [
            (row.inst_id, row.matched_query)
            for row in session.scalars(
                select(NewsInstrumentRow).order_by(
                    NewsInstrumentRow.inst_id, NewsInstrumentRow.matched_query
                )
            )
        ]


def _round(clock: datetime | None = None, **kwargs: object) -> NewsRoundResult | None:
    return sync(clock=_FixedClock(clock or NOW), **kwargs)  # type: ignore[arg-type]


def test_round_writes_news_and_associates_the_watched_instrument(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """AC1：跑一轮后有新增新闻行，并且关联到了关注列表里的标的。"""

    seed_watchlist()
    _install(monkeypatch, {"AAPL": _page(_hit("Apple ships new chip", "https://e.com/aapl"))})

    result = _round()

    assert result is not None
    assert result.status == "synced"
    assert result.items == 1
    assert result.associations == 1
    assert count_items() == 1
    assert item_count_for(WATCHED) == 1
    assert _associations() == [(WATCHED, "AAPL")]


def test_duplicate_round_writes_nothing_new(monkeypatch: pytest.MonkeyPatch) -> None:
    """AC2：同一轮再跑一次，新闻零新增（URL 规范化生效）。"""

    seed_watchlist()
    _install(monkeypatch, {"AAPL": _page(_hit("Apple ships new chip", "https://e.com/aapl"))})
    first = _round()
    assert first is not None and first.items == 1

    second = _round()

    assert second is not None
    assert second.items == 0
    assert second.associations == 0
    assert count_items() == 1


def test_url_tracking_parameters_collapse_to_one_row(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """同一篇文章带不同跟踪参数：规范化后是同一个 URL，只入库一行。"""

    seed_watchlist()
    _install(
        monkeypatch,
        {
            "AAPL": _page(
                _hit("Apple ships new chip", "https://e.com/aapl?utm_source=brave"),
                _hit("Apple ships new chip", "https://e.com/aapl?utm_medium=news#top"),
            )
        },
    )

    result = _round()

    assert result is not None
    assert result.items == 1
    assert count_items() == 1


def test_same_article_from_two_queries_keeps_both_matched_queries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """AC3：同一篇被两个关键词命中 → 新闻一行、关联两行，`matched_query` 不同。"""

    seed_watchlist()
    save_settings(data_sources={"news": {"aliases": {WATCHED: ["Apple"]}}})
    _install(
        monkeypatch,
        {
            "AAPL": _page(_hit("Apple ships new chip", "https://e.com/aapl")),
            "Apple": _page(_hit("Apple ships new chip", "https://e.com/aapl")),
        },
    )

    result = _round()

    assert result is not None
    assert result.items == 1
    assert result.associations == 2
    assert count_items() == 1
    assert _associations() == [(WATCHED, "AAPL"), (WATCHED, "Apple")]


def test_reposted_article_with_a_different_url_is_merged_by_title(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """第三层去重：URL 不同、标题几乎一样（转载）时合并成一条并保留两边命中。"""

    seed_watchlist()
    save_settings(data_sources={"news": {"aliases": {WATCHED: ["Apple"]}}})
    _install(
        monkeypatch,
        {
            "AAPL": _page(_hit("Apple ships new chip on schedule", "https://a.com/x")),
            "Apple": _page(_hit("Apple ships new chip on schedule today", "https://b.com/y")),
        },
    )

    result = _round()

    assert result is not None
    assert result.items == 1
    assert result.associations == 2
    assert count_items() == 1


def test_unreachable_upstream_is_recorded_as_failed_not_empty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """AC4：地址不可达时这一轮记 failed 并在状态里可见，不产生空结果假象。"""

    seed_watchlist()
    _install(monkeypatch, {query: UpstreamError("连接被拒绝") for query in _all_queries()})

    result = _round()

    assert result is not None
    assert result.status == "failed"
    assert result.items == 0
    assert count_items() == 0
    status = runtime().status()
    assert status["last_round"]["status"] == "failed"
    assert "连接被拒绝" in (status["last_error"] or "")
    assert status["last_success_at"] is None


def test_one_failed_query_does_not_stop_the_others(monkeypatch: pytest.MonkeyPatch) -> None:
    """MUST：单个查询失败不影响其它查询；整轮如实记成 partial。"""

    seed_watchlist()
    pages: dict[str, SearchPage | Exception] = {
        "AAPL": _page(_hit("Apple ships new chip", "https://e.com/aapl")),
        MACRO_QUERY: UpstreamError("searxng 查询无结果且引擎不可用"),
    }
    _install(monkeypatch, pages)

    result = _round()

    assert result is not None
    assert result.status == "partial"
    assert result.synced == 1
    assert result.failed == 1
    assert result.items == 1
    # 部分失败也算「这一轮没拿到完整数据」，错误要留在状态里。
    assert runtime().status()["last_error"] is not None


def test_three_empty_rounds_back_off_to_thirty_minutes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """AC5：连续 3 轮全空后退避到 30 分钟；恢复后回到 10 分钟。"""

    seed_watchlist()
    _install(monkeypatch, {})

    moments = [NOW + timedelta(minutes=10 * index) for index in range(3)]
    results = [_round(moment) for moment in moments]

    assert [item.status for item in results if item is not None] == ["empty", "empty", "empty"]
    assert [item.interval_seconds for item in results if item is not None] == [600, 600, 1800]
    last = results[-1]
    assert last is not None
    assert last.next_run_at == moments[-1] + timedelta(minutes=30)
    assert runtime().status()["degraded"] is True

    # 上游恢复：拿回结果立即回到正常节奏。
    _install(monkeypatch, {"AAPL": _page(_hit("Apple ships new chip", "https://e.com/aapl"))})
    recovered = _round(moments[-1] + timedelta(minutes=30))

    assert recovered is not None
    assert recovered.status == "synced"
    assert recovered.interval_seconds == 600
    assert runtime().status()["consecutive_empty_rounds"] == 0
    assert runtime().status()["degraded"] is False


def test_empty_round_does_not_set_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """「今天没新闻」是成功的一轮，不是失败。"""

    seed_watchlist()
    _install(monkeypatch, {})

    result = _round()

    assert result is not None
    assert result.status == "empty"
    status = runtime().status()
    assert status["last_error"] is None
    assert status["last_success_at"] is not None


def test_scheduled_round_skips_before_the_next_run(monkeypatch: pytest.MonkeyPatch) -> None:
    """采集挂在 1 分钟的调度 tick 上：没到计划时刻就不发上游请求。"""

    seed_watchlist()
    calls = _install(monkeypatch, {})
    _round()

    assert _round(NOW + timedelta(minutes=1), respect_schedule=True) is None
    assert len(calls) == len(_all_queries())


def test_scheduled_round_runs_when_due(monkeypatch: pytest.MonkeyPatch) -> None:
    seed_watchlist()
    _install(monkeypatch, {})
    _round()

    assert _round(NOW + timedelta(minutes=10), respect_schedule=True) is not None


def test_round_does_not_repeat_the_same_query_for_two_forms_of_one_product(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """现货与永续共享 `product_key`：同一段查询只发一次。"""

    from app.instrument import sync_instruments
    from app.watchlist import add_item
    from tests.factories.instruments import make_swap_ref

    sync_instruments([make_ref(), make_swap_ref()])
    add_item(make_ref().inst_id)
    add_item(make_swap_ref().inst_id)
    calls = _install(monkeypatch, {})

    _round()

    assert [query for _base, query in calls].count("AAPL") == 1


def test_round_uses_the_configured_searxng_address(monkeypatch: pytest.MonkeyPatch) -> None:
    """MUST：地址走配置，不写死在抓取实现里。"""

    seed_watchlist()
    monkeypatch.setenv("NEWS_SEARXNG_URL", "https://search.internal")
    get_settings.cache_clear()
    calls = _install(monkeypatch, {})
    try:
        _round()
    finally:
        get_settings.cache_clear()

    assert {base for base, _query in calls} == {"https://search.internal"}


def test_index_and_macro_queries_create_no_associations(monkeypatch: pytest.MonkeyPatch) -> None:
    """大盘与宏观不对应具体标的：新闻入库但不产生关联行。"""

    _install(
        monkeypatch,
        {MARKET_QUERIES[0]: _page(_hit("S&P 500 hits record", "https://e.com/spx"))},
    )

    result = _round()

    assert result is not None
    assert result.items == 1
    assert result.associations == 0
    with session_scope() as session:
        assert list(session.scalars(select(WatchlistItemRow.inst_id))) == []


def _candidate(url: str, title: str, *, inst_id: str | None = WATCHED, query: str = "AAPL"):
    """一条待落库新闻；用来直接构造「很久以前抓到的」行，绕开上游。"""

    return NewsCandidate(
        url_canonical=url,
        title=title,
        summary=None,
        source_engine="brave.news",
        source_domain="e.com",
        published_at=None,
        fingerprint=fingerprint(title),
        matches=() if inst_id is None else (NewsMatch(inst_id=inst_id, query=query),),
    )


def test_news_outside_the_retention_window_is_pruned(monkeypatch: pytest.MonkeyPatch) -> None:
    """MUST 保留窗口：抓取时间早于 7 天的新闻在每轮采集之后清理。"""

    seed_watchlist()
    save_candidates([_candidate("https://e.com/old", "Old news")], now=NOW - timedelta(days=30))
    assert count_items() == 1
    _install(monkeypatch, {})

    result = _round()

    assert result is not None
    assert result.pruned == 1
    assert count_items() == 0
    # 关联行随外键一起走，不留孤儿。
    assert _associations() == []
    assert item_count_for(WATCHED) == 0


def test_news_inside_the_retention_window_is_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    seed_watchlist()
    save_candidates([_candidate("https://e.com/fresh", "Fresh news")], now=NOW - timedelta(days=2))
    _install(monkeypatch, {})

    result = _round()

    assert result is not None
    assert result.pruned == 0
    assert count_items() == 1


def test_retention_window_comes_from_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    """窗口可配：把保留天数改成 1，两天前的新闻就该被清掉。"""

    seed_watchlist()
    save_settings(data_sources={"news": {"retention_days": 1}})
    save_candidates(
        [_candidate("https://e.com/two-days", "Two days old")], now=NOW - timedelta(days=2)
    )
    _install(monkeypatch, {})

    result = _round()

    assert result is not None
    assert result.pruned == 1
    assert count_items() == 0


def test_failed_round_still_prunes(monkeypatch: pytest.MonkeyPatch) -> None:
    """上游挂掉的那一轮也照常清理，否则「采集一直失败」会连带把表撑大。"""

    seed_watchlist()
    save_candidates([_candidate("https://e.com/old", "Old news")], now=NOW - timedelta(days=30))
    _install(monkeypatch, {query: UpstreamError("boom") for query in _all_queries()})

    result = _round()

    assert result is not None
    assert result.status == "failed"
    assert result.pruned == 1
    assert count_items() == 0


def test_round_reports_pruned_count_in_the_status_snapshot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seed_watchlist()
    save_candidates([_candidate("https://e.com/old", "Old news")], now=NOW - timedelta(days=30))
    _install(monkeypatch, {})

    _round()

    assert runtime().status()["last_round"]["pruned"] == 1


def _all_queries() -> list[str]:
    """一轮会发的全部查询：3 个指数 + 1 个宏观 + 关注列表里的标的。"""

    return [*MARKET_QUERIES, MACRO_QUERY, "AAPL"]
