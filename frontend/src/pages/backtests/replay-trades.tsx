import { Button } from "../../components/ui/button";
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
  /** 定位中的那一行（`row.key`）；只是高亮，不影响翻页。 */
  selectedKey: string | null;
  /** 点一行或按 `Enter` / `Space`：把图定位到这一笔（`position` 是它在当前页里的位置）。 */
  onSelect: (row: FillRow, position: number) => void;
  /** 筛选后的成交腿总数；页数由它与每页条数算出来。 */
  total: number;
  /** 每页条数。 */
  limit: number;
  /** 本页第一条在全部成交腿里的位置。 */
  offset: number;
  onPageChange: (offset: number) => void;
  /** 正在读取本页：翻页按钮先禁用，避免连点翻过两页。 */
  loading?: boolean;
  /** 读取失败：只显示原因，不展示上一页的旧行。 */
  error?: string | null;
};

/**
 * 买卖表：一腿一行，按成交时刻顺序，分页由后端完成。
 *
 * 光标之后的成交整行暗色（`data-future="1"` + `opacity-50`）；点任意一行把图定位到那一刻，
 * 该行用 `bg-accent` 高亮。行可以按 `Tab` 走到、按 `Enter` / `Space` 触发（`role="button"`），
 * 只用键盘也能定位——只做鼠标点击等于把键盘用户挡在门外。
 * 盈亏与手续费按「一笔完整交易」记，因此只出现在平仓行，开仓行写「—」，表脚注明口径。
 * 表体固定 380px 高、自己滚动：每页 20 行也装得下，整页不会被表格撑长。
 */
export function ReplayTradesTable({
  rows,
  instId,
  selectedKey,
  onSelect,
  total,
  limit,
  offset,
  onPageChange,
  loading = false,
  error = null,
}: ReplayTradesTableProps) {
  const size = Math.max(1, limit);
  const pageCount = Math.max(1, Math.ceil(total / size));
  const page = Math.min(pageCount, Math.floor(offset / size) + 1);
  const lastOffset = Math.max(0, (pageCount - 1) * size);

  return (
    <div>
      <div className="flex flex-wrap items-baseline justify-between gap-2 border-b px-4 py-3">
        <h3 className="text-base font-semibold tracking-tight">买卖记录</h3>
        <span className="text-[11px] text-muted-foreground" data-testid="replay-trades-total">
          {`${instId} · 共 ${total} 条`}
        </span>
      </div>
      {error !== null ? (
        <p className="px-4 py-8 text-center text-sm text-destructive">{error}</p>
      ) : (
        <div
          className="max-h-[380px] overflow-auto"
          data-testid="replay-trades-scroll"
          data-max-height="380"
        >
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
                    本页没有成交。
                  </td>
                </tr>
              ) : (
                rows.map((row, position) => {
                  const buy = row.side === "buy";
                  const selected = row.key === selectedKey;
                  return (
                    <tr
                      key={row.key}
                      data-future={row.future ? "1" : "0"}
                      data-index={row.index}
                      role="button"
                      tabIndex={0}
                      aria-selected={selected}
                      aria-label={`第 ${offset + position + 1} 笔，${row.sideLabel}，${row.time}`}
                      title={row.index < 0 ? "该时刻不在回放时间轴上" : `定位到第 ${row.index + 1} 根`}
                      onClick={() => row.index >= 0 && onSelect(row, position)}
                      onKeyDown={(event) => {
                        if (event.key !== "Enter" && event.key !== " ") return;
                        event.preventDefault();
                        if (row.index >= 0) onSelect(row, position);
                      }}
                      style={{ height: ROW_HEIGHT, cursor: "pointer" }}
                      className={cn(
                        "border-b last:border-0 transition-colors hover:bg-accent/60",
                        "focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none",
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
      )}
      <div className="flex flex-wrap items-center justify-between gap-2 border-t px-4 py-2">
        <p className="text-[11px] text-muted-foreground">
          暗色行表示回放光标之后、尚未发生的成交；点任意一行（或按 Enter）把图放大并居中到那一笔，
          Esc 或「回到全览」恢复全量。盈亏与手续费按一笔完整交易记账，因此只在平仓行显示。
        </p>
        <div className="flex items-center gap-2">
          <Button
            type="button"
            size="sm"
            variant="outline"
            onClick={() => onPageChange(Math.max(0, offset - size))}
            disabled={loading || error !== null || page <= 1}
          >
            上一页
          </Button>
          <span className="text-[11px] text-muted-foreground" data-testid="replay-trades-pager">
            {`第 ${page} / ${pageCount} 页`}
          </span>
          <Button
            type="button"
            size="sm"
            variant="outline"
            onClick={() => onPageChange(Math.min(lastOffset, offset + size))}
            disabled={loading || error !== null || page >= pageCount}
          >
            下一页
          </Button>
        </div>
      </div>
    </div>
  );
}
