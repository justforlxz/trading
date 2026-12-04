import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { describe, expect, it } from "vitest";

import type { AdviceAction, AdviceEntryStatus, InstrumentAdviceResponse } from "../../lib/api";
import type { PositionCard } from "../../lib/positions";
import { AdviceCard } from "../instrument-detail/advice-card";
import { AnalysisMetricsCard, HoldingsBand } from "../instrument-detail/summary-cards";

function response(
  overrides: Partial<InstrumentAdviceResponse> & { action?: AdviceAction } = {},
): InstrumentAdviceResponse {
  const { action, ...rest } = overrides;
  return {
    inst_id: "ASTS-USDT-SWAP",
    as_of: "2026-11-30T16:00:00Z",
    advice: {
      action: action ?? "open_long",
      confidence: "0.62",
      entry_low: "29.40",
      entry_high: "30.30",
      stop_price: "27.00",
      target_price: "34.50",
      sentiment: "bullish",
      sentiment_score: "0.35",
      reasons: ["价格站上 MA20"],
      news_refs: [1],
    },
    entry_status: "below",
    risk_reward: "1.63",
    news_refs: [{ index: 1, title: "ASTS 与运营商达成新协议", url: "example.com", published: "2026-12-01" }],
    context: {
      last: "29.16",
      atr20: "2.608",
      ma20: "27.31",
      rsi14: "51.63",
      position_side: "long",
      position_qty: "0.63",
    },
    model: "group/flash",
    elapsed_ms: 8220,
    cached: false,
    generated_at: "2026-12-01T12:31:00Z",
    ...rest,
  };
}

function adviceMarkup(options: {
  state?: Parameters<typeof AdviceCard>[0]["state"];
  refreshing?: boolean;
} = {}): string {
  return renderToStaticMarkup(
    createElement(AdviceCard, {
      state: options.state ?? { kind: "ready", response: response() },
      refreshing: options.refreshing ?? false,
      positionCost: "38.06",
      onRefresh: () => {},
    }),
  );
}

const STATUS_CASES: Array<{ status: AdviceEntryStatus; text: string }> = [
  { status: "in_range", text: "在入场区间内" },
  { status: "above", text: "高于入场区间上沿 30.30" },
  { status: "below", text: "低于入场区间下沿 29.40" },
];

describe("详情页 AI 建议卡", () => {
  it.each(STATUS_CASES)("entry_status=$status 的提示文案来自服务端判定", ({ status, text }) => {
    const html = adviceMarkup({
      state: { kind: "ready", response: response({ entry_status: status }) },
    });

    expect(html).toContain(text);
  });

  it("盈亏比来自响应里的 risk_reward，不由前端算", () => {
    const html = adviceMarkup();

    expect(html).toContain("盈亏比");
    expect(html).toContain("1:1.6");
  });

  it("五种动作各渲染自己的中文徽标", () => {
    const cases: Array<[AdviceAction, string]> = [
      ["open_long", "开多"],
      ["add", "加仓"],
      ["reduce", "减仓"],
      ["close", "平仓"],
      ["hold", "观望"],
    ];
    for (const [action, label] of cases) {
      const html = adviceMarkup({
        state: { kind: "ready", response: response({ action }) },
      });
      expect(html).toContain(`>${label}<`);
    }
  });

  it("刷新中：按钮禁用、50% 透明、时间戳换成进度文案", () => {
    const html = adviceMarkup({ refreshing: true });

    expect(html).toContain("分析中… 约 8 秒");
    expect(html).toContain("disabled");
    expect(html).toContain("opacity-50");
    expect(html).not.toContain("12:31");
  });

  it("失败态只显示「分析失败，可重试」，不渲染半截数据", () => {
    const html = adviceMarkup({ state: { kind: "error", message: "HTTP 502" } });

    expect(html).toContain("分析失败，可重试");
    expect(html).not.toContain("止损");
    expect(html).not.toContain("目标");
    expect(html).not.toContain("入场");
  });
});

function card(overrides: Partial<PositionCard> = {}): PositionCard {
  return {
    pos_id: "ASTS-USDT-SWAP:long",
    inst_id: "ASTS-USDT-SWAP",
    display_symbol: "ASTS-USDT",
    name: "AST SpaceMobile",
    asset_class: "equity_perp",
    inst_type: "SWAP",
    pos_side: "long",
    size: "0.63",
    avg_px: "38.0632",
    mark_px: "29.16",
    upl: "-6.59",
    upl_ratio: "-0.2765",
    lever: "10",
    ...overrides,
  } as PositionCard;
}

describe("详情页我的持仓信息带", () => {
  it("有持仓时给出成本、浮盈亏与收益率", () => {
    const html = renderToStaticMarkup(
      createElement(HoldingsBand, { card: card(), loading: false, error: null }),
    );

    expect(html).toContain("38.0632");
    expect(html).toContain("-6.59");
    expect(html).toContain("-27.65%");
    expect(html).toContain("永续");
  });

  it("无持仓时只写事实，不填 0", () => {
    const html = renderToStaticMarkup(
      createElement(HoldingsBand, { card: null, loading: false, error: null }),
    );

    expect(html).toContain("当前无持仓");
    expect(html).not.toContain(">0<");
    expect(html).not.toContain("成本");
  });
});

describe("详情页分析指标卡", () => {
  it("两列十项，覆盖均线、RSI、ATR 与数据覆盖", () => {
    const html = renderToStaticMarkup(
      createElement(AnalysisMetricsCard, {
        indicators: {
          trend: { close: "29.16", ma20: "27.31", ma60: "38.62", slope_window: 20 },
          momentum: { rsi14: "47.99", macd: "-2.73" },
          volatility: { atr14: "2.7435" },
          volume: { current: "9308", average20: "7100", relative: "1.31" },
          relative_strength: { window: 60 },
          readings: [],
        },
        levels: { window: 20, high20: "37.12", low20: "22.35" },
        changePct: "2.45",
        benchmark: { instId: "QQQ-USDT", coefficient: "0.44" },
        barLabel: "日线",
        candleCount: 182,
      }),
    );

    for (const label of ["MA20 / MA60", "RSI14", "MACD", "ATR(14)", "20 日高 / 低", "数据覆盖"]) {
      expect(html).toContain(label);
    }
    expect(html).toContain("grid-cols-2");
    expect(html).toContain("日线 182 根");
    expect(html).toContain("对 QQQ-USDT 相关");
  });

  it("指标未生成时写「未生成」，不编造数值", () => {
    const html = renderToStaticMarkup(
      createElement(AnalysisMetricsCard, {
        indicators: null,
        levels: null,
        changePct: null,
        benchmark: null,
        barLabel: "日线",
        candleCount: 0,
      }),
    );

    expect(html).toContain("未生成");
    expect(html).toContain("尚未同步");
  });
});
