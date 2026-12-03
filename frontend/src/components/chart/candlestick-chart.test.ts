import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { describe, expect, it, vi } from "vitest";

import { CandlestickChart } from "./candlestick-chart";

/** 组件通过 `useTheme` 取图表配色；静态渲染只关心结构，给一个固定值即可。 */
vi.mock("../../lib/theme", () => ({
  useTheme: () => ({ mode: "system", resolved: "light", setMode: () => {} }),
}));

/** 打开一个尚未同步的标的，或切到尚未同步的周期时，页面传进来的就是这一份。 */
const EMPTY_INPUT = { candles: [], overlays: [], gaps: [], markers: [] };

/** 一根已收盘的日线：副图开关只在有 K 线时才渲染。 */
const ONE_CANDLE = {
  candles: [
    {
      open_time: "2026-11-12T16:00:00Z",
      open: "229.80",
      high: "232.10",
      low: "229.44",
      close: "231.42",
      volume: "1520.335",
      is_closed: true,
      data_source: "okx_spot" as const,
    },
  ],
  overlays: [],
  gaps: [],
  markers: [],
};

const PERIODS = createElement(
  "div",
  { role: "group", "aria-label": "周期" },
  createElement("button", { type: "button" }, "1D"),
  createElement("button", { type: "button" }, "4H"),
  createElement("button", { type: "button" }, "1H"),
);

describe("CandlestickChart 空数据状态", () => {
  it("没有 K 线时周期开关仍然在，用户切得回有数据的周期", () => {
    const html = renderToStaticMarkup(
      createElement(CandlestickChart, { data: EMPTY_INPUT, periods: PERIODS }),
    );

    expect(html).toContain("尚未同步");
    expect(html).toContain("1D");
    expect(html).toContain("4H");
    expect(html).toContain("1H");
  });

  it("没有 K 线时范围开关与数据范围说明仍然在", () => {
    const html = renderToStaticMarkup(
      createElement(CandlestickChart, {
        data: EMPTY_INPUT,
        summary: createElement("span", null, "无缺口标记"),
      }),
    );

    expect(html).toContain('aria-label="视窗范围"');
    expect(html).toContain("全部");
    expect(html).toContain("无缺口标记");
  });

  it("页面不传周期开关时不留下孤立的分隔线", () => {
    const html = renderToStaticMarkup(
      createElement(CandlestickChart, { data: EMPTY_INPUT, periods: null }),
    );

    expect(html).toContain("尚未同步");
    expect(html).not.toContain("│");
  });
});

describe("CandlestickChart 副图开关", () => {
  it("不传指标数据时不出现副图，也不出现副图开关", () => {
    // 回测页只画 K 线：多出两块空副图还会把主图的时间轴挪下去。
    const html = renderToStaticMarkup(createElement(CandlestickChart, { data: ONE_CANDLE }));

    expect(html).not.toContain("indicator-pane-");
    expect(html).not.toContain('aria-label="副图"');
    expect(html).toContain("height:380px");
    expect(html).not.toContain("height:608px");
  });

  it("传了指标数据时副图与折叠开关都在，整块高度为副图留出位置", () => {
    const html = renderToStaticMarkup(
      createElement(CandlestickChart, {
        data: ONE_CANDLE,
        indicators: { series: [], titles: {} },
      }),
    );

    expect(html).toContain("indicator-pane-macd");
    expect(html).toContain("indicator-pane-rsi");
    expect(html).toContain('aria-label="副图"');
    expect(html).toContain("height:608px");
  });
});
