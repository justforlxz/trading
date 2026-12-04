"""决策行的读写：断点续跑的跳过判断与 `prompt_hash` 缓存命中。

两条读路径各有一个明确的口径：

- `find_run_decision`：本批次这一根**已经生成过**吗？按唯一键
  `(run_key, inst_id, as_of, prompt_hash)` 查。命中即跳过，不再调模型——这就是断点续跑。
- `find_cached_response`：这一份提示词以前**任意一次**生成过吗？按
  `(inst_id, as_of, prompt_hash, model)` 查，取最新一条拿到回复的行。命中就直接用落库的
  原文重新校验，不再调模型——这就是「缓存是复现前提」。

缓存为什么还要比 `model`：换模型之后同一份提示词会被另一个模型答成别的内容。若不比
模型，新行会记着 `model=<新模型>` 而原文来自旧模型——行上的模型名就成了假话。

`response_raw` 为空或状态是 `timeout` / `failed` 的行不进缓存：没有原文可复用，重试时
应当真的重新调用一次。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as postgresql_insert

from app.agent.model import AgentDecisionRow
from app.agent.prompt import AgentTemplate
from app.agent.response import AgentDecision
from app.db import session_scope

__all__ = [
    "CHAT_FAILURE_STATUSES",
    "DECISION_STATUSES",
    "DecisionRecord",
    "StoredDecision",
    "find_cached_response",
    "find_run_decision",
    "list_decisions",
    "new_id",
    "save_decision",
]

#: 一行决策的状态：三条是拿到回复后的校验结论，两条是没拿到回复。
DECISION_STATUSES = ("ok", "parse_error", "invalid_action", "timeout", "failed")
#: 没拿到回复的状态；这两类行没有原文，不进缓存。
CHAT_FAILURE_STATUSES = ("timeout", "failed")


@dataclass(frozen=True, slots=True)
class StoredDecision:
    """已落库的一行决策里、推进仓位需要的部分。"""

    action: str
    weight: Decimal
    response_status: str


def new_id() -> str:
    """决策行主键：`ad_` + 24 位十六进制，与仓库里其它域同一写法。"""

    return "ad_" + uuid4().hex[:24]


def find_run_decision(
    *,
    run_key: str,
    inst_id: str,
    as_of: datetime,
    prompt_hash: str,
) -> StoredDecision | None:
    """本批次这一根是否已经生成过；命中就跳过，不再调模型。"""

    statement = (
        select(
            AgentDecisionRow.action,
            AgentDecisionRow.weight,
            AgentDecisionRow.response_status,
        )
        .where(
            AgentDecisionRow.run_key == run_key,
            AgentDecisionRow.inst_id == inst_id,
            AgentDecisionRow.as_of == as_of,
            AgentDecisionRow.prompt_hash == prompt_hash,
        )
        .limit(1)
    )
    with session_scope() as session:
        row = session.execute(statement).first()
    if row is None:
        return None
    return StoredDecision(action=row.action, weight=row.weight, response_status=row.response_status)


def find_cached_response(
    *,
    inst_id: str,
    as_of: datetime,
    prompt_hash: str,
    model: str,
) -> str | None:
    """同一份提示词在同模型上的最近一条回复；没有就返回 `None`（要真调一次）。

    只看 `inst_id` / `as_of` / `prompt_hash` / `model`，不看 `run_key`：换一批次重跑同一
    份行情必须复用同一段原文，否则两次结论会分岔，`result_hash` 失去意义。
    """

    statement = (
        select(AgentDecisionRow.response_raw)
        .where(
            AgentDecisionRow.inst_id == inst_id,
            AgentDecisionRow.as_of == as_of,
            AgentDecisionRow.prompt_hash == prompt_hash,
            AgentDecisionRow.model == model,
            AgentDecisionRow.response_raw.is_not(None),
            AgentDecisionRow.response_status.not_in(CHAT_FAILURE_STATUSES),
        )
        .order_by(AgentDecisionRow.created_at.desc())
        .limit(1)
    )
    with session_scope() as session:
        return session.scalar(statement)


def save_decision(
    *,
    run_key: str,
    inst_id: str,
    bar: str,
    as_of: datetime,
    template: AgentTemplate,
    model: str,
    prompt_hash: str,
    decision: AgentDecision,
    latency_ms: int,
    now: datetime,
) -> None:
    """写一行决策；同一唯一键重复写入时静默跳过（幂等的第二道保险）。

    跳过判断已经在 `find_run_decision` 里做过，这里的 `ON CONFLICT DO NOTHING` 只挡并发
    写同一行的窗口——同一根被两个线程同时处理时，后到的静默丢弃而不是报错中断整批。
    """

    values = {
        "id": new_id(),
        "run_key": run_key,
        "inst_id": inst_id,
        "bar": bar,
        "as_of": as_of,
        "template_id": template.id,
        "template_version": template.version,
        "prompt_hash": prompt_hash,
        "model": model,
        "response_raw": decision.raw or None,
        "action": decision.action,
        "weight": decision.weight,
        "target_price": decision.target_price,
        "stop_price": decision.stop_price,
        "confidence": decision.confidence,
        "reason": decision.reason,
        "warnings": json.dumps(list(decision.warnings), ensure_ascii=False),
        "response_status": decision.response_status,
        "latency_ms": latency_ms,
        "created_at": now,
    }
    statement = (
        postgresql_insert(AgentDecisionRow)
        .values(**values)
        .on_conflict_do_nothing(index_elements=["run_key", "inst_id", "as_of", "prompt_hash"])
    )
    with session_scope() as session:
        session.execute(statement)


@dataclass(frozen=True, slots=True)
class DecisionRecord:
    """回测要读的一行决策：时点、动作、权重、两个价位与状态。

    `target_price` / `stop_price` 是绝对价格；没给就是 `None`，表示这条腿不设该价位。
    `response_status` 不是 `ok` 的行按 `hold` 处理，并计入缺失根数。
    """

    as_of: datetime
    action: str
    weight: Decimal
    target_price: Decimal | None
    stop_price: Decimal | None
    response_status: str


def list_decisions(
    *,
    inst_id: str,
    bar: str,
    start: datetime,
    end: datetime,
    model: str | None = None,
    run_key: str | None = None,
) -> tuple[DecisionRecord, ...]:
    """一个标的在区间内、按时间顺序可回放的决策；同一时点只留最新的一条。

    `run_key` 按批次筛：行上的批次按标的分开写成 `{批次}:{标的}`，因此批次名与
    `{批次}:{标的}` 两种写法都认。`model` 一并参与筛选，两次不同模型的生成不会混成
    同一份决策集。

    同一时点可能有多行：`prompt_hash` 是唯一键的一部分，改了模板会为同一根重新生成。
    这里按写入时刻取最新的一条，因此「按这个批次回测」读到的是最后一次生成的结果。
    """

    conditions = [
        AgentDecisionRow.inst_id == inst_id,
        AgentDecisionRow.bar == bar,
        AgentDecisionRow.as_of >= start,
        AgentDecisionRow.as_of <= end,
    ]
    if run_key is not None:
        conditions.append(AgentDecisionRow.run_key.in_([run_key, f"{run_key}:{inst_id}"]))
    if model is not None:
        conditions.append(AgentDecisionRow.model == model)
    statement = (
        select(
            AgentDecisionRow.as_of,
            AgentDecisionRow.action,
            AgentDecisionRow.weight,
            AgentDecisionRow.target_price,
            AgentDecisionRow.stop_price,
            AgentDecisionRow.response_status,
            AgentDecisionRow.created_at,
        )
        .where(*conditions)
        .order_by(
            AgentDecisionRow.as_of,
            AgentDecisionRow.created_at.desc(),
            AgentDecisionRow.id.desc(),
        )
    )
    with session_scope() as session:
        rows = session.execute(statement).all()
    latest: dict[datetime, DecisionRecord] = {}
    for row in rows:
        # 行按 as_of 升序、同一时点按写入时刻降序：第一条就是该时点最新的一条。
        latest.setdefault(
            row.as_of,
            DecisionRecord(
                as_of=row.as_of,
                action=row.action,
                weight=row.weight,
                target_price=row.target_price,
                stop_price=row.stop_price,
                response_status=row.response_status,
            ),
        )
    return tuple(latest.values())
