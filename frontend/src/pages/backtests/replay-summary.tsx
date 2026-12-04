import type { BacktestDetailResponse } from "../../lib/api";
import { ratioToPercent } from "../../lib/backtest-detail";
import { cn } from "../../lib/utils";

type SummaryTone = "up" | "down";

function SummaryCard({
  name,
  label,
  value,
  note,
  tone,
}: {
  /** 稳定的取值锚点：测试按它读卡片的三个字段，不靠类名。 */
  name: string;
  label: string;
  value: string;
  note: string;
  tone?: SummaryTone;
}) {
  return (
    <div className="rounded-lg border bg-card p-4 shadow-sm" data-testid={`replay-summary-${name}`}>
      <p className="text-xs text-muted-foreground">{label}</p>
      <p
        className={cn(
          "mt-1 font-mono text-lg font-normal tabular-nums",
          tone === "up" ? "text-emerald-600 dark:text-emerald-400" : null,
          tone === "down" ? "text-rose-600 dark:text-rose-400" : null,
        )}
      >
        {value}
      </p>
      <p className="text-[11px] text-muted-foreground">{note}</p>
    </div>
  );
}

export type ReplaySummaryProps = {
  detail: BacktestDetailResponse;
  /** 回放序列的根数，只用于「数据源」卡的副行。 */
  barCount: number;
};

/**
 * 回放页顶部的四个数字：总收益 / 交易笔数 / 最大回撤 / 数据源。
 *
 * 四个值全部直接取自 `GET /api/backtests/{run_id}` 的 `run.metrics` 与 `run`，
 * 这里只做「数值 + 单位」的拼接，不重算收益、回撤或胜率。
 */
export function ReplaySummary({ detail, barCount }: ReplaySummaryProps) {
  const metrics = detail.run.metrics ?? null;
  const totalReturn = metrics === null ? "—" : `${metrics.total_return_pct}%`;

  return (
    <section
      className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4"
      aria-label="回测摘要"
      data-testid="replay-summary"
    >
      <SummaryCard
        name="total-return"
        label="总收益"
        value={totalReturn}
        note={metrics === null ? "接口未返回指标" : `最终资金 ${metrics.final_capital}`}
        tone={metrics === null ? undefined : metrics.total_return_pct.startsWith("-") ? "down" : "up"}
      />
      <SummaryCard
        name="trade-count"
        label="交易笔数"
        value={metrics === null ? "—" : String(metrics.trade_count)}
        note={metrics === null ? "接口未返回指标" : `胜率 ${ratioToPercent(metrics.win_rate)}`}
      />
      <SummaryCard
        name="max-drawdown"
        label="最大回撤"
        value={metrics === null ? "—" : `${metrics.max_drawdown_pct}%`}
        note={metrics === null ? "接口未返回指标" : `夏普 ${metrics.sharpe}`}
        tone="down"
      />
      <SummaryCard
        name="data-source"
        label="数据源"
        value={detail.run.data_source}
        note={`${detail.run.bar} · ${barCount} 根`}
      />
    </section>
  );
}
