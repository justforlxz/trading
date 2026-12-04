import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { describe, expect, it } from "vitest";

import type { FillRow } from "../../lib/backtest-replay";
import { ReplayTradesTable } from "../backtests/replay-trades";

const BUY: FillRow = {
  key: "tr-1-entry",
  index: 3,
  time: "2026-11-05 08:00",
  side: "buy",
  sideLabel: "买入",
  price: "101",
  qty: "8.63",
  amount: "871.63",
  pnl: null,
  fee: null,
  future: false,
};

const SELL: FillRow = {
  key: "tr-1-exit",
  index: 9,
  time: "2026-11-09 16:00",
  side: "sell",
  sideLabel: "卖出",
  price: "103",
  qty: "8.63",
  amount: "888.89",
  pnl: "17.26",
  fee: "0.87",
  future: true,
};

/** 一页 20 行：行数由后端分页决定，这里只是把后端给的那一页铺出来。 */
function pageOf(count: number): FillRow[] {
  return Array.from({ length: count }, (_unused, position) => ({
    ...BUY,
    key: `tr-${position}-entry`,
    index: position,
  }));
}

type RenderOptions = {
  selectedKey?: string | null;
  rows?: FillRow[];
  total?: number;
  offset?: number;
  error?: string | null;
};

function render(options: RenderOptions = {}): string {
  return renderToStaticMarkup(
    createElement(ReplayTradesTable, {
      rows: options.rows ?? [BUY, SELL],
      instId: "XAAPL-USDT",
      selectedKey: options.selectedKey ?? null,
      onSelect: () => undefined,
      total: options.total ?? 2,
      limit: 20,
      offset: options.offset ?? 0,
      onPageChange: () => undefined,
      error: options.error ?? null,
    }),
  );
}

describe("买卖表", () => {
  it("列齐全且按契约顺序排列", () => {
    const html = render();
    const headers = [...html.matchAll(/<th[^>]*>([^<]+)<\/th>/g)].map((match) => match[1]);

    expect(headers).toEqual([
      "时间",
      "标的",
      "方向",
      "价格",
      "数量",
      "金额",
      "盈亏",
      "手续费",
    ]);
  });

  it("行可以用键盘触发：tabindex、role=button、焦点环与全局序号的说明", () => {
    const html = render({ rows: pageOf(3), total: 190, offset: 20 });

    expect(html.match(/tabindex="0"/g) ?? []).toHaveLength(3);
    expect(html.match(/role="button"/g) ?? []).toHaveLength(3);
    expect(html).toContain("focus-visible:ring-2");
    expect(html).toContain("focus-visible:outline-none");
    // 第 2 页第 1 行的全局序号是第 21 笔，不是第 1 笔。
    expect(html).toContain("第 21 笔");
    expect(html).toContain("第 23 笔");
  });

  it("只有定位中的那一行高亮，换一行不会累积", () => {
    const rows = pageOf(3);
    const first = render({ rows, selectedKey: rows[0]?.key ?? null });
    const second = render({ rows, selectedKey: rows[1]?.key ?? null });

    expect(first.match(/bg-accent\/40/g) ?? []).toHaveLength(1);
    expect(second.match(/bg-accent\/40/g) ?? []).toHaveLength(1);
    expect(first).toMatch(/data-index="0"[^>]*aria-selected="true"/);
    expect(second).toMatch(/data-index="1"[^>]*aria-selected="true"/);
    // 换一行时上一行必须退回未选中，高亮不累积。
    expect(second).toMatch(/data-index="0"[^>]*aria-selected="false"/);
  });

  it("行高 41px、单元格内边距 10px 12px、垂直居中、数字不换行", () => {
    const html = render();

    expect(html).toContain('style="height:41px;cursor:pointer"');
    expect(html).toContain("padding:10px 12px");
    expect(html).toContain("vertical-align:middle");
    expect(html).toContain("white-space:nowrap");
    // 数据行数 = 表头之外的两个 tr。
    expect(html.match(/style="height:41px/g) ?? []).toHaveLength(2);
  });

  it("未发生的成交整行暗色，并带上跳转用的下标", () => {
    const html = render();

    expect(html).toContain('data-future="0"');
    expect(html).toContain('data-future="1"');
    expect(html).toContain('data-index="3"');
    expect(html).toContain('data-index="9"');
    expect(html).toContain("opacity-50");
    expect(html).toContain("定位到第 10 根");
  });

  it("盈亏与手续费只在平仓行显示，开仓行写破折号", () => {
    const html = render();

    expect(html).toContain("871.63");
    expect(html).toContain("17.26");
    expect(html).toContain("0.87");
    // 开仓行的两列都是破折号。
    expect(html.match(/—/g) ?? []).toHaveLength(2);
  });

  it("一页只铺后端给的那 20 行，并报出总条数与当前页", () => {
    const html = render({ rows: pageOf(20), total: 190, offset: 0 });

    expect(html.match(/style="height:41px/g) ?? []).toHaveLength(20);
    expect(html).toContain("XAAPL-USDT · 共 190 条");
    expect(html).toContain("第 1 / 10 页");
  });

  it("最后一页只有 10 行，页码跟着偏移走", () => {
    const html = render({ rows: pageOf(10), total: 190, offset: 180 });

    expect(html.match(/style="height:41px/g) ?? []).toHaveLength(10);
    expect(html).toContain("第 10 / 10 页");
  });

  it("表体固定 380px 高并自己滚动，不把整页撑长", () => {
    const html = render({ rows: pageOf(20), total: 190 });

    expect(html).toContain("max-h-[380px]");
    expect(html).toContain("overflow-auto");
  });

  it("没有成交时给出明确的空行，而不是空白表格", () => {
    const html = render({ rows: [], total: 0 });

    expect(html).toContain("本页没有成交。");
    // React 的 SSR 输出保留 `colSpan` 的驼峰写法，所以按不区分大小写匹配。
    expect(html).toMatch(/colspan="8"/i);
  });

  it("读取失败只显示原因，不铺上一页的旧行", () => {
    const html = render({ rows: [BUY], total: 2, error: "买卖记录加载失败" });

    expect(html).toContain("买卖记录加载失败");
    expect(html).not.toContain('data-testid="replay-trades"');
  });
});
