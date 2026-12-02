"""自选异动规则契约：一份整体读写的规则文档，以及按标的展开的状态。

## 为什么只有三个端点

规则是「一份文档」，不是「每种类型/周期一套资源」：`GET` / `PUT /api/notify-rules`
整体读写，界面上的新增、编辑、暂停、删除都在这份文档上算出来再整份提交。状态
（ATR 等价幅度、阈值、就绪状态）全部来自后端，前端不做换算。

## 为什么模板字段不是 `Literal`

`kind` / `period` / `direction` / `threshold_mode` 的白名单校验放在域层
（`app.alerts.notify_rules`），这样非法值返回 **400 + 指出是哪一项**（如
`templates[0].period: '10m' 不在允许范围`），而不是 FastAPI 的 422 通用报错。
契约里因此只约束形状（字符串、数组、对象），不重复写一份白名单。

`overrides` 的条目是**局部补丁**：只带要替换的键。用开放对象承载，才能原样读回
「只覆盖了哪几个键」；具体能覆盖哪些键、值是否合法，同样由域层校验。
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict

from app.api.schemas.common import UtcDatetime

__all__ = [
    "NotifyRuleStatusResponse",
    "NotifyRuleStatusRow",
    "NotifyRuleTemplate",
    "NotifyRulesDocument",
    "NotifyRulesResponse",
    "PeriodReadinessRow",
    "RuleInstrumentAtrRow",
]

_EXAMPLE_TEMPLATE = {
    "id": "t1",
    "kind": "change_pct",
    "period": "5m",
    "direction": "both",
    "threshold_mode": "atr",
    "atr_multiple": "1.5",
    "absolute": None,
    "channels": ["telegram", "browser"],
    "cooldown_minutes": 10,
    "enabled": True,
}

_EXAMPLE_DOCUMENT = {
    "auto_threshold": True,
    "atr_period": 20,
    "atr_multiple": "1.5",
    "templates": [_EXAMPLE_TEMPLATE],
    "overrides": {
        "ASTS-USDT-SWAP": [{"template_id": "t1", "threshold_mode": "absolute", "absolute": "3.0"}]
    },
}


class NotifyRuleTemplate(BaseModel):
    """一条全局规则模板：对全部自选生效，单个标的可用覆盖改其中几个键。"""

    id: str
    kind: str
    period: str
    direction: str
    threshold_mode: str
    atr_multiple: str | None = None
    absolute: str | None = None
    channels: list[str]
    cooldown_minutes: int
    enabled: bool

    model_config = ConfigDict(extra="forbid", json_schema_extra={"examples": [_EXAMPLE_TEMPLATE]})


class NotifyRulesDocument(BaseModel):
    """整份规则文档：自动阈值参数 + 模板 + 覆盖。"""

    model_config = ConfigDict(extra="forbid")

    auto_threshold: bool
    atr_period: int
    atr_multiple: str
    templates: list[NotifyRuleTemplate]
    #: `{标的: [{template_id, 覆盖的键…}]}`；条目为局部补丁，键的合法性与取值由域层校验。
    overrides: dict[str, list[dict[str, Any]]]


class NotifyRulesResponse(NotifyRulesDocument):
    model_config = ConfigDict(
        json_schema_extra={"examples": [_EXAMPLE_DOCUMENT]},
    )


class RuleInstrumentAtrRow(BaseModel):
    """「自动阈值」表的一行：最新收盘、ATR、ATR 占比与等价幅度。

    没有已收盘日线的标的（`state="no_daily"`）四个数值全为 `null`：ATR 只能由日线
    算，不用其它周期插值凑，界面按「无日线」标注并要求手动阈值。
    """

    inst_id: str
    last_close: str | None = None
    atr: str | None = None
    atr_pct: str | None = None
    equivalent_pct: str | None = None
    daily_bars: int
    daily_last_bar: str | None = None
    state: str


class PeriodReadinessRow(BaseModel):
    """某标的某周期的判定就绪状态。

    `waiting_close` = 当前这根窗口还没收盘（正常状态，判定在它收盘后进行）；
    `no_data` = 该周期一根已收盘 K 线都没有，跳过判定；`stale` = 库里连续两根都没有
    新数据（同步断流），此时不判定，也不拿旧窗口当刚刚发生。
    """

    inst_id: str
    period: str
    state: str
    window_start: UtcDatetime | None = None
    window_end: UtcDatetime | None = None
    next_close_at: UtcDatetime | None = None


class NotifyRuleStatusRow(BaseModel):
    """某标的上一条生效规则：合并后的值 + 来源 + 阈值 + 当前窗口状态。"""

    inst_id: str
    template_id: str
    kind: str
    period: str
    direction: str
    threshold_mode: str
    atr_multiple: str | None = None
    absolute: str | None = None
    channels: list[str]
    cooldown_minutes: int
    enabled: bool
    #: `inherit` = 完全跟随模板；`override` = 该标的上覆盖了 `overridden_keys` 里的键。
    source: str
    overridden_keys: list[str]
    #: 阈值（百分比）。`threshold_state` 说明为什么没有值：
    #: `ok` 可判定；`disabled` 用户关掉了自动阈值（`atr` 模式的规则不判定）；
    #: `no_atr` 该标的没有已收盘日线，算不出自动阈值。
    threshold_pct: str | None = None
    threshold_state: str
    #: 最新一根已收盘窗口的幅度；与 `period_state` 一起说明「判到什么程度了」。
    metric_pct: str | None = None
    period_state: str
    window_start: UtcDatetime | None = None
    window_end: UtcDatetime | None = None
    next_close_at: UtcDatetime | None = None


_EXAMPLE_STATUS = {
    "auto_threshold": True,
    "atr_period": 20,
    "atr_multiple": "1.5",
    "instruments": [
        {
            "inst_id": "AAPL-USDT-SWAP",
            "last_close": "351.5",
            "atr": "6.8337",
            "atr_pct": "1.94",
            "equivalent_pct": "2.92",
            "daily_bars": 273,
            "daily_last_bar": "2026-11-30",
            "state": "ok",
        },
        {
            "inst_id": "MSFT-USDT-SWAP",
            "last_close": None,
            "atr": None,
            "atr_pct": None,
            "equivalent_pct": None,
            "daily_bars": 0,
            "daily_last_bar": None,
            "state": "no_daily",
        },
    ],
    "periods": [
        {
            "inst_id": "AAPL-USDT-SWAP",
            "period": "5m",
            "state": "waiting_close",
            "window_start": "2026-12-01T23:15:00Z",
            "window_end": "2026-12-01T23:20:00Z",
            "next_close_at": "2026-12-01T23:25:00Z",
        }
    ],
    "rules": [
        {
            "inst_id": "AAPL-USDT-SWAP",
            "template_id": "t1",
            "kind": "change_pct",
            "period": "5m",
            "direction": "both",
            "threshold_mode": "atr",
            "atr_multiple": "1.5",
            "absolute": None,
            "channels": ["telegram", "browser"],
            "cooldown_minutes": 10,
            "enabled": True,
            "source": "inherit",
            "overridden_keys": [],
            "threshold_pct": "2.92",
            "threshold_state": "ok",
            "metric_pct": "-0.41",
            "period_state": "waiting_close",
            "window_start": "2026-12-01T23:15:00Z",
            "window_end": "2026-12-01T23:20:00Z",
            "next_close_at": "2026-12-01T23:25:00Z",
        }
    ],
}


class NotifyRuleStatusResponse(BaseModel):
    """规则状态的完整视图：三个界面区块（ATR 表、板块状态、规则行）一次取齐。"""

    auto_threshold: bool
    atr_period: int
    atr_multiple: str
    instruments: list[RuleInstrumentAtrRow]
    periods: list[PeriodReadinessRow]
    rules: list[NotifyRuleStatusRow]

    model_config = ConfigDict(json_schema_extra={"examples": [_EXAMPLE_STATUS]})
