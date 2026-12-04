"""新闻的落库与读回。

写：按 `url_canonical` 唯一键幂等写入，重复抓取只跳过、不产生副本。新增行数由
`INSERT ... ON CONFLICT DO NOTHING RETURNING id` 直接读回，不靠「先数再插」猜——那样
并发下会数错。

关联：`news_instruments` 的三元组唯一，重复命中只跳过。关联行只写「这一轮的候选所对应
的新闻」，因此一条新闻被同一标的的两个关键词命中时是两行（`matched_query` 不同）。

清理：`prune_expired` 按抓取时间删掉超出保留窗口的行，关联行靠外键 `ON DELETE CASCADE`
一起走。保留窗口按 `fetched_at` 而不是 `published_at`：后者可空、且由上游决定，拿它做
判据会让旧文一到货就被删掉。

读：`count_items` / `item_count_for` 给验收与后续读路径用；不做按页读取，详情页与 AI
分析的读取形状由各自的 issue 决定。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import uuid4

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert as postgresql_insert

from app.db import session_scope
from app.news.model import NewsInstrumentRow, NewsItemRow

__all__ = [
    "NewsCandidate",
    "NewsItem",
    "NewsMatch",
    "count_items",
    "item_count_for",
    "new_id",
    "prune_expired",
    "recent_for_instrument",
    "save_candidates",
]


@dataclass(frozen=True, slots=True)
class NewsMatch:
    """一条新闻命中的一次查询；`inst_id` 为空表示这条查询不对应具体标的。"""

    inst_id: str | None
    query: str


@dataclass(frozen=True, slots=True)
class NewsCandidate:
    """去重后的一条待落库新闻，以及命中它的全部查询。"""

    url_canonical: str
    title: str
    summary: str | None
    source_engine: str
    source_domain: str
    published_at: datetime | None
    fingerprint: str
    matches: tuple[NewsMatch, ...] = ()


def new_id() -> str:
    """新闻主键：`nw_` + 24 位十六进制，与仓库里其它域同一写法。"""

    return "nw_" + uuid4().hex[:24]


def _item_rows(candidates: Sequence[NewsCandidate], now: datetime) -> list[dict[str, object]]:
    return [
        {
            "id": new_id(),
            "url_canonical": item.url_canonical,
            "title": item.title,
            "summary": item.summary,
            "source_engine": item.source_engine,
            "source_domain": item.source_domain,
            "published_at": item.published_at,
            "fetched_at": now,
            "fingerprint": item.fingerprint,
        }
        for item in candidates
    ]


def _association_rows(
    candidates: Sequence[NewsCandidate],
    id_by_url: dict[str, str],
) -> list[dict[str, object]]:
    rows: dict[tuple[str, str, str], dict[str, object]] = {}
    for candidate in candidates:
        news_id = id_by_url.get(candidate.url_canonical)
        if news_id is None:
            continue
        for match in candidate.matches:
            if match.inst_id is None:
                continue
            key = (news_id, match.inst_id, match.query)
            rows.setdefault(
                key,
                {"news_id": news_id, "inst_id": match.inst_id, "matched_query": match.query},
            )
    return list(rows.values())


def save_candidates(
    candidates: Sequence[NewsCandidate],
    *,
    now: datetime,
) -> tuple[int, int]:
    """写入一批候选，返回「（新增新闻行数, 新增关联行数）」。

    两个计数都是**新增**行数：重复抓取时两者都是 0，这正是幂等写入要断言的事实。
    """

    if not candidates:
        return 0, 0
    urls = [item.url_canonical for item in candidates]
    with session_scope() as session:
        inserted = session.execute(
            postgresql_insert(NewsItemRow)
            .values(_item_rows(candidates, now))
            .on_conflict_do_nothing(index_elements=["url_canonical"])
            .returning(NewsItemRow.id)
        ).scalars()
        new_items = len(list(inserted))
        # 已存在的行也要拿到主键，否则「同一篇文章被新关键词命中」时关联写不进去。
        id_by_url = dict(
            session.execute(
                select(NewsItemRow.url_canonical, NewsItemRow.id).where(
                    NewsItemRow.url_canonical.in_(urls)
                )
            ).all()
        )
        rows = _association_rows(candidates, id_by_url)
        if not rows:
            return new_items, 0
        # 关联行同样用 `RETURNING` 数新增：`CursorResult.rowcount` 在
        # `INSERT ... ON CONFLICT DO NOTHING` 上不可靠（实测给 -1）。
        inserted_links = session.execute(
            postgresql_insert(NewsInstrumentRow)
            .values(rows)
            .on_conflict_do_nothing(index_elements=["news_id", "inst_id", "matched_query"])
            .returning(NewsInstrumentRow.news_id)
        ).scalars()
        new_links = len(list(inserted_links))
    return new_items, new_links


def prune_expired(*, retention_days: int, now: datetime) -> int:
    """删掉抓取时间早于保留窗口的新闻，返回删除行数。

    关联行由 `news_instruments.news_id` 的 `ON DELETE CASCADE` 一起删，不在应用层再发
    一条 `DELETE`——两条语句之间失败会留下孤儿关联行。

    用 `RETURNING` 数行数而不是 `CursorResult.rowcount`：后者在 `INSERT ... ON CONFLICT
    DO NOTHING` 上不可靠（实测给 `-1`），同一条经验不在这里重踩。
    """

    if retention_days < 1:
        raise ValueError(f"保留天数必须是正整数，收到 {retention_days!r}")
    cutoff = now - timedelta(days=retention_days)
    statement = delete(NewsItemRow).where(NewsItemRow.fetched_at < cutoff).returning(NewsItemRow.id)
    with session_scope() as session:
        return len(list(session.execute(statement).scalars()))


def count_items() -> int:
    """`news_items` 的总行数；验收与排障用。"""

    with session_scope() as session:
        return session.execute(select(func.count()).select_from(NewsItemRow)).scalar_one()


def item_count_for(inst_id: str) -> int:
    """某个标的关联的新闻条数（按新闻去重）。"""

    statement = select(func.count(func.distinct(NewsInstrumentRow.news_id))).where(
        NewsInstrumentRow.inst_id == inst_id
    )
    with session_scope() as session:
        return session.execute(statement).scalar_one()


@dataclass(frozen=True, slots=True)
class NewsItem:
    """一条可展示的新闻；AI 分析的提示词与响应明细都用这个形状。

    只带标题、URL 与发布日期：正文留在原文里由用户点开看，不进提示词。
    """

    id: str
    title: str
    url: str
    published_at: datetime | None


def recent_for_instrument(inst_id: str, *, limit: int = 5) -> tuple[NewsItem, ...]:
    """某个标的最近关联的新闻，按发布时间倒序（没有发布时间的排在最后）。

    同一篇文章被同一标的的多个关键词命中时关联表里是多行，这里按新闻去重——提示词里
    的编号对应的是「一条新闻」，不是「一次命中」。
    """

    if limit < 1:
        raise ValueError(f"条数必须是正整数，收到 {limit!r}")
    statement = (
        select(NewsItemRow)
        .join(NewsInstrumentRow, NewsInstrumentRow.news_id == NewsItemRow.id)
        .where(NewsInstrumentRow.inst_id == inst_id)
        .distinct()
        .order_by(
            NewsItemRow.published_at.desc().nullslast(),
            NewsItemRow.fetched_at.desc(),
        )
        .limit(limit)
    )
    with session_scope() as session:
        return tuple(
            NewsItem(
                id=row.id,
                title=row.title,
                url=row.url_canonical,
                published_at=row.published_at,
            )
            for row in session.scalars(statement)
        )
