import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { describe, expect, it } from "vitest";

import type { BacktestDetailResponse } from "../../lib/api";
import detailFixture from "../../mocks/fixtures/backtest/get-backtests-run_id.json";
import { ReplaySummary } from "../backtests/replay-summary";

/** 契约示例就是接口形状：顶部四个数字必须与它逐项一致。 */
const DETAIL = detailFixture as unknown as BacktestDetailResponse;

/** 契约示例必须带指标；缺了就是夹具坏了，测试直接失败而不是跳过断言。 */
function metricsOf(detail: BacktestDetailResponse): NonNullable<BacktestDetailResponse["run"]["metrics"]> {
  const metrics = detail.run.metrics;
  if (metrics === undefined || metrics === null) throw new Error("契约示例缺少 run.metrics");
  return metrics;
}

const METRICS = metricsOf(DETAIL);

type Card = { label: string; value: string; note: string };

function render(detail: BacktestDetailResponse = DETAIL, barCount = 371): string {
  return renderToStaticMarkup(createElement(ReplaySummary, { detail, barCount }));
}

/** 按卡片的 `data-testid` 取它内部三段文字：标签 / 数值 / 副行。样式改动不影响断言。 */
function cards(html: string): Record<string, Card> {
  const found: Record<string, Card> = {};
  for (const card of html.matchAll(
    /<div[^>]*data-testid="replay-summary-([a-z-]+)"[^>]*>(.*?)<\/div>/g,
  )) {
    const fields = [...card[2].matchAll(/<p[^>]*>(.*?)<\/p>/g)].map((field) => field[1]);
    found[card[1]] = { label: fields[0], value: fields[1], note: fields[2] };
  }
  return found;
}

describe("回放页顶部摘要", () => {
  it("四个数字按契约顺序排列", () => {
    expect(Object.keys(cards(render()))).toEqual([
      "total-return",
      "trade-count",
      "max-drawdown",
      "data-source",
    ]);
    expect(Object.values(cards(render())).map((card) => card.label)).toEqual([
      "总收益",
      "交易笔数",
      "最大回撤",
      "数据源",
    ]);
  });

  it("数值逐项取自 /api/backtests/{run_id} 的 run 与 run.metrics", () => {
    expect(cards(render())).toEqual({
      "total-return": {
        label: "总收益",
        value: `${METRICS.total_return_pct}%`,
        note: `最终资金 ${METRICS.final_capital}`,
      },
      "trade-count": {
        label: "交易笔数",
        value: String(METRICS.trade_count),
        note: `胜率 ${(Number(METRICS.win_rate) * 100).toFixed(2)}%`,
      },
      "max-drawdown": {
        label: "最大回撤",
        value: `${METRICS.max_drawdown_pct}%`,
        note: `夏普 ${METRICS.sharpe}`,
      },
      "data-source": {
        label: "数据源",
        value: DETAIL.run.data_source,
        note: `${DETAIL.run.bar} · 371 根`,
      },
    });
  });

  it("换一份接口数值，界面跟着换：不重算收益、回撤或胜率", () => {
    const changed: BacktestDetailResponse = {
      ...DETAIL,
      run: {
        ...DETAIL.run,
        data_source: "okx_swap",
        metrics: {
          ...METRICS,
          total_return_pct: "-3.5",
          trade_count: 7,
          max_drawdown_pct: "-12.25",
          win_rate: "0.125",
        },
      },
    };

    const rendered = cards(render(changed, 42));

    expect(rendered["total-return"].value).toBe("-3.5%");
    expect(rendered["trade-count"].value).toBe("7");
    expect(rendered["trade-count"].note).toBe("胜率 12.50%");
    expect(rendered["max-drawdown"].value).toBe("-12.25%");
    expect(rendered["data-source"].value).toBe("okx_swap");
    expect(rendered["data-source"].note).toBe("1h · 42 根");
  });

  it("接口没有指标时写破折号，不编造数值", () => {
    const rendered = cards(render({ ...DETAIL, run: { ...DETAIL.run, metrics: null } }));

    expect(rendered["total-return"].value).toBe("—");
    expect(rendered["trade-count"].value).toBe("—");
    expect(rendered["max-drawdown"].value).toBe("—");
    expect(rendered["total-return"].note).toBe("接口未返回指标");
    expect(rendered["data-source"].value).toBe(DETAIL.run.data_source);
  });
});
