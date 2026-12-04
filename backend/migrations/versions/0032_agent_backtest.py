"""agent 回测：`backtest_runs` 多一列「缺失决策根数」。

条件规则回测不读决策，这一列对它没有意义，所以可空：`NULL` 表示「这次不适用」，
`0` 表示「区间内每一根都有可用决策」，两者不能被读成同一件事。

缺失根数是运行事实而不是指标：它回答「这份结果覆盖了多少根」，与收益率、回撤这些
绩效指标不是一类东西，因此不塞进 `metrics_json`。

迁移脚本不导入应用代码。

Revision ID: 0032
Revises: 0031
Create Date: 2026-12-04
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0032"
down_revision: str | None = "0031"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "backtest_runs",
        sa.Column("agent_missing_bars", sa.Integer(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("backtest_runs", "agent_missing_bars")
