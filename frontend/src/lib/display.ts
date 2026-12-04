/**
 * 展示层格式化。
 *
 * 契约里的数值都是十进制字符串，页面**原样呈现**，这里只补正负号与配色，
 * 不对数值做业务派生。收益率按百分比显示属于展示单位的换算：契约里 0.05 表示 5%，
 * 页面显示 +5%，数值本身仍由后端计算。
 */

import type { components } from "../api/types";

export type InstType = components["schemas"]["InstrumentInfo"]["inst_type"];
export type AssetType = components["schemas"]["InstrumentInfo"]["asset_type"];
export type SignalAction = components["schemas"]["Signal"]["action"];

const ASSET_TYPE_LABELS: Record<AssetType, string> = {
  tokenized_equity: "代币化股票",
  crypto: "加密资产",
  commodity_token: "代币化商品",
  unknown: "未知资产类型",
};

export function assetTypeLabel(assetType: AssetType): string {
  return ASSET_TYPE_LABELS[assetType];
}

/** 契约用 SPOT / SWAP，页面对用户展示 SPOT / PERP。 */
export function instTypeLabel(instType: InstType): "SPOT" | "PERP" {
  return instType === "SWAP" ? "PERP" : "SPOT";
}

/** 按数值正负补 `+`，负号沿用契约原值。 */
export function signedValue(value: string): string {
  return value.trim().startsWith("-") ? value : `+${value}`;
}

/** 涨跌额按价格自身的小数位数显示，避免低价标的被四舍五入成 +0.00。 */
export function priceChangeValue(change: string, price: string | null | undefined): string {
  const number = Number(change);
  if (!Number.isFinite(number)) return change;
  const decimalsOf = (value: string | null | undefined) =>
    value?.includes(".") ? value.split(".")[1].length : 0;
  const places = Math.min(Math.max(decimalsOf(price), 2), 8);
  const [whole, fraction = ""] = number.toFixed(places).split(".");
  const trimmed = fraction.replace(/0+$/, "").padEnd(2, "0");
  return signedValue(`${whole}.${trimmed}`);
}

export function signedTone(value: string): string {
  const trimmed = value.trim();
  if (trimmed.startsWith("-")) return "text-rose-600 dark:text-rose-400";
  if (Number(trimmed) === 0) return "text-muted-foreground";
  return "text-emerald-600 dark:text-emerald-400";
}

/** 把契约里的比率（0.05 表示 5%）显示成百分比，并补上正号。 */
export function percentValue(value: string): string {
  const number = Number(value);
  if (!Number.isFinite(number)) return value;
  const percent = (number * 100).toFixed(2).replace(/\.?0+$/, "");
  return percent.startsWith("-") ? `${percent}%` : `+${percent}%`;
}

export function signalTone(action: SignalAction): string {
  if (action === "BUY") return "border-emerald-600/40 text-emerald-600 dark:text-emerald-400";
  if (action === "SELL") return "border-rose-600/40 text-rose-600 dark:text-rose-400";
  return "text-muted-foreground";
}

/**
 * 涨跌文字的成对配色：浅色用 700 档。
 *
 * `signedTone` 的 600 档在白卡片上实测只有 3.77（emerald-600），正文与小字都达不到
 * 4.5:1；详情页这些数值紧挨着正文，因此登记一档 700。
 */
export function textTone(value: string | null | undefined): string {
  if (value == null) return "text-muted-foreground";
  const trimmed = value.trim();
  if (trimmed.startsWith("-")) return "text-rose-700 dark:text-rose-400";
  if (Number(trimmed) === 0) return "text-muted-foreground";
  return "text-emerald-700 dark:text-emerald-400";
}

/** 后端时间戳是 UTC；界面统一按北京时间显示。 */
export function formatBeijingTime(iso: string, withTime = true): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  const parts = new Intl.DateTimeFormat("zh-CN", {
    timeZone: "Asia/Shanghai",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    ...(withTime ? { hour: "2-digit", minute: "2-digit", hour12: false } : {}),
  }).formatToParts(date);
  const pick = (type: Intl.DateTimeFormatPartTypes) =>
    parts.find((part) => part.type === type)?.value ?? "";
  const day = `${pick("year")}-${pick("month")}-${pick("day")}`;
  return withTime ? `${day} ${pick("hour")}:${pick("minute")}` : day;
}

const pad2 = (value: number): string => String(value).padStart(2, "0");

/**
 * 详情页 AI 建议按 UTC 显示（与 MKACG-1033 的图表读数同一口径）。
 *
 * 只换时区，不改数据：入参是后端 `as_of` / `generated_at` 的 ISO 字符串。
 */
export function formatUtcTime(iso: string, withTime = true): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  const day = `${date.getUTCFullYear()}-${pad2(date.getUTCMonth() + 1)}-${pad2(date.getUTCDate())}`;
  return withTime ? `${day} ${pad2(date.getUTCHours())}:${pad2(date.getUTCMinutes())}` : day;
}

/** 只要 UTC 的「时:分」，用于建议卡右上角的时间戳。 */
export function utcClock(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  return `${pad2(date.getUTCHours())}:${pad2(date.getUTCMinutes())}`;
}


/** 数值缺省文案；与详情页各表的「未生成」保持同一个词。 */
export const DISPLAY_MISSING = "未生成";

/** 只做显示精度，数值本身原样来自后端；缺值写「未生成」，不写 0。 */
export function numberText(
  value: string | null | undefined,
  places = 2,
  fallback = DISPLAY_MISSING,
): string {
  if (value == null) return fallback;
  const number = Number(value);
  if (!Number.isFinite(number)) return value;
  return number.toFixed(places);
}

/** 只做显示精度与正负号；比率字段本身已是百分数（`-27.65` 表示 -27.65%）。 */
export function percentText(
  value: string | null | undefined,
  fallback = DISPLAY_MISSING,
): string {
  if (value == null) return fallback;
  const number = Number(value);
  if (!Number.isFinite(number)) return value;
  return `${signedValue(number.toFixed(2))}%`;
}
