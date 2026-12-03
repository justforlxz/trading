"""新闻采集：`news_items` 与 `news_instruments` 两张表。

0018 曾建过一张 `news_items`（`provider_id` / `publisher` / `tickers_json` 那套字段），
0020 因为「没有真实数据来源」把它删掉了。本迁移新建的是**不同形状**的同一张表：去重
靠规范化 URL（`url_canonical` 唯一），来源记到引擎与站点，标的关联拆到关联表并带上
命中的查询文本。两者不是同一个设计，不保留旧字段，也不从旧表迁移任何数据。

- `news_items.url_canonical` 唯一：同一篇文章只入库一行，重复抓取是幂等的。
  长度 2048 是因为它在 btree 唯一索引上，超长 URL 由应用层在入库前丢弃。
- `published_at` 可空：searxng 不保证每条结果都带发布时间，缺就留空，不拿抓取时间顶替。
- 两个索引各服务一条读/写路径：`published_at` 给「最近的新闻」倒序读，`fetched_at`
  给保留窗口的过期清理（每轮采集之后按它删行，没有索引就是全表扫描）。
- `news_instruments` 主键是 `(news_id, inst_id, matched_query)`：同一篇文章被同一个
  标的的两个关键词命中时是两行，`matched_query` 不同——去重后的条目必须保留「被哪些
  查询命中」。
- `inst_id` 外键指向 `instruments.symbol`：标的元数据的唯一真源是标的表，新闻不自己
  存一份代码与名称。

迁移脚本不导入应用代码。

Revision ID: 0029
Revises: 0028
Create Date: 2026-12-03
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0029"
down_revision: str | None = "0028"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "news_items",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("url_canonical", sa.String(length=2048), nullable=False),
        sa.Column("title", sa.String(length=512), nullable=False),
        sa.Column("summary", sa.Text(), nullable=True),
        sa.Column("source_engine", sa.String(length=64), nullable=False),
        sa.Column("source_domain", sa.String(length=128), nullable=False),
        sa.Column("published_at", sa.DateTime(), nullable=True),
        sa.Column("fetched_at", sa.DateTime(), nullable=False),
        sa.Column("fingerprint", sa.String(length=64), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("url_canonical", name="uq_news_items_url_canonical"),
    )
    op.create_index("ix_news_items_published", "news_items", ["published_at"], unique=False)
    op.create_index("ix_news_items_fetched", "news_items", ["fetched_at"], unique=False)

    op.create_table(
        "news_instruments",
        sa.Column("news_id", sa.String(length=64), nullable=False),
        sa.Column("inst_id", sa.String(length=64), nullable=False),
        sa.Column("matched_query", sa.String(length=200), nullable=False),
        sa.ForeignKeyConstraint(["news_id"], ["news_items.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["inst_id"], ["instruments.symbol"]),
        sa.PrimaryKeyConstraint("news_id", "inst_id", "matched_query"),
    )
    op.create_index("ix_news_instruments_inst", "news_instruments", ["inst_id"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_news_instruments_inst", table_name="news_instruments")
    op.drop_table("news_instruments")
    op.drop_index("ix_news_items_fetched", table_name="news_items")
    op.drop_index("ix_news_items_published", table_name="news_items")
    op.drop_table("news_items")
