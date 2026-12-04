import { describe, expect, it } from "vitest";

import type { AdviceContext } from "./api";
import {
  adviceActionLabel,
  adviceEntryHint,
  advicePositionText,
  adviceStampText,
  confidenceText,
  entryRangeText,
  riskRewardText,
} from "./advice";

function context(overrides: Partial<AdviceContext> = {}): AdviceContext {
  return {
    last: "29.16",
    atr20: "2.608",
    ma20: "27.31",
    rsi14: "51.63",
    position_side: "flat",
    position_qty: "--",
    ...overrides,
  };
}

describe("AI 建议的展示口径", () => {
  it("六个动作各有一个中文词", () => {
    expect(adviceActionLabel("open_long")).toBe("开多");
    expect(adviceActionLabel("open_short")).toBe("开空");
    expect(adviceActionLabel("add")).toBe("加仓");
    expect(adviceActionLabel("reduce")).toBe("减仓");
    expect(adviceActionLabel("close")).toBe("平仓");
    expect(adviceActionLabel("hold")).toBe("观望");
  });

  it("入场区间判定按 entry_status 给文案，不由前端比价格", () => {
    const current = context();
    expect(adviceEntryHint("in_range", current, "29.40", "30.30")).toContain("在入场区间内");
    expect(adviceEntryHint("above", current, "29.40", "30.30")).toContain("追高有风险");
    expect(adviceEntryHint("above", current, "29.40", "30.30")).toContain("30.30");
    expect(adviceEntryHint("below", current, "29.40", "30.30")).toContain("等回落到区间内");
    expect(adviceEntryHint("below", current, "29.40", "30.30")).toContain("29.40");
    expect(adviceEntryHint("unknown", current, null, null)).toContain("没有给出入场区间");
  });

  it("入场区间只有一端时写单个价位，两端都没有写「未给区间」", () => {
    expect(entryRangeText("29.40", "30.30")).toBe("29.40–30.30");
    expect(entryRangeText("29.40", null)).toBe("29.40");
    expect(entryRangeText(null, "30.30")).toBe("30.30");
    expect(entryRangeText(null, null)).toBe("未给区间");
  });

  it("盈亏比只把后端算好的比值显示成 1:N", () => {
    expect(riskRewardText("1.63")).toBe("1:1.6");
    expect(riskRewardText("1.857")).toBe("1:1.9");
    expect(riskRewardText("2")).toBe("1:2.0");
    expect(riskRewardText(null)).toBe("—");
    expect(riskRewardText("")).toBe("—");
  });

  it("置信度是 0~1 的比率，显示成整数百分比", () => {
    expect(confidenceText("0.62")).toBe("62%");
    expect(confidenceText("1")).toBe("100%");
    expect(confidenceText(null)).toBeNull();
    expect(confidenceText("--")).toBeNull();
  });

  it("时间戳按 UTC 显示，刷新中换成进度文案", () => {
    expect(adviceStampText(false, "2026-12-01T12:31:00Z", 8220)).toBe("12:31 · 8.2s");
    expect(adviceStampText(false, "2026-12-01T12:31:00Z", null)).toBe("12:31");
    expect(adviceStampText(true, "2026-12-01T12:31:00Z", 8220)).toBe("分析中… 约 8 秒");
    expect(adviceStampText(false, null, null)).toBe("—");
  });

  it("已持数量来自 context，成本有就带上、没有就只写数量", () => {
    const long = context({ position_side: "long", position_qty: "0.63" });
    expect(advicePositionText(long, "38.06")).toBe("已持 0.63 · 成本 38.06");
    expect(advicePositionText(long, null)).toBe("已持 0.63");
    expect(advicePositionText(context(), null)).toBeNull();
    expect(advicePositionText(long, null)).not.toBeNull();
  });
});
