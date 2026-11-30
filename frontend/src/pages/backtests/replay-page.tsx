import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";

import { ReplayChart } from "../../components/chart/replay-chart";
import { PageHeading } from "../../components/layout/page-parts";
import { Button } from "../../components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "../../components/ui/card";
import {
  fetchBacktest,
  fetchBacktestChart,
  fetchBacktestReplay,
  type BacktestChartResponse,
  type BacktestDetailResponse,
  type BacktestReplayResponse,
} from "../../lib/api";
import { ratioToPercent } from "../../lib/backtest-detail";
import {
  fillRows,
  isLineMode,
  mergeReplayBars,
  parseRunIds,
  shortMoment,
  windowLabel,
  windowRange,
  zoomAll,
  zoomIn,
  zoomOut,
} from "../../lib/backtest-replay";
import { cn } from "../../lib/utils";
import { ReplayTradesTable } from "./replay-trades";

/** 播放间隔（毫秒）：与原型一致，慢到能看清每一根。 */
const PLAY_INTERVAL_MS = 200;

function messageOf(reason: unknown, fallback: string): string {
  return reason instanceof Error ? reason.message : fallback;
}

function MetricCard({
  label,
  value,
  tone,
}: {
  label: string;
  value: string;
  tone?: "up" | "down";
}) {
  return (
    <div className="rounded-lg border bg-card p-4 shadow-sm">
      <p className="text-[11px] text-muted-foreground">{label}</p>
      <p
        className={cn(
          "mt-1 font-mono text-lg font-normal tabular-nums",
          tone === "up" ? "text-emerald-600 dark:text-emerald-400" : null,
          tone === "down" ? "text-rose-600 dark:text-rose-400" : null,
        )}
      >
        {value}
      </p>
    </div>
  );
}

/**
 * 回放页：一次批量回测按标的分成的多条运行，这里一次只看一个标的。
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

  const [cursor, setCursor] = useState(0);
  const [zoom, setZoom] = useState(1);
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

  const activeDetail = details.find((item) => item.run.run_id === activeRunId) ?? null;
  const bars = useMemo(
    () => (replay === null ? [] : mergeReplayBars(chart?.candles ?? [], replay.points)),
    [chart, replay],
  );
  const total = bars.length;
  const lastIndex = Math.max(0, total - 1);
  const safeCursor = Math.min(cursor, lastIndex);
  const range = windowRange(total, zoom, safeCursor);
  const lineMode = isLineMode(range);
  const rows = useMemo(
    () =>
      replay === null
        ? []
        : fillRows(bars, replay.trades, activeDetail?.trades ?? [], safeCursor),
    [bars, replay, activeDetail, safeCursor],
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

  const metrics = activeDetail?.run.metrics ?? null;
  const cursorPoint = replay?.points.find((point) => point.index === safeCursor) ?? null;
  const allOccurred = safeCursor >= lastIndex;

  return (
    <>
      <PageHeading
        eyebrow="Backtest replay"
        title="回放"
        description="一次批量回测按标的分成多条运行，这里一次只看一个标的：上面 K 线、下面该标的累计收益，共用一条时间轴。光标之后是尚未发生的行情，画成暗色。"
        actions={
          <Button asChild variant="outline" size="sm">
            <Link to="/backtests">返回回测列表</Link>
          </Button>
        }
      />

      {error !== null ? (
        <p className="mb-6 rounded-md border border-destructive/40 px-3 py-2 text-sm text-destructive">
          {error}
        </p>
      ) : null}

      {runIds.length === 0 ? (
        <Card>
          <CardHeader>
            <CardTitle>还没有选择回测</CardTitle>
            <CardDescription>
              回放页按运行标识打开：从「回测」页发起一次回测，或在历史结果里点开一条。
            </CardDescription>
          </CardHeader>
          <CardContent>
            <Button asChild size="sm">
              <Link to="/backtests">去发起回测</Link>
            </Button>
          </CardContent>
        </Card>
      ) : null}

      {loading && details.length === 0 ? (
        <p className="py-12 text-center text-sm text-muted-foreground">正在读取回测结果…</p>
      ) : null}

      {details.length > 0 && activeDetail !== null ? (
        <div className="grid gap-4">
          <div className="grid gap-3 sm:grid-cols-3 lg:grid-cols-5">
            <MetricCard
              label="总收益"
              value={metrics === null ? "—" : `${metrics.total_return_pct}%`}
              tone={
                metrics === null
                  ? undefined
                  : metrics.total_return_pct.startsWith("-")
                    ? "down"
                    : "up"
              }
            />
            <MetricCard
              label="最大回撤"
              value={metrics === null ? "—" : `${metrics.max_drawdown_pct}%`}
              tone="down"
            />
            <MetricCard
              label="胜率"
              value={metrics === null ? "—" : ratioToPercent(metrics.win_rate)}
            />
            <MetricCard label="盈亏比" value={metrics?.payoff_ratio ?? "—"} />
            <MetricCard
              label="交易笔数"
              value={metrics === null ? "—" : String(metrics.trade_count)}
            />
          </div>

          <Card>
            <CardHeader>
              <div className="flex flex-wrap items-center gap-2">
                <CardTitle>K 线与该标的累计收益</CardTitle>
                <div className="ml-2 flex flex-wrap items-center gap-1" aria-label="切换标的">
                  {details.map((item) => {
                    const selected = item.run.run_id === activeRunId;
                    return (
                      <button
                        key={item.run.run_id}
                        type="button"
                        aria-pressed={selected}
                        onClick={() => setActiveRunId(item.run.run_id)}
                        className={cn(
                          "rounded-md border px-2.5 py-1 text-xs transition-colors",
                          selected
                            ? "bg-accent text-accent-foreground"
                            : "text-muted-foreground hover:bg-accent hover:text-accent-foreground",
                        )}
                      >
                        {item.run.inst_id}
                      </button>
                    );
                  })}
                </div>
              </div>
              <CardDescription>
                {activeDetail.run.inst_id} · {activeDetail.run.bar} ·{" "}
                {activeDetail.run.start_date} ~ {activeDetail.run.end_date} · 数据源{" "}
                {activeDetail.run.data_source}
              </CardDescription>
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="text-[11px] text-muted-foreground" aria-live="polite">
                  {windowLabel(range, total)}
                </span>
                <span className="text-[11px] text-muted-foreground" data-testid="replay-mode">
                  当前模式：{lineMode ? "折线" : "蜡烛"}
                </span>
              </div>
            </CardHeader>
            <CardContent className="space-y-3">
              <div className="flex flex-wrap items-center gap-2">
                <span className="text-xs text-muted-foreground" data-testid="replay-cursor-label">
                  {cursorPoint === null
                    ? "—"
                    : `${activeDetail.run.inst_id} · 第 ${cursorPoint.index + 1} / ${total} 根 · 累计收益 ${cursorPoint.cumulative_pnl} USDT（${shortMoment(cursorPoint.time)}）`}
                </span>
                <div className="ml-auto flex flex-wrap items-center gap-2">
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
                    onClick={() => setZoom(zoomAll())}
                  >
                    全部
                  </Button>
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
                </div>
              </div>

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
                <>
                  <ReplayChart
                    bars={bars}
                    trades={replay?.trades ?? []}
                    cursor={safeCursor}
                    zoom={zoom}
                    onZoomChange={setZoom}
                    instId={activeDetail.run.inst_id}
                  />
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
                    线与累计收益一起换。
                  </p>
                </>
              )}
            </CardContent>
          </Card>

          <Card className="overflow-hidden">
            <CardContent className="p-0">
              <ReplayTradesTable
                rows={rows}
                instId={activeDetail.run.inst_id}
                cursor={safeCursor}
                onSelect={jumpTo}
              />
            </CardContent>
          </Card>
        </div>
      ) : null}
    </>
  );
}
