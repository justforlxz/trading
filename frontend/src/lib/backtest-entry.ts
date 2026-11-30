/**
 * 回测入口的纯计算：区间档位、区间对应的周期建议、回填成本文案与标的可用性标注。
 *
 * 这里不取数：回填根数、上游请求次数与「最早可用时间」全部来自
 * `POST /api/backtests/candle-plans`，本模块只把这些值整理成可读文案。唯一的外推是
 * 「预计多少秒」——按每次上游往返估算，页面把它写成「预计」，不当成承诺。
 */

import type { CandleBackfillInstrument, CandleBackfillPlan } from "./api";

/** 回填计划使用的周期；与接口的 `bar` 同源，不另建一套枚举。 */
export type BackfillBar = CandleBackfillPlan["bar"];

export type RangeKey = "1d" | "7d" | "1m" | "6m" | "1y";

export type RangePreset = { key: RangeKey; label: string; days: number };

/** 五个固定区间；`days` 是「含首含尾」的天数，与后端的业务日期区间口径一致。 */
export const RANGE_PRESETS: readonly RangePreset[] = [
  { key: "1d", label: "1 天", days: 1 },
  { key: "7d", label: "7 天", days: 7 },
  { key: "1m", label: "1 月", days: 30 },
  { key: "6m", label: "半年", days: 180 },
  { key: "1y", label: "1 年", days: 365 },
];

/** 可手动选择的周期；顺序由粗到细的反向排列，与周期长度递增一致。 */
export const BAR_CHOICES: readonly { value: BackfillBar; label: string }[] = [
  { value: "1m", label: "1 分钟" },
  { value: "5m", label: "5 分钟" },
  { value: "15m", label: "15 分钟" },
  { value: "1h", label: "1 小时" },
  { value: "4h", label: "4 小时" },
  { value: "1d", label: "1 天" },
];

/**
 * 每次上游往返的估算耗时（秒）：一页 100 根，含网络往返与写库。
 *
 * 只用来填「预计 M 秒」。取值偏保守，因为把成本说小、让用户等一个没算过的时间，
 * 比说大一点更糟。
 */
export const SECONDS_PER_REQUEST = 0.6;

const DAY_MS = 86_400_000;
const MAX_DAYS = 3650;

/** 把用户输入的天数收进 [1, 3650]：0、负数、NaN 都当成 1 天，不抛错打断输入。 */
export function normaliseDays(days: number): number {
  if (!Number.isFinite(days)) return 1;
  return Math.min(MAX_DAYS, Math.max(1, Math.floor(days)));
}

/** 区间天数 → 周期建议：1 天→1m、7 天→15m、1 月→1h、半年→4h、1 年→1d。 */
export function recommendedBar(days: number): BackfillBar {
  const span = normaliseDays(days);
  if (span <= 2) return "1m";
  if (span <= 14) return "15m";
  if (span <= 60) return "1h";
  if (span <= 180) return "4h";
  return "1d";
}

/**
 * 含首含尾的 N 天区间。
 *
 * `today` 由调用方给出（浏览器时钟），本函数不读时钟，同一份输入必然得到同一份
 * 区间，便于断言。1 天就是今天一天，不是「今天往前数一天」。
 */
export function rangeWindow(days: number, today: Date): { startDate: string; endDate: string } {
  const span = normaliseDays(days);
  const end = new Date(`${isoDate(today)}T00:00:00Z`);
  const start = new Date(end.getTime() - (span - 1) * DAY_MS);
  return { startDate: isoDate(start), endDate: isoDate(end) };
}

function isoDate(value: Date): string {
  return value.toISOString().slice(0, 10);
}


/** 回填请求次数 → 预计秒数；没有要补的根数时是 0，不是「至少 1 秒」。 */
export function estimateBackfillSeconds(requests: number): number {
  if (!Number.isFinite(requests) || requests <= 0) return 0;
  return Math.max(1, Math.ceil(requests * SECONDS_PER_REQUEST));
}

export type PlanSummary = { bars: number; requests: number; seconds: number };

/** 一次回填计划的成本摘要；三个数都来自接口，只有秒数是估算。 */
export function planSummary(plan: CandleBackfillPlan): PlanSummary {
  return {
    bars: plan.total_bars,
    requests: plan.total_requests,
    seconds: estimateBackfillSeconds(plan.total_requests),
  };
}

/** 「需回填 N 根 / 预计 M 秒」；没有缺口时明确说不用补，而不是写「需回填 0 根」。 */
export function planCostText(summary: PlanSummary): string {
  if (summary.bars === 0) return "数据齐全，无需回填";
  return `需回填 ${summary.bars} 根 / 预计 ${summary.seconds} 秒`;
}

/** 一个标的在入口处的数据标注：够用就说够用，不够就说缺多少与最早可用时间。 */
export function availabilityNote(item: CandleBackfillInstrument): string {
  if (item.bars_needed === 0) return "数据齐全";
  if (item.earliest_available === null || item.earliest_available === undefined) return "无数据";
  return `缺 ${item.bars_needed} 根 · 最早 ${shortDate(item.earliest_available)}`;
}

/** UTC 时刻 → 「11-17」；只裁字符串，不换时区。 */
export function shortDate(iso: string): string {
  return iso.slice(5, 10);
}

/**
 * 一批标的共用的数据源。
 *
 * 一次回测只允许一个数据源，而计划的每个标的自带**按类别解析后**的来源：选中的标的
 * 跨现货与永续时没有共同来源，返回 null，由页面明确拒绝，而不是替用户挑一个。
 */
export function sharedDataSource(
  plan: CandleBackfillPlan,
): CandleBackfillPlan["data_source"] | null {
  const sources = new Set(plan.items.map((item) => item.data_source));
  return sources.size === 1 ? [...sources][0] : null;
}

/** 计划里某个标的的那一项；不在计划里时返回 null（不猜、不补）。 */
export function planItemOf(
  plan: CandleBackfillPlan,
  instId: string,
): CandleBackfillInstrument | null {
  return plan.items.find((item) => item.inst_id === instId) ?? null;
}
