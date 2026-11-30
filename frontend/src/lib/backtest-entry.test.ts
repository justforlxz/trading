import { describe, expect, it } from "vitest";

import type { CandleBackfillInstrument, CandleBackfillPlan } from "./api";
import {
  RANGE_PRESETS,
  availabilityNote,
  estimateBackfillSeconds,
  normaliseDays,
  planCostText,
  planItemOf,
  planSummary,
  rangeWindow,
  recommendedBar,
  sharedDataSource,
  shortDate,
} from "./backtest-entry";

const TODAY = new Date("2026-11-30T05:20:00Z");

function item(overrides: Partial<CandleBackfillInstrument> = {}): CandleBackfillInstrument {
  return {
    inst_id: "XAAPL-USDT",
    inst_type: "SPOT",
    data_source: "okx_spot",
    expected_bars: 365,
    cached_bars: 120,
    bars_needed: 245,
    requests: 3,
    missing: [{ start: "2026-04-01T16:00:00Z", end: "2026-11-29T00:00:00Z" }],
    earliest_available: "2025-11-29T16:00:00Z",
    latest_available: "2026-03-31T16:00:00Z",
    ...overrides,
  };
}

function plan(items: CandleBackfillInstrument[]): CandleBackfillPlan {
  return {
    bar: "1d",
    data_source: "okx",
    start_date: "2025-11-29",
    end_date: "2026-11-28",
    total_bars: items.reduce((sum, one) => sum + one.bars_needed, 0),
    total_requests: items.reduce((sum, one) => sum + one.requests, 0),
    items,
  };
}

describe("区间档位与周期建议", () => {
  it("五个固定区间都给出契约里写明的周期", () => {
    expect(RANGE_PRESETS.map((preset) => [preset.label, preset.days])).toEqual([
      ["1 天", 1],
      ["7 天", 7],
      ["1 月", 30],
      ["半年", 180],
      ["1 年", 365],
    ]);
    expect(RANGE_PRESETS.map((preset) => recommendedBar(preset.days))).toEqual([
      "1m",
      "15m",
      "1h",
      "4h",
      "1d",
    ]);
  });

  it("自定义天数落在档位之间时按上界取周期", () => {
    expect(recommendedBar(1)).toBe("1m");
    expect(recommendedBar(2)).toBe("1m");
    expect(recommendedBar(3)).toBe("15m");
    expect(recommendedBar(14)).toBe("15m");
    expect(recommendedBar(15)).toBe("1h");
    expect(recommendedBar(60)).toBe("1h");
    expect(recommendedBar(61)).toBe("4h");
    expect(recommendedBar(180)).toBe("4h");
    expect(recommendedBar(181)).toBe("1d");
    expect(recommendedBar(3650)).toBe("1d");
  });

  it("天数输入被收进 [1, 3650]：0、负数、NaN 都当 1 天", () => {
    expect(normaliseDays(0)).toBe(1);
    expect(normaliseDays(-5)).toBe(1);
    expect(normaliseDays(Number.NaN)).toBe(1);
    expect(normaliseDays(9999)).toBe(3650);
    expect(normaliseDays(7.9)).toBe(7);
  });
});

describe("区间换算", () => {
  it("1 天就是今天一天，含首含尾", () => {
    expect(rangeWindow(1, TODAY)).toEqual({ startDate: "2026-11-30", endDate: "2026-11-30" });
  });

  it("7 天含今天共 7 天，跨月也对", () => {
    expect(rangeWindow(7, TODAY)).toEqual({ startDate: "2026-11-24", endDate: "2026-11-30" });
    expect(rangeWindow(5, new Date("2026-12-02T00:00:00Z"))).toEqual({
      startDate: "2026-11-28",
      endDate: "2026-12-02",
    });
  });

  it("一年按 365 天算，不读时钟也不受本地时区影响", () => {
    expect(rangeWindow(365, new Date("2026-11-30T23:30:00Z"))).toEqual({
      startDate: "2025-12-01",
      endDate: "2026-11-30",
    });
  });
});

describe("回填成本文案", () => {
  it("预计秒数按每次上游往返 0.6 秒向上取整，没有请求时为 0", () => {
    expect(estimateBackfillSeconds(0)).toBe(0);
    expect(estimateBackfillSeconds(-1)).toBe(0);
    expect(estimateBackfillSeconds(1)).toBe(1);
    expect(estimateBackfillSeconds(4)).toBe(3);
    expect(estimateBackfillSeconds(100)).toBe(60);
  });

  it("成本摘要与文案同时给出根数与预计秒数", () => {
    const summary = planSummary(plan([item()]));
    expect(summary).toEqual({ bars: 245, requests: 3, seconds: 2 });
    expect(planCostText(summary)).toBe("需回填 245 根 / 预计 2 秒");
  });

  it("没有缺口时明确说不用补，不写「需回填 0 根」", () => {
    expect(planCostText(planSummary(plan([item({ bars_needed: 0 })])))).toBe(
      "数据齐全，无需回填",
    );
  });
});

describe("标的可用性标注", () => {
  it("够用时说数据齐全", () => {
    expect(availabilityNote(item({ bars_needed: 0 }))).toBe("数据齐全");
  });

  it("库里一根都没有时说无数据", () => {
    expect(
      availabilityNote(item({ cached_bars: 0, earliest_available: null, latest_available: null })),
    ).toBe("无数据");
  });

  it("缺数据时同时给出缺多少与最早可用日期", () => {
    expect(availabilityNote(item())).toBe("缺 245 根 · 最早 11-29");
  });

  it("最早可用时间只裁日期，不换时区", () => {
    expect(shortDate("2026-11-17T16:00:00Z")).toBe("11-17");
  });
});

describe("数据源归并", () => {
  it("全部同源时返回那一个来源", () => {
    expect(sharedDataSource(plan([item(), item({ inst_id: "XMSFT-USDT" })]))).toBe("okx_spot");
  });

  it("跨现货与永续时返回 null，由页面明确拒绝而不是替用户挑一个", () => {
    const mixed = plan([
      item(),
      item({ inst_id: "AAPL-USDT-SWAP", inst_type: "SWAP", data_source: "okx_swap" }),
    ]);
    expect(sharedDataSource(mixed)).toBeNull();
  });

  it("按标的取计划里的那一项；不在计划里就是 null", () => {
    const one = plan([item()]);
    expect(planItemOf(one, "XAAPL-USDT")?.bars_needed).toBe(245);
    expect(planItemOf(one, "ETH-USDT")).toBeNull();
  });
});
