import { createElement, type ReactElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter } from "react-router-dom";

import { describe, expect, it } from "vitest";

import type {
  BacktestRankingResponse,
  BacktestRunSummary,
  StrategyVersionDetail,
} from "../../lib/api";
import BacktestsPage from "../backtests";
import { BacktestHistoryPanel } from "../backtests/backtest-history";
import { BacktestLaunchDialog } from "../backtests/backtest-launch-dialog";
import { BacktestRankingPanel } from "../backtests/backtest-ranking";

const VERSION: StrategyVersionDetail = {
  version_id: "sv_0001",
  strategy_id: "st_0001",
  version: 1,
  timeframe: "1h",
  direction: "long_only",
  rule_json: {},
  parameters: { fast: 20, slow: 60 },
  instrument_ids: ["XAAPL-USDT", "AAPL-USDT-SWAP"],
  created_at: "2026-11-08T02:15:00Z",
  change_note: "初始版本",
  cost_model: null,
  position_sizing: { max_positions: 3, type: "equal_weight", weight: 0.3333 },
};

/** 改前页面上的发起表单字段，逐项列在这里：收进弹窗后少一项就算回归。 */
const LAUNCH_FIELD_LABELS = [
  "策略版本（周期 1h）",
  "数据源（筛选历史记录；发起时按标的类别解析）",
  "时间范围",
  "自定义天数",
  "周期",
  "回测标的",
  "XAAPL-USDT",
  "AAPL-USDT-SWAP",
  "初始资金",
  "单标的投入上限（计价货币）",
  "单标的仓位上限（0 到 1 的比例）",
  "挂单手续费（bps）",
  "吃单手续费（bps）",
  "滑点（bps）",
  "买卖价差（bps）",
  "计价货币",
  "执行模型",
  "永续计入资金费",
];

function render(element: ReactElement): string {
  return renderToStaticMarkup(createElement(MemoryRouter, null, element));
}

function countOf(html: string, needle: string): number {
  return html.split(needle).length - 1;
}

describe("回测页：发起入口收进弹窗", () => {
  it("默认进入页面时不渲染发起表单", () => {
    const html = render(createElement(BacktestsPage));

    expect(countOf(html, "<form")).toBe(0);
    expect(countOf(html, 'role="dialog"')).toBe(0);
    expect(html).toContain("新建回测");
  });

  it("弹窗关闭时不渲染任何 DOM", () => {
    const html = render(
      createElement(BacktestLaunchDialog, {
        open: false,
        versions: [VERSION],
        versionsError: null,
        runSource: "okx_spot",
        onRunSourceChange: () => undefined,
        onLaunched: () => undefined,
        onClose: () => undefined,
      }),
    );

    expect(html).toBe("");
  });

  it("弹窗满足无障碍契约：role / aria-modal / aria-labelledby 指向标题", () => {
    const html = render(
      createElement(BacktestLaunchDialog, {
        open: true,
        versions: [VERSION],
        versionsError: null,
        runSource: "okx_spot",
        onRunSourceChange: () => undefined,
        onLaunched: () => undefined,
        onClose: () => undefined,
      }),
    );

    expect(html).toContain('role="dialog"');
    expect(html).toContain('aria-modal="true"');
    const labelledBy = /aria-labelledby="([^"]+)"/.exec(html)?.[1] ?? "";
    expect(labelledBy).not.toBe("");
    expect(html).toContain(`id="${labelledBy}"`);
    expect(html).toContain("发起回测");
  });

  it("弹窗内的入参与改前页面表单逐项一致", () => {
    const html = render(
      createElement(BacktestLaunchDialog, {
        open: true,
        versions: [VERSION],
        versionsError: null,
        runSource: "okx_spot",
        onRunSourceChange: () => undefined,
        onLaunched: () => undefined,
        onClose: () => undefined,
      }),
    );

    for (const label of LAUNCH_FIELD_LABELS) {
      expect(html, `缺少字段：${label}`).toContain(label);
    }
    // 提交按钮仍在表单里：提交后关闭弹窗、发起回测、跳回放页的行为由它触发。
    expect(html).toContain('type="submit"');
  });

  it("没有策略版本时弹窗给出与改前一致的提示", () => {
    const html = render(
      createElement(BacktestLaunchDialog, {
        open: true,
        versions: [],
        versionsError: null,
        runSource: "okx_spot",
        onRunSourceChange: () => undefined,
        onLaunched: () => undefined,
        onClose: () => undefined,
      }),
    );

    expect(html).toContain("还没有可发起回测的策略版本");
    expect(countOf(html, "<form")).toBe(0);
  });
});

describe("回测页：排名与历史结果是两块独立区块", () => {
  const RANKING: BacktestRankingResponse = {
    data_source: "okx",
    metric: "total_return_pct",
    items: [
      {
        run_id: "bt_0001",
        inst_id: "XAAPL-USDT",
        inst_type: "SPOT",
        params: { pair_count: 1 },
        total_return_pct: "12.4055",
        max_drawdown_pct: "-6.12",
        sharpe: "1.31",
        profit_factor: "1.95",
        trade_count: 37,
      },
    ],
  };

  const RUN: BacktestRunSummary = {
    run_id: "bt_0001",
    status: "succeeded",
    strategy_version_id: "sv_0001",
    params: { pair_count: 1 },
    data_source: "okx",
    inst_id: "XAAPL-USDT",
    inst_type: "SPOT",
    bar: "1h",
    start_date: "2026-08-01",
    end_date: "2026-11-01",
    symbol_count: 1,
    created_at: "2026-11-10T01:20:00Z",
    finished_at: null,
    error_message: null,
    metrics: null,
  };

  function panels(withData: boolean): string {
    return renderToStaticMarkup(
      createElement(
        "div",
        null,
        createElement(BacktestRankingPanel, {
          ranking: withData ? RANKING : null,
          metric: "total_return_pct" as const,
          selectedRunId: null,
          onMetricChange: () => undefined,
        }),
        createElement(BacktestHistoryPanel, {
          runs: withData ? [RUN] : [],
          total: withData ? 1 : 0,
          selectedRunId: null,
          onSelect: () => undefined,
          onDelete: () => undefined,
        }),
      ),
    );
  }

  it("两块的标题都是 h2", () => {
    const html = panels(true);

    expect(countOf(html, "<h2")).toBe(2);
    expect(html).toContain(">排名</h2>");
    expect(html).toContain(">历史结果</h2>");
  });

  it("两块各自有滚动容器，不共用一个", () => {
    const html = panels(true);

    expect(countOf(html, "overflow-y:auto")).toBe(2);
  });

  it("两块各自有数据与空态，互不影响", () => {
    const html = panels(false);

    expect(html).toContain("该数据源还没有回测结果。");
    expect(html).toContain("还没有回测记录。");
  });
});
