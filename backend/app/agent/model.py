"""Agent 域的两张表：逐根决策与 AI 分析结果。

## `agent_decisions`（MKACG-1042）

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

## `instrument_advices`（MKACG-1045）

一行是「某个标的、某个周期、某一版提示词」的一次结构化建议。`(inst_id, bar,
prompt_hash)` 唯一：同一个 `prompt_hash` 说明行情、指标、持仓与新闻完全一致，再调
一次模型只会得到另一份措辞不同的结论，可复现性因此丢失。命中唯一键直接返回落库结果，
`force=true` 才覆盖。

`response_raw` 保留模型原文：结构化建议由 `app.agent.response.validate_advice` 从原文
重新校验得到，不另存一份「已经解析过的结果」——两份数据迟早会不一致，而原文才是事实。
`news_refs` / `context` 存 JSON 文本：它们是这次分析的输入快照（引用的新闻明细、当时的
现价与指标、持仓），形状由 `app.agent.advice` 决定，不为每个字段单开一列。
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from sqlalchemy import ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base, DecimalText, UtcDateTime

__all__ = ["AgentDecisionRow", "InstrumentAdviceRow"]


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


class InstrumentAdviceRow(Base):
    """一条落库的分析建议；唯一键即缓存键。"""

    __tablename__ = "instrument_advices"
    __table_args__ = (
        UniqueConstraint("inst_id", "bar", "prompt_hash", name="uq_instrument_advices_cache"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    inst_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("instruments.symbol"), nullable=False
    )
    bar: Mapped[str] = mapped_column(String(8), nullable=False)
    #: 渲染后提示词的 sha256；同一份输入必然同值，缓存与可复现都靠它。
    prompt_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    template_id: Mapped[str] = mapped_column(String(64), nullable=False)
    template_version: Mapped[int] = mapped_column(Integer, nullable=False)
    #: 提示词里「当前时间」的取值：分析所依据的最后一根 K 线收盘时刻。
    as_of: Mapped[datetime] = mapped_column(UtcDateTime, nullable=False)
    generated_at: Mapped[datetime] = mapped_column(UtcDateTime, nullable=False)
    model: Mapped[str] = mapped_column(String(128), nullable=False)
    elapsed_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    #: 给模型看过的新闻条数。命中缓存时用它重新校验原文——`news_refs` 里只有被引用的
    #: 那几条，拿它反推会把「5 条里引用第 4、5 条」判成越界，也会抹掉没有引用时的情绪。
    news_count: Mapped[int] = mapped_column(Integer, nullable=False)
    #: 服务端按现价与入场区间算出的档位，不采信模型的自我描述。
    entry_status: Mapped[str] = mapped_column(String(16), nullable=False)
    #: 建议引用的新闻明细（JSON 文本，含编号、标题、URL 与发布日期）。
    news_refs: Mapped[str] = mapped_column(Text, nullable=False)
    #: 当时的输入快照（JSON 文本）：现价、指标与持仓。
    context: Mapped[str] = mapped_column(Text, nullable=False)
    #: 模型原文，排障与复盘用。
    response_raw: Mapped[str] = mapped_column(Text, nullable=False)
