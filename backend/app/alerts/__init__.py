"""提醒域：规则候选、去重落库、状态流转与扫描。

跨包只允许 `from app.alerts import ...`。

两条扫描入口之外，自选异动规则（`app.alerts.notify_rules` 的判定 + `notify_scan` 的
取数）也在这里发布：规则的形状校验与阈值换算必须和扫描用同一份实现，接口层不另写。
只在域内使用的名字（周期白名单、窗口状态视图等）留在子模块里，不做门面导出。
"""

from app.alerts.model import AlertEventRow
from app.alerts.notify_rules import normalize_document
from app.alerts.notify_scan import (
    NotifyRuleStatusView,
    RuleStatusView,
    notify_rule_status,
    scan_notify_rules,
)
from app.alerts.rules import (
    ALERT_SEVERITIES,
    ALERT_TYPES,
    AlertCandidate,
    technical_candidates,
)
from app.alerts.service import (
    AlertNotification,
    AlertRecord,
    list_alerts,
    record_candidate,
    scan_alerts,
    scan_market_alerts,
    update_alert_status,
)

__all__ = [
    "ALERT_SEVERITIES",
    "ALERT_TYPES",
    "AlertCandidate",
    "AlertEventRow",
    "AlertNotification",
    "AlertRecord",
    "NotifyRuleStatusView",
    "RuleStatusView",
    "list_alerts",
    "normalize_document",
    "notify_rule_status",
    "record_candidate",
    "scan_alerts",
    "scan_market_alerts",
    "scan_notify_rules",
    "technical_candidates",
    "update_alert_status",
]
