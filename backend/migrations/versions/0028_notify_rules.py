"""设置文档新增 `notify_rules`：自选异动规则（全局模板 + 个股覆盖 + ATR 自动阈值）。

规则文档与其它分组一样以 JSON 文本存在 `settings` 行里，新增分组不需要为每个字段
单开一列。列不可空：已有设置行必须先有合法值，因此先带默认值加列、再撤掉默认值，
之后的默认值由域层负责——与 `0021_notification_channels` 同一写法。

默认是一份空规则表（没有模板、没有覆盖），扫描因此什么也不做，不会凭空产生提醒。

迁移脚本不导入应用代码。

Revision ID: 0028
Revises: 0027
Create Date: 2026-12-01
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0028"
down_revision: str | None = "0027"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

DEFAULT_NOTIFY_RULES = (
    '{"atr_multiple":"1.5","atr_period":20,"auto_threshold":true,"overrides":{},"templates":[]}'
)


def upgrade() -> None:
    op.add_column(
        "settings",
        sa.Column(
            "notify_rules",
            sa.Text(),
            nullable=False,
            server_default=DEFAULT_NOTIFY_RULES,
        ),
    )
    op.alter_column("settings", "notify_rules", server_default=None)


def downgrade() -> None:
    op.drop_column("settings", "notify_rules")
