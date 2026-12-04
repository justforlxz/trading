"""逐根决策的持久化模型：`agent_decisions`。

一行为「一根 bar 的一次决策」：提示词 hash、模型原文、校验后的结构化结果与状态。三件
事靠它成立：

- **缓存**：同一 `prompt_hash` 命中时不再调模型，直接用落库的 `response_raw` 重新校验。
  缓存键是提示词 hash，不是「标的 + 时间」——同一时点的不同提示词（改了模板）必须重新
  生成，否则 `result_hash` 解释不了当时的结论。
- **断点续跑**：唯一键 `(run_key, inst_id, as_of, prompt_hash)` 让重复生成幂等，重启后
  重新提交同一批次只会跳过已生成的行。
- **复现依据**：`template_id` + `template_version` 记下当时用的是哪一版提示词；`model`
  记下产出这段原文的模型。两者都在行上，事后不需要再从设置文档里猜。

`confidence` 可空：模型会返回 `hold` 而不给置信度，「没给」与「给了 0」是两件事，不拿
0 充当缺失。

`response_status` 取值见 `app.agent.decisions.DECISION_STATUSES`：`ok` / `parse_error` /
`invalid_action` 是拿到回复后的校验结论，`timeout` / `failed` 是没拿到回复。没拿到回复
的行没有 `response_raw`，失败原因记在 `warnings` 的第一条（`chat_error: ...`）。
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from sqlalchemy import ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base, DecimalText, UtcDateTime

__all__ = ["AgentDecisionRow"]


class AgentDecisionRow(Base):
    """一根 bar 的一次决策；`(run_key, inst_id, as_of, prompt_hash)` 唯一。"""

    __tablename__ = "agent_decisions"
    __table_args__ = (
        # 重复生成幂等：同一批次、同一根、同一份提示词只留一行。
        UniqueConstraint(
            "run_key",
            "inst_id",
            "as_of",
            "prompt_hash",
            name="uq_agent_decisions_key",
        ),
        # 缓存查找按「标的 + 时点 + 提示词 hash」进行，跨批次复用同一份回复。
        Index("ix_agent_decisions_cache", "inst_id", "as_of", "prompt_hash"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    #: 批次标识按标的分开（`{批次}:{标的}`），一个批次多标的时各自独立续跑。
    run_key: Mapped[str] = mapped_column(String(128), nullable=False)
    inst_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("instruments.symbol"), nullable=False
    )
    bar: Mapped[str] = mapped_column(String(8), nullable=False)
    #: 该根的时间（`open_time`）：既是决策时点，也是提示词里的 `as_of`。
    as_of: Mapped[datetime] = mapped_column(UtcDateTime, nullable=False)
    template_id: Mapped[str] = mapped_column(String(64), nullable=False)
    template_version: Mapped[int] = mapped_column(Integer, nullable=False)
    prompt_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    model: Mapped[str] = mapped_column(String(128), nullable=False)
    #: 模型原文；没拿到回复（`timeout` / `failed`）时为空。
    response_raw: Mapped[str | None] = mapped_column(Text, nullable=True)
    action: Mapped[str] = mapped_column(String(8), nullable=False)
    weight: Mapped[Decimal] = mapped_column(DecimalText, nullable=False)
    target_price: Mapped[Decimal | None] = mapped_column(DecimalText, nullable=True)
    stop_price: Mapped[Decimal | None] = mapped_column(DecimalText, nullable=True)
    confidence: Mapped[Decimal | None] = mapped_column(DecimalText, nullable=True)
    #: 模型的决策理由（校验后截断到 200 字），事后解释一笔决策时它是唯一依据。
    reason: Mapped[str] = mapped_column(String(200), nullable=False)
    #: 校验告警的 JSON 数组；调用失败时第一条是 `chat_error: <可读原因>`。
    warnings: Mapped[str] = mapped_column(Text, nullable=False)
    response_status: Mapped[str] = mapped_column(String(16), nullable=False)
    #: 模型调用耗时；缓存命中与跳过时是 0（这一行没有发起调用）。
    latency_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(UtcDateTime, nullable=False)
