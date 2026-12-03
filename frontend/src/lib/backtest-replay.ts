/**
 * 回放图的几何计算与买卖表的行整理。
 *
 * 只把后端给的值摆到 SVG 坐标上：指标、盈亏、金额、累计收益都由后端算好，这里除
 * 「第几根 → 屏幕 x」这类坐标换算外不做业务计算。
 *
 * 为什么另建一份几何而不是复用 `lib/chart-view.ts`：那个模块画的是固定窗口的行情图
 * （960×380、无缩放、无光标），回放图要的是「可缩放窗口 + 共享时间轴 + 光标之后暗色 +
 * 密度不足改折线」。把两种需求塞进一个几何类型，只会让两边都变难读。
 */

import type {
  BacktestChartCandle,
  BacktestReplayPoint,
  BacktestReplayTrade,
  BacktestTradeRow,
} from "./api";

/** 画布宽度：与 K 线 + 累计收益两段的总高度（450）一起决定 viewBox 比例 760:450 ≈ 1.69。
 * 回放页把图放进 1.6fr 的左栏（1440 下约 631px 宽），按这个比例铺满后高度约 374px，
 * 既不用留黑边，也高于「900 宽下不低于 360px」的下限。 */
export const REPLAY_WIDTH = 760;
/** 左侧价格刻度区的宽度。 */
export const REPLAY_LABEL_WIDTH = 92;
/** 右侧留白。 */
export const REPLAY_PAD_RIGHT = 12;
/** K 线区高度。 */
export const KLINE_HEIGHT = 300;
/** 累计收益区高度；两图共用横向比例尺，纵向各自按窗口内的极值伸缩。 */
export const EQUITY_HEIGHT = 150;
/** 两图合在一张 SVG 里：高度相加，横向比例尺天然共用，不必手动对齐。 */
export const REPLAY_HEIGHT_TOTAL = KLINE_HEIGHT + EQUITY_HEIGHT;
/** 蜡烛体窄于这个宽度就改折线：再窄只是一堆竖线，看不出开盘收盘。 */
export const MIN_CANDLE_WIDTH = 3;
/** 最多放大到 8 倍。 */
export const MAX_ZOOM = 8;
/** 最少显示 8 根：再少就只剩两根柱，缩放失去意义。 */
export const MIN_VISIBLE = 8;
/** 「+」「−」每次缩放的倍率。 */
export const ZOOM_STEP = 1.6;
/** 滚轮每次缩放的倍率。 */
export const WHEEL_STEP = 1.25;

export type WindowRange = { start: number; end: number; visible: number };

/**
 * 回放图上的一根：把同一时刻的 K 线与累计收益配成一行。
 *
 * `candle` 为 null 的情况真实存在（该 bar 有净值但没有对应行情），此时这根不画蜡烛，
 * 但累计收益照画——把两者强行当成等长数组，缺一根就整条曲线错位。
 */
export type ReplayBar = {
  index: number;
  time: string;
  /** 后端给的累计收益原文（净值和 − 初始资金）。 */
  pnl: string;
  candle: BacktestChartCandle | null;
};

export function clampZoom(zoom: number): number {
  if (!Number.isFinite(zoom)) return 1;
  return Math.min(MAX_ZOOM, Math.max(1, zoom));
}

/** 「+」：放大一倍多，光标所在位置之外的两端被裁掉。 */
export function zoomIn(zoom: number): number {
  return clampZoom(zoom * ZOOM_STEP);
}

/** 「−」：缩小一倍多。 */
export function zoomOut(zoom: number): number {
  return clampZoom(zoom / ZOOM_STEP);
}

/** 「全部」：回到显示全部。 */
export function zoomAll(): number {
  return 1;
}

/** 滚轮：向上（deltaY < 0）放大，向下缩小。 */
export function zoomWheel(zoom: number, deltaY: number): number {
  return clampZoom(deltaY < 0 ? zoom * WHEEL_STEP : zoom / WHEEL_STEP);
}

/** 当前缩放下窗口里放几根；放大倍数越大放得越少，最少 `MIN_VISIBLE` 根。 */
export function visibleCount(total: number, zoom: number): number {
  if (total <= 0) return 0;
  return Math.min(total, Math.max(MIN_VISIBLE, Math.round(total / clampZoom(zoom))));
}

/**
 * 窗口范围：光标始终留在窗口里，因此放大后窗口跟着光标走。
 *
 * 与原型同一套算式——缩放不该把用户正在看的那一根甩出屏幕。
 */
export function windowRange(total: number, zoom: number, cursor: number): WindowRange {
  const visible = visibleCount(total, zoom);
  if (total <= 0) return { start: 0, end: 0, visible: 0 };
  const clampedCursor = Math.min(total - 1, Math.max(0, cursor));
  const end = Math.min(total - 1, Math.max(visible - 1, clampedCursor));
  const start = Math.max(0, end - visible + 1);
  return { start, end, visible };
}

/** 绘图区宽度（去掉左侧刻度与右侧留白）。 */
export function plotWidth(): number {
  return REPLAY_WIDTH - REPLAY_LABEL_WIDTH - REPLAY_PAD_RIGHT;
}

/** 窗口里一根占的横向宽度。 */
export function barWidth(range: WindowRange): number {
  return plotWidth() / Math.max(1, range.end - range.start);
}

/** 蜡烛体宽度；低于 `MIN_CANDLE_WIDTH` 时整图改折线。 */
export function candleWidthOf(range: WindowRange): number {
  return Math.max(1, barWidth(range) * 0.62);
}

/** 是否该画折线（而不是蜡烛）。 */
export function isLineMode(range: WindowRange): boolean {
  return candleWidthOf(range) < MIN_CANDLE_WIDTH;
}

/** 第 `index` 根的横向坐标。 */
export function xOf(index: number, range: WindowRange): number {
  const span = Math.max(1, range.end - range.start);
  return REPLAY_LABEL_WIDTH + ((index - range.start) * plotWidth()) / span;
}

export type KlineCandle = {
  index: number;
  x: number;
  bodyX: number;
  bodyWidth: number;
  bodyTop: number;
  bodyHeight: number;
  highY: number;
  lowY: number;
  up: boolean;
  /** 光标之后（尚未发生）：渲染成暗色。 */
  future: boolean;
};

export type Marker = { index: number; x: number; y: number; direction: "buy" | "sell" };
export type PriceTick = { y: number; label: string };

export type KlineGeometry = {
  width: number;
  height: number;
  range: WindowRange;
  lineMode: boolean;
  candleWidth: number;
  priceTicks: PriceTick[];
  candles: KlineCandle[];
  /** 折线模式下已发生部分的折线；蜡烛模式为空串。 */
  pastLine: string;
  /** 折线模式下光标之后的折线（暗色）；蜡烛模式为空串。 */
  futureLine: string;
  markers: Marker[];
  cursorX: number;
  /** 窗口内是否至少有一根带行情的 K 线。 */
  hasCandles: boolean;
};

export type EquityGeometry = {
  width: number;
  height: number;
  range: WindowRange;
  /** 已发生部分的折线。 */
  pastLine: string;
  /** 光标之后的折线（暗色，含光标那一点起）。 */
  futureLine: string;
  low: number;
  high: number;
  lowLabel: string;
  highLabel: string;
  cursorX: number;
  cursorY: number | null;
  hasValues: boolean;
};

function numeric(value: string | null | undefined): number | null {
  if (value === null || value === undefined || value.trim() === "") return null;
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : null;
}

/** 折线点串；少于两点时为空串（单点画不出线）。 */
function polyline(points: { x: number; y: number }[]): string {
  if (points.length < 2) return "";
  return points.map((point) => `${point.x.toFixed(2)},${point.y.toFixed(2)}`).join(" ");
}

/** 窗口内的价格区间；没有行情时返回 null。 */
function priceBounds(bars: ReplayBar[], range: WindowRange): { low: number; high: number } | null {
  let low = Number.POSITIVE_INFINITY;
  let high = Number.NEGATIVE_INFINITY;
  for (let index = range.start; index <= range.end; index += 1) {
    const candle = bars[index]?.candle;
    if (!candle) continue;
    const candleLow = numeric(candle.low);
    const candleHigh = numeric(candle.high);
    if (candleLow === null || candleHigh === null) continue;
    low = Math.min(low, candleLow);
    high = Math.max(high, candleHigh);
  }
  return Number.isFinite(low) && Number.isFinite(high) ? { low, high } : null;
}

/** K 线区几何：蜡烛或折线、价格刻度、已发生的买卖标记与光标竖线。 */
export function klineGeometry(
  bars: ReplayBar[],
  trades: readonly { index: number; side: "buy" | "sell" }[],
  cursor: number,
  zoom: number,
): KlineGeometry {
  const range = windowRange(bars.length, zoom, cursor);
  const lineMode = isLineMode(range);
  const candleWidth = candleWidthOf(range);
  const bounds = priceBounds(bars, range);
  const base: KlineGeometry = {
    width: REPLAY_WIDTH,
    height: KLINE_HEIGHT,
    range,
    lineMode,
    candleWidth,
    priceTicks: [],
    candles: [],
    pastLine: "",
    futureLine: "",
    markers: [],
    cursorX: xOf(Math.min(Math.max(cursor, 0), Math.max(0, bars.length - 1)), range),
    hasCandles: bounds !== null,
  };
  if (bounds === null) return base;

  const plotHeight = KLINE_HEIGHT - 34;
  const span = bounds.high - bounds.low;
  const yOf = (value: number) =>
    14 + (1 - (span === 0 ? 0.5 : (value - bounds.low) / span)) * plotHeight;

  const priceTicks: PriceTick[] = [];
  for (let tick = 0; tick <= 4; tick += 1) {
    const y = 14 + (tick * plotHeight) / 4;
    const value = bounds.high - (span * tick) / 4;
    priceTicks.push({ y, label: value.toFixed(1) });
  }

  const past: { x: number; y: number }[] = [];
  const future: { x: number; y: number }[] = [];
  const candles: KlineCandle[] = [];
  for (let index = range.start; index <= range.end; index += 1) {
    const bar = bars[index];
    if (!bar?.candle) continue;
    const open = numeric(bar.candle.open);
    const close = numeric(bar.candle.close);
    const high = numeric(bar.candle.high);
    const low = numeric(bar.candle.low);
    if (open === null || close === null || high === null || low === null) continue;
    const x = xOf(index, range);
    const isFuture = index > cursor;
    (isFuture ? future : past).push({ x, y: yOf(close) });
    if (lineMode) continue;
    const bodyTop = Math.min(yOf(open), yOf(close));
    candles.push({
      index,
      x,
      bodyX: x - candleWidth / 2,
      bodyWidth: candleWidth,
      bodyTop,
      bodyHeight: Math.max(1.2, Math.abs(yOf(open) - yOf(close))),
      highY: yOf(high),
      lowY: yOf(low),
      up: close >= open,
      future: isFuture,
    });
  }

  const markers: Marker[] = [];
  for (const trade of trades) {
    if (trade.index > cursor) continue;
    if (trade.index < range.start || trade.index > range.end) continue;
    const candle = bars[trade.index]?.candle;
    if (!candle) continue;
    const high = numeric(candle.high);
    const low = numeric(candle.low);
    if (high === null || low === null) continue;
    markers.push({
      index: trade.index,
      x: xOf(trade.index, range),
      y: trade.side === "buy" ? yOf(low) + 10 : yOf(high) - 10,
      direction: trade.side,
    });
  }

  return {
    ...base,
    priceTicks,
    candles,
    pastLine: lineMode ? polyline(past) : "",
    futureLine: lineMode ? polyline(future) : "",
    markers,
  };
}

/** 累计收益区几何：与 K 线共用横向比例尺，纵向按窗口内极值伸缩。 */
export function equityGeometry(
  bars: ReplayBar[],
  cursor: number,
  zoom: number,
): EquityGeometry {
  const range = windowRange(bars.length, zoom, cursor);
  const clampedCursor = Math.min(Math.max(cursor, 0), Math.max(0, bars.length - 1));
  const cursorX = xOf(clampedCursor, range);
  const values: { index: number; x: number; value: number }[] = [];
  for (let index = range.start; index <= range.end; index += 1) {
    const value = numeric(bars[index]?.pnl);
    if (value === null) continue;
    values.push({ index, x: xOf(index, range), value });
  }
  const empty: EquityGeometry = {
    width: REPLAY_WIDTH,
    height: EQUITY_HEIGHT,
    range,
    pastLine: "",
    futureLine: "",
    low: 0,
    high: 0,
    lowLabel: "0",
    highLabel: "0",
    cursorX,
    cursorY: null,
    hasValues: false,
  };
  if (values.length === 0) return empty;

  const low = Math.min(...values.map((item) => item.value));
  const high = Math.max(...values.map((item) => item.value));
  const span = high - low;
  const plotHeight = EQUITY_HEIGHT - 30;
  const yOf = (value: number) =>
    12 + (1 - (span === 0 ? 0.5 : (value - low) / span)) * plotHeight;

  const past = values
    .filter((item) => item.index <= clampedCursor)
    .map((item) => ({ x: item.x, y: yOf(item.value) }));
  const future = values
    .filter((item) => item.index >= clampedCursor)
    .map((item) => ({ x: item.x, y: yOf(item.value) }));
  const atCursor = values.find((item) => item.index === clampedCursor);

  return {
    ...empty,
    pastLine: polyline(past),
    futureLine: polyline(future),
    low,
    high,
    lowLabel: low.toFixed(0),
    highLabel: high.toFixed(0),
    cursorY: atCursor === undefined ? null : yOf(atCursor.value),
    hasValues: true,
  };
}

export type FillRow = {
  key: string;
  index: number;
  time: string;
  side: "buy" | "sell";
  sideLabel: string;
  price: string;
  qty: string;
  amount: string;
  /** 一笔完整交易的盈亏：记在平仓行，开仓行为 null（那时还没算出来）。 */
  pnl: string | null;
  /** 一笔完整交易的手续费：同样记在平仓行，开仓行为 null（不摊一半冒充两笔）。 */
  fee: string | null;
  /** 光标之后（尚未发生）：整行暗色。 */
  future: boolean;
};

/**
 * 买卖表的行：每一笔成交一行，按时间轴顺序。
 *
 * 手续费与盈亏在库里是「一笔完整交易一行」，不是每一笔成交一行，所以只在平仓行显示，
 * 开仓行写「—」并在表脚注明口径——把整笔手续费平摊到两行会让两行都错。
 */
export function fillRows(
  bars: ReplayBar[],
  events: readonly BacktestReplayTrade[],
  trades: readonly BacktestTradeRow[],
  cursor: number,
): FillRow[] {
  const byTradeId = new Map(trades.map((trade) => [trade.trade_id, trade]));
  return events.map((event) => {
    const trade = byTradeId.get(event.trade_id);
    const settled = event.kind === "exit" ? trade : undefined;
    return {
      key: `${event.trade_id}-${event.kind}`,
      index: event.index,
      time: shortMoment(bars[event.index]?.time ?? ""),
      side: event.side,
      sideLabel: event.side === "buy" ? "买入" : "卖出",
      price: event.price,
      qty: event.qty,
      amount: event.amount,
      pnl: settled?.pnl ?? null,
      fee: settled?.fee ?? null,
      future: event.index > cursor,
    };
  });
}

/**
 * 回放点 + 该运行的 K 线 → 回放图的一行。
 *
 * 按 `time` 对齐而不是假设两个数组等长：接口的 K 线与回放点各自过滤过自己的缺口，
 * 下标对下标会把一根错位的行情画到另一根上。
 */
export function mergeReplayBars(
  candles: readonly BacktestChartCandle[],
  points: readonly Pick<BacktestReplayPoint, "index" | "time" | "cumulative_pnl">[],
): ReplayBar[] {
  const byTime = new Map(candles.map((candle) => [candle.time, candle]));
  return points.map((point) => ({
    index: point.index,
    time: point.time,
    pnl: point.cumulative_pnl,
    candle: byTime.get(point.time) ?? null,
  }));
}

/** UTC 时刻 → 「11-05 00:00」；只裁字符串，不换时区。 */
export function shortMoment(iso: string): string {
  return iso.slice(0, 16).replace("T", " ");
}

/** `?runs=a,b,c` → 运行标识数组；空串、重复项都丢掉，顺序保持。 */
export function parseRunIds(raw: string | null | undefined): string[] {
  if (raw === null || raw === undefined) return [];
  return [
    ...new Set(
      raw
        .split(",")
        .map((value) => value.trim())
        .filter((value) => value !== ""),
    ),
  ];
}

/** 回放页的地址：一批运行标识按顺序拼成一个查询参数。 */
export function replayHref(runIds: readonly string[]): string {
  return `/backtests/replay?runs=${runIds.map((runId) => encodeURIComponent(runId)).join(",")}`;
}

/** 窗口在整段序列里的位置文案：「显示第 12–41 根（共 365）」。 */
export function windowLabel(range: WindowRange, total: number): string {
  if (total === 0) return "没有可回放的 K 线";
  return `显示第 ${range.start + 1}–${range.end + 1} 根（共 ${total}）`;
}
