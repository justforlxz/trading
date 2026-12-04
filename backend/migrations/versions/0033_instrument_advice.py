"""AI 分析结果：`instrument_advices` 一张表。

一行为「某个标的、某个周期、某一版提示词」的一次结构化建议。唯一键是
`(inst_id, bar, prompt_hash)`：同一个 `prompt_hash` 说明行情、指标、持仓与新闻
完全一致，再调一次模型只会得到另一份措辞不同的结论，可复现性因此丢失。命中唯一键
就直接返回落库结果（`cached: true`），`force=true` 才覆盖。

- `response_raw` 保留模型原文：结构化建议由 `app.agent.response.validate_advice` 从原文
  重新校验得到，不另存一份「已经解析过的结果」——两份数据迟早会不一致，而原文才是事实。
- `news_refs` / `context` 两列存 JSON 文本：它们是这次分析的输入快照（引用的新闻明细、
  当时的现价与指标、持仓），形状由 `app.agent.advice` 决定，不为每个字段单开一列。
- `news_count` 是**给模型看过的新闻条数**，必须单独落库：命中缓存时要拿它重新校验原文，
  而 `news_refs` 里只有被引用的那几条。从被引用条数反推会让「5 条里引用第 4、5 条」
  在缓存路径上被判成越界，也会把没有引用时的情绪抹掉——同一份输入给出两份结论。
- `entry_status` 由服务端按现价与入场区间算出，不采信模型的自我描述，因此单独落库，
  事后能看出当时页面显示的是哪一档。
- `elapsed_ms` 与 `model` 是「这次分析花了多久、用的哪个模型」的事实来源。

迁移脚本不导入应用代码。

Revision ID: 0033
Revises: 0032
Create Date: 2026-12-04
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0033"
down_revision: str | None = "0032"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "instrument_advices",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("inst_id", sa.String(length=64), nullable=False),
        sa.Column("bar", sa.String(length=8), nullable=False),
        sa.Column("prompt_hash", sa.String(length=64), nullable=False),
        sa.Column("template_id", sa.String(length=64), nullable=False),
        sa.Column("template_version", sa.Integer(), nullable=False),
        sa.Column("as_of", sa.DateTime(), nullable=False),
        sa.Column("generated_at", sa.DateTime(), nullable=False),
        sa.Column("model", sa.String(length=128), nullable=False),
        sa.Column("elapsed_ms", sa.Integer(), nullable=False),
        sa.Column("news_count", sa.Integer(), nullable=False),
        sa.Column("entry_status", sa.String(length=16), nullable=False),
        sa.Column("news_refs", sa.Text(), nullable=False),
        sa.Column("context", sa.Text(), nullable=False),
        sa.Column("response_raw", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(["inst_id"], ["instruments.symbol"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("inst_id", "bar", "prompt_hash", name="uq_instrument_advices_cache"),
    )


def downgrade() -> None:
    op.drop_table("instrument_advices")
