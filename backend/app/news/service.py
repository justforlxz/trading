"""新闻采集的抓取、去重与状态。

一轮 = 关注列表每个标的 1 条主查询（配了别名就按别名追加）+ 3 个大盘指数 + 1 个宏观，
默认 9 条。三条边界必须分清：

- **单条查询失败不影响其它查询**：一条查询抛错只记这一条 `failed`，本轮其余查询照常
  抓取、照常入库。整轮所有查询都失败才把这一轮记成 `failed`，并通过健康组件把原因
  显示出来——「引擎全挂」与「今天没新闻」是两件不同的事实，前者不能静默成后者。
- **落空要退避**：连续 `backoff.empty_rounds` 轮全部落空（每条查询都成功但都没结果）
  就把间隔切到 30 分钟，任何一轮拿回结果立即回到 10 分钟。上游（brave）已经在限流，
  高频打只会更快被墙。
- **同一时刻只有一轮在跑**：非阻塞锁，撞上了直接跳过并记一行日志，不排队。
- **保留窗口**：每轮采集之后按 `retention_days`（默认 7 天）删掉抓取时间过期的新闻，
  关联行随外键一起走。清理挂在同一个 tick 里，不新增定时器；上游挂掉的那一轮也照常清理，
  否则「采集一直失败」会连带把表撑大。

**串行而不是并行**：一轮 9 条查询串行发，单条约 2 秒，整轮十几秒，跑在调度器的后台
线程上，不阻塞任何请求。并行发 9 条只会让已经在限流的 brave 更快被墙，还会让单轮的
上游压力与「同时有多少个新闻渠道」耦合；串行的代价是一轮变长，而一轮的预算是 10 分钟。
"""

from __future__ import annotations

import logging
import time
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime

import httpx

from app.core import Clock, SystemClock, TradingError
from app.news.config import NewsConfig, resolve_config
from app.news.dedup import (
    MAX_URL_LENGTH,
    TITLE_SIMILARITY_THRESHOLD,
    canonical_url,
    fingerprint,
    jaccard,
    title_tokens,
)
from app.news.queries import NewsQuery, build_queries
from app.news.runtime import NewsRuntime, RoundFacts
from app.news.searxng import SearchHit, search
from app.news.store import NewsCandidate, NewsMatch, prune_expired, save_candidates
from app.settings import load_settings
from app.watchlist import tracked_instruments

__all__ = [
    "NewsRoundResult",
    "QueryOutcome",
    "news_status",
    "reset_runtime",
    "runtime",
    "sync",
]

logger = logging.getLogger(__name__)

#: 单条查询的三种结果：抓到结果、成功但没有结果、失败（上游挂了或引擎全挂）。
QUERY_SYNCED = "synced"
QUERY_EMPTY = "empty"
QUERY_FAILED = "failed"

#: 整轮的四种结果：全部成功且有结果、全部成功但全空、部分失败、全部失败。
ROUND_SYNCED = "synced"
ROUND_EMPTY = "empty"
ROUND_PARTIAL = "partial"
ROUND_FAILED = "failed"

_RUNTIME = NewsRuntime()


@dataclass(frozen=True, slots=True)
class QueryOutcome:
    """一条查询的结果；`error` 只在失败时有值。"""

    query: str
    inst_ids: tuple[str, ...]
    status: str
    hits: int
    error: str | None


@dataclass(frozen=True, slots=True)
class NewsRoundResult:
    """一轮采集的结果：查询分布、新增行数、耗时与下一轮的计划时刻。"""

    status: str
    queries: int
    synced: int
    empty: int
    failed: int
    items: int
    associations: int
    #: 本轮清理掉的过期新闻行数（保留窗口之外）。
    pruned: int
    duration_ms: int
    interval_seconds: int
    next_run_at: datetime
    error: str | None
    outcomes: tuple[QueryOutcome, ...]


def runtime() -> NewsRuntime:
    """进程内共享的采集状态；调度器与健康组件读同一份。"""

    return _RUNTIME


def reset_runtime() -> None:
    """清空采集状态；测试在用例之间调用。"""

    _RUNTIME.reset()


def news_status() -> dict:
    """健康组件读的快照：最近一轮做了什么、下次什么时候跑、连空几轮。"""

    return _RUNTIME.status()


def _query_set(config: NewsConfig) -> tuple[NewsQuery, ...]:
    """本轮要发的查询：关注列表里的标的（主查询 + 别名）+ 固定的指数与宏观。"""

    watched = tuple(
        (instrument.symbol, instrument.product_key) for instrument in tracked_instruments()
    )
    return build_queries(watched, config.aliases)


def _matches(query: NewsQuery) -> tuple[NewsMatch, ...]:
    return tuple(NewsMatch(inst_id=inst_id, query=query.text) for inst_id in query.inst_ids)


def _candidates(hits: Sequence[SearchHit], query: NewsQuery) -> list[NewsCandidate]:
    """一条查询的结果 → 候选；缺链接或超长 URL 的项丢弃并记日志。"""

    found: list[NewsCandidate] = []
    for hit in hits:
        url = canonical_url(hit.url)
        if not url:
            logger.debug("新闻候选缺少链接，丢弃: %r", hit.title)
            continue
        if len(url) > MAX_URL_LENGTH:
            # 唯一索引上放不下超长 URL；丢弃而不是让整轮写入失败。
            logger.warning("新闻候选 URL 过长（%d 字符），丢弃: %s", len(url), url[:80])
            continue
        found.append(
            NewsCandidate(
                url_canonical=url,
                title=hit.title,
                summary=hit.summary,
                source_engine=hit.engine,
                source_domain=hit.domain,
                published_at=hit.published_at,
                fingerprint=fingerprint(hit.title),
                matches=_matches(query),
            )
        )
    return found


def _merge_matches(left: Sequence[NewsMatch], right: Sequence[NewsMatch]) -> tuple[NewsMatch, ...]:
    """合并两次命中的查询，保持首次出现的顺序、去掉完全重复的项。"""

    merged: dict[tuple[str | None, str], NewsMatch] = {}
    for match in (*left, *right):
        merged.setdefault((match.inst_id, match.query), match)
    return tuple(merged.values())


def _collapse(candidates: Sequence[NewsCandidate]) -> list[NewsCandidate]:
    """三层去重的第二、三层：先按规范化 URL 收敛，再按标题相似度收敛。

    第一层（URL 规范化）已经在 `_candidates` 里做过了。这里按候选出现的顺序处理，合并
    时把两边的命中查询并到留下的那一条上——否则同一篇文章被两个关键词命中时，关联表
    只会留下最后处理的那一个关键词。
    """

    by_url: dict[str, NewsCandidate] = {}
    for item in candidates:
        kept = by_url.get(item.url_canonical)
        by_url[item.url_canonical] = (
            item
            if kept is None
            else replace(kept, matches=_merge_matches(kept.matches, item.matches))
        )

    collapsed: list[NewsCandidate] = []
    tokens: list[frozenset[str]] = []
    for item in by_url.values():
        current = title_tokens(item.title)
        for index, existing in enumerate(tokens):
            if jaccard(current, existing) >= TITLE_SIMILARITY_THRESHOLD:
                previous = collapsed[index]
                collapsed[index] = replace(
                    previous, matches=_merge_matches(previous.matches, item.matches)
                )
                break
        else:
            collapsed.append(item)
            tokens.append(current)
    return collapsed


def _round_status(outcomes: Sequence[QueryOutcome]) -> tuple[str, str | None]:
    """整轮状态与错误文案：全部失败才算 `failed`，部分失败是 `partial`。"""

    failed = [item for item in outcomes if item.status == QUERY_FAILED]
    if failed and len(failed) == len(outcomes):
        return ROUND_FAILED, "; ".join(item.error or "采集失败" for item in failed)
    if failed:
        return ROUND_PARTIAL, "; ".join(item.error or "采集失败" for item in failed)
    if all(item.status == QUERY_EMPTY for item in outcomes):
        return ROUND_EMPTY, None
    return ROUND_SYNCED, None


def _collect(
    config: NewsConfig,
) -> tuple[list[QueryOutcome], list[NewsCandidate]]:
    """串行跑完本轮全部查询；每条查询自己兜异常，一条挂了不影响其它。"""

    outcomes: list[QueryOutcome] = []
    candidates: list[NewsCandidate] = []
    queries = _query_set(config)
    # 同一个 client 复用连接：9 条查询串行发，不必每条重新握手。
    with httpx.Client(follow_redirects=True) as client:
        for query in queries:
            try:
                page = search(client, config.base_url, query.text)
            except TradingError as exc:
                logger.warning("新闻查询失败: %r: %s", query.text, exc)
                outcomes.append(QueryOutcome(query.text, query.inst_ids, QUERY_FAILED, 0, str(exc)))
                continue
            if not page.hits:
                outcomes.append(QueryOutcome(query.text, query.inst_ids, QUERY_EMPTY, 0, None))
                continue
            logger.info(
                "新闻查询完成: %r 命中 %d 条（当前不可用引擎: %s）",
                query.text,
                len(page.hits),
                ", ".join(page.unresponsive_engines) or "无",
            )
            outcomes.append(
                QueryOutcome(query.text, query.inst_ids, QUERY_SYNCED, len(page.hits), None)
            )
            candidates.extend(_candidates(page.hits, query))
    return outcomes, candidates


def sync(
    *,
    clock: Clock | None = None,
    respect_schedule: bool = False,
) -> NewsRoundResult | None:
    """跑一轮采集并落库；返回本轮结果，跳过的两种情况返回 `None`。

    `respect_schedule` 只由调度器打开：还没到计划时刻就跳过，这样 10 分钟的采集节奏
    可以挂在 1 分钟的调度 tick 上，不用新增定时器。手动入口（测试、排障）不开它，
    想跑就跑。
    """

    now = (clock or SystemClock()).now()
    config = resolve_config(load_settings().data_sources)
    if respect_schedule and not _RUNTIME.due(now):
        logger.debug("新闻采集尚未到计划时刻: next=%s", _RUNTIME.next_run_at)
        return None
    if not _RUNTIME.acquire():
        logger.info("新闻采集跳过（上一轮仍在运行）")
        return None
    started = time.monotonic()
    try:
        outcomes, candidates = _collect(config)
        collapsed = _collapse(candidates)
        items, associations = save_candidates(collapsed, now=now)
        pruned = prune_expired(retention_days=config.retention_days, now=now)
        status, error = _round_status(outcomes)
        duration_ms = int((time.monotonic() - started) * 1000)
        facts = RoundFacts(
            status=status,
            queries=len(outcomes),
            synced=sum(1 for item in outcomes if item.status == QUERY_SYNCED),
            empty=sum(1 for item in outcomes if item.status == QUERY_EMPTY),
            failed=sum(1 for item in outcomes if item.status == QUERY_FAILED),
            items=items,
            associations=associations,
            pruned=pruned,
            error=error,
        )
        interval_seconds, next_run_at = _RUNTIME.record_round(
            now=now,
            duration_ms=duration_ms,
            normal_seconds=config.interval_seconds,
            backoff_seconds=config.backoff_seconds,
            empty_rounds_threshold=config.empty_rounds,
            facts=facts,
        )
    finally:
        _RUNTIME.release()

    logger.info(
        "新闻采集完成: status=%s 查询=%d 成功=%d 落空=%d 失败=%d 新增新闻=%d 新增关联=%d "
        "清理过期=%d 耗时=%dms 间隔=%ds 下次=%s",
        status,
        facts.queries,
        facts.synced,
        facts.empty,
        facts.failed,
        items,
        associations,
        pruned,
        duration_ms,
        interval_seconds,
        next_run_at.isoformat(),
    )
    return NewsRoundResult(
        status=status,
        queries=facts.queries,
        synced=facts.synced,
        empty=facts.empty,
        failed=facts.failed,
        items=items,
        associations=associations,
        pruned=pruned,
        duration_ms=duration_ms,
        interval_seconds=interval_seconds,
        next_run_at=next_run_at,
        error=error,
        outcomes=tuple(outcomes),
    )
