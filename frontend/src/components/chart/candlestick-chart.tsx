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
  type LogicalRange,
  type MouseEventParams,
  type SeriesMarker,
  type Time,
  type UTCTimestamp,
} from "lightweight-charts";

import type { IndicatorSeries } from "../../lib/api";
import {
  BOLLINGER_COLUMNS,
  PANE_SPECS,
  indicatorRows,
  seriesByName,
  type IndicatorRow,
} from "../../lib/chart-panes";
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
/** 副图高度固定 110px；折叠后这段高度归主图，整块高度不变，页面不跳。 */
const PANE_HEIGHT = 110;
const PANE_GAP = 4;
const PANES_EXTRA = PANE_SPECS.length * (PANE_HEIGHT + PANE_GAP);
const EXPANDED_HEIGHT = CHART_HEIGHT + PANES_EXTRA;
/** RSI 的两条参考线：低位与高位。 */
const RSI_REFERENCE_LEVELS = [30, 70];

/** 详情页的参考位：全部来自 `/api/instruments/{id}/analysis`，缺失时不画。 */
export type CandlestickChartReference = {
  last?: string | null;
  high20?: string | null;
  low20?: string | null;
};

/**
 * 副图与主图叠加指标的数据：整份 `/indicators/series` 响应 + 每个指标带当前参数的标题。
 *
 * 数值一律来自接口，组件不重算；`titles` 只是图例文案（例如 `MACD 12,26,9`）。
 */
export type ChartIndicators = {
  series: readonly IndicatorSeries[];
  titles: Record<string, string>;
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
  /** 副图与布林带的数据；不传时只有主图。 */
  indicators?: ChartIndicators | null;
  /** 持仓成本价：来自 `/analysis` 的 `position_cost_px`，没有持仓时为空，不画线。 */
  costPx?: string | null;
};

type ChartHandle = {
  chart: IChartApi;
  candles: ISeriesApi<"Candlestick">;
  volume: ISeriesApi<"Histogram">;
  volumeMa: ISeriesApi<"Line">;
  /** 叠加线按名字建一次，数据变了只换 `setData`。 */
  overlays: Map<string, ISeriesApi<"Line">>;
  /** 布林带三条线：按列名建一次，数据变了只换 `setData`。 */
  bollinger: Map<string, ISeriesApi<"Line">>;
  priceLines: IPriceLine[];
  palette: ChartPalette;
};

/** 一张副图：独立图表，靠逻辑区间与主图联动。 */
type PaneHandle = {
  key: string;
  container: HTMLDivElement;
  chart: IChartApi;
  lines: Map<string, ISeriesApi<"Line">>;
  bars: ISeriesApi<"Histogram"> | null;
  /** RSI 的 30 / 70 参考线；配色随主题切换时直接改这几条线。 */
  references: IPriceLine[];
  observer: ResizeObserver;
  onRange: (range: LogicalRange | null) => void;
};

/** 时间轴与十字光标的文案函数：日线到天、日内到分钟。 */
type TimeLabel = (time: Time) => string;

function overlayColor(name: string, palette: ChartPalette): string {
  if (name === "MA20") return palette.ma20;
  if (name === "MA60") return palette.ma60;
  return palette.text;
}

/** 副图曲线的颜色：MACD 沿用主图均线语义，RSI 用独立的一种。 */
function paneLineColor(pane: string, column: string, palette: ChartPalette): string {
  if (pane === "macd") return column === "signal" ? palette.macdSignal : palette.macd;
  return palette.paneLine;
}

/** 布林带三条线的颜色：上/下轨半透明，中轨实线。 */
function bollingerColor(column: string, palette: ChartPalette): string {
  if (column === "upper") return palette.bollingerUpper;
  if (column === "lower") return palette.bollingerLower;
  return palette.bollingerMiddle;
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

type ChartOptionInput = {
  palette: ChartPalette;
  width: number;
  height: number;
  tickLabel: TimeLabel;
  /** 十字光标的文案函数；副图不显示时间轴，也就不需要本地化文案。 */
  crosshairLabel?: TimeLabel;
  /** 时间轴是否可见：副图默认不显示，只有最下面那张打开。 */
  timeAxisVisible?: boolean;
  /** 主图给成交量让出底部空间，副图上下留白对称。 */
  scaleMargins: { top: number; bottom: number };
};

/** 主图与副图共用一套配色、网格与交互：只有价格轴的留白与时间轴可见性不同。 */
function chartOptions({
  palette,
  width,
  height,
  tickLabel,
  crosshairLabel,
  timeAxisVisible = true,
  scaleMargins,
}: ChartOptionInput): DeepPartial<ChartOptions> {
  return {
    width,
    height,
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
      scaleMargins,
    },
    timeScale: {
      borderColor: palette.border,
      visible: timeAxisVisible,
      timeVisible: true,
      secondsVisible: false,
      // 容器变宽变窄时保留已选的时间范围：预设「全部」不会因为窗口变化变成一段空白。
      lockVisibleTimeRangeOnResize: true,
      tickMarkFormatter: tickLabel,
    },
    ...(crosshairLabel === undefined ? {} : { localization: { timeFormatter: crosshairLabel } }),
    handleScroll: true,
    handleScale: true,
  };
}

/** 把每张图自己的可见区间写进 DOM：三图联动要读每张图的实际值，不能只看主图。 */
function writeRange(container: HTMLDivElement | null, chart: IChartApi): void {
  if (container === null) return;
  const range = chart.timeScale().getVisibleLogicalRange();
  container.dataset.visibleRange =
    range === null ? "" : `${range.from.toFixed(3)},${range.to.toFixed(3)}`;
}

/** 对齐行 → 折线数据；没有值的位置留空白点，逻辑下标才与主图逐根对齐。 */
function lineData(rows: readonly IndicatorRow[], column: string) {
  return rows.map((row) => {
    const value = row.values[column];
    const time = row.time as UTCTimestamp;
    return value === null ? { time } : { time, value };
  });
}

/** 对齐行 → 柱状数据；正负分色，与成交量柱同一套语义。 */
function histogramData(rows: readonly IndicatorRow[], column: string, palette: ChartPalette) {
  return rows.map((row) => {
    const value = row.values[column];
    const time = row.time as UTCTimestamp;
    if (value === null) return { time };
    return { time, value, color: value >= 0 ? palette.up : palette.down };
  });
}

/** 某一列最后三个有值的点：与接口返回值逐个对照时直接读这里，不靠肉眼看 canvas。 */
function lastValues(rows: readonly IndicatorRow[], column: string) {
  return rows
    .filter((row) => row.values[column] !== null)
    .slice(-3)
    .map((row) => ({
      time: new Date(row.time * 1000).toISOString(),
      value: row.values[column],
    }));
}

/** 只换配色，不动视窗与数据。 */
function applyChartColors(chart: IChartApi, palette: ChartPalette): void {
  chart.applyOptions({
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
    cost: palette.cost,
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
  indicators = null,
  costPx = null,
}: CandlestickChartProps) {
  const { candles, overlays, gaps, markers } = data;
  const referenceLast = reference?.last ?? null;
  const referenceHigh20 = reference?.high20 ?? null;
  const referenceLow20 = reference?.low20 ?? null;
  const { resolved } = useTheme();

  const containerRef = useRef<HTMLDivElement | null>(null);
  const handleRef = useRef<ChartHandle | null>(null);
  const paneRefs = useRef<Record<string, HTMLDivElement | null>>({});
  const panesRef = useRef(new Map<string, PaneHandle>());
  /** 联动写入区间时会再触发对方的回调，用它挡住回环。 */
  const syncingRef = useRef(false);
  const candlesRef = useRef<CandlestickInput["candles"]>([]);
  const gapsRef = useRef<readonly ChartGap[]>([]);
  const overlayRef = useRef(overlayValues([]));
  const indexByTimeRef = useRef(new Map<number, number>());
  const digitsRef = useRef(2);
  const dailyRef = useRef(true);
  const referenceRef = useRef<ReferenceValues>({
    cost: null,
    last: null,
    high20: null,
    low20: null,
  });
  const lastReadoutIndexRef = useRef<number | null>(null);
  const rowCountRef = useRef(0);

  const [readout, setReadout] = useState<ChartReadout | null>(null);
  const [bands, setBands] = useState<GapBand[]>([]);
  const [visibleBars, setVisibleBars] = useState(0);
  const [preset, setPreset] = useState<RangePresetKey>("all");
  const presetRef = useRef<RangePresetKey>("all");
  const appliedSeriesRef = useRef<string | null>(null);
  /**
   * 副图默认展开：它们是这个图表的主要信息，折叠是用户主动收起的动作。
   *
   * 但副图只在调用方给了指标数据时才存在：回测页只画 K 线，不传 `indicators`，
   * 那里既不该多出两块空副图，也不该把主图的时间轴挪下去。
   */
  const [panesOpen, setPanesOpen] = useState(true);
  const panesAvailable = indicators !== null;
  const panesVisible = panesAvailable && panesOpen;
  const empty = candles.length === 0;
  /** 折叠或没有副图时，主图占满整块高度；有副图时主图只占自己那一段。 */
  const mainHeight = panesVisible || !panesAvailable ? CHART_HEIGHT : EXPANDED_HEIGHT;
  /** 整块图表的高度：有副图时把副图那一段也算进去，折叠与否都不变。 */
  const boxHeight = empty || !panesAvailable ? CHART_HEIGHT : EXPANDED_HEIGHT;
  const titleOf = (name: string) => indicators?.titles[name] ?? name.toUpperCase();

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
    writeRange(containerRef.current, handle.chart);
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
   * 三图时间轴联动：任一图上缩放或平移，其余两张跟着走。
   *
   * 写区间会再触发被写那张图的回调，`syncing` 挡住回环；写完按主图重新读一遍，
   * 副图各自的可见区间也一并写进 DOM 供验收读取。
   */
  const broadcastRange = useCallback(
    (range: LogicalRange | null) => {
      if (range === null || syncingRef.current) return;
      syncingRef.current = true;
      const main = handleRef.current;
      if (main !== null) main.chart.timeScale().setVisibleLogicalRange(range);
      for (const pane of panesRef.current.values()) {
        pane.chart.timeScale().setVisibleLogicalRange(range);
      }
      syncingRef.current = false;
      if (main !== null) writeRange(containerRef.current, main.chart);
      for (const pane of panesRef.current.values()) writeRange(pane.container, pane.chart);
    },
    [],
  );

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
      chartOptions({
        palette,
        width: Math.max(1, container.clientWidth),
        height: CHART_HEIGHT,
        tickLabel,
        crosshairLabel,
        scaleMargins: { top: 0.1, bottom: 0.24 },
      }),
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
      bollinger: new Map(),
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

    const onRangeChange = (range: LogicalRange | null) => {
      if (syncingRef.current) return;
      broadcastRange(range);
      syncViewport();
    };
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
  }, [empty, tickLabel, crosshairLabel, syncViewport, broadcastRange, handleCrosshair]);

  // 折叠副图后主图占满整块高度：总高度不变，下面的内容不跟着上下跳。
  useEffect(() => {
    const handle = handleRef.current;
    if (handle === null) return;
    handle.chart.applyOptions({ height: mainHeight });
    syncViewport();
  }, [mainHeight, empty, syncViewport]);

  /**
   * 副图建图：MACD 与 RSI 各自一张独立图表，靠逻辑区间与主图联动。
   *
   * `lightweight-charts` 4.x 没有内置分区，三图联动就是三张图共用同一个可见逻辑区间：
   * 谁被缩放或平移，其余两张跟着写同一个区间。折叠时直接销毁，不留空画布。
   */
  useEffect(() => {
    if (empty || !panesVisible) return;
    const main = handleRef.current;
    if (main === null) return;

    // 这个 Map 是组件自己持有的（不会被替换），闭包里留一份引用就够了。
    const registry = panesRef.current;
    const created: PaneHandle[] = [];
    for (const spec of PANE_SPECS) {
      const container = paneRefs.current[spec.key];
      if (container === undefined || container === null) continue;
      const palette = main.palette;
      const chart = createChart(
        container,
        chartOptions({
          palette,
          width: Math.max(1, container.clientWidth),
          height: PANE_HEIGHT,
          tickLabel,
          timeAxisVisible: false,
          scaleMargins: { top: 0.16, bottom: 0.16 },
        }),
      );
      const lines = new Map<string, ISeriesApi<"Line">>();
      for (const column of spec.lines) {
        lines.set(
          column,
          chart.addLineSeries({
            color: paneLineColor(spec.key, column, palette),
            lineWidth: 1,
            priceLineVisible: false,
            lastValueVisible: false,
            crosshairMarkerVisible: false,
            // RSI 的 Y 轴固定 0~100：不随数据自动缩放，超买超卖才读得准。
            ...(spec.key === "rsi"
              ? { autoscaleInfoProvider: () => ({ priceRange: { minValue: 0, maxValue: 100 } }) }
              : {}),
          }),
        );
      }
      const bars =
        spec.bar === null
          ? null
          : chart.addHistogramSeries({ priceLineVisible: false, lastValueVisible: false });
      const references: IPriceLine[] = [];
      if (spec.key === "rsi") {
        for (const value of RSI_REFERENCE_LEVELS) {
          const series = lines.get("rsi");
          if (series === undefined) continue;
          references.push(
            series.createPriceLine({
              price: value,
              color: palette.reference,
              lineWidth: 1,
              lineStyle: LineStyle.Dashed,
              axisLabelVisible: true,
              title: "",
            }),
          );
        }
      }

      const pane: PaneHandle = {
        key: spec.key,
        container,
        chart,
        lines,
        bars,
        references,
        observer: new ResizeObserver(() => {
          const width = container.clientWidth;
          if (width <= 0) return;
          chart.applyOptions({ width });
        }),
        onRange: (range: LogicalRange | null) => {
          if (syncingRef.current) return;
          broadcastRange(range);
          syncViewport();
        },
      };
      pane.observer.observe(container);
      chart.timeScale().subscribeVisibleLogicalRangeChange(pane.onRange);
      const range = main.chart.timeScale().getVisibleLogicalRange();
      if (range !== null) chart.timeScale().setVisibleLogicalRange(range);
      writeRange(container, chart);
      registry.set(spec.key, pane);
      created.push(pane);
    }

    return () => {
      for (const pane of created) {
        pane.chart.timeScale().unsubscribeVisibleLogicalRangeChange(pane.onRange);
        pane.observer.disconnect();
        pane.chart.remove();
        registry.delete(pane.key);
      }
    };
  }, [empty, panesVisible, tickLabel, broadcastRange, syncViewport]);

  // 数据：K 线、成交量、均线、成交标记、参考线全部由 props 推导。
  useEffect(() => {
    candlesRef.current = candles;
    gapsRef.current = gaps;
    overlayRef.current = overlayValues(overlays);
    digitsRef.current = priceDigits(candles.map((row) => row.close));
    dailyRef.current = isDailySeries(candles);
    referenceRef.current = {
      cost: costPx,
      last: referenceLast,
      high20: referenceHigh20,
      low20: referenceLow20,
    };

    const rows = candleRows(candles);
    rowCountRef.current = rows.length;
    const rowTimes = rows.map((row) => row.time);
    const times = new Set(rowTimes);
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

    // 布林带：主图叠加，三条线都来自 `/indicators/series`，缺列就不建这条线。
    const bollinger = seriesByName(indicators?.series ?? [], "bollinger");
    const bollingerRows = indicatorRows(bollinger?.points, BOLLINGER_COLUMNS, rowTimes);
    for (const column of BOLLINGER_COLUMNS) {
      const drawn = bollingerRows.some((row) => row.values[column] !== null);
      const existing = handle.bollinger.get(column);
      if (!drawn) {
        if (existing !== undefined) {
          handle.chart.removeSeries(existing);
          handle.bollinger.delete(column);
        }
        continue;
      }
      let series = existing;
      if (series === undefined) {
        series = handle.chart.addLineSeries({
          color: bollingerColor(column, handle.palette),
          lineWidth: 1,
          priceLineVisible: false,
          lastValueVisible: false,
          crosshairMarkerVisible: false,
        });
        handle.bollinger.set(column, series);
      }
      series.setData(lineData(bollingerRows, column));
    }

    // 副图：数据写进各自图表；没有值的根留空白点，逻辑下标才与主图一致。
    const panes = [...panesRef.current.values()];
    for (const pane of panes) {
      const spec = PANE_SPECS.find((row) => row.key === pane.key);
      if (spec === undefined) continue;
      const columns = [...spec.lines, ...(spec.bar === null ? [] : [spec.bar])];
      const paneRows = indicatorRows(
        seriesByName(indicators?.series ?? [], pane.key)?.points,
        columns,
        rowTimes,
      );
      for (const column of spec.lines) {
        pane.lines.get(column)?.setData(lineData(paneRows, column));
      }
      if (spec.bar !== null) {
        pane.bars?.setData(histogramData(paneRows, spec.bar, handle.palette));
      }
      pane.container.dataset.lastValues = JSON.stringify(
        Object.fromEntries(columns.map((column) => [column, lastValues(paneRows, column)])),
      );
      // 换数据之后重新对齐到主图：根数变化不该把副图挪到别的区间上。
      const range = handle.chart.timeScale().getVisibleLogicalRange();
      if (range !== null) pane.chart.timeScale().setVisibleLogicalRange(range);
      writeRange(pane.container, pane.chart);
    }
    // 时间轴只在最下面那张图上显示：有副图时主图与中间那层都收起来。
    handle.chart.timeScale().applyOptions({ visible: panes.length === 0 });
    panes.forEach((pane, position) =>
      pane.chart.timeScale().applyOptions({ visible: position === panes.length - 1 }),
    );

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
    costPx,
    indicators,
    panesVisible,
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
      applyChartColors(handle.chart, palette);
      for (const [name, series] of handle.overlays) {
        series.applyOptions({ color: overlayColor(name, palette) });
      }
      for (const [column, series] of handle.bollinger) {
        series.applyOptions({ color: bollingerColor(column, palette) });
      }
      handle.volumeMa.applyOptions({ color: palette.volumeMa });
      applyReferenceLines(handle, referenceRef.current, palette);
      // 副图的网格、文字与参考线也要跟着主题走，否则暗色下只剩一块浅色底。
      for (const pane of panesRef.current.values()) {
        applyChartColors(pane.chart, palette);
        for (const [column, series] of pane.lines) {
          series.applyOptions({ color: paneLineColor(pane.key, column, palette) });
        }
        for (const line of pane.references) {
          line.applyOptions({ color: palette.reference });
        }
      }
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
        {/* 副图折叠：折叠后主图占满整块高度，不留空画布，也不让下面的内容上下跳。 */}
        {panesAvailable ? (
          <button
            type="button"
            aria-pressed={panesVisible}
            aria-label="副图"
            title={panesOpen ? "折叠 MACD / RSI 副图" : "展开 MACD / RSI 副图"}
            onClick={() => setPanesOpen((open) => !open)}
            className={cn(
              "h-8 shrink-0 rounded-md border px-2.5 text-xs transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background",
              panesOpen
                ? "bg-secondary font-medium text-secondary-foreground"
                : "text-muted-foreground hover:bg-accent hover:text-accent-foreground",
            )}
          >
            副图
          </button>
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
        className="w-full overflow-hidden"
        style={{ height: boxHeight }}
        data-testid="candlestick-chart"
        data-visible-bars={visibleBars}
        data-panes-open={panesVisible}
      >
        {/* 没有 K 线时只把画布换成提示：开关行留在上面，用户还能切回有数据的周期。 */}
        {empty ? (
          <p className="flex h-full items-center justify-center text-sm text-muted-foreground">
            尚未同步
          </p>
        ) : (
          <>
            {/* 缺口带与读数只铺在主图上：铺到副图会遮住指标曲线。 */}
            <div className="relative w-full overflow-hidden" style={{ height: mainHeight }}>
              <div
                ref={containerRef}
                className="h-full w-full"
                role="img"
                aria-label={`${label}，共 ${candles.length} 根 K 线`}
                data-testid="candlestick-chart-main"
              />

              {bands.map((band) => (
                <div
                  key={band.key}
                  aria-hidden="true"
                  className="pointer-events-none absolute border-x border-dashed border-amber-500/50 bg-amber-500/10"
                  style={{
                    left: band.left,
                    width: band.width,
                    top: 0,
                    bottom: panesVisible ? 0 : TIME_AXIS_HEIGHT,
                  }}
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

            {panesVisible
              ? PANE_SPECS.map((spec) => (
                  <div
                    key={spec.key}
                    className="relative w-full overflow-hidden border-t"
                    style={{ height: PANE_HEIGHT, marginTop: PANE_GAP }}
                    data-testid={`indicator-pane-${spec.key}`}
                  >
                    <div
                      ref={(element) => {
                        paneRefs.current[spec.key] = element;
                      }}
                      className="h-full w-full"
                      role="img"
                      aria-label={`${titleOf(spec.key)} 副图`}
                    />
                    <span className="pointer-events-none absolute left-3 top-1 z-10 whitespace-nowrap text-[11px] text-muted-foreground">
                      {titleOf(spec.key)}
                    </span>
                  </div>
                ))
              : null}
          </>
        )}
      </div>
    </div>
  );
}
