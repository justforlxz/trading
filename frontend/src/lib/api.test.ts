import { afterEach, describe, expect, it, vi } from "vitest";

import {
  ApiError,
  fetchAiSummary,
  fetchBacktestTrades,
  fetchMarketOverview,
  request,
} from "./api";

function respond(body: string, status = 200): Response {
  return new Response(body, {
    status,
    headers: { "content-type": "application/json" },
  });
}

describe("HTTP 客户端错误归一", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("响应不是 JSON 时给出可读提示，不暴露解析器原文", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(respond("<html>gateway error</html>")),
    );

    await expect(request("/dashboard/summary")).rejects.toBeInstanceOf(ApiError);
    await expect(request("/dashboard/summary")).rejects.toThrow(
      "请求失败（HTTP 200，响应不是有效的 JSON）",
    );
  });

  it("错误响应按 detail 归一", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(respond(JSON.stringify({ detail: "账户未配置" }), 400)),
    );

    await expect(request("/dashboard/summary")).rejects.toThrow("账户未配置");
  });
});

describe("市场数据接口", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("市场概况按契约路径读取", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(respond(JSON.stringify({ items: [] })));
    vi.stubGlobal("fetch", fetchMock);

    await fetchMarketOverview();

    expect(fetchMock.mock.calls[0][0]).toBe("/api/market/overview");
  });

  it("摘要以不带请求体的 POST 读取，不把查询参数拼进路径", async () => {
    const fetchMock = vi.fn().mockResolvedValue(respond(JSON.stringify({ points: [] })));
    vi.stubGlobal("fetch", fetchMock);

    await fetchAiSummary();

    const [path, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(path).toBe("/api/ai/summary");
    expect(init.method).toBe("POST");
    expect(init.body).toBeUndefined();
  });
});

describe("回测交易明细的单页条数", () => {
  const PAGE = JSON.stringify({
    run_id: "bt_1",
    view: "trade",
    items: [],
    total: 0,
    limit: 200,
    offset: 0,
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("默认就取契约允许的最大一页，调用方不必自己记上限", async () => {
    const fetchMock = vi.fn().mockResolvedValueOnce(respond(PAGE));
    vi.stubGlobal("fetch", fetchMock);

    await fetchBacktestTrades("bt_1");

    expect(fetchMock.mock.calls[0][0]).toContain("limit=200");
  });

  it("超过契约上限的旧调用方被压到 200，不会换回一个 422", async () => {
    const fetchMock = vi.fn().mockResolvedValueOnce(respond(PAGE));
    vi.stubGlobal("fetch", fetchMock);

    // 交易明细页历史上按 500 一页取；后端上限是 200，这里必须压住。
    await fetchBacktestTrades("bt_1", {}, 500, 0);

    expect(fetchMock.mock.calls[0][0]).toContain("limit=200");
  });
});
