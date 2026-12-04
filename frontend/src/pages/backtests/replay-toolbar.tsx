import type { ReactNode } from "react";

import type { BacktestDetailResponse } from "../../lib/api";
import { cn } from "../../lib/utils";

export type ReplayToolbarProps = {
  /** 本次批量回测按标的分成的多条运行；一个标的对应一个切换按钮。 */
  details: BacktestDetailResponse[];
  activeRunId: string | null;
  onSelectRun: (runId: string) => void;
  /** 当前运行的周期（`run.bar`），只读展示。 */
  bar: string;
  /** 右侧的回放控制（缩放、播放、回到起点），由页面传入。 */
  actions?: ReactNode;
};

/**
 * 回放图的工具条：标的切换与周期在左，回放控制在右，同一行。
 *
 * 标的选择属于「看什么」，与周期放在一起、位于图表上方；它不在页面 `<header>` 里，
 * 也不放在卡片右上角——那是页头的位置，用户会先找图表再找标的。
 */
export function ReplayToolbar({
  details,
  activeRunId,
  onSelectRun,
  bar,
  actions,
}: ReplayToolbarProps) {
  return (
    <div className="flex flex-wrap items-center justify-between gap-3 px-4 pt-3 pb-2">
      <div className="flex flex-wrap items-center gap-2">
        <span id="replay-symbol-label" className="text-[11px] text-muted-foreground">
          标的
        </span>
        <div
          role="group"
          aria-labelledby="replay-symbol-label"
          data-testid="replay-symbols"
          className="inline-flex items-center gap-1 rounded-md border p-1"
        >
          {details.map((item) => {
            const selected = item.run.run_id === activeRunId;
            return (
              <button
                key={item.run.run_id}
                type="button"
                aria-pressed={selected}
                onClick={() => onSelectRun(item.run.run_id)}
                className={cn(
                  "rounded-sm px-2.5 py-1 text-xs transition-colors",
                  selected
                    ? "bg-secondary font-medium text-secondary-foreground"
                    : "text-muted-foreground hover:bg-accent hover:text-accent-foreground",
                )}
              >
                {item.run.inst_id}
              </button>
            );
          })}
        </div>
        <span id="replay-period-label" className="text-[11px] text-muted-foreground">
          周期
        </span>
        <span
          role="group"
          aria-labelledby="replay-period-label"
          data-testid="replay-period"
          className="rounded-md border px-2 py-1 font-mono text-xs tabular-nums"
        >
          {bar}
        </span>
      </div>
      {actions ? <div className="flex flex-wrap items-center gap-2">{actions}</div> : null}
    </div>
  );
}
