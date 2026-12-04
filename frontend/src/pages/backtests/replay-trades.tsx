import type { FillRow } from "../../lib/backtest-replay";
import { cn } from "../../lib/utils";

/** 表头列；顺序即契约里的列顺序：时间 / 标的 / 方向 / 价格 / 数量 / 金额 / 盈亏 / 手续费。 */
const COLUMNS = ["时间", "标的", "方向", "价格", "数量", "金额", "盈亏", "手续费"] as const;

/** 数据行高 41px、单元格内边距 10px 12px：两处都是实测值，用内联样式写死，不靠类名堆出来。 */
const ROW_HEIGHT = 41;
const CELL_PADDING = "10px 12px";

const CELL_STYLE = {
  padding: CELL_PADDING,
  verticalAlign: "middle" as const,
  whiteSpace: "nowrap" as const,
};

export type ReplayTradesTableProps = {
  rows: FillRow[];
  instId: string;
  /** 当前回放光标所在的那一根；用来标记选中的行。 */
  cursor: number;
  onSelect: (index: number) => void;
};

/**
 * 买卖表：一笔成交一行，时间轴顺序。
 *
 * 光标之后的成交整行暗色（`data-future="1"` + `opacity-50`）；点任意一行把回放跳到那一刻。
 * 盈亏与手续费在库里按「一笔完整交易」记，因此只出现在平仓行，开仓行写「—」，表脚注明口径。
 */
export function ReplayTradesTable({ rows, instId, cursor, onSelect }: ReplayTradesTableProps) {
  const occurred = rows.filter((row) => !row.future).length;

  return (
    <div>
      <div className="flex flex-wrap items-baseline justify-between gap-2 border-b px-4 py-3">
        <h3 className="text-base font-semibold tracking-tight">买卖记录</h3>
        <span className="text-[11px] text-muted-foreground">
          {instId} · 共 {rows.length} 笔，已发生 {occurred} 笔
        </span>
      </div>
      {/* 买卖记录在自己的滚动区里翻：行数由后端决定，不能把整页撑长（分页是后续单的事）。 */}
      <div className="max-h-[420px] overflow-auto min-[901px]:max-h-[520px]">
        <table className="w-full text-sm" data-testid="replay-trades">
          <thead>
            <tr className="border-b text-xs text-muted-foreground">
              {COLUMNS.map((column, index) => (
                <th
                  key={column}
                  scope="col"
                  style={CELL_STYLE}
                  className={cn(
                    "sticky top-0 bg-card font-medium",
                    index <= 2 ? "text-left" : "text-right",
                  )}
                >
                  {column}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.length === 0 ? (
              <tr>
                <td colSpan={COLUMNS.length} style={CELL_STYLE} className="text-muted-foreground">
                  这次回测没有成交。
                </td>
              </tr>
            ) : (
              rows.map((row) => {
                const buy = row.side === "buy";
                const selected = row.index === cursor;
                return (
                  <tr
                    key={row.key}
                    data-future={row.future ? "1" : "0"}
                    data-index={row.index}
                    aria-selected={selected}
                    title={`跳到第 ${row.index + 1} 根`}
                    onClick={() => onSelect(row.index)}
                    style={{ height: ROW_HEIGHT, cursor: "pointer" }}
                    className={cn(
                      "border-b last:border-0 transition-colors hover:bg-accent/60",
                      row.future ? "opacity-50" : null,
                      selected ? "bg-accent/40" : null,
                    )}
                  >
                    <td style={CELL_STYLE} className="font-mono text-[11px] text-muted-foreground">
                      {row.time}
                    </td>
                    <td style={CELL_STYLE} className="font-mono text-xs">
                      {instId}
                    </td>
                    <td
                      style={CELL_STYLE}
                      className={cn(
                        "text-xs",
                        buy
                          ? "text-emerald-600 dark:text-emerald-400"
                          : "text-rose-600 dark:text-rose-400",
                      )}
                    >
                      {row.sideLabel}
                    </td>
                    <td style={CELL_STYLE} className="text-right font-mono text-xs tabular-nums">
                      {row.price}
                    </td>
                    <td style={CELL_STYLE} className="text-right font-mono text-xs tabular-nums">
                      {row.qty}
                    </td>
                    <td style={CELL_STYLE} className="text-right font-mono text-xs tabular-nums">
                      {row.amount}
                    </td>
                    <td
                      style={CELL_STYLE}
                      className={cn(
                        "text-right font-mono text-xs tabular-nums",
                        row.pnl === null
                          ? "text-muted-foreground"
                          : row.pnl.startsWith("-")
                            ? "text-rose-600 dark:text-rose-400"
                            : "text-emerald-600 dark:text-emerald-400",
                      )}
                    >
                      {row.pnl ?? "—"}
                    </td>
                    <td
                      style={CELL_STYLE}
                      className="text-right font-mono text-xs tabular-nums text-muted-foreground"
                    >
                      {row.fee ?? "—"}
                    </td>
                  </tr>
                );
              })
            )}
          </tbody>
        </table>
      </div>
      <p className="border-t px-4 py-2 text-[11px] text-muted-foreground">
        暗色行表示回放光标之后、尚未发生的成交；点任意一行可把回放跳到那一刻。盈亏与手续费按
        一笔完整交易记账，因此只在平仓行显示。
      </p>
    </div>
  );
}
