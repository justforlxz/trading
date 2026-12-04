"""Agent 域门面：模型端点、提示词模板与响应校验。

跨包只允许 `from app.agent import ...`。本域三件事：

- **模型客户端**：把 messages 发给 OpenAI 兼容端点拿回一段文本，以及读写端点配置
  （地址、模型、并发、超时、重试）。密钥只从环境变量 `AGENT_API_KEY` 读，不落库、
  不回显、不进日志。
- **提示词模板**：设置文档里维护的 system / user 模板与行情根数，渲染是纯函数，
  同一（模板版本 + 变量值）必然得到同一段文本与同一个 `prompt_hash`。
- **响应校验**：把模型回复按六条规则降级成结构化决策，坏响应不中断整轮。
- **逐根生成**：读一次 K 线切片，按时间顺序一根一根渲染提示词、取响应、校验并落库
  （`agent_decisions`），带 `prompt_hash` 缓存、断点续跑与失败降级。并行的装配（守护
  线程队列与并发上限）在 `app.jobs`。

- **AI 分析**：把某个标的的行情、指标、持仓与最近新闻拼成提示词，调模型拿回一条
  结构化建议，由服务端判定 `entry_status` 并落库（`instrument_advices`）；同一
  `prompt_hash` 命中缓存时不调模型。

回测接入（策略类别 `agent`、逐根止盈止损）不在本域，属于后续节点。
"""

from app.agent.advice import (
    ENTRY_ABOVE,
    ENTRY_BELOW,
    ENTRY_IN_RANGE,
    ENTRY_UNKNOWN,
    InstrumentAdvice,
    entry_status,
    generate_advice,
)
from app.agent.client import AgentChatError, OpenAiCompatibleProvider
from app.agent.decisions import (
    DECISION_STATUSES,
    DecisionRecord,
    list_decisions,
    save_decision,
)
from app.agent.generate import (
    BarOutcome,
    Chat,
    GenerationPlan,
    GenerationPlanItem,
    InstrumentOutcome,
    plan_generation,
    run_instrument,
)
from app.agent.model import AgentDecisionRow, InstrumentAdviceRow
from app.agent.position import DEFAULT_EQUITY, VirtualPosition, advance_position
from app.agent.preview import (
    PromptPreview,
    get_template,
    list_templates,
    render_preview,
    save_template,
)
from app.agent.prompt import (
    BARS_COUNT_RANGE,
    CONTRACT_TEXT,
    DEFAULT_BARS_COUNT,
    DEFAULT_TEMPLATE,
    VARIABLE_NAMES,
    AgentTemplate,
    InstrumentMeta,
    PositionContext,
    RiskConventions,
    build_variables,
    normalize_template,
    placeholders,
    prompt_hash,
    render_template,
)
from app.agent.response import AgentDecision, validate_advice, validate_response
from app.agent.service import (
    AgentConfig,
    AgentTestResult,
    ChatExchange,
    chat_completion,
    chat_exchange,
    load_agent_config,
    save_agent_config,
    test_connection,
)

__all__ = [
    "BARS_COUNT_RANGE",
    "CONTRACT_TEXT",
    "DECISION_STATUSES",
    "DEFAULT_BARS_COUNT",
    "DEFAULT_EQUITY",
    "DEFAULT_TEMPLATE",
    "ENTRY_ABOVE",
    "ENTRY_BELOW",
    "ENTRY_IN_RANGE",
    "ENTRY_UNKNOWN",
    "VARIABLE_NAMES",
    "AgentChatError",
    "AgentConfig",
    "AgentDecision",
    "AgentDecisionRow",
    "AgentTemplate",
    "AgentTestResult",
    "BarOutcome",
    "Chat",
    "ChatExchange",
    "DecisionRecord",
    "GenerationPlan",
    "GenerationPlanItem",
    "InstrumentAdvice",
    "InstrumentAdviceRow",
    "InstrumentMeta",
    "InstrumentOutcome",
    "OpenAiCompatibleProvider",
    "PositionContext",
    "PromptPreview",
    "RiskConventions",
    "VirtualPosition",
    "advance_position",
    "build_variables",
    "chat_completion",
    "chat_exchange",
    "entry_status",
    "generate_advice",
    "get_template",
    "list_decisions",
    "list_templates",
    "load_agent_config",
    "normalize_template",
    "placeholders",
    "plan_generation",
    "prompt_hash",
    "render_preview",
    "render_template",
    "run_instrument",
    "save_agent_config",
    "save_decision",
    "save_template",
    "test_connection",
    "validate_advice",
    "validate_response",
]
