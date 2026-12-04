"""设置域门面：唯一的一份可持久化配置文档。

跨包只允许 `from app.settings import ...`；HTTP 层不得直接读表。
"""

from app.settings.model import SettingsRow
from app.settings.service import (
    AGENT_BATCH_BAR_LIMIT_RANGE,
    AGENT_MAX_CONCURRENCY_RANGE,
    AGENT_MAX_RETRIES_RANGE,
    AGENT_RETRY_BACKOFF_SECONDS_RANGE,
    AGENT_TIMEOUT_SECONDS_RANGE,
    DEFAULT_AGENT,
    DEFAULT_DATA_SOURCES,
    DEFAULT_RISK,
    HOMEPAGE_PINNED_LIMIT,
    SettingsRecord,
    apply_saved_settings,
    load_settings,
    normalize_homepage_pinned,
    read_settings,
    save_settings,
)

__all__ = [
    "AGENT_BATCH_BAR_LIMIT_RANGE",
    "AGENT_MAX_CONCURRENCY_RANGE",
    "AGENT_MAX_RETRIES_RANGE",
    "AGENT_RETRY_BACKOFF_SECONDS_RANGE",
    "AGENT_TIMEOUT_SECONDS_RANGE",
    "DEFAULT_AGENT",
    "DEFAULT_DATA_SOURCES",
    "DEFAULT_RISK",
    "HOMEPAGE_PINNED_LIMIT",
    "SettingsRecord",
    "SettingsRow",
    "apply_saved_settings",
    "load_settings",
    "normalize_homepage_pinned",
    "read_settings",
    "save_settings",
]
