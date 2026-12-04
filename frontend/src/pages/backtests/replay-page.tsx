import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";

import { ReplayChart } from "../../components/chart/replay-chart";
import { Button } from "../../components/ui/button";
import { Card } from "../../components/ui/card";
import {
  fetchBacktest,
  fetchBacktestChart,
  fetchBacktestReplay,
  fetchBacktestTradeFills,
  type BacktestChartResponse,
  type BacktestDetailResponse,
  type BacktestFillListResponse,
  type BacktestReplayResponse,
} from "../../lib/api";
import {
  fillRows,
  isLineMode,
  mergeReplayBars,
  parseRunIds,
  shortMoment,
  visibleRange,
  windowLabel,
  zoomAll,
  zoomIn,
  zoomOut,
  type FillRow,
} from "../../lib/backtest-replay";
import { formatParams } from "./format";
import { ReplaySummary } from "./replay-summary";
import { ReplayToolbar } from "./replay-toolbar";
import { ReplayTradesTable } from "./replay-trades";

/** 播放间隔（毫秒）：与原型一致，慢到能看清每一根。 */
const PLAY_INTERVAL_MS = 200;

/** 买卖记录每页条数：一页一次请求，翻页才取下一页。 */
const TRADES_PAGE_LIMIT = 20;

function messageOf(reason: unknown, fallback: string): string {
  return reason instanceof Error ? reason.message : fallback;
}

/**
 * 回放页：一次批量回测按标的分成的多条运行，这里一次只看一个标的。
 *
 * 版面自下而上分三段：标的选择与周期在同一行、四个数字来自接口、K 线与买卖记录并排两栏。
 * 900px 以下两栏堆叠成单栏，买卖记录在自己的滚动区里翻，不把整页撑长。
 *
 * 上面是 K 线、下面是该标的累计收益，两图共用时间轴；光标之后的行情与成交是暗色
 * （尚未发生）。所有数值来自后端：累计收益、成交金额、盈亏与手续费都不在这里算。
 */
export default function BacktestReplayPage() {
  const [searchParams] = useSearchParams();
  const runIds = useMemo(() => parseRunIds(searchParams.get("runs")), [searchParams]);

  const [details, setDetails] = useState<BacktestDetailResponse[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [activeRunId, setActiveRunId] = useState<string | null>(runIds[0] ?? null);

  const [chart, setChart] = useState<BacktestChartResponse | null>(null);
  const [replay, setReplay] = useState<BacktestReplayResponse | null>(null);
  const [seriesLoading, setSeriesLoading] = useState(false);
  const [seriesError, setSeriesError] = useState<string | null>(null);

  const [trades, setTrades] = useState<BacktestFillListResponse | null>(null);
  const [tradesLoading, setTradesLoading] = useState(false);
  const [tradesError, setTradesError] = useState<string | null>(null);
  // 翻页位置与它所属的运行绑在一起：换标的会自动回到第 1 页，不会先拿旧偏移量多发一次请求。
  const [page, setPage] = useState<{ runId: string | null; offset: number }>({
    runId: null,
    offset: 0,
  });
  const pageOffset = page.runId === activeRunId ? page.offset : 0;
  // 只认当前这一页所属运行的行：换标的的瞬间不会把上一个标的的成交腿留在表里。
  const pageTrades = trades !== null && trades.run_id === activeRunId ? trades : null;

  const [cursor, setCursor] = useState(0);
  const [zoom, setZoom] = useState(1);
  // 定位到某一笔：`index` 是它在时间轴上的那一根，`label` 是全局序号（`#N`），`key` 用来高亮那一行。
  const [focus, setFocus] = useState<{ index: number; label: string; key: string } | null>(null);
  const [playing, setPlaying] = useState(false);
  const timerRef = useRef<number | null>(null);

  useEffect(() => {
    let active = true;
    setLoading(true);
    setError(null);
    if (runIds.length === 0) {
      setDetails([]);
      setLoading(false);
      return () => {
        active = false;
      };
    }
    Promise.all(runIds.map((runId) => fetchBacktest(runId)))
      .then((loaded) => {
        if (!active) return;
        setDetails(loaded);
        setActiveRunId((current) =>
          current !== null && loaded.some((item) => item.run.run_id === current)
            ? current
            : loaded[0]?.run.run_id ?? null,
        );
      })
      .catch((reason: unknown) => {
        if (active) setError(messageOf(reason, "回测结果加载失败"));
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [runIds]);

  useEffect(() => {
    if (activeRunId === null) return;
    let active = true;
    setSeriesLoading(true);
    setSeriesError(null);
    setPlaying(false);
    Promise.all([fetchBacktestChart(activeRunId), fetchBacktestReplay(activeRunId)])
      .then(([nextChart, nextReplay]) => {
        if (!active) return;
        setChart(nextChart);
        setReplay(nextReplay);
        // 默认显示全部，且光标停在最后一根：进入页面先看到完整结果，回放从「全部已发生」开始。
        setZoom(1);
        setFocus(null);
        setCursor(Math.max(0, nextReplay.points.length - 1));
      })
      .catch((reason: unknown) => {
        if (!active) return;
        setChart(null);
        setReplay(null);
        setSeriesError(messageOf(reason, "回放数据加载失败"));
      })
      .finally(() => {
        if (active) setSeriesLoading(false);
      });
    return () => {
      active = false;
    };
  }, [activeRunId]);

  useEffect(() => {
    if (activeRunId === null) return;
    let active = true;
    setTradesLoading(true);
    setTradesError(null);
    // 一页一次请求：表格只拿本页的成交腿，不在前端取全量再切片。
    fetchBacktestTradeFills(activeRunId, TRADES_PAGE_LIMIT, pageOffset)
      .then((loaded) => {
        if (active) setTrades(loaded);
      })
      .catch((reason: unknown) => {
        if (!active) return;
        setTrades(null);
        setTradesError(messageOf(reason, "买卖记录加载失败"));
      })
      .finally(() => {
        if (active) setTradesLoading(false);
      });
    return () => {
      active = false;
    };
  }, [activeRunId, pageOffset]);

  const activeDetail = details.find((item) => item.run.run_id === activeRunId) ?? null;
  const bars = useMemo(
    () => (replay === null ? [] : mergeReplayBars(chart?.candles ?? [], replay.points)),
    [chart, replay],
  );
  const total = bars.length;
  const lastIndex = Math.max(0, total - 1);
  const safeCursor = Math.min(cursor, lastIndex);
  const focusIndex = focus === null ? null : focus.index;
  const range = visibleRange(total, zoom, safeCursor, focusIndex);
  const lineMode = isLineMode(range);
  const rows = useMemo(
    () => (pageTrades === null ? [] : fillRows(bars, pageTrades.items, safeCursor)),
    [bars, pageTrades, safeCursor],
  );

  const stopPlayback = useCallback(() => {
    if (timerRef.current !== null) {
      window.clearInterval(timerRef.current);
      timerRef.current = null;
    }
    setPlaying(false);
  }, []);

  useEffect(() => stopPlayback, [stopPlayback, activeRunId]);

  const togglePlayback = useCallback(() => {
    if (playing) {
      stopPlayback();
      return;
    }
    if (total === 0) return;
    setCursor((current) => (current >= lastIndex ? 0 : current));
    setPlaying(true);
    timerRef.current = window.setInterval(() => {
      setCursor((current) => {
        if (current >= lastIndex) return current;
        return current + 1;
      });
    }, PLAY_INTERVAL_MS);
  }, [playing, stopPlayback, total, lastIndex]);

  useEffect(() => {
    if (playing && cursor >= lastIndex) stopPlayback();
  }, [playing, cursor, lastIndex, stopPlayback]);

  const jumpTo = useCallback(
    (index: number) => {
      stopPlayback();
      setCursor(Math.min(Math.max(0, index), lastIndex));
    },
    [stopPlayback, lastIndex],
  );

  /** 回到全览：清掉定位并把窗口还原到全部。按钮与 `Esc` 走同一条路。 */
  const resetView = useCallback(() => {
    setFocus(null);
    setZoom(zoomAll());
  }, []);

  useEffect(() => {
    const handle = (event: KeyboardEvent) => {
      if (event.key === "Escape") resetView();
    };
    window.addEventListener("keydown", handle);
    return () => window.removeEventListener("keydown", handle);
  }, [resetView]);

  /**
   * 点一行（或键盘 `Enter` / `Space`）：把窗口居中到那一笔，并记下它在全表里的序号。
   *
   * 行号是全局序号：翻到第 2 页的第 5 行是第 25 笔，不是第 5 笔。定位只挪窗口，
   * 不动回放光标，也不重新取数。
   */
  const focusRow = useCallback(
    (row: FillRow, position: number) => {
      if (row.index < 0) return;
      stopPlayback();
      setFocus({ index: row.index, label: `#${pageOffset + position + 1}`, key: row.key });
    },
    [pageOffset, stopPlayback],
  );

  // 图上的买卖点按交易记：一笔一个进场标记，多头蓝↑、空头紫↓。
  const tradeMarkers = useMemo(
    () => (replay?.trades ?? []).filter((trade) => trade.kind === "entry"),
    [replay],
  );

  const cursorPoint = replay?.points.find((point) => point.index === safeCursor) ?? null;
  const allOccurred = safeCursor >= lastIndex;

  return (
    <>
      <div className="mb-4 flex flex-wrap items-center gap-3">
        <Link to="/backtests" className="text-sm text-muted-foreground hover:underline">
          ← 回测列表
        </Link>
        <h1 className="text-base font-semibold tracking-tight">回放</h1>
        {activeDetail === null ? null : (
          <span className="text-[11px] text-muted-foreground" data-testid="replay-run-summary">
            {formatParams(activeDetail.run.params)} · {activeDetail.run.bar} ·{" "}
            {activeDetail.run.start_date} → {activeDetail.run.end_date}
          </span>
        )}
      </div>

      {error !== null ? (
        <p className="mb-4 rounded-md border border-destructive/40 px-3 py-2 text-sm text-destructive">
          {error}
        </p>
      ) : null}

      {runIds.length === 0 ? (
        <Card className="p-6">
          <h2 className="text-base font-semibold tracking-tight">还没有选择回测</h2>
          <p className="mt-1.5 text-sm text-muted-foreground">
            回放页按运行标识打开：从「回测」页发起一次回测，或在历史结果里点开一条。
          </p>
          <div className="mt-4">
            <Button asChild size="sm">
              <Link to="/backtests">去发起回测</Link>
            </Button>
          </div>
        </Card>
      ) : null}

      {loading && details.length === 0 ? (
        <p className="py-12 text-center text-sm text-muted-foreground">正在读取回测结果…</p>
      ) : null}

      {details.length > 0 && activeDetail !== null ? (
        <div className="grid gap-4">
          <ReplaySummary detail={activeDetail} barCount={total} />

          <div className="grid gap-4 min-[901px]:grid-cols-[minmax(0,1.6fr)_minmax(300px,1fr)]">
            <Card className="flex flex-col">
              <ReplayToolbar
                details={details}
                activeRunId={activeRunId}
                onSelectRun={setActiveRunId}
                bar={activeDetail.run.bar}
                actions={
                  <>
                    <Button
                      type="button"
                      size="sm"
                      variant="outline"
                      aria-label="缩小"
                      onClick={() => setZoom((current) => zoomOut(current))}
                    >
                      −
                    </Button>
                    <Button
                      type="button"
                      size="sm"
                      variant="outline"
                      aria-label="放大"
                      onClick={() => setZoom((current) => zoomIn(current))}
                    >
                      +
                    </Button>
                    <Button
                      type="button"
                      size="sm"
                      variant="outline"
                      onClick={resetView}
                    >
                      全部
                    </Button>
                    {focus === null ? null : (
                      <Button
                        type="button"
                        size="sm"
                        variant="outline"
                        data-testid="replay-reset-view"
                        onClick={resetView}
                      >
                        回到全览
                      </Button>
                    )}
                    <Button
                      type="button"
                      size="sm"
                      variant="outline"
                      onClick={togglePlayback}
                      disabled={total === 0}
                    >
                      {playing ? "暂停" : allOccurred ? "从头播放" : "播放"}
                    </Button>
                    <Button
                      type="button"
                      size="sm"
                      variant="ghost"
                      className="text-muted-foreground"
                      onClick={() => jumpTo(0)}
                      disabled={safeCursor === 0}
                    >
                      回到起点
                    </Button>
                  </>
                }
              />

              <div className="flex flex-wrap items-center justify-between gap-2 px-4 pb-2">
                <span
                  className="text-[11px] text-muted-foreground"
                  data-testid="replay-cursor-label"
                >
                  {cursorPoint === null
                    ? "—"
                    : `${activeDetail.run.inst_id} · 第 ${cursorPoint.index + 1} / ${total} 根 · 累计收益 ${cursorPoint.cumulative_pnl} USDT（${shortMoment(cursorPoint.time)}）`}
                </span>
                <span className="flex flex-wrap items-center gap-3 text-[11px] text-muted-foreground">
                  <span aria-live="polite">{windowLabel(range, total)}</span>
                  <span data-testid="replay-mode">当前模式：{lineMode ? "折线" : "蜡烛"}</span>
                  {focus === null ? null : (
                    <span data-testid="replay-focus-label">定位 {focus.label}</span>
                  )}
                </span>
              </div>

              <div className="px-4">
                {seriesLoading ? (
                  <p className="py-12 text-center text-sm text-muted-foreground">
                    正在读取回放序列…
                  </p>
                ) : seriesError !== null ? (
                  <p className="py-12 text-center text-sm text-destructive">{seriesError}</p>
                ) : bars.length === 0 ? (
                  <p className="py-12 text-center text-sm text-muted-foreground">
                    这次回测没有保存可回放的 K 线。
                  </p>
                ) : (
                  <div className="aspect-[760/450] min-h-[360px] w-full min-[901px]:min-h-0">
                    <ReplayChart
                      className="h-full"
                      bars={bars}
                      trades={tradeMarkers}
                      cursor={safeCursor}
                      zoom={zoom}
                      focus={focus}
                      onZoomChange={setZoom}
                      instId={activeDetail.run.inst_id}
                    />
                  </div>
                )}
              </div>

              <div className="space-y-2 px-4 pt-2 pb-4">
                <input
                  type="range"
                  min={0}
                  max={lastIndex}
                  step={1}
                  value={safeCursor}
                  aria-label="回放进度"
                  className="w-full accent-sky-500"
                  onChange={(event) => jumpTo(Number(event.target.value))}
                />
                <p className="text-[11px] text-muted-foreground">
                  默认显示全部；蜡烛宽度不足 3px 时自动切换为折线。滚轮或 ± 缩放，切换标的后 K
                  线与累计收益一起换。点买卖记录任意一行把图放大并居中到那一笔，Esc 或「回到全览」恢复。
                </p>
              </div>
            </Card>

            <Card className="overflow-hidden">
              <ReplayTradesTable
                rows={rows}
                instId={activeDetail.run.inst_id}
                selectedKey={focus === null ? null : focus.key}
                onSelect={focusRow}
                total={pageTrades?.total ?? 0}
                limit={TRADES_PAGE_LIMIT}
                offset={pageOffset}
                onPageChange={(offset) => setPage({ runId: activeRunId, offset })}
                loading={tradesLoading}
                error={tradesError}
              />
            </Card>
          </div>
        </div>
      ) : null}
    </>
  );
}
