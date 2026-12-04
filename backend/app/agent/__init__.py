"""Agent 域门面：模型端点、提示词模板与响应校验。

跨包只允许 `from app.agent import ...`。本域三件事：

- **模型客户端**：把 messages 发给 OpenAI 兼容端点拿回一段文本，以及读写端点配置
  （地址、模型、并发、超时、重试）。密钥只从环境变量 `AGENT_API_KEY` 读，不落库、
  不回显、不进日志。
- **提示词模板**：设置文档里维护的 system / user 模板与行情根数，渲染是纯函数，
  同一（模板版本 + 变量值）必然得到同一段文本与同一个 `prompt_hash`。
- **响应校验**：把模型回复按六条规则降级成结构化决策，坏响应不中断整轮。

决策生成（逐根调用模型）与回测接入不在本域，属于后续节点。
"""

from app.agent.client import AgentChatError, OpenAiCompatibleProvider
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
from app.agent.response import AgentDecision, validate_response
from app.agent.service import (
    AgentConfig,
    AgentTestResult,
    chat_completion,
    load_agent_config,
    save_agent_config,
    test_connection,
)

__all__ = [
    "BARS_COUNT_RANGE",
    "CONTRACT_TEXT",
    "DEFAULT_BARS_COUNT",
    "DEFAULT_TEMPLATE",
    "VARIABLE_NAMES",
    "AgentChatError",
    "AgentConfig",
    "AgentDecision",
    "AgentTemplate",
    "AgentTestResult",
    "InstrumentMeta",
    "OpenAiCompatibleProvider",
    "PositionContext",
    "PromptPreview",
    "RiskConventions",
    "build_variables",
    "chat_completion",
    "get_template",
    "list_templates",
    "load_agent_config",
    "normalize_template",
    "placeholders",
    "prompt_hash",
    "render_preview",
    "render_template",
    "save_agent_config",
    "save_template",
    "test_connection",
    "validate_response",
]
