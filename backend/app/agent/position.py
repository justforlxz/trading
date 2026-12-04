"""决策累积出的虚拟仓位：给下一根的提示词提供持仓语境。

生成阶段**不做撮合**：不判成交、不算手续费与滑点、不看止盈止损是否触发——那是回测
引擎的事（MKACG-1043）。这里只把前几根决策给出的「想做多重的仓」累积成一个持仓语境，
填进下一根的提示词，让模型看到自己的前期决定。规则只有四条：

1. `hold` 什么都不改。
2. `buy` / `sell` 把方向与权重置换成这条决策给的值；权重截到 [0,1]（校验器已截过）。
3. 权重归零 → 空仓，成本清空。
4. 同方向调整权重不重算成本：加权成本需要成交价与数量，那是撮合的结果，这里没有。

`avg_cost` 是「方向翻转到当前方向的这根 K 线的收盘价」，因此它是参考进场价，不是成交
均价。`qty` 按 `weight × equity / close` 折算成名义数量，`unrealized_pnl` 由它和参考
成本算出——两者都只进提示词，不参与任何结算。
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from decimal import ROUND_HALF_UP, Decimal

from app.agent.prompt import PositionContext

__all__ = ["DEFAULT_EQUITY", "ZERO_WEIGHT", "VirtualPosition", "advance_position"]

#: 折算数量的名义权益：生成阶段没有账户余额，用一个可配置的常量当基准。
DEFAULT_EQUITY = Decimal("10000")
ZERO_WEIGHT = Decimal(0)
_QTY_PLACES = Decimal("0.00000001")


@dataclass(frozen=True, slots=True)
class VirtualPosition:
    """一根 K 线结束时的虚拟持仓；`flat` 时 `avg_cost` 为空。"""

    side: str = "flat"
    weight: Decimal = ZERO_WEIGHT
    qty: Decimal = ZERO_WEIGHT
    avg_cost: Decimal | None = None
    unrealized_pnl: Decimal | None = None
    equity: Decimal = DEFAULT_EQUITY

    def context(self) -> PositionContext:
        """转成提示词用的持仓值对象；空仓时数量给 0、成本与浮盈亏留空。"""

        return PositionContext(
            side=self.side,
            qty=self.qty,
            avg_cost=self.avg_cost,
            unrealized_pnl=self.unrealized_pnl,
            equity=self.equity,
        )


def advance_position(
    state: VirtualPosition,
    *,
    action: str,
    weight: Decimal,
    close: Decimal,
) -> VirtualPosition:
    """按一条决策推进仓位；`close` 是这根 K 线的收盘价。

    权重为 0 的 `buy` / `sell` 等同于空仓：模型说「买 0 权重」等于不动仓。数量只在
    开仓与调仓时按 `weight × equity / close` 折算，`hold` 沿用已有数量——持仓不会因为
    价格变化自己改大小，那样等于每根都偷偷再平衡一次。
    """

    if action not in {"buy", "sell"}:
        return _mark(state, close)
    wanted = min(max(weight, ZERO_WEIGHT), Decimal(1))
    if wanted == ZERO_WEIGHT:
        return VirtualPosition(equity=state.equity)
    side = "long" if action == "buy" else "short"
    # 同方向只改权重与数量，成本沿用原来的参考进场价；换方向才把这根的收盘价当成新进场价。
    same_side = state.side == side and state.avg_cost is not None
    cost = state.avg_cost if same_side else close
    qty = (wanted * state.equity / close).quantize(_QTY_PLACES, rounding=ROUND_HALF_UP)
    return _mark(
        VirtualPosition(side=side, weight=wanted, qty=qty, avg_cost=cost, equity=state.equity),
        close,
    )


def _mark(state: VirtualPosition, close: Decimal) -> VirtualPosition:
    """按收盘价给已有持仓重估浮动盈亏；空仓归零。"""

    if state.side == "flat":
        return VirtualPosition(equity=state.equity)
    if state.avg_cost is None:
        return state
    move = close - state.avg_cost if state.side == "long" else state.avg_cost - close
    return replace(state, unrealized_pnl=(move * state.qty).quantize(_QTY_PLACES))
