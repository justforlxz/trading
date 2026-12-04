"""Agent 模型端点门面：OpenAI 兼容的 chat 客户端与端点配置。

跨包只允许 `from app.agent import ...`。本域只负责两件事：把 messages 发给模型拿回
一段文本，以及读写端点配置（地址、模型、并发、超时、重试）。prompt 构造、决策解析与
回测接入不在本域，属于后续节点。

密钥只从环境变量 `AGENT_API_KEY` 读，不落库、不回显、不进日志。
"""

from app.agent.client import AgentChatError, OpenAiCompatibleProvider
from app.agent.service import (
    AgentConfig,
    AgentTestResult,
    chat_completion,
    load_agent_config,
    save_agent_config,
    test_connection,
)

__all__ = [
    "AgentChatError",
    "AgentConfig",
    "AgentTestResult",
    "OpenAiCompatibleProvider",
    "chat_completion",
    "load_agent_config",
    "save_agent_config",
    "test_connection",
]
