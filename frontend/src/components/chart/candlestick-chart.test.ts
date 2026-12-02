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
