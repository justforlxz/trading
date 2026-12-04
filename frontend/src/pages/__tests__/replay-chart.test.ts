import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { describe, expect, it } from "vitest";

import type { BacktestChartCandle } from "../../lib/api";
import type { ReplayBar } from "../../lib/backtest-replay";
import { ReplayChart } from "../../components/chart/replay-chart";

function bars(count: number): ReplayBar[] {
  return Array.from({ length: count }, (_unused, index) => {
    const price = 100 + index * 0.5;
    const candle: BacktestChartCandle = {
      time: `2026-01-01T${String(index % 24).padStart(2, "0")}:00:00Z`,
      open: price.toFixed(1),
      high: (price + 1).toFixed(1),
      low: (price - 1).toFixed(1),
      close: price.toFixed(1),
      volume: "10",
      is_complete: true,
      source: "okx_spot",
    };
    return { index, time: candle.time, pnl: index.toFixed(2), candle };
  });
}

function render(
  count: number,
  cursor: number,
  zoom = 1,
  focus: { index: number; label: string } | null = null,
): string {
  return renderToStaticMarkup(
    createElement(ReplayChart, {
      bars: bars(count),
      trades: [
        { index: 2, side: "buy" as const },
        { index: 5, side: "sell" as const },
      ],
      cursor,
      zoom,
      focus,
      onZoomChange: () => undefined,
      instId: "XAAPL-USDT",
    }),
  );
}

function count(html: string, pattern: RegExp): number {
  return (html.match(pattern) ?? []).length;
}

/** 第一条折线（K 线已发生段）上有几个点：窗口里放了几根就画几个点。 */
function firstPolylinePoints(html: string): number {
  const match = html.match(/<polyline[^>]*points="([^"]*)"/);
  return match === null ? 0 : match[1].split(" ").length;
}

describe("回放图 DOM", () => {
  it("365 根时自动折线：没有蜡烛体，只有折线", () => {
    const html = render(365, 364);

    expect(html).toContain('data-mode="折线"');
    expect(html).toContain('data-visible="365"');
    expect(count(html, /<rect/g)).toBe(0);
    expect(count(html, /<polyline/g)).toBeGreaterThanOrEqual(1);
  });

  it("60 根时是蜡烛：一根一个蜡烛体，没有折线", () => {
    const html = render(60, 59);

    expect(html).toContain('data-mode="蜡烛"');
    expect(html).toContain('data-visible="60"');
    expect(count(html, /<rect/g)).toBe(60);
    // 只有累计收益区那一条已发生折线（未来段为空）。
    expect(count(html, /<polyline/g)).toBe(1);
  });

  it("放大后窗口变窄、蜡烛数变少", () => {
    const before = render(365, 364, 1);
    const after = render(365, 364, 1.6);

    expect(before).toContain('data-visible="365"');
    expect(after).toContain('data-visible="228"');
    expect(firstPolylinePoints(before)).toBe(365);
    expect(firstPolylinePoints(after)).toBe(228);
  });

  it("光标之后的 K 线与成交是暗色：带 data-future 且不透明度 0.2", () => {
    const html = render(60, 30);

    expect(count(html, /data-future="1"/g)).toBe(30);
    expect(html).toContain('opacity="0.2"');
    // 已发生的部分保持不透明。
    expect(html).toContain('opacity="1"');
  });

  it("买卖标记只画已发生的，并带方向", () => {
    const early = render(60, 2);

    expect(count(early, /data-marker="buy"/g)).toBe(1);
    expect(count(early, /data-marker="sell"/g)).toBe(0);

    const later = render(60, 5);
    expect(count(later, /data-marker="buy"/g)).toBe(1);
    expect(count(later, /data-marker="sell"/g)).toBe(1);
  });

  it("定位到某一笔：窗口变成 ±60 根，常驻标记一个不少，另加一个带 #N 的琥珀圆点", () => {
    const overview = render(370, 369);
    const focused = render(370, 369, 1, { index: 200, label: "#3" });

    expect(overview).toContain('data-visible="370"');
    expect(focused).toContain('data-visible="121"');
    expect(overview).toContain('data-markers="2"');
    expect(focused).toContain('data-markers="3"');
    // 常驻的两个买卖点仍在，没有被定位标记替换。
    expect(count(focused, /data-marker="buy"/g)).toBe(1);
    expect(count(focused, /data-marker="sell"/g)).toBe(1);
    expect(count(focused, /data-marker="focus"/g)).toBe(1);
    expect(focused).toContain('data-focus-index="200"');
    expect(focused).toContain("#3");
    expect(focused).toContain("fill-amber-500");
  });

  it("回到全览：窗口还原、标记数回到常驻数量，圆点消失", () => {
    const focused = render(370, 369, 1, { index: 200, label: "#3" });
    const reset = render(370, 369);

    expect(focused).toContain('data-markers="3"');
    expect(reset).toContain('data-markers="2"');
    expect(reset).toContain('data-visible="370"');
    expect(count(reset, /data-marker="focus"/g)).toBe(0);
  });

  it("边界处不越界：第一根与最后一根各只有一侧的上下文", () => {
    expect(render(370, 369, 1, { index: 0, label: "#1" })).toContain('data-visible="61"');
    expect(render(370, 369, 1, { index: 369, label: "#9" })).toContain('data-visible="61"');
  });
});
