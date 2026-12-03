"""新闻采集的持久化模型：`news_items` 与 `news_instruments`。

`news_items.url_canonical` 是**唯一去重保证**：同一篇文章无论从哪个查询、哪个来源
返回，规范化 URL 相同就只有一行，重复抓取变成幂等写入。标题指纹（`fingerprint`）不
进唯一键——标题被上游改写后同一篇文章会重复入库，而 URL 不会。

`news_instruments` 是「新闻 × 标的 × 命中它的查询」的关联表。**同一篇文章被同一个标的
的两个关键词命中时是两行**（`matched_query` 不同）：去重后的条目要保留「被哪些查询
命中」，后续回填标的关联、解释「这条新闻为什么和这个标的相关」都靠它。主键因此是
三元组，不是 `(news_id, inst_id)`。

`published_at` 可空：searxng 不保证每条结果都带发布时间，缺就如实留空，不拿抓取时间
顶替——那会让「三天前的新闻」看起来像刚刚发布。保留窗口因此按 `fetched_at` 算（我们
什么时候收进来的），不按 `published_at`：后者由上游决定，旧文一到货就会被删掉。
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import ForeignKey, Index, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base, UtcDateTime

__all__ = ["NewsInstrumentRow", "NewsItemRow"]


class NewsItemRow(Base):
    """一篇去重后的新闻；`url_canonical` 唯一，重复抓取只更新抓取时间。"""

    __tablename__ = "news_items"
    __table_args__ = (
        # 读路径按发布时间倒序取「最近的新闻」，没有它每次都要全表排序。
        Index("ix_news_items_published", "published_at"),
        # 保留窗口按抓取时间清理；没有它每次清理都要全表扫描。
        Index("ix_news_items_fetched", "fetched_at"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    url_canonical: Mapped[str] = mapped_column(String(2048), unique=True)
    title: Mapped[str] = mapped_column(String(512))
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    source_engine: Mapped[str] = mapped_column(String(64))
    source_domain: Mapped[str] = mapped_column(String(128))
    published_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    fetched_at: Mapped[datetime] = mapped_column(UtcDateTime)
    fingerprint: Mapped[str] = mapped_column(String(64))


class NewsInstrumentRow(Base):
    """一条新闻命中一个标的的一次查询；三元组唯一。"""

    __tablename__ = "news_instruments"
    __table_args__ = (
        # 「某个标的最近有哪些新闻」是唯一的已知读路径，按标的分组取。
        Index("ix_news_instruments_inst", "inst_id"),
    )

    news_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("news_items.id", ondelete="CASCADE"), primary_key=True
    )
    inst_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("instruments.symbol"), primary_key=True
    )
    matched_query: Mapped[str] = mapped_column(String(200), primary_key=True)
