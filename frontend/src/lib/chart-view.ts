/**
 * K 线图的展示计算。
 *
 * 这里只做「把接口给的数值摆到图上、把悬停的那一根读成一行文字」：
 * 指标、价位、缺口、涨跌方向全部来自后端，不重算、不补造缺失的 K 线。
 * 唯一的例外是读数条里的「涨跌%」：契约只给最新一根的 `quote.last.change_pct`，
 * 单根涨跌按「本根收盘 ÷ 上一根收盘」算，仅用于显示，不参与任何判定。
 */

import type { InstrumentAnalysisCandle, InstrumentAnalysisCandles } from "./api";

export type ChartGap = InstrumentAnalysisCandles["gaps"][number];

/** 一条带时间的序列点（均线、成交量均线）；值原样是接口给的十进制字符串。 */
export type ChartPoint = { time: string; value: string };

/** 回测成交在 K 线上的入场或出场标记；字段原样来自后端成交表。 */
export type CandlestickMarker = {
  trade_id: string;
  kind: "entry" | "exit";
  time: string;
  price: string;
  side: "buy" | "sell";
  qty: string;
  pnl?: string | null;
  reason?: string | null;
};

/** 蜡烛图的数据输入：详情页与回测页共用。 */
export type CandlestickInput = Pick<InstrumentAnalysisCandles, "candles" | "overlays" | "gaps"> & {
  markers?: CandlestickMarker[];
};

export type ChartReadout = {
  time: string;
  open: string;
  high: string;
  low: string;
  close: string;
  changePct: string;
  tone: "up" | "down" | "flat";
  volume: string;
  ma20: string;
  ma60: string;
};

/** 均线取值索引：`MA20` / `MA60` 各自的「时间 → 值」。 */
export type OverlayValues = {
  ma20: Map<string, string>;
  ma60: Map<string, string>;
};

export type ChartCandleRow = {
  /** 源码数组里的下标，读数条用它回查原始 K 线。 */
  index: number;
  time: number;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
};

/** 视窗范围预设；`bars` 为 0 表示「全部」交给 `fitContent()` 处理。 */
export const RANGE_PRESETS = [
  { key: "1m", label: "1 月", bars: 22 },
  { key: "3m", label: "3 月", bars: 66 },
  { key: "6m", label: "6 月", bars: 130 },
  { key: "all", label: "全部", bars: 0 },
] as const;

export type RangePresetKey = (typeof RANGE_PRESETS)[number]["key"];

/** 缺口两侧的位置；`null` 表示那一侧没有 K 线，直接画到绘图区边缘。 */
export type GapSpan = {
  key: string;
  fromTime: number | null;
  toTime: number | null;
  missing: number;
};

export type GapBand = { key: string; left: number; width: number; missing: number };

/**
 * 详情页参考位的原值：全部来自 `/api/instruments/{id}/analysis`。
 *
 * `cost` 是持仓成本价（`position_cost_px`，现货与永续合并后的一条），没有持仓时为空。
 */
export type ReferenceValues = {
  cost?: string | null;
  last?: string | null;
  high20?: string | null;
  low20?: string | null;
};

export type ReferenceColors = {
  cost: string;
  last: string;
  high20: string;
  low20: string;
};

/** 一条参考线的显示规格；价格原样来自后端，缺值或非数字时不画。 */
export type ReferenceLineSpec = {
  key: keyof ReferenceColors;
  price: number;
  title: string;
  color: string;
  style: "dashed" | "dotted";
};

const REFERENCE_TITLES: Array<{
  key: keyof ReferenceColors;
  title: string;
  style: ReferenceLineSpec["style"];
}> = [
  // 成本线画在最前面：它是最粗的一条水平位，被别的线盖住会看不出来。
  { key: "cost", title: "成本", style: "dashed" },
  { key: "last", title: "最新", style: "dashed" },
  { key: "high20", title: "20日高", style: "dotted" },
  { key: "low20", title: "20日低", style: "dotted" },
];

/**
 * 参考线：持仓成本（虚线）、最新价（虚线）、最近 20 日高与低（点线）。
 *
 * 价格不做任何换算与派生，缺值的那条线直接不画。
 */
export function referenceLines(
  reference: ReferenceValues | null | undefined,
  colors: ReferenceColors,
): ReferenceLineSpec[] {
  const lines: ReferenceLineSpec[] = [];
  for (const row of REFERENCE_TITLES) {
    const raw = reference?.[row.key];
    const price = raw === null || raw === undefined ? Number.NaN : Number(raw);
    if (!Number.isFinite(price)) continue;
    lines.push({ key: row.key, price, title: row.title, color: colors[row.key], style: row.style });
  }
  return lines;
}

/** 缺口标记带的最小可见宽度（像素）。 */
const MIN_GAP_WIDTH = 24;
const VOLUME_FORMAT = new Intl.NumberFormat("zh-CN");

function parseNumber(value: string | null | undefined): number | null {
  if (value === null || value === undefined) return null;
  const parsed = Number(value.trim());
  return Number.isFinite(parsed) ? parsed : null;
}

/** ISO 时间 → 图表用的秒级时间戳；解析失败返回 `null`。 */
export function chartTimestamp(iso: string): number | null {
  const parsed = Date.parse(iso);
  return Number.isNaN(parsed) ? null : Math.floor(parsed / 1000);
}

/** 序列点 → 「时间 → 值」索引；无法解析时间的点直接丢弃。 */
export function valueByTime(points: readonly ChartPoint[]): Map<string, string> {
  const map = new Map<string, string>();
  for (const point of points) {
    if (chartTimestamp(point.time) === null) continue;
    map.set(point.time, point.value);
  }
  return map;
}

/** 只取读数条要用的两条均线；其它叠加线不参与读数。 */
export function overlayValues(
  overlays: InstrumentAnalysisCandles["overlays"],
): OverlayValues {
  const find = (name: string): Map<string, string> => {
    const overlay = overlays.find((row) => row.name === name);
    return overlay ? valueByTime(overlay.points) : new Map<string, string>();
  };
  return { ma20: find("MA20"), ma60: find("MA60") };
}

/**
 * K 线 → 图表行：只保留四个价格与成交量都能解析、时间可用的行。
 *
 * 行的 `index` 指回源码数组，读数条据此回查，因此跳过的行不会让指标串位。
 */
export function candleRows(candles: readonly InstrumentAnalysisCandle[]): ChartCandleRow[] {
  const rows: ChartCandleRow[] = [];
  candles.forEach((candle, index) => {
    const time = chartTimestamp(candle.open_time);
    const open = parseNumber(candle.open);
    const high = parseNumber(candle.high);
    const low = parseNumber(candle.low);
    const close = parseNumber(candle.close);
    if (time === null || open === null || high === null || low === null || close === null) return;
    rows.push({
      index,
      time,
      open,
      high,
      low,
      close,
      volume: parseNumber(candle.volume) ?? 0,
    });
  });
  // 图表要求时间升序；接口本身按时间升序返回，这里只做兜底。
  return rows.sort((left, right) => left.time - right.time);
}

/**
 * 价格显示位数。
 *
 * 取整段 K 线里绝对值最小的收盘价决定：高价标的两位小数够用，
 * 低价标的（例如 0.0123）多给几位，避免读数条把不同价位显示成同一个数字。
 */
export function priceDigits(values: readonly string[]): number {
  const magnitudes = values
    .map((value) => Math.abs(parseNumber(value) ?? 0))
    .filter((value) => value > 0);
  if (magnitudes.length === 0) return 2;
  const smallest = Math.min(...magnitudes);
  if (smallest >= 1) return 2;
  return Math.min(8, 2 + Math.ceil(-Math.log10(smallest)));
}

/**
 * K 线的时间文案，统一按 UTC。
 *
 * 日线的 `open_time` 落在 16:00Z（OKX 的日线边界），按 UTC 显示就是美东那个交易日当日
 * （09-09），与库里的 `open_time`、SQL 查询和通知正文同一口径；按北京时间渲染会多出一天。
 * 这是图表唯一的时间格式化入口：时间轴刻度与读数条都从这里取值。
 */
export function utcTimeLabel(timestamp: number, withTime = true): string {
  const date = new Date(timestamp * 1000);
  if (Number.isNaN(date.getTime())) return "";
  const pad = (value: number) => String(value).padStart(2, "0");
  const day = `${date.getUTCFullYear()}-${pad(date.getUTCMonth() + 1)}-${pad(date.getUTCDate())}`;
  return withTime ? `${day} ${pad(date.getUTCHours())}:${pad(date.getUTCMinutes())}` : day;
}

/** 时间轴刻度：日线只到「月-日」，日内到分钟。 */
export function axisTimeLabel(timestamp: number, daily: boolean): string {
  // 日线占 24 小时，标签只需要「月-日」；更粗的刻度一并截到这个粒度。
  return utcTimeLabel(timestamp, !daily).slice(5);
}

/** 读数条：日线到天、日内到分钟，并在后面显式标出 `UTC`。 */
export function readoutTimeLabel(timestamp: number, daily: boolean): string {
  return `${utcTimeLabel(timestamp, !daily)} UTC`;
}

/** 序列是否日线级（最小相邻间隔不短于 24 小时）。 */
export function isDailySeries(candles: readonly InstrumentAnalysisCandle[]): boolean {
  const stamps = candles
    .map((candle) => chartTimestamp(candle.open_time))
    .filter((stamp): stamp is number => stamp !== null);
  if (stamps.length < 2) return true;
  let smallest = Number.POSITIVE_INFINITY;
  for (let index = 1; index < stamps.length; index += 1) {
    const delta = stamps[index] - stamps[index - 1];
    if (delta > 0 && delta < smallest) smallest = delta;
  }
  return !Number.isFinite(smallest) || smallest >= 24 * 60 * 60;
}

function formatPrice(value: string | null | undefined, digits: number): string {
  if (value === null || value === undefined) return "—";
  const parsed = parseNumber(value);
  return parsed === null ? value : parsed.toFixed(digits);
}

function formatVolume(value: string | null | undefined): string {
  const parsed = parseNumber(value);
  return parsed === null ? "—" : VOLUME_FORMAT.format(Math.round(parsed));
}

/**
 * 十字光标读数：`时间 / 开 / 高 / 低 / 收 / 涨跌% / 量 / MA20 / MA60`。
 *
 * 均线缺失时写「—」，不插值、不拿最近一条顶上。
 */
export function readoutAt(
  candles: readonly InstrumentAnalysisCandle[],
  index: number,
  overlays: OverlayValues,
  options: { digits: number; daily: boolean },
): ChartReadout | null {
  const candle = candles[index];
  if (candle === undefined) return null;
  const time = chartTimestamp(candle.open_time);
  const close = parseNumber(candle.close);
  const previous = index > 0 ? parseNumber(candles[index - 1].close) : parseNumber(candle.open);
  const change =
    close !== null && previous !== null && previous !== 0
      ? ((close - previous) / previous) * 100
      : 0;
  const fixed = change.toFixed(2);
  const magnitude = Math.abs(change) < 0.005 ? 0 : change;

  return {
    time: time === null ? candle.open_time : readoutTimeLabel(time, options.daily),
    open: formatPrice(candle.open, options.digits),
    high: formatPrice(candle.high, options.digits),
    low: formatPrice(candle.low, options.digits),
    close: formatPrice(candle.close, options.digits),
    changePct: `${magnitude > 0 ? "+" : ""}${fixed === "-0.00" ? "0.00" : fixed}%`,
    tone: magnitude > 0 ? "up" : magnitude < 0 ? "down" : "flat",
    volume: formatVolume(candle.volume),
    ma20: formatPrice(overlays.ma20.get(candle.open_time), options.digits),
    ma60: formatPrice(overlays.ma60.get(candle.open_time), options.digits),
  };
}

/**
 * 是否该把范围预设重新应用到视窗。
 *
 * 只在换了一条序列（标的或周期变了）时应用；同一条序列的数据刷新（同步轮询回来
 * 的新对象、量均线回包）只换数据，不碰用户已经调好的缩放与平移。
 * 页面不传 `seriesKey` 时始终是同一个键，等价于「只应用一次」。
 */
export function shouldApplyPreset(appliedSeries: string | null, seriesKey: string): boolean {
  return appliedSeries !== seriesKey;
}

/** 视窗预设 → 可见逻辑区间；`null` 表示「全部」（交给 `fitContent()`）。 */
export function rangeWindow(total: number, bars: number): { from: number; to: number } | null {
  if (total <= 0) return null;
  if (bars <= 0 || bars >= total) return null;
  return { from: total - bars, to: total };
}

/** 缺口 → 两侧 K 线的时间；缺口在序列首尾时那一侧为 `null`。 */
export function gapSpans(
  candles: readonly InstrumentAnalysisCandle[],
  gaps: readonly ChartGap[],
): GapSpan[] {
  const stamps = candles
    .map((candle) => chartTimestamp(candle.open_time))
    .filter((stamp): stamp is number => stamp !== null);
  if (stamps.length === 0) return [];

  const spans: GapSpan[] = [];
  gaps.forEach((gap, position) => {
    const start = chartTimestamp(gap.start);
    const end = chartTimestamp(gap.end);
    if (start === null || end === null || end <= start) return;
    let before = -1;
    let after = -1;
    stamps.forEach((stamp, index) => {
      if (stamp < start) before = index;
      if (stamp >= end && after === -1) after = index;
    });
    spans.push({
      key: `gap-${position}-${gap.start}`,
      fromTime: before === -1 ? null : stamps[before],
      toTime: after === -1 ? null : stamps[after],
      missing: gap.missing,
    });
  });
  return spans;
}

/**
 * 缺口带的像素位置。
 *
 * `leftX` / `rightX` 是缺口两侧 K 线的中心坐标，各让半个柱宽，缺口就画在两条 K 线之间。
 * 两侧 K 线在数组里相邻时等距摆放会重合，此时保留一条固定宽度的可见标记带。
 */
export function gapBandPixels(
  key: string,
  missing: number,
  leftX: number,
  rightX: number,
  barSpacing: number,
): GapBand | null {
  const rawLeft = leftX + barSpacing / 2;
  const rawRight = rightX - barSpacing / 2;
  if (!Number.isFinite(rawLeft) || !Number.isFinite(rawRight)) return null;
  if (rawRight - rawLeft >= MIN_GAP_WIDTH) {
    return { key, missing, left: rawLeft, width: rawRight - rawLeft };
  }
  const center = (rawLeft + rawRight) / 2;
  return { key, missing, left: center - MIN_GAP_WIDTH / 2, width: MIN_GAP_WIDTH };
}
