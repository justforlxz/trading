"""自选异动规则端点：一份文档整体读写，外加按标的展开的状态。

三条约定：

- `GET` / `PUT /api/notify-rules` 是同一个文档的两个动作，界面的新增、编辑、暂停、
  删除都在前端把文档算好再整份提交；没有「每条规则一个资源」的接口。
- `PUT` 先交给 `app.alerts` 的校验再落库：非法值返回 400 并指出是哪一项（
  `templates[0].period: '10m' 不在允许范围`），不做「存进去再说」。
- 状态接口只读库里的设置文档与 `candles`，不触发同步，也不在这里算判定：阈值、
  等价幅度、就绪状态都由同一个域层给出，页面只显示。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from fastapi import APIRouter

from app.alerts import (
    NotifyRuleStatusView,
    RuleStatusView,
    normalize_document,
    notify_rule_status,
)
from app.api.schemas import (
    NotifyRulesResponse,
    NotifyRuleStatusResponse,
    NotifyRuleStatusRow,
    NotifyRuleTemplate,
    PeriodReadinessRow,
    RuleInstrumentAtrRow,
)
from app.settings import load_settings, save_settings

__all__ = ["notify_rules_router"]

notify_rules_router = APIRouter(tags=["notify-rules"])


@notify_rules_router.get("/notify-rules", response_model=NotifyRulesResponse)
def get_notify_rules() -> NotifyRulesResponse:
    """当前规则文档：自动阈值参数、全局模板与个股覆盖，原样返回。"""

    return _document_response(load_settings().notify_rules)


@notify_rules_router.put("/notify-rules", response_model=NotifyRulesResponse)
def put_notify_rules(payload: NotifyRulesResponse) -> NotifyRulesResponse:
    """整份替换规则文档；非法值返回 400 并指出是哪一项。"""

    document = normalize_document(payload.model_dump(mode="json"))
    record = save_settings(notify_rules=document)
    return _document_response(record.notify_rules)


@notify_rules_router.get("/notify-rules/status", response_model=NotifyRuleStatusResponse)
def get_notify_rule_status() -> NotifyRuleStatusResponse:
    """各标的的 ATR、判定周期就绪状态与每条生效规则的阈值。"""

    return _status_response(notify_rule_status())


def _document_response(document: object) -> NotifyRulesResponse:
    """把存下来的 JSON 文档交给响应模型；形状由写入时的校验保证。

    `SettingsRecord` 把每个分组包成只读映射，因此这里按 `Mapping` 判断，不能按 `dict`：
    按 `dict` 判断会把整份文档当成空的（`templates` 与 `overrides` 一起丢掉）。
    """

    values: Mapping[str, Any] = document if isinstance(document, Mapping) else {}
    return NotifyRulesResponse(
        auto_threshold=bool(values.get("auto_threshold", True)),
        atr_period=int(values.get("atr_period", 20)),
        atr_multiple=str(values.get("atr_multiple", "1.5")),
        templates=[
            NotifyRuleTemplate(**template)
            for template in values.get("templates", [])
            if isinstance(template, Mapping)
        ],
        overrides={
            str(symbol): [dict(entry) for entry in entries if isinstance(entry, Mapping)]
            for symbol, entries in (values.get("overrides") or {}).items()
            if isinstance(entries, list)
        },
    )


def _status_response(view: NotifyRuleStatusView) -> NotifyRuleStatusResponse:
    return NotifyRuleStatusResponse(
        auto_threshold=view.auto_threshold,
        atr_period=view.atr_period,
        atr_multiple=view.atr_multiple,
        instruments=[
            RuleInstrumentAtrRow(
                inst_id=row.inst_id,
                last_close=row.last_close,
                atr=row.atr,
                atr_pct=row.atr_pct,
                equivalent_pct=row.equivalent_pct,
                daily_bars=row.daily_bars,
                daily_last_bar=row.daily_last_bar,
                state=row.state,
            )
            for row in view.instruments
        ],
        periods=[
            PeriodReadinessRow(
                inst_id=row.inst_id,
                period=row.period,
                state=row.state,
                window_start=row.window_start,
                window_end=row.window_end,
                next_close_at=row.next_close_at,
            )
            for row in view.periods
        ],
        rules=[_rule(row) for row in view.rules],
    )


def _rule(row: RuleStatusView) -> NotifyRuleStatusRow:
    return NotifyRuleStatusRow(
        inst_id=row.inst_id,
        template_id=row.rule.template_id,
        kind=row.rule.kind,
        period=row.rule.period,
        direction=row.rule.direction,
        threshold_mode=row.rule.threshold_mode,
        atr_multiple=None if row.rule.atr_multiple is None else str(row.rule.atr_multiple),
        absolute=None if row.rule.absolute is None else str(row.rule.absolute),
        channels=list(row.rule.channels),
        cooldown_minutes=row.rule.cooldown_minutes,
        enabled=row.rule.enabled,
        source=row.rule.source,
        overridden_keys=list(row.rule.overridden),
        threshold_pct=row.threshold_pct,
        threshold_state=row.threshold_state,
        metric_pct=row.metric_pct,
        period_state=row.period_state,
        window_start=row.window_start,
        window_end=row.window_end,
        next_close_at=row.next_close_at,
    )
