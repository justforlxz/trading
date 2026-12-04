import { describe, expect, it } from "vitest";

import type { AgentConfigResponse, AgentConfigTestResponse } from "./api";
import {
  agentConfigPatch,
  agentKeyStateText,
  agentTestText,
  toAgentConfigDraft,
} from "./agent-config";

const CONFIG: AgentConfigResponse = {
  base_url: "https://models.example.invalid/v1",
  model: "group/flash",
  max_concurrency: 8,
  timeout_seconds: 60,
  max_retries: 2,
  retry_backoff_seconds: 0.5,
  batch_bar_limit: 500,
  api_key_configured: true,
};

describe("agentConfigDraft", () => {
  it("把接口字段映射成草稿，地址与模型原样保留", () => {
    expect(toAgentConfigDraft(CONFIG)).toEqual({
      baseUrl: "https://models.example.invalid/v1",
      model: "group/flash",
    });
  });

  it("保存时只提交地址与模型，并去掉首尾空白", () => {
    expect(agentConfigPatch({ baseUrl: "  https://a.example.invalid/v1  ", model: " m " })).toEqual(
      { base_url: "https://a.example.invalid/v1", model: "m" },
    );
  });

  it("两个字段都清空时提交空串：由后端回退到环境变量里的值", () => {
    expect(agentConfigPatch({ baseUrl: "", model: "" })).toEqual({ base_url: "", model: "" });
  });
});

describe("agentKeyStateText", () => {
  it("只按布尔显示「已配置 / 未配置」，不显示任何内容", () => {
    expect(agentKeyStateText(true)).toBe("已配置");
    expect(agentKeyStateText(false)).toBe("未配置");
  });
});

describe("agentTestText", () => {
  const success: AgentConfigTestResponse = {
    ok: true,
    model: "group/flash",
    elapsed_ms: 5187,
    reply: "OK",
    error: null,
  };

  it("成功时给出模型、实测耗时与回复", () => {
    expect(agentTestText(success)).toBe("连接正常：group/flash，耗时 5187 毫秒，回复「OK」");
  });

  it("成功但没有回复时只报模型与耗时", () => {
    expect(agentTestText({ ...success, reply: "   " })).toBe(
      "连接正常：group/flash，耗时 5187 毫秒",
    );
  });

  it("失败时只说可读原因", () => {
    expect(
      agentTestText({
        ok: false,
        model: "",
        elapsed_ms: 12,
        reply: null,
        error: "认证失败：请检查环境变量 AGENT_API_KEY",
      }),
    ).toBe("连接失败：认证失败：请检查环境变量 AGENT_API_KEY");
  });

  it("失败且没有原因时也不留空", () => {
    expect(agentTestText({ ok: false, model: "", elapsed_ms: 0, reply: null, error: null })).toBe(
      "连接失败：未返回原因",
    );
  });
});
