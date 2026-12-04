/**
 * 详情页 AI 建议卡的展示口径。
 *
 * 这里只翻译文案、拼算式：入场区间该不该动手由服务端的 `entry_status` 决定，
 * 页面不比较价格、不自己得出结论。价位、情绪分、置信度都原样来自 `/advice`。
 */

import type {
  AdviceAction,
  AdviceContext,
  AdviceEntryStatus,
  AdviceSentiment,
  InstrumentAdviceResponse,
} from "./api";
import { utcClock } from "./display";

/** 动作徽标的中文：六种 `action` 各一个词，不合并、不改写。 */
export const ADVICE_ACTION_LABELS: Record<AdviceAction, string> = {
  open_long: "开多",
  open_short: "开空",
  add: "加仓",
  reduce: "减仓",
  close: "平仓",
  hold: "观望",
};

/** 动作徽标的成对配色；与 `design.md` §4 的状态色一致，浅色都用 700 档保证对比度。 */
export const ADVICE_ACTION_TONES: Record<AdviceAction, string> = {
  open_long: "border-emerald-600/40 bg-emerald-500/10 text-emerald-700 dark:text-emerald-400",
  add: "border-emerald-600/40 bg-emerald-500/10 text-emerald-700 dark:text-emerald-400",
  open_short: "border-rose-600/40 bg-rose-500/10 text-rose-700 dark:text-rose-400",
  close: "border-rose-600/40 bg-rose-500/10 text-rose-700 dark:text-rose-400",
  reduce: "border-amber-600/40 bg-amber-500/10 text-amber-700 dark:text-amber-400",
  hold: "border-border text-muted-foreground",
};

export const ADVICE_SENTIMENT_LABELS: Record<AdviceSentiment, string> = {
  bullish: "偏多",
  neutral: "中性",
  bearish: "偏空",
};

/** 情绪徽标的色调：偏多绿、偏空红、中性灰。 */
export const ADVICE_SENTIMENT_TONES: Record<AdviceSentiment, string> = {
  bullish: "text-emerald-700 dark:text-emerald-400",
  neutral: "text-muted-foreground",
  bearish: "text-rose-700 dark:text-rose-400",
};

export function adviceActionLabel(action: AdviceAction): string {
  return ADVICE_ACTION_LABELS[action];
}

export function adviceActionTone(action: AdviceAction): string {
  return ADVICE_ACTION_TONES[action];
}

/**
 * 入场区间判定的那一行提示。
 *
 * 四种 `entry_status` 各对应一句话；价格只作为事实展示，判定不由前端重算。
 */
export function adviceEntryHint(
  status: AdviceEntryStatus,
  context: AdviceContext | null | undefined,
  entryLow: string | null | undefined,
  entryHigh: string | null | undefined,
): string {
  const price = context?.last ?? "—";
  if (status === "in_range") {
    return `当前 ${price} 在入场区间内 · 可按计划执行`;
  }
  if (status === "above") {
    return `当前 ${price} 高于入场区间上沿 ${entryHigh ?? "—"} · 追高有风险`;
  }
  if (status === "below") {
    return `当前 ${price} 低于入场区间下沿 ${entryLow ?? "—"} · 等回落到区间内再动手`;
  }
  return "模型没有给出入场区间 · 自行判断";
}

/** 置信度是 0~1 的比率，显示成整数百分比，不补正负号。 */
export function confidenceText(value: string | null | undefined): string | null {
  if (value == null || value.trim() === "") return null;
  const number = Number(value);
  if (!Number.isFinite(number)) return null;
  return `${Math.round(number * 100)}%`;
}

/**
 * 盈亏比：后端算好的「报酬 / 风险」，这里只把小数显示成 `1:1.6`。
 *
 * 前端不做派生计算（`AGENTS.md` §6）：入场区间中点、方向、风险与报酬都由
 * `/advice` 的 `risk_reward` 给出；缺值显示「—」，不自己补算。
 */
export function riskRewardText(value: string | null | undefined): string {
  if (value == null || value.trim() === "") return "—";
  const number = Number(value);
  if (!Number.isFinite(number)) return value;
  return `1:${number.toFixed(1)}`;
}

/**
 * 右上角时间戳：刷新中显示进度，否则显示 UTC 时刻与这次分析的耗时。
 *
 * 进度文案与原型一致，耗时取接口的 `elapsed_ms`，不用前端计时。
 */
export function adviceStampText(
  refreshing: boolean,
  generatedAt: string | null | undefined,
  elapsedMs: number | null | undefined,
): string {
  if (refreshing) return "分析中… 约 8 秒";
  if (!generatedAt) return "—";
  const clock = utcClock(generatedAt);
  if (elapsedMs == null || !Number.isFinite(elapsedMs)) return clock;
  return `${clock} · ${(elapsedMs / 1000).toFixed(1)}s`;
}

/** 「已持 0.63 · 成本 38.06」：成本来自持仓卡，取不到时只写数量。 */
export function advicePositionText(
  context: AdviceContext | null | undefined,
  positionCost: string | null | undefined,
): string | null {
  if (context == null || context.position_side === "flat") return null;
  const qty = context.position_qty;
  if (qty == null || qty === "" || qty === "--") return null;
  return positionCost ? `已持 ${qty} · 成本 ${positionCost}` : `已持 ${qty}`;
}
/** 入场区间：两端都有写区间，只有一端就写单个价位，都没有写「未给区间」。 */
export function entryRangeText(
  entryLow: string | null | undefined,
  entryHigh: string | null | undefined,
): string {
  if (entryLow && entryHigh) return `${entryLow}–${entryHigh}`;
  return entryLow ?? entryHigh ?? "未给区间";
}


/** 建议卡的三种展示态：兜底态不渲染半截数据。 */
export type AdviceCardState =
  | { kind: "loading" }
  | { kind: "error"; message: string }
  | { kind: "ready"; response: InstrumentAdviceResponse };
