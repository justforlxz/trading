"""逐根决策落库：`agent_decisions` 一张表。

一行是「一根 bar 的一次决策」，三个约束各有明确用途：

- 唯一键 `(run_key, inst_id, as_of, prompt_hash)`：重复生成幂等，重启后重新提交同一批次
  只跳过已生成的行；同一时点的不同提示词是两行，改了模板必须重新生成。
- `(inst_id, as_of, prompt_hash)` 索引：缓存查找的读路径。不加索引时每根都要扫全表。
- `confidence` 可空：模型会返回 `hold` 而不给置信度，「没给」与「给了 0」是两件事，
  列上不许用 0 充当缺失。

`inst_id` 外键指向 `instruments.symbol`：标的元数据的唯一真源是标的表。`response_raw`
可空（调用失败时没有原文），`warnings` 存 JSON 数组文本，与其它域的「原样存、原样读」
JSON 列同一口径。

迁移脚本不导入应用代码。

Revision ID: 0031
Revises: 0030
Create Date: 2026-12-04
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0031"
down_revision: str | None = "0030"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "agent_decisions",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("run_key", sa.String(length=128), nullable=False),
        sa.Column("inst_id", sa.String(length=64), nullable=False),
        sa.Column("bar", sa.String(length=8), nullable=False),
        sa.Column("as_of", sa.DateTime(), nullable=False),
        sa.Column("template_id", sa.String(length=64), nullable=False),
        sa.Column("template_version", sa.Integer(), nullable=False),
        sa.Column("prompt_hash", sa.String(length=64), nullable=False),
        sa.Column("model", sa.String(length=128), nullable=False),
        sa.Column("response_raw", sa.Text(), nullable=True),
        sa.Column("action", sa.String(length=8), nullable=False),
        sa.Column("weight", sa.Text(), nullable=False),
        sa.Column("target_price", sa.Text(), nullable=True),
        sa.Column("stop_price", sa.Text(), nullable=True),
        sa.Column("confidence", sa.Text(), nullable=True),
        sa.Column("reason", sa.String(length=200), nullable=False),
        sa.Column("warnings", sa.Text(), nullable=False),
        sa.Column("response_status", sa.String(length=16), nullable=False),
        sa.Column("latency_ms", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["inst_id"], ["instruments.symbol"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "run_key",
            "inst_id",
            "as_of",
            "prompt_hash",
            name="uq_agent_decisions_key",
        ),
    )
    op.create_index(
        "ix_agent_decisions_cache",
        "agent_decisions",
        ["inst_id", "as_of", "prompt_hash"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_agent_decisions_cache", table_name="agent_decisions")
    op.drop_table("agent_decisions")
