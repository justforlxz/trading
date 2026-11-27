"""`exchange_position_snapshots` 增加原料持仓接口的五个字段。

MKACG-1024 的字段审计发现：上游持仓接口还给了名义价值（`notionalUsd`）、保本价
（`bePx`）、已实现盈亏（`realizedPnl`）、资金费（`fundingFee`）与手续费（`fee`），
而我们只落了数量、成本价与未实现盈亏，于是页面上的名义价值是本地用
`数量 × 标记价` 算的（1600.29 与上游 1600.37 不一致），保本价与已实现盈亏完全看不见。

五列都可空：现货持仓由余额明细推导，上游不下发这些字段，`NULL` 说的是「这一行没有
这个值」，不是 0。历史行不回填，读侧按空处理。

迁移脚本不导入应用代码。

Revision ID: 0027
Revises: 0026
Create Date: 2026-11-29
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0027"
down_revision: str | None = "0026"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_COLUMNS = ("notional_usd", "be_px", "realized_pnl", "funding_fee", "fee")


def upgrade() -> None:
    for name in _COLUMNS:
        op.add_column(
            "exchange_position_snapshots",
            sa.Column(name, sa.String(length=64), nullable=True),
        )


def downgrade() -> None:
    for name in reversed(_COLUMNS):
        op.drop_column("exchange_position_snapshots", name)
