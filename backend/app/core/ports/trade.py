"""交易端口。

下单、撤单、查单，以及查询资金与持仓。执行层是唯一持有账户凭据的地方，其余模块
只能通过本协议间接交易。

实现约定：交易所明确拒单抛 `ExecutionRejected`，风控拒绝抛 `RiskBlocked`，上游
故障抛 `UpstreamError` 的子类；传参不合法抛 `ValidationError`。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Protocol, runtime_checkable

from app.core.types import Money, OrderIntent

__all__ = [
    "AccountSnapshot",
    "ExchangePosition",
    "Fill",
    "Order",
    "OrderRecord",
    "Position",
    "StopOrder",
    "TradePort",
]


@dataclass(frozen=True, slots=True)
class Order:
    """交易所侧的一张订单。`status` 保留上游状态字面量，由执行层做语义映射。"""

    order_id: str
    client_order_id: str
    inst_id: str
    side: str
    order_type: str
    qty: Decimal
    price: Decimal | None
    filled_qty: Decimal
    status: str
    ts: datetime


@dataclass(frozen=True, slots=True)
class Fill:
    """一次成交。手续费按实际扣费币种记账，因此是 `Money` 而不是裸数值。"""

    fill_id: str
    order_id: str
    inst_id: str
    side: str
    qty: Decimal
    price: Decimal
    fee: Money
    ts: datetime


@dataclass(frozen=True, slots=True)
class Position:
    """当前持仓。`qty` 带符号：正为多、负为空。"""

    inst_id: str
    qty: Decimal
    avg_price: Decimal
    unrealized_pnl: Money


@dataclass(frozen=True, slots=True)
class AccountSnapshot:
    """OKX 账户权益的只读快照，不进入交易意图。

    `margin_ratio` 是保证金使用率（0 到 1），口径为
    `used_margin / (used_margin + available_margin)`；四个金额字段都可能为 0，
    0 表示上游确实给了 0，不是缺失。
    """

    currency: str
    equity: Decimal
    available_equity: Decimal
    cash_balance: Decimal
    unrealized_pnl: Decimal
    used_margin: Decimal
    available_margin: Decimal
    margin_ratio: Decimal


@dataclass(frozen=True, slots=True)
class ExchangePosition:
    """交易所侧持仓的只读快照。

    `pos_side` 归一化为 `long` / `short`；上游单向持仓模式的 `net` 按数量符号
    拆分。可空字段表示上游没有下发该值，不用 0 冒充。

    上游持仓接口比「数量 + 成本价 + 盈亏」给得更多，这里逐项保留原值，不在适配层
    重算：`notional_usd`（交易所算好的名义价值，单位 USD）、`be_px`（保本价）、
    `realized_pnl`（已实现盈亏）、`funding_fee`（资金费）、`fee`（手续费）。现货
    由余额明细推导，这些字段上游不下发，一律为空。
    """

    pos_id: str
    inst_id: str
    pos_side: str
    size: Decimal
    avg_px: Decimal
    mark_px: Decimal | None
    upl: Decimal | None
    upl_ratio: Decimal | None
    lever: Decimal | None
    mgn_mode: str | None
    liq_px: Decimal | None
    margin: Decimal | None
    #: 上游算好的名义价值（`notionalUsd`），单位 USD；拿它代替 `数量 × 标记价`。
    notional_usd: Decimal | None = None
    #: 保本价 `bePx`：算上已实现盈亏与费用之后，回到不亏不赚的价位。
    be_px: Decimal | None = None
    realized_pnl: Decimal | None = None
    funding_fee: Decimal | None = None
    fee: Decimal | None = None


@dataclass(frozen=True, slots=True)
class StopOrder:
    """一条挂在交易所或订单上的止盈止损。

    `stop_px` 只取止损触发价（`slTriggerPx`）。只带止盈的单子（`tpTriggerPx` 有值、
    `slTriggerPx` 为空）`stop_px` 仍为空——止盈不是止损，不能当成「已挂止损」。
    """

    inst_id: str
    order_id: str
    order_type: str
    side: str
    stop_px: Decimal | None
    pos_side: str | None


@dataclass(frozen=True, slots=True)
class OrderRecord:
    """单标的的一笔订单记录：`is_open` 区分挂单与历史，`pnl` / `fee` 可空。

    字段全部保留上游原值；`status` 是上游状态字面量，由展示层做语义映射。
    """

    order_id: str
    inst_id: str
    side: str
    order_type: str
    price: Decimal | None
    avg_px: Decimal | None
    qty: Decimal
    filled_qty: Decimal
    pnl: Decimal | None
    fee: Decimal | None
    status: str
    is_open: bool
    ts: datetime


@runtime_checkable
class TradePort(Protocol):
    """交易端口：业务模块只依赖这些方法签名。

    方法体一律 `raise NotImplementedError`：继承本协议却不实现某个方法是装配错误，
    应该在第一次调用时立刻暴露，而不是返回 None 让错误流到下游。
    """

    def balance(self, currency: str = "USDT") -> Money:
        """返回指定币种的可用余额。"""

        raise NotImplementedError

    def positions(self) -> list[Position]:
        """返回当前持仓（无持仓的标的不出现）。"""

        raise NotImplementedError

    def place(self, intent: OrderIntent) -> Order:
        """按意图下单，返回交易所确认后的订单。"""

        raise NotImplementedError

    def cancel(self, inst_id: str, order_id: str) -> None:
        """撤单；订单已终结时抛 `ExecutionRejected`。"""

        raise NotImplementedError

    def order(self, inst_id: str, order_id: str) -> Order:
        """按订单号查询订单。"""

        raise NotImplementedError

    def fills(self, inst_id: str, order_id: str | None = None) -> list[Fill]:
        """查询成交记录；`order_id` 为空时返回该标的的全部成交。"""

        raise NotImplementedError

    def stop_orders(self) -> list[StopOrder]:
        """返回账户上所有止盈止损委托与订单携带的触发价。

        上游整体不可用时抛 `UpstreamError`；「查到了、一条止损都没有」返回空列表。
        调用方必须区分这两者，不能把失败当成「没设止损」。
        """

        raise NotImplementedError

    def order_history(self, inst_id: str, *, days: int = 90) -> list[OrderRecord]:
        """返回单个标的的挂单与历史订单，按时间倒序；`days` 是历史回溯天数上限。"""

        raise NotImplementedError
