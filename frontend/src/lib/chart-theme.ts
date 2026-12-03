/**
 * 图表配色：把 `index.css` 的 CSS 变量换成 `lightweight-charts` 认得的颜色。
 *
 * `lightweight-charts` 的解析器只认 hex / rgb / rgba，不认 `hsl()`：项目的变量是
 * `240 4% 46%` 这种 HSL 三段值，拼成 `hsl(...)` 传进去会抛 `Cannot parse color`，
 * 整个图表白屏（canvas 都不生成）。所以变量值必须先在这里转成 hex。
 */

/** `index.css` 里的变量值，形如 `240 4% 46%`。 */
export type ChartTokens = {
  card: string;
  foreground: string;
  mutedForeground: string;
  muted: string;
  border: string;
  ring: string;
};

/**
 * 不随主题变化的固定调色板：涨跌绿红与两条均线。
 *
 * 取值与界面里的 Tailwind 色板同源（emerald-500 / rose-500 / sky-500 / amber-500），
 * 图例色块用的就是同一组，切换主题时不跟着变。
 */
export const SERIES_COLORS = {
  up: "#10b981",
  down: "#f43f5e",
  ma20: "#0ea5e9",
  ma60: "#f59e0b",
  /** RSI 曲线与布林带：与涨跌、两条均线都不撞色。 */
  pane: "#8b5cf6",
  /** 持仓成本线：与最新价（前景色）、20 日高低（均线色）都区分得开。 */
  cost: "#14b8a6",
} as const;

export type ChartPalette = {
  background: string;
  text: string;
  grid: string;
  crosshair: string;
  crosshairLabel: string;
  border: string;
  up: string;
  down: string;
  volumeUp: string;
  volumeDown: string;
  volumeMa: string;
  ma20: string;
  ma60: string;
  lastPrice: string;
  high20: string;
  low20: string;
  /** 副图（RSI）曲线。 */
  paneLine: string;
  /** MACD 的 DIF / DEA 与柱：共用均线色与涨跌色，副图与主图同一套语义。 */
  macd: string;
  macdSignal: string;
  /** 布林带的上/中/下轨。 */
  bollingerUpper: string;
  bollingerMiddle: string;
  bollingerLower: string;
  /** 副图里的参考线（RSI 的 30 / 70）：跟着主题前景色走，暗色下也看得见。 */
  reference: string;
  /** 主图上的持仓成本线。 */
  cost: string;
};

const FALLBACK_COLOR = "#888888";
const NUMBER_PATTERN = /^-?\d+(?:\.\d+)?$/;

function channelToHex(value: number): string {
  const clamped = Math.min(1, Math.max(0, value));
  return Math.round(clamped * 255)
    .toString(16)
    .padStart(2, "0");
}


/**
 * `240 4% 46%` → `#71717a`。
 *
 * 认三种写法：空格分隔带 `%`（项目现状）、空格分隔不带 `%`、逗号分隔。
 * 解析不出来时返回 `fallback`，让图表退化成灰色而不是整块白屏。
 */
export function hslTripletToHex(value: string, fallback = FALLBACK_COLOR): string {
  const parts = value
    .replace(/[%]/g, "")
    .split(/[\s,]+/)
    .filter((part) => part !== "");

  if (parts.length !== 3) return fallback;
  if (!parts.every((part) => NUMBER_PATTERN.test(part))) return fallback;

  const [hue, saturation, lightness] = parts.map(Number);
  const h = (((hue % 360) + 360) % 360) / 360;
  const s = Math.min(1, Math.max(0, saturation / 100));
  const l = Math.min(1, Math.max(0, lightness / 100));

  // HSL → RGB 的标准写法：q 为色度最饱和的通道，p 为对侧通道。
  const q = l < 0.5 ? l * (1 + s) : l + s - l * s;
  const p = 2 * l - q;
  const hueToChannel = (t: number): number => {
    let x = t;
    if (x < 0) x += 1;
    if (x > 1) x -= 1;
    if (x < 1 / 6) return p + (q - p) * 6 * x;
    if (x < 1 / 2) return q;
    if (x < 2 / 3) return p + (q - p) * (2 / 3 - x) * 6;
    return p;
  };

  return `#${channelToHex(hueToChannel(h + 1 / 3))}${channelToHex(hueToChannel(h))}${channelToHex(
    hueToChannel(h - 1 / 3),
  )}`;
}

/** hex → `rgba(...)`，用于成交量柱、缺口带这类需要半透明的地方。 */
export function withAlpha(hex: string, alpha: number): string {
  const body = hex.replace("#", "");
  if (!/^[0-9a-fA-F]{6}$/.test(body)) return hex;
  const red = Number.parseInt(body.slice(0, 2), 16);
  const green = Number.parseInt(body.slice(2, 4), 16);
  const blue = Number.parseInt(body.slice(4, 6), 16);
  return `rgba(${red}, ${green}, ${blue}, ${alpha})`;
}

/** CSS 变量 → 图表配色；所有输出都是 hex 或 rgba。 */
export function chartPalette(tokens: ChartTokens): ChartPalette {
  const background = hslTripletToHex(tokens.card);
  const text = hslTripletToHex(tokens.mutedForeground);
  const grid = hslTripletToHex(tokens.border);
  const crosshair = hslTripletToHex(tokens.ring);
  const crosshairLabel = hslTripletToHex(tokens.muted);
  const border = hslTripletToHex(tokens.border);
  const lastPrice = hslTripletToHex(tokens.foreground);

  return {
    background,
    text,
    grid,
    crosshair,
    crosshairLabel,
    border,
    up: SERIES_COLORS.up,
    down: SERIES_COLORS.down,
    volumeUp: withAlpha(SERIES_COLORS.up, 0.45),
    volumeDown: withAlpha(SERIES_COLORS.down, 0.45),
    volumeMa: withAlpha(text, 0.9),
    ma20: SERIES_COLORS.ma20,
    ma60: SERIES_COLORS.ma60,
    lastPrice,
    high20: SERIES_COLORS.ma60,
    low20: SERIES_COLORS.ma20,
    paneLine: SERIES_COLORS.pane,
    macd: SERIES_COLORS.ma20,
    macdSignal: SERIES_COLORS.ma60,
    bollingerUpper: withAlpha(SERIES_COLORS.pane, 0.55),
    bollingerMiddle: SERIES_COLORS.pane,
    bollingerLower: withAlpha(SERIES_COLORS.pane, 0.55),
    reference: withAlpha(text, 0.45),
    cost: SERIES_COLORS.cost,
  };
}

/** 从 `<html>` 上读 CSS 变量；主题切换后重新调用即得到新配色。 */
export function readChartTokens(): ChartTokens {
  const styles = getComputedStyle(document.documentElement);
  const read = (name: string) => styles.getPropertyValue(name).trim();
  return {
    card: read("--card"),
    foreground: read("--foreground"),
    mutedForeground: read("--muted-foreground"),
    muted: read("--muted"),
    border: read("--border"),
    ring: read("--ring"),
  };
}

/** 当前主题下的图表配色。 */
export function readChartPalette(): ChartPalette {
  return chartPalette(readChartTokens());
}
