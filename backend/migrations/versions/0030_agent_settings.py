"""设置文档新增 `agent`：Agent 模型端点的地址、模型、并发、超时与重试参数。

分组与其它设置一样以 JSON 文本存在 `settings` 行里，新增分组不需要为每个字段单开
一列。列不可空：已有设置行必须先有合法值，因此先带默认值加列、再撤掉默认值，之后
的默认值由域层负责——与 `0021_notification_channels`、`0028_notify_rules` 同一写法。

默认里地址与模型是空串：它们的真实取值来自环境变量（`AGENT_BASE_URL` /
`AGENT_MODEL`），代码里不写死某个供应商的模型名。密钥不在这张表里，也不在这份默认
值里——它只经环境变量 `AGENT_API_KEY` 注入。

迁移脚本不导入应用代码。

编号说明：`0029` 已被 MKACG-1044 的 `0029_news` 占用（已合入 master），本单顺延为 `0030`，
`down_revision` 指向 `0029`，迁移图因此只有一个 head。

Revision ID: 0030
Revises: 0029
Create Date: 2026-12-03
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0030"
down_revision: str | None = "0029"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

DEFAULT_AGENT = (
    '{"base_url":"","max_concurrency":8,"max_retries":2,"model":"",'
    '"retry_backoff_seconds":0.5,"timeout_seconds":60.0}'
)


def upgrade() -> None:
    op.add_column(
        "settings",
        sa.Column(
            "agent",
            sa.Text(),
            nullable=False,
            server_default=DEFAULT_AGENT,
        ),
    )
    op.alter_column("settings", "agent", server_default=None)


def downgrade() -> None:
    op.drop_column("settings", "agent")
