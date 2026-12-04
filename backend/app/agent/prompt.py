"""Prompt 构造：模板占位、变量白名单、可复现渲染与 prompt_hash。

本模块是**纯函数**：只读入参、只返回新对象，不碰数据库、不发网络请求、不留全局状态。
同一（模板版本 + 变量值）永远渲染出同一段文本、同一个 `prompt_hash`。

## 前视隔离

变量构造函数的入参只有一段「截至当前时点的 K 线切片」，渲染前再按 `as_of` 过滤一次：
只保留 `open_time <= as_of` 的根。因此调用方即使误传了更靠后的根，也进不了提示词。
`{{bars_table}}` 只铺模板配置的根数（10~500，默认 60），指标用切片里全部可见根计算——
表短指标长是有意的：最近 20 根的表格也能谈到 MA60。

## 数值格式

一律用 `Decimal` 做定点字符串输出，不做浮点运算，因此不会出现
`0.30000000000000004` 这种读数；同一个值重复渲染必然得到同一串字符。
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

from app.core import Bar, InvariantViolation, ValidationError
from app.indicators import compute

__all__ = [
    "BARS_COUNT_RANGE",
    "CONTRACT_TEXT",
    "DEFAULT_BARS_COUNT",
    "DEFAULT_MAX_WEIGHT",
    "DEFAULT_STOP_MULT",
    "DEFAULT_TEMPLATE",
    "DEFAULT_TP_MULT",
    "MISSING_TEXT",
    "VARIABLE_NAMES",
    "AgentTemplate",
    "InstrumentMeta",
    "PositionContext",
    "RenderedPrompt",
    "RiskConventions",
    "build_variables",
    "normalize_template",
    "placeholders",
    "prompt_hash",
    "render_template",
    "template_from_store",
    "template_to_store",
    "unknown_variables",
]

#: 行情表根数的配置区间；超出范围在保存模板时就拒绝。
BARS_COUNT_RANGE = (10, 500)
DEFAULT_BARS_COUNT = 60
#: 缺值统一显示成短横，模型能一眼看出「这一项没有」，不会把空串当成 0。
MISSING_TEXT = "--"
#: 约定的默认止损 / 止盈倍数（1:2 盈亏比），也作为模板变量注入。
DEFAULT_STOP_MULT = Decimal("1.0")
DEFAULT_TP_MULT = Decimal("2.0")
#: 单笔权重上限的兜底值；预览时优先读设置文档里的风控阈值。
DEFAULT_MAX_WEIGHT = Decimal("0.35")

#: 定点小数位：价格与数量保留到 8 位、成交量 4 位、指标 4 位、百分比 2 位。
_PRICE_PLACES = 8
_QUANTITY_PLACES = 8
_VOLUME_PLACES = 4
_INDICATOR_PLACES = 4
_PERCENT_PLACES = 2
_WEIGHT_PLACES = 4
_HUNDRED = Decimal(100)

#: 变量白名单：模板里只允许出现这些占位，别的变量在保存时就 400。
VARIABLE_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("标的与周期", ("inst_id", "display_symbol", "inst_type", "bar", "quote_ccy", "as_of")),
    (
        "当前这根",
        ("last_open", "last_high", "last_low", "last_close", "last_volume", "change_pct"),
    ),
    ("序列", ("bars_table", "bars_count")),
    (
        "指标",
        ("atr20", "atr_pct", "ma20", "ma60", "rsi14", "macd", "boll_upper", "boll_lower"),
    ),
    (
        "当前持仓",
        ("position_side", "position_qty", "avg_cost", "unrealized_pnl", "equity"),
    ),
    ("约束与约定", ("max_weight", "default_stop_mult", "default_tp_mult")),
    ("输出契约", ("contract",)),
)
VARIABLE_NAMES = frozenset(name for _, names in VARIABLE_GROUPS for name in names)

#: 输出契约正文。它是一个变量（`{{contract}}`），模板漏写时渲染会自动追加到 user 末尾。
CONTRACT_TEXT = (
    "输出契约：只输出一个 JSON 对象，不要 Markdown 代码块，不要额外文字。\n"
    '字段：{"action":"buy|sell|hold","weight":0.0,"target_price":0.0,"stop_price":0.0,'
    '"confidence":0.0,"reason":"不超过 200 字"}。\n'
    "weight 是仓位权重（0~1）。target_price / stop_price 必须是绝对价格，可以留空表示不设。\n"
    "止损止盈约定：默认 止损 = 进场价 − 1.0 × ATR20，止盈 = 进场价 + 2.0 × ATR20"
    "（1:2 盈亏比）。\n"
    "若给出价位，必须与 action 方向一致：buy 时 target_price > 进场价 > stop_price，"
    "sell 时 target_price < 进场价 < stop_price；方向矛盾的价位会被丢弃。"
)

#: 占位只认 `{{名字}}`：名字可以含中文——写错的中文变量也要在保存时报出来，而不是
#: 被悄悄留在提示词里。空占位 `{{ }}` 不算变量。
_PLACEHOLDER = re.compile(r"\{\{\s*([^{}\s]+)\s*\}\}")


@dataclass(frozen=True, slots=True)
class AgentTemplate:
    """一份可版本化的提示词模板。

    `version` 只在内容真正变化时 +1：同样的正文重复保存不制造新版本，否则历史决策
    记录的 `template_version` 会对应到一堆完全相同的模板。
    """

    id: str
    name: str
    version: int
    system: str
    user: str
    bars_count: int = DEFAULT_BARS_COUNT


@dataclass(frozen=True, slots=True)
class InstrumentMeta:
    """标的与周期元信息；字段来自标的域，纯值对象，不带 ORM 引用。"""

    inst_id: str
    display_symbol: str
    inst_type: str
    bar: str
    quote_ccy: str


@dataclass(frozen=True, slots=True)
class PositionContext:
    """当前持仓语境；没有持仓时 `side` 为 `flat`、数量为 0。"""

    side: str = "flat"
    qty: Decimal = Decimal(0)
    avg_cost: Decimal | None = None
    unrealized_pnl: Decimal | None = None
    equity: Decimal | None = None


@dataclass(frozen=True, slots=True)
class RiskConventions:
    """写进提示词的风控约定：单笔权重上限与默认止损止盈倍数。"""

    max_weight: Decimal = DEFAULT_MAX_WEIGHT
    default_stop_mult: Decimal = DEFAULT_STOP_MULT
    default_tp_mult: Decimal = DEFAULT_TP_MULT


@dataclass(frozen=True, slots=True)
class RenderedPrompt:
    """渲染结果。

    `variables_used` 是渲染后文本真正依赖的变量名（含自动追加的 `contract`），
    用于回答「这版模板用了哪些字段」，排序后给出，便于逐字比对。
    """

    system: str
    user: str
    variables_used: tuple[str, ...]


#: 内置默认模板：用户没有维护任何模板时按它渲染，`{{contract}}` 缺省也不会缺契约。
DEFAULT_TEMPLATE = AgentTemplate(
    id="t1",
    name="默认",
    version=1,
    system="你是量化交易助手。只输出 JSON，不要解释。",
    user=(
        "标的 {{inst_id}}（{{display_symbol}}，{{inst_type}}），周期 {{bar}}，"
        "当前时间 {{as_of}}（UTC）。\n"
        "当前持仓：{{position_side}} {{position_qty}}，成本 {{avg_cost}}，"
        "浮盈亏 {{unrealized_pnl}}，权益 {{equity}}。\n"
        "行情（最近 {{bars_count}} 根，由早到晚，每行：时间 开 高 低 收 量）：\n"
        "{{bars_table}}\n"
        "ATR20={{atr20}}（占价 {{atr_pct}}%），MA20={{ma20}}，MA60={{ma60}}，"
        "RSI14={{rsi14}}，MACD={{macd}}，布林上轨={{boll_upper}}，"
        "布林下轨={{boll_lower}}。\n"
        "风控约定：单笔权重上限 {{max_weight}}；建议止损 {{default_stop_mult}}×ATR20、"
        "止盈 {{default_tp_mult}}×ATR20（1:2 盈亏比）。\n"
        "{{contract}}"
    ),
    bars_count=DEFAULT_BARS_COUNT,
)


def placeholders(text: str) -> frozenset[str]:
    """文本里出现的 `{{变量}}` 名字集合。"""

    return frozenset(_PLACEHOLDER.findall(text))


def unknown_variables(*texts: str) -> tuple[str, ...]:
    """文本里用了、但不在白名单里的变量名（排序后返回，便于直接报给用户）。"""

    found: set[str] = set()
    for text in texts:
        found |= placeholders(text)
    return tuple(sorted(found - VARIABLE_NAMES))


def normalize_template(
    *,
    template_id: str,
    name: str,
    system: str,
    user: str,
    bars_count: int = DEFAULT_BARS_COUNT,
    version: int = 1,
) -> AgentTemplate:
    """校验并规范化一份模板；不合规直接抛 `ValidationError`（HTTP 400）。

    未定义的变量在这里就拒绝：等到生成决策时才炸，坏的是整轮回测。
    """

    identifier = template_id.strip()
    if not identifier:
        raise ValidationError("模板标识不能为空")
    if len(identifier) > 64:
        raise ValidationError(f"模板标识最长 64 个字符, 实际 {len(identifier)}")
    if not user.strip():
        raise ValidationError("模板正文（user）不能为空")
    if not BARS_COUNT_RANGE[0] <= bars_count <= BARS_COUNT_RANGE[1]:
        raise ValidationError(
            f"行情根数必须在 {BARS_COUNT_RANGE[0]}~{BARS_COUNT_RANGE[1]} 之间, 实际 {bars_count}"
        )
    unknown = unknown_variables(system, user)
    if unknown:
        raise ValidationError(f"模板里有未定义的变量: {', '.join(unknown)}")
    title = name.strip() or identifier
    if len(title) > 128:
        raise ValidationError(f"模板名称最长 128 个字符, 实际 {len(title)}")
    return AgentTemplate(
        id=identifier,
        name=title,
        version=version,
        system=system,
        user=user,
        bars_count=bars_count,
    )


def template_from_store(raw: Mapping[str, Any]) -> AgentTemplate | None:
    """把设置文档里的一行还原成模板；缺标识或正文的行返回 `None`（读侧容忍坏值）。

    正文里的变量不做校验：那是保存时的责任。手工改库留下的坏模板会在渲染时明确报错，
    而不是被悄悄替换成默认模板——「用了哪版提示词」必须是真的。
    """

    identifier = raw.get("id")
    user = raw.get("user")
    if not isinstance(identifier, str) or not identifier.strip() or not isinstance(user, str):
        return None
    system = raw.get("system")
    name = raw.get("name")
    version = raw.get("version")
    bars_count = raw.get("bars_count")
    stored_version = version if _positive_int(version) else 1
    stored_bars = (
        bars_count
        if _positive_int(bars_count) and BARS_COUNT_RANGE[0] <= bars_count <= BARS_COUNT_RANGE[1]
        else DEFAULT_BARS_COUNT
    )
    return AgentTemplate(
        id=identifier.strip(),
        name=name.strip() if isinstance(name, str) and name.strip() else identifier.strip(),
        version=stored_version,
        system=system if isinstance(system, str) else "",
        user=user,
        bars_count=stored_bars,
    )


def _positive_int(value: Any) -> bool:
    """设置文档里的整数：`bool` 不算整数，0 与负数也不认。"""

    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def template_to_store(template: AgentTemplate) -> dict[str, Any]:
    """模板 → 设置文档里的一行；字段与读取侧一一对应。"""

    return {
        "id": template.id,
        "name": template.name,
        "version": template.version,
        "system": template.system,
        "user": template.user,
        "bars_count": template.bars_count,
    }


def render_template(template: AgentTemplate, variables: Mapping[str, str]) -> RenderedPrompt:
    """把变量填进模板；模板漏写 `{{contract}}` 时把契约自动追加到 user 末尾。

    `variables` 必须覆盖模板用到的全部变量——缺一个是构造方的 bug，不是用户输入问题，
    因此抛 `InvariantViolation`。
    """

    used = placeholders(template.system) | placeholders(template.user)
    missing = tuple(sorted(name for name in used if name not in variables))
    if missing:
        raise InvariantViolation(f"渲染缺少变量值: {', '.join(missing)}")
    system = _substitute(template.system, variables)
    user = _substitute(template.user, variables)
    if "contract" not in used:
        user = _append_line(user, variables["contract"])
        used = used | {"contract"}
    return RenderedPrompt(system=system, user=user, variables_used=tuple(sorted(used)))


def prompt_hash(rendered: RenderedPrompt) -> str:
    """对**渲染后的文本**取 sha256：改模板、改数据都会换 hash，同一输入必然同 hash。

    序列化用固定的键序与紧凑分隔符，不依赖字典插入顺序。
    """

    payload = json.dumps(
        {"system": rendered.system, "user": rendered.user},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def build_variables(
    bars: Sequence[Bar],
    *,
    meta: InstrumentMeta,
    position: PositionContext,
    conventions: RiskConventions,
    as_of: datetime,
    bars_count: int,
) -> dict[str, str]:
    """把一段已截断的 K 线切片、持仓与元信息摊平成模板变量（全部是字符串）。

    `bars` 是调用方给的切片。这里再按 `as_of` 过滤一遍：`open_time > as_of` 的根
    一律丢掉，前视隔离不依赖调用方是否截断正确。
    """

    if as_of.tzinfo is None:
        raise ValidationError("as_of 必须带时区")
    moment = as_of.astimezone(UTC)
    if not BARS_COUNT_RANGE[0] <= bars_count <= BARS_COUNT_RANGE[1]:
        raise ValidationError(
            f"行情根数必须在 {BARS_COUNT_RANGE[0]}~{BARS_COUNT_RANGE[1]} 之间, 实际 {bars_count}"
        )
    history = [bar for bar in bars if bar.open_time <= moment]
    window = history[-bars_count:]

    last = history[-1] if history else None
    previous = history[-2] if len(history) >= 2 else None
    change_pct = None
    if last is not None and previous is not None and previous.close != 0:
        change_pct = (last.close - previous.close) / previous.close * _HUNDRED

    atr = _indicator(history, "atr", (("period", 20),), "atr")
    atr_pct = atr / last.close * _HUNDRED if atr is not None and last and last.close != 0 else None
    variables = {
        "inst_id": meta.inst_id,
        "display_symbol": meta.display_symbol,
        "inst_type": meta.inst_type,
        "bar": meta.bar,
        "quote_ccy": meta.quote_ccy,
        "as_of": _timestamp(moment),
        "last_open": _optional(last.open if last else None, _PRICE_PLACES),
        "last_high": _optional(last.high if last else None, _PRICE_PLACES),
        "last_low": _optional(last.low if last else None, _PRICE_PLACES),
        "last_close": _optional(last.close if last else None, _PRICE_PLACES),
        "last_volume": _optional(last.volume if last else None, _VOLUME_PLACES),
        "change_pct": _optional(change_pct, _PERCENT_PLACES),
        "bars_table": _bars_table(window),
        "bars_count": str(len(window)),
        "atr20": _optional(atr, _INDICATOR_PLACES),
        "atr_pct": _optional(atr_pct, _PERCENT_PLACES),
        "ma20": _optional(_indicator(history, "sma", (("period", 20),), "sma"), _INDICATOR_PLACES),
        "ma60": _optional(_indicator(history, "sma", (("period", 60),), "sma"), _INDICATOR_PLACES),
        "rsi14": _optional(_indicator(history, "rsi", (("period", 14),), "rsi"), _PERCENT_PLACES),
        "macd": _optional(
            _indicator(history, "macd", (("fast", 12), ("slow", 26), ("signal", 9)), "macd"),
            _INDICATOR_PLACES,
        ),
        "boll_upper": _optional(
            _indicator(history, "bollinger", (("period", 20), ("num_std", 2.0)), "upper"),
            _INDICATOR_PLACES,
        ),
        "boll_lower": _optional(
            _indicator(history, "bollinger", (("period", 20), ("num_std", 2.0)), "lower"),
            _INDICATOR_PLACES,
        ),
        "position_side": position.side or "flat",
        "position_qty": _optional(position.qty, _QUANTITY_PLACES),
        "avg_cost": _optional(position.avg_cost, _PRICE_PLACES),
        "unrealized_pnl": _optional(position.unrealized_pnl, _PRICE_PLACES),
        "equity": _optional(position.equity, _PRICE_PLACES),
        "max_weight": _plain(conventions.max_weight, _WEIGHT_PLACES),
        "default_stop_mult": _multiplier(conventions.default_stop_mult),
        "default_tp_mult": _multiplier(conventions.default_tp_mult),
        "contract": CONTRACT_TEXT,
    }
    missing = sorted(VARIABLE_NAMES - set(variables))
    if missing:  # 白名单加了变量却忘了在这里赋值：渲染必然缺值，早点说清
        raise InvariantViolation(f"变量构造缺少: {', '.join(missing)}")
    return variables


def _substitute(text: str, variables: Mapping[str, str]) -> str:
    return _PLACEHOLDER.sub(lambda match: variables[match.group(1)], text)


def _append_line(text: str, line: str) -> str:
    body = text.rstrip()
    return f"{body}\n{line}" if body else line


def _indicator(
    bars: Sequence[Bar],
    name: str,
    params: tuple[tuple[str, Any], ...],
    key: str,
) -> Decimal | None:
    """取指标在最后一根上的取值；K 线不足时指标返回空序列，这里给 `None`。"""

    if not bars:
        return None
    series = compute(name, bars, dict(params))
    if not series.points:
        return None
    return series.points[-1].values.get(key)


def _bars_table(bars: Sequence[Bar]) -> str:
    """一根 K 线一行：「时间 开 高 低 收 量」，不加表头（行数即根数）。"""

    if not bars:
        return MISSING_TEXT
    return "\n".join(
        " ".join(
            (
                _bar_time(bar.open_time),
                _plain(bar.open, _PRICE_PLACES),
                _plain(bar.high, _PRICE_PLACES),
                _plain(bar.low, _PRICE_PLACES),
                _plain(bar.close, _PRICE_PLACES),
                _plain(bar.volume, _VOLUME_PLACES),
            )
        )
        for bar in bars
    )


def _bar_time(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y-%m-%d %H:%M")


def _timestamp(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _optional(value: Decimal | None, places: int) -> str:
    return MISSING_TEXT if value is None else _plain(value, places)


def _plain(value: Decimal, places: int) -> str:
    """定点字符串：先按 `places` 四舍五入，再去掉多余的零，不会出现指数写法。"""

    try:
        rounded = value.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)
    except InvalidOperation:
        # 位数超出上下文精度（极端价格或成交量）时退回原值的定点写法，仍然确定性。
        rounded = value.normalize()
    text = format(rounded, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return "0" if text in {"", "-0"} else text


def _multiplier(value: Decimal) -> str:
    """倍数固定显示一位小数：`1.0` / `2.0`，让提示词里的「1.0×ATR」明明白白。"""

    return format(value.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP), "f")
