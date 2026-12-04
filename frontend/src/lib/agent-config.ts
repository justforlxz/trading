/**
 * 设置页「Agent 模型」区块的草稿与文案。
 *
 * 地址与模型放在独立的 `/api/agent-config` 资源里（与 `/api/settings` 分开）：密钥只回
 * 一个「是否已配置」布尔，页面因此只需要两块文本输入、一条状态文案，草稿不参与设置
 * 文档的保存。并发、超时与重试参数由契约管理，页面上不改它们。
 */

import type { AgentConfigResponse, AgentConfigTestResponse, AgentConfigUpdate } from "./api";

/** 页面上的两个可编辑字段；输入原文保留，去空白只在保存时做。 */
export type AgentConfigDraft = {
  baseUrl: string;
  model: string;
};

export function toAgentConfigDraft(config: AgentConfigResponse): AgentConfigDraft {
  return { baseUrl: config.base_url, model: config.model };
}

/** 保存时只提交地址与模型，两者去首尾空白（地址留空表示用环境变量里的值）。 */
export function agentConfigPatch(draft: AgentConfigDraft): AgentConfigUpdate {
  return { base_url: draft.baseUrl.trim(), model: draft.model.trim() };
}

/** 密钥状态：接口只给布尔，页面不推断内容，也不显示任何掩码值。 */
export function agentKeyStateText(configured: boolean): string {
  return configured ? "已配置" : "未配置";
}

/** 自测结果的一句话：成功带模型、耗时与回复，失败只说可读原因。 */
export function agentTestText(result: AgentConfigTestResponse): string {
  if (!result.ok) {
    return `连接失败：${result.error ?? "未返回原因"}`;
  }
  const elapsed = `耗时 ${result.elapsed_ms} 毫秒`;
  const reply = (result.reply ?? "").trim();
  return reply
    ? `连接正常：${result.model}，${elapsed}，回复「${reply}」`
    : `连接正常：${result.model}，${elapsed}`;
}
