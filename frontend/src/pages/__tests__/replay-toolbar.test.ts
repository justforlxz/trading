import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { describe, expect, it } from "vitest";

import type { BacktestDetailResponse } from "../../lib/api";
import detailFixture from "../../mocks/fixtures/backtest/get-backtests-run_id.json";
import { ReplayToolbar } from "../backtests/replay-toolbar";

const DETAIL = detailFixture as unknown as BacktestDetailResponse;

const BTC: BacktestDetailResponse = {
  ...DETAIL,
  run: { ...DETAIL.run, run_id: "bt_btc", inst_id: "BTC-USDT", bar: "1d" },
};

const ETH: BacktestDetailResponse = {
  ...DETAIL,
  run: { ...DETAIL.run, run_id: "bt_eth", inst_id: "ETH-USDT", bar: "4h" },
};

function render(
  details: BacktestDetailResponse[] = [BTC, ETH],
  activeRunId: string | null = "bt_eth",
  bar = "4h",
  actions?: string,
): string {
  return renderToStaticMarkup(
    createElement(ReplayToolbar, {
      details,
      activeRunId,
      onSelectRun: () => undefined,
      bar,
      actions,
    }),
  );
}

describe("回放工具条", () => {
  it("一个标的对应一个切换按钮，当前标的按下", () => {
    const html = render();

    expect([...html.matchAll(/aria-pressed="(true|false)"/g)].map((match) => match[1])).toEqual([
      "false",
      "true",
    ]);
    expect(html).toContain("BTC-USDT");
    expect(html).toContain("ETH-USDT");
  });

  it("标的选择是一个可命名的按钮组，周期只读展示当前运行的 bar", () => {
    const html = render();

    expect(html).toContain('role="group"');
    expect(html).toContain('aria-labelledby="replay-symbol-label"');
    expect(html).toContain('data-testid="replay-period"');
    expect(html).toContain('aria-labelledby="replay-period-label"');
    expect(html).toMatch(/data-testid="replay-period"[^>]*>4h</);
  });

  it("标的与周期是同一行里的两个具名分组，都不在页头里", () => {
    const html = render();

    // 页面里没有 header 元素；两个分组各带自己的可见标签，读屏读得到「标的」「周期」。
    expect(html).not.toContain("<header");
    expect([...html.matchAll(/role="group"/g)]).toHaveLength(2);
    expect(html).toContain('aria-labelledby="replay-symbol-label"');
    expect(html).toContain('aria-labelledby="replay-period-label"');
    // 同一行内先标的、后周期。
    expect(html.indexOf('data-testid="replay-symbols"')).toBeLessThan(
      html.indexOf('data-testid="replay-period"'),
    );
  });

  it("右侧回放控制由页面传入，与标的同一行", () => {
    const html = render([BTC, ETH], "bt_eth", "4h", '<button type="button">播放</button>');

    expect(html).toContain("播放");
    expect(html.indexOf('data-testid="replay-period"')).toBeLessThan(html.indexOf("播放"));
  });
});
