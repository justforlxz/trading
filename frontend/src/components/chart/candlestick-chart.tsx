import { type ReactNode, useCallback, useEffect, useRef, useState } from "react";
import {
  ColorType,
  CrosshairMode,
  LineStyle,
  createChart,
  type ChartOptions,
  type DeepPartial,
  type IChartApi,
  type IPriceLine,
  type ISeriesApi,
  type ITimeScaleApi,
  type Logical,
  type MouseEventParams,
  type SeriesMarker,
  type Time,
  type UTCTimestamp,
} from "lightweight-charts";

import { readChartPalette, type ChartPalette } from "../../lib/chart-theme";
import {
  RANGE_PRESETS,
  axisTimeLabel,
  candleRows,
  gapBandPixels,
  gapSpans,
  isDailySeries,
  overlayValues,
  priceDigits,
  rangeWindow,
  readoutAt,
  readoutTimeLabel,
  referenceLines,
  shouldApplyPreset,
  type CandlestickInput,
  type ChartCandleRow,
  type ChartGap,
  type ChartPoint,
  type ChartReadout,
  type GapBand,
  type RangePresetKey,
  type ReferenceValues,
} from "../../lib/chart-view";
import { useTheme } from "../../lib/theme";
import { cn } from "../../lib/utils";

const CHART_HEIGHT = 380;
const VOLUME_SCALE = "volume";
const TIME_AXIS_HEIGHT = 28;

/** 详情页的参考位：全部来自 `/api/instruments/{id}/analysis`，缺失时不画。 */
export type CandlestickChartReference = {
  last?: string | null;
  high20?: string | null;
  low20?: string | null;
};

export type CandlestickChartProps = {
  data: CandlestickInput;
  label?: string;
  className?: string;
  reference?: CandlestickChartReference | null;
  /** 成交量均线：来自 `/api/indicators/series`，缺失时不画。 */
  volumeMa?: readonly ChartPoint[] | null;
  /**
   * 这条数据属于哪一条序列（标的 + 周期），由页面给出。
   *
   * 变了才重置视窗；同一条序列的数据刷新（同步轮询、量均线回包）不动用户已经调好的
   * 缩放与平移。不传时视为同一条序列，预设只在首次拿到数据时应用一次。
   */
  seriesKey?: string;
  /**
   * 周期开关由页面给出：与视窗范围同属「看图范围」，渲染在同一行，顺序在范围之前。
   * 不传时只剩范围开关（回测页只用得上范围）。
   */
  periods?: ReactNode;
  /** 数据范围说明文字，渲染在同一行的最右侧；不传时不占位。 */
  summary?: ReactNode;
};

type ChartHandle = {
  chart: IChartApi;
  candles: ISeriesApi<"Candlestick">;
  volume: ISeriesApi<"Histogram">;
  volumeMa: ISeriesApi<"Line">;
  /** 叠加线按名字建一次，数据变了只换 `setData`。 */
  overlays: Map<string, ISeriesApi<"Line">>;
  priceLines: IPriceLine[];
  palette: ChartPalette;
};

/** 时间轴与十字光标的文案函数：日线到天、日内到分钟。 */
type TimeLabel = (time: Time) => string;

function overlayColor(name: string, palette: ChartPalette): string {
  if (name === "MA20") return palette.ma20;
  if (name === "MA60") return palette.ma60;
  return palette.text;
}

function isNumericTime(time: Time | undefined): time is UTCTimestamp {
  return typeof time === "number";
}

/** 一个柱占的像素宽度：用第 0、1 个逻辑下标反推，等价于时间轴自己的柱间距。 */
function barSpacing(scale: ITimeScaleApi<Time>): number {
  const first = scale.logicalToCoordinate(0 as Logical);
  const second = scale.logicalToCoordinate(1 as Logical);
  if (first === null || second === null) return 8;
  return Math.abs(second - first) || 8;
}

function chartOptions(
  palette: ChartPalette,
  width: number,
  tickLabel: TimeLabel,
  crosshairLabel: TimeLabel,
): DeepPartial<ChartOptions> {
  return {
    width,
    height: CHART_HEIGHT,
    layout: {
      background: { type: ColorType.Solid, color: palette.background },
      textColor: palette.text,
      fontSize: 11,
      fontFamily: "ui-monospace, SFMono-Regular, Menlo, monospace",
    },
    grid: {
      vertLines: { color: palette.grid },
      horzLines: { color: palette.grid },
    },
    crosshair: {
      mode: CrosshairMode.Normal,
      vertLine: { color: palette.crosshair, labelBackgroundColor: palette.crosshairLabel },
      horzLine: { color: palette.crosshair, labelBackgroundColor: palette.crosshairLabel },
    },
    rightPriceScale: {
      borderColor: palette.border,
      scaleMargins: { top: 0.1, bottom: 0.24 },
    },
    timeScale: {
      borderColor: palette.border,
      timeVisible: true,
      secondsVisible: false,
      // 容器变宽变窄时保留已选的时间范围：预设「全部」不会因为窗口变化变成一段空白。
      lockVisibleTimeRangeOnResize: true,
      tickMarkFormatter: tickLabel,
    },
    localization: { timeFormatter: crosshairLabel },
    handleScroll: true,
    handleScale: true,
  };
}

/** 只换配色，不动视窗与数据。 */
function applyChartColors(handle: ChartHandle, palette: ChartPalette): void {
  handle.chart.applyOptions({
    layout: {
      background: { type: ColorType.Solid, color: palette.background },
      textColor: palette.text,
    },
    grid: {
      vertLines: { color: palette.grid },
      horzLines: { color: palette.grid },
    },
    crosshair: {
      vertLine: { color: palette.crosshair, labelBackgroundColor: palette.crosshairLabel },
      horzLine: { color: palette.crosshair, labelBackgroundColor: palette.crosshairLabel },
    },
    rightPriceScale: { borderColor: palette.border },
    timeScale: { borderColor: palette.border },
  });
}

/** 参考线：最新价（虚线）、最近 20 日高与低（点线）；没有值的线不画。 */
function applyReferenceLines(
  handle: ChartHandle,
  reference: ReferenceValues,
  palette: ChartPalette,
): void {
  for (const line of handle.priceLines) handle.candles.removePriceLine(line);
  handle.priceLines = [];

  const lines = referenceLines(reference, {
    last: palette.lastPrice,
    high20: palette.high20,
    low20: palette.low20,
  });
  for (const line of lines) {
    handle.priceLines.push(
      handle.candles.createPriceLine({
        price: line.price,
        color: line.color,
        lineWidth: 1,
        lineStyle: line.style === "dashed" ? LineStyle.Dashed : LineStyle.Dotted,
        axisLabelVisible: true,
        title: line.title,
      }),
    );
  }
}

function applyPreset(chart: IChartApi, preset: RangePresetKey, total: number): void {
  const bars = RANGE_PRESETS.find((row) => row.key === preset)?.bars ?? 0;
  const range = rangeWindow(total, bars);
  if (range === null) {
    chart.timeScale().fitContent();
    return;
  }
  chart.timeScale().setVisibleLogicalRange(range);
}

/** 序列点 → 折线数据；只保留落在 K 线时间轴上的点，多出来的点不画。 */
function toLineData(
  points: readonly ChartPoint[] | null | undefined,
  times: Set<number>,
): Array<{ time: UTCTimestamp; value: number }> {
  if (points === null || points === undefined) return [];
  const rows: Array<{ time: UTCTimestamp; value: number }> = [];
  for (const point of points) {
    const parsed = Date.parse(point.time);
    if (Number.isNaN(parsed)) continue;
    const time = Math.floor(parsed / 1000);
    if (!times.has(time)) continue;
    const value = Number(point.value);
    if (!Number.isFinite(value)) continue;
    rows.push({ time: time as UTCTimestamp, value });
  }
  return rows.sort((left, right) => left.time - right.time);
}

/** 回测成交标记 → 图表标记；没有对应 K 线的标记不画，也不插值。 */
function markerData(
  markers: CandlestickInput["markers"],
  rows: readonly ChartCandleRow[],
  palette: ChartPalette,
): SeriesMarker<Time>[] {
  if (markers === undefined || markers.length === 0) return [];
  const times = new Set(rows.map((row) => row.time));
  const result: SeriesMarker<Time>[] = [];
  for (const marker of markers) {
    const parsed = Date.parse(marker.time);
    if (Number.isNaN(parsed)) continue;
    const time = Math.floor(parsed / 1000);
    if (!times.has(time)) continue;
    const buy = marker.side === "buy";
    result.push({
      time: time as UTCTimestamp,
      position: buy ? "belowBar" : "aboveBar",
      color: buy ? palette.up : palette.down,
      shape: buy ? "arrowUp" : "arrowDown",
      text: `${buy ? "买" : "卖"} ${marker.qty}`,
      size: 1,
    });
  }
  return result.sort((left, right) => Number(left.time) - Number(right.time));
}

/**
 * 蜡烛图 + 均线 + 成交量 + 参考线 + 十字光标读数 + 视窗缩放。
 *
 * 数值全部来自后端（详情页把 `/analysis`、`/indicators/series` 的结果当 props 传进来），
 * 组件不 `fetch`、不重算指标；颜色取自 `index.css` 的 CSS 变量，经 `chart-theme`
 * 转成 hex 后再交给 `lightweight-charts`。
 */
export function CandlestickChart({
  data,
  label = "K 线图",
  className,
  reference = null,
  volumeMa = null,
  seriesKey = "",
  periods,
  summary,
}: CandlestickChartProps) {
  const { candles, overlays, gaps, markers } = data;
  const referenceLast = reference?.last ?? null;
  const referenceHigh20 = reference?.high20 ?? null;
  const referenceLow20 = reference?.low20 ?? null;
  const { resolved } = useTheme();

  const containerRef = useRef<HTMLDivElement | null>(null);
  const handleRef = useRef<ChartHandle | null>(null);
  const candlesRef = useRef<CandlestickInput["candles"]>([]);
  const gapsRef = useRef<readonly ChartGap[]>([]);
  const overlayRef = useRef(overlayValues([]));
  const indexByTimeRef = useRef(new Map<number, number>());
  const digitsRef = useRef(2);
  const dailyRef = useRef(true);
  const referenceRef = useRef<ReferenceValues>({ last: null, high20: null, low20: null });
  const lastReadoutIndexRef = useRef<number | null>(null);
  const rowCountRef = useRef(0);

  const [readout, setReadout] = useState<ChartReadout | null>(null);
  const [bands, setBands] = useState<GapBand[]>([]);
  const [visibleBars, setVisibleBars] = useState(0);
  const [preset, setPreset] = useState<RangePresetKey>("all");
  const presetRef = useRef<RangePresetKey>("all");
  const appliedSeriesRef = useRef<string | null>(null);

  const empty = candles.length === 0;

  useEffect(() => {
    presetRef.current = preset;
  }, [preset]);

  const tickLabel = useCallback<TimeLabel>(
    (time) => (isNumericTime(time) ? axisTimeLabel(time, dailyRef.current) : ""),
    [],
  );
  const crosshairLabel = useCallback<TimeLabel>(
    (time) => (isNumericTime(time) ? readoutTimeLabel(time, dailyRef.current) : ""),
    [],
  );

  /**
   * 视窗变化时重算两件派生量 —— 可见 K 线根数（缩放与预设的实测口径）和缺口带的像素位置。
   * 缺口本身来自后端，这里只算「画在哪」。
   */
  const syncViewport = useCallback(() => {
    const handle = handleRef.current;
    if (handle === null) return;
    const scale = handle.chart.timeScale();
    const visible = scale.getVisibleLogicalRange();
    setVisibleBars(visible === null ? 0 : Math.max(0, Math.round(visible.to - visible.from)));
    const plotWidth = scale.width();
    const spacing = barSpacing(scale);
    const next: GapBand[] = [];
    for (const span of gapSpans(candlesRef.current, gapsRef.current)) {
      const leftX =
        span.fromTime === null ? 0 : scale.timeToCoordinate(span.fromTime as UTCTimestamp);
      const rightX =
        span.toTime === null ? plotWidth : scale.timeToCoordinate(span.toTime as UTCTimestamp);
      if (leftX === null || rightX === null) continue;
      const band = gapBandPixels(span.key, span.missing, leftX, rightX, spacing);
      if (band !== null) next.push(band);
    }
    setBands(next);
  }, []);

  /**
   * 预设按钮：先改高亮，再直接应用一次范围。
   *
   * 只依赖状态变化不行 —— 同一档再点一次时 React 不会重跑数据效果，拖拽过的视窗
   * 就回不到预设范围。
   */
  const selectPreset = useCallback((key: RangePresetKey) => {
    setPreset(key);
    const handle = handleRef.current;
    if (handle === null) return;
    applyPreset(handle.chart, key, rowCountRef.current);
  }, []);

  const handleCrosshair = useCallback((param: MouseEventParams<Time>) => {
    const time = param.time;
    if (param.point === undefined || !isNumericTime(time)) {
      lastReadoutIndexRef.current = null;
      setReadout(null);
      return;
    }
    const index = indexByTimeRef.current.get(time);
    if (index === undefined) {
      lastReadoutIndexRef.current = null;
      setReadout(null);
      return;
    }
    if (lastReadoutIndexRef.current === index) return;
    lastReadoutIndexRef.current = index;
    setReadout(
      readoutAt(candlesRef.current, index, overlayRef.current, {
        digits: digitsRef.current,
        daily: dailyRef.current,
      }),
    );
  }, []);

  // 建图只做一次：主题、数据、参考线都在各自的效果里更新，避免重建图表丢掉视窗。
  useEffect(() => {
    if (empty) return;
    const container = containerRef.current;
    if (container === null) return;

    const palette = readChartPalette();
    const chart = createChart(
      container,
      chartOptions(palette, Math.max(1, container.clientWidth), tickLabel, crosshairLabel),
    );

    const candlesSeries = chart.addCandlestickSeries({
      upColor: palette.up,
      downColor: palette.down,
      borderUpColor: palette.up,
      borderDownColor: palette.down,
      wickUpColor: palette.up,
      wickDownColor: palette.down,
      borderVisible: false,
    });
    const volumeSeries = chart.addHistogramSeries({
      priceScaleId: VOLUME_SCALE,
      priceFormat: { type: "volume" },
      priceLineVisible: false,
      lastValueVisible: false,
    });
    const volumeMaSeries = chart.addLineSeries({
      priceScaleId: VOLUME_SCALE,
      color: palette.volumeMa,
      lineWidth: 1,
      priceLineVisible: false,
      lastValueVisible: false,
      crosshairMarkerVisible: false,
    });

    // 成交量柱固定在底部 18% 的区域，主图让出这段高度。
    chart.priceScale(VOLUME_SCALE).applyOptions({
      scaleMargins: { top: 0.82, bottom: 0 },
      borderVisible: false,
    });

    const handle: ChartHandle = {
      chart,
      candles: candlesSeries,
      volume: volumeSeries,
      volumeMa: volumeMaSeries,
      overlays: new Map(),
      priceLines: [],
      palette,
    };
    handleRef.current = handle;

    // 容器宽度用 ResizeObserver 跟随：不写死像素宽，窄屏也不产生横向滚动。
    const observer = new ResizeObserver(() => {
      const width = container.clientWidth;
      if (width <= 0) return;
      chart.applyOptions({ width });
      syncViewport();
    });
    observer.observe(container);

    const onRangeChange = () => syncViewport();
    chart.timeScale().subscribeVisibleLogicalRangeChange(onRangeChange);
    chart.subscribeCrosshairMove(handleCrosshair);

    return () => {
      observer.disconnect();
      chart.unsubscribeCrosshairMove(handleCrosshair);
      chart.timeScale().unsubscribeVisibleLogicalRangeChange(onRangeChange);
      chart.remove();
      handleRef.current = null;
      setReadout(null);
      setBands([]);
    };
  }, [empty, tickLabel, crosshairLabel, syncViewport, handleCrosshair]);

  // 数据：K 线、成交量、均线、成交标记、参考线全部由 props 推导。
  useEffect(() => {
    candlesRef.current = candles;
    gapsRef.current = gaps;
    overlayRef.current = overlayValues(overlays);
    digitsRef.current = priceDigits(candles.map((row) => row.close));
    dailyRef.current = isDailySeries(candles);
    referenceRef.current = {
      last: referenceLast,
      high20: referenceHigh20,
      low20: referenceLow20,
    };

    const rows = candleRows(candles);
    rowCountRef.current = rows.length;
    const times = new Set(rows.map((row) => row.time));
    const indexByTime = new Map<number, number>();
    for (const row of rows) indexByTime.set(row.time, row.index);
    indexByTimeRef.current = indexByTime;
    lastReadoutIndexRef.current = null;

    const handle = handleRef.current;
    if (handle === null) return;

    // 时间轴粒度跟着周期走：1D 只到天，1H / 4H 到分钟。
    handle.chart.applyOptions({
      timeScale: { tickMarkFormatter: tickLabel },
      localization: { timeFormatter: crosshairLabel },
    });

    handle.candles.setData(
      rows.map((row) => ({
        time: row.time as UTCTimestamp,
        open: row.open,
        high: row.high,
        low: row.low,
        close: row.close,
      })),
    );

    handle.volume.setData(
      rows.map((row) => ({
        time: row.time as UTCTimestamp,
        value: row.volume,
        color: row.close >= row.open ? handle.palette.volumeUp : handle.palette.volumeDown,
      })),
    );

    handle.volumeMa.setData(toLineData(volumeMa, times));

    for (const overlay of overlays) {
      let series = handle.overlays.get(overlay.name);
      if (series === undefined) {
        series = handle.chart.addLineSeries({
          color: overlayColor(overlay.name, handle.palette),
          lineWidth: 1,
          priceLineVisible: false,
          lastValueVisible: false,
          crosshairMarkerVisible: false,
        });
        handle.overlays.set(overlay.name, series);
      }
      series.setData(toLineData(overlay.points, times));
    }
    for (const [name, series] of handle.overlays) {
      if (overlays.some((overlay) => overlay.name === name)) continue;
      handle.chart.removeSeries(series);
      handle.overlays.delete(name);
    }

    handle.candles.setMarkers(markerData(markers, rows, handle.palette));
    applyReferenceLines(handle, referenceRef.current, handle.palette);
    // 预设只在换了一条序列时应用：同步轮询与量均线回包都会换 props 引用，
    // 每次 fitContent 会把用户刚做的缩放与平移冲掉。
    if (shouldApplyPreset(appliedSeriesRef.current, seriesKey)) {
      appliedSeriesRef.current = seriesKey;
      applyPreset(handle.chart, presetRef.current, rows.length);
    }
    syncViewport();
  }, [
    candles,
    overlays,
    gaps,
    markers,
    volumeMa,
    seriesKey,
    referenceLast,
    referenceHigh20,
    referenceLow20,
    tickLabel,
    crosshairLabel,
    syncViewport,
  ]);

  // 主题：`<html>` 的 class 由 ThemeProvider 在同一个提交里改，读变量要等它落盘。
  useEffect(() => {
    const frame = requestAnimationFrame(() => {
      const handle = handleRef.current;
      if (handle === null) return;
      const palette = readChartPalette();
      handle.palette = palette;
      applyChartColors(handle, palette);
      for (const [name, series] of handle.overlays) {
        series.applyOptions({ color: overlayColor(name, palette) });
      }
      handle.volumeMa.applyOptions({ color: palette.volumeMa });
      applyReferenceLines(handle, referenceRef.current, palette);
    });
    return () => cancelAnimationFrame(frame);
  }, [resolved]);


  const readoutItems: Array<{ label: string; value: string; tone?: ChartReadout["tone"] }> =
    readout === null
      ? []
      : [
          { label: "时间", value: readout.time },
          { label: "开", value: readout.open },
          { label: "高", value: readout.high },
          { label: "低", value: readout.low },
          { label: "收", value: readout.close },
          { label: "涨跌", value: readout.changePct, tone: readout.tone },
          { label: "量", value: readout.volume },
          { label: "MA20", value: readout.ma20 },
          { label: "MA60", value: readout.ma60 },
        ];

  return (
    <div className={cn("w-full", className)}>
      {/* 两组开关高矮不同（周期按钮 h-8、范围按钮更矮），拉伸到同一行高，顶边才对得齐。 */}
      <div className="mb-2 flex flex-wrap items-stretch gap-x-3 gap-y-2">
        {periods ? (
          <>
            <div className="shrink-0">{periods}</div>
            {/* 竖线是装饰分隔，不是文本：用半透明前景色才看得见，`self-center` 保证与按钮中心齐平。 */}
            <span
              aria-hidden="true"
              className="h-5 w-px shrink-0 self-center rounded-full bg-muted-foreground/75"
            />
          </>
        ) : null}
        <div
          role="group"
          aria-label="视窗范围"
          className="inline-flex shrink-0 items-center gap-1 rounded-md border p-1"
        >
          {RANGE_PRESETS.map((option) => (
            <button
              key={option.key}
              type="button"
              aria-pressed={preset === option.key}
              onClick={() => selectPreset(option.key)}
              className={cn(
                "rounded-sm px-2 py-1 text-xs transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background",
                preset === option.key
                  ? "bg-secondary font-medium text-secondary-foreground"
                  : "text-muted-foreground hover:bg-accent hover:text-accent-foreground",
              )}
            >
              {option.label}
            </button>
          ))}
        </div>
        {summary ? (
          <div className="ml-auto flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-muted-foreground">
            {summary}
          </div>
        ) : null}
      </div>

      <div
        className="relative w-full overflow-hidden"
        style={{ height: CHART_HEIGHT }}
        data-testid="candlestick-chart"
        data-visible-bars={visibleBars}
      >
        {/* 没有 K 线时只把画布换成提示：开关行留在上面，用户还能切回有数据的周期。 */}
        {empty ? (
          <p className="flex h-full items-center justify-center text-sm text-muted-foreground">
            尚未同步
          </p>
        ) : (
          <div
            ref={containerRef}
            className="h-full w-full"
            role="img"
            aria-label={`${label}，共 ${candles.length} 根 K 线`}
          />
        )}

        {bands.map((band) => (
          <div
            key={band.key}
            aria-hidden="true"
            className="pointer-events-none absolute border-x border-dashed border-amber-500/50 bg-amber-500/10"
            style={{ left: band.left, width: band.width, top: 0, bottom: TIME_AXIS_HEIGHT }}
          >
            {band.width >= 24 ? (
              <span className="absolute left-1 top-1 whitespace-nowrap text-[10px] text-amber-600 dark:text-amber-400">
                缺口 {band.missing}
              </span>
            ) : null}
          </div>
        ))}

        <div
          data-testid="chart-readout"
          className="pointer-events-none absolute left-3 top-2 z-10 flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] text-muted-foreground"
        >
          {readoutItems.map((item) => (
            <span key={item.label} className="whitespace-nowrap">
              {item.label}{" "}
              <span
                className={cn(
                  "font-mono tabular-nums",
                  item.tone === "up"
                    ? "text-emerald-600 dark:text-emerald-400"
                    : item.tone === "down"
                      ? "text-rose-600 dark:text-rose-400"
                      : "text-foreground",
                )}
              >
                {item.value}
              </span>
            </span>
          ))}
        </div>
      </div>
    </div>
  );
}
