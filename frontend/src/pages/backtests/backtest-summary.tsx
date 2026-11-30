import { Link } from "react-router-dom";

import { Button } from "../../components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "../../components/ui/card";
import type { BacktestDetailResponse } from "../../lib/api";
import { ratioToPercent } from "../../lib/backtest-detail";
import { instTypeLabel } from "../../lib/display";
import { formatParams } from "./format";
import { ReadingGrid, type Reading } from "./reading";

export type BacktestSummaryProps = {
  detail: BacktestDetailResponse;
};

/**
 * 组合级汇总卡片：资金与绩效一行，组合级四项（净敞口、多腿/空腿合计盈亏、资金费）一行。
 *
 * 逐腿明细在下面的表里；这张卡片只回答「整个组合怎么样」，所有数值都来自后端。
 */
export function BacktestSummary({ detail }: BacktestSummaryProps) {
  const { run, request, portfolio } = detail;
  const metrics = run.metrics;
  const annualized = metrics?.annualized_return_pct ?? null;

  const performance: Reading[] = [
    { label: "初始资金", value: metrics?.initial_capital ?? "—" },
    { label: "最终资金", value: metrics?.final_capital ?? "—" },
    {
      label: "总收益率",
      value: metrics ? `${metrics.total_return_pct}%` : "—",
      tone: true,
    },
    { label: "最大回撤", value: metrics ? `${metrics.max_drawdown_pct}%` : "—" },
    { label: "Sharpe", value: metrics?.sharpe ?? "—" },
    { label: "交易次数", value: metrics ? String(metrics.trade_count) : "—" },
    {
      label: "年化收益",
      value: annualized === null ? "—" : `${annualized}%`,
      tone: annualized !== null,
    },
    { label: "胜率", value: metrics ? ratioToPercent(metrics.win_rate) : "—" },
    { label: "盈亏比", value: metrics?.payoff_ratio ?? "—" },
  ];

  const combined: Reading[] = [
    { label: "净敞口", value: portfolio.net_exposure, tone: true },
    { label: "多腿合计盈亏", value: portfolio.long_pnl, tone: true },
    { label: "空腿合计盈亏", value: portfolio.short_pnl, tone: true },
    { label: "资金费合计", value: metrics?.funding_total ?? "—" },
  ];

  const winRates = Object.entries(portfolio.leg_win_rate);

  return (
    <Card>
      <CardHeader>
        <div className="flex flex-wrap items-baseline justify-between gap-3">
          <CardTitle>
            组合级汇总 · {run.inst_id}
            <span className="ml-2 rounded-full border px-2 py-0.5 text-xs font-normal text-muted-foreground">
              {instTypeLabel(run.inst_type)}
            </span>
          </CardTitle>
          <span className="font-mono text-xs text-muted-foreground" title={run.run_id}>
            {run.run_id}
          </span>
        </div>
        <CardDescription>
          {request.start_date} ~ {request.end_date} · {request.bar} · {request.data_source} ·
          执行模型 {request.execution_model}
        </CardDescription>
        <p className="text-xs text-muted-foreground">
          成本口径：挂单手续费 {request.costs.maker_fee_bps} bps · 吃单手续费{" "}
          {request.costs.taker_fee_bps} bps · 滑点 {request.costs.slippage_bps} bps · 价差{" "}
          {request.costs.spread_bps} bps
        </p>
        <p className="break-words font-mono text-xs text-muted-foreground">
          参数：{formatParams(run.params)}
        </p>
      </CardHeader>
      <CardContent className="space-y-4">
        <ReadingGrid readings={performance} className="sm:grid-cols-3 lg:grid-cols-5" />
        <ReadingGrid readings={combined} className="border-t pt-4 sm:grid-cols-2 lg:grid-cols-4" />
        <div className="text-xs text-muted-foreground">
          <span className="mr-2">每腿胜率</span>
          {winRates.length === 0 ? (
            <span>没有成交腿</span>
          ) : (
            winRates.map(([key, value]) => (
              <span key={key} className="mr-3 font-mono tabular-nums">
                {key}：{ratioToPercent(value)}
              </span>
            ))
          )}
        </div>
        <p className="text-xs text-muted-foreground">
          资金费覆盖率与缺口数未随本版结果落库；资金费结算接入回测主循环由后续节点承接，
          当前资金费合计恒为 0，不代表「没有资金费」。
        </p>
        <div className="flex flex-wrap items-center gap-3 border-t pt-4">
          <Button asChild variant="outline" size="sm">
            <Link to={`/backtests/replay?runs=${encodeURIComponent(run.run_id)}`}>
              打开回放
            </Link>
          </Button>
          <Button asChild variant="outline" size="sm">
            <Link to={`/journal?new=1&type=review&backtest=${encodeURIComponent(run.run_id)}`}>
              写复盘
            </Link>
          </Button>
          <span className="text-xs text-muted-foreground">
            回放页看这笔运行的逐笔成交与累计收益；复盘按钮打开记录页并预填关联本次回测的记录。
          </span>
        </div>
      </CardContent>
    </Card>
  );
}
