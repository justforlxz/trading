/**
 * 设置页的输入文本与接口字段之间的转换。
 *
 * “订阅标的”在界面上是逗号分隔的一行文本，接口里是字符串数组。输入过程必须保留
 * 用户原始文本（包括刚键入、尚未写完的逗号），否则逐项键入时逗号会被立刻过滤掉。
 * 因此解析只在保存时发生，页面拿到的是纯函数结果。
 *
 * 通知分组在接口里是嵌套的（`channels` / `subscriptions` / `telegram.chat_id` /
 * `webhook.url`），界面上是三个通道开关、三组类型复选框与两条接收方输入。草稿因此
 * 拍平成「开关、按通道的订阅、两条接收方」，保存时再由 `notificationsPatch` 组装回
 * 接口形状：这样切换某个通道开关、改某一组订阅都不会顺手覆盖另一个通道的配置。
 *
 * 宏观分组同理：界面上只有「VIX 的分钟级 provider」一个可写项，草稿只存这一项，
 * 保存时由 `macroPatch` 组装成 `data_sources.macro.series.vix.minute`；其它序列与调度
 * 周期不在页面上改，也就不会被顺手覆盖。
 *
 * 美股分组有两个可写项：`provider`（换实现）与 `symbols`（首页要显示哪些美股指数）。
 * 标的清单与订阅标的同一套输入约定——草稿里保留用户原文，保存时才拆分。
 */

import type {
  DisplaySettings,
  ExecutionSettings,
  NotificationSettings,
  NotificationSettingsUpdate,
  RiskDefaults,
  SettingsResponse,
  SettingsUpdateRequest,
} from "./api";

/** 契约为宏观序列覆盖生成的写入形状；provider 名是枚举，不是任意字符串。 */
export type MacroSeriesUpdate = NonNullable<
  NonNullable<NonNullable<SettingsUpdateRequest["data_sources"]>["macro"]>["series"]
>[string];

/** 三个可订阅的通道；接口里 `subscriptions` 的三个键与之一一对应。 */
export type NotificationChannelKey = "browser" | "telegram" | "webhook";

/** 一个通道的订阅草稿：类型清单 + 最低严重度，与界面上的一组复选框一一对应。 */
export type ChannelSubscriptionDraft = {
  types: string[];
  minSeverity: string;
};

/** 通知分组在草稿里的扁平形状：开关、站点地址、按通道的订阅、接收方各自一块。 */
export type NotificationDraft = {
  channels: string[];
  baseUrl: string;
  subscriptions: Record<string, ChannelSubscriptionDraft>;
  telegramChatId: string;
  webhookUrl: string;
};

/** 宏观分组在草稿里只有一项：VIX 的分钟级取数 provider。 */
export type MacroDraft = {
  vixMinute: string;
};

/** 美股分组的写入形状；provider 名是枚举，不是任意字符串。 */
export type EquityProviderName = NonNullable<
  NonNullable<SettingsUpdateRequest["data_sources"]>["equity"]
>["provider"];

/** 美股分组在草稿里的两项：provider 是枚举，标的清单是逗号分隔的原文。 */
export type EquityDraft = {
  provider: string;
  symbols: string;
};

/** 设置页的草稿：只放可编辑字段，订阅标的原文由页面单独持有。 */
export type SettingsDraft = {
  display: DisplaySettings;
  risk_defaults: RiskDefaults;
  execution: ExecutionSettings;
  notifications: NotificationDraft;
  macro: MacroDraft;
  equity: EquityDraft;
};

/** 可选的两个 VIX 分钟级 provider；标签写明它实际提供什么粒度。 */
export const VIX_MINUTE_PROVIDERS: readonly { value: string; label: string }[] = [
  { value: "yahoo", label: "Yahoo（分钟级）" },
  { value: "cboe", label: "CBOE（日结 CSV）" },
];

/** 可选的美股 provider；标签写明它实际提供什么粒度、是不是延迟行情。 */
export const EQUITY_PROVIDERS: readonly { value: string; label: string }[] = [
  { value: "yahoo", label: "Yahoo（分钟级，延迟 15 分钟）" },
  { value: "stooq", label: "Stooq（日线，延迟，备用）" },
];

export function toEquityDraft(
  equity: SettingsResponse["data_sources"]["equity"] | undefined,
): EquityDraft {
  return {
    provider: equity?.provider ?? "",
    symbols: (equity?.symbols ?? []).join(", "),
  };
}

/**
 * 草稿 → 美股分组的 PATCH 载荷。
 *
 * 两个子项都可缺省：provider 为空表示不改（不写空字符串覆盖配置），标的清单为空表示
 * 保持原值（后端不允许空清单，提交空数组只会换来一次 400）。
 */
export function equityPatch(
  draft: EquityDraft,
): NonNullable<NonNullable<SettingsUpdateRequest["data_sources"]>["equity"]> | null {
  const provider = draft.provider.trim();
  const symbols = parseInstruments(draft.symbols);
  const patch: { provider?: EquityProviderName; symbols?: string[] } = {};
  if (provider !== "") patch.provider = provider as EquityProviderName;
  if (symbols.length > 0) patch.symbols = symbols;
  return Object.keys(patch).length === 0 ? null : patch;
}

export function toMacroDraft(
  macro: SettingsResponse["data_sources"]["macro"],
): MacroDraft {
  return { vixMinute: macro?.series?.vix?.minute ?? "" };
}

/** 草稿 → 宏观分组的 PATCH 载荷；空值表示不修改（不写空字符串覆盖配置）。 */
export function macroPatch(draft: MacroDraft): { series: { vix: MacroSeriesUpdate } } | null {
  const minute = draft.vixMinute.trim();
  if (minute === "") return null;
  return {
    series: { vix: { minute: minute as MacroSeriesUpdate["minute"] } },
  };
}

/** 三个通道的固定顺序：界面按这个顺序排列开关。 */
export const NOTIFICATION_CHANNELS: readonly NotificationChannelKey[] = [
  "browser",
  "telegram",
  "webhook",
];

export function toSettingsDraft(settings: SettingsResponse): SettingsDraft {
  return {
    display: settings.display,
    risk_defaults: settings.risk_defaults,
    execution: settings.execution,
    notifications: toNotificationDraft(settings.notifications),
    macro: toMacroDraft(settings.data_sources.macro),
    equity: toEquityDraft(settings.data_sources.equity),
  };
}

/** 接口的通知分组 → 扁平草稿；缺项按「未配置」处理。 */
export function toNotificationDraft(
  notifications: Partial<NotificationSettings>,
): NotificationDraft {
  const subscriptions: Record<string, ChannelSubscriptionDraft> = {};
  for (const channel of NOTIFICATION_CHANNELS) {
    const entry = notifications.subscriptions?.[channel];
    subscriptions[channel] = {
      types: [...(entry?.types ?? [])],
      minSeverity: entry?.min_severity ?? "info",
    };
  }
  return {
    channels: [...(notifications.channels ?? [])],
    baseUrl: notifications.base_url ?? "",
    subscriptions,
    telegramChatId: notifications.telegram?.chat_id ?? "",
    webhookUrl: notifications.webhook?.url ?? "",
  };
}

/** 勾选/取消一个类型，保留该通道已有的顺序与最低严重度。 */
export function withSubscriptionType(
  subscriptions: Record<string, ChannelSubscriptionDraft>,
  channel: string,
  type: string,
  enabled: boolean,
): Record<string, ChannelSubscriptionDraft> {
  const current = subscriptions[channel] ?? { types: [], minSeverity: "info" };
  const rest = current.types.filter((item) => item !== type);
  return {
    ...subscriptions,
    [channel]: { ...current, types: enabled ? [...rest, type] : rest },
  };
}

/** 改一个通道的最低严重度。 */
export function withMinSeverity(
  subscriptions: Record<string, ChannelSubscriptionDraft>,
  channel: string,
  severity: string,
): Record<string, ChannelSubscriptionDraft> {
  const current = subscriptions[channel] ?? { types: [], minSeverity: "info" };
  return { ...subscriptions, [channel]: { ...current, minSeverity: severity } };
}

/**
 * 切换一个通道开关，保留其它通道的原有开关状态。
 *
 * 只按名字增删，不重排已有项：后端按提交顺序落库，顺序变了只是噪音。
 */
export function withChannel(
  channels: readonly string[],
  channel: string,
  enabled: boolean,
): string[] {
  const rest = channels.filter((item) => item !== channel);
  return enabled ? [...rest, channel] : rest;
}

/** 草稿 → 通知分组的 PATCH 载荷：五个子项一次给全，接收方为空表示清空。 */
export function notificationsPatch(draft: NotificationDraft): NotificationSettingsUpdate {
  const subscriptions: NonNullable<NotificationSettingsUpdate["subscriptions"]> = {};
  for (const channel of NOTIFICATION_CHANNELS) {
    const current = draft.subscriptions[channel] ?? { types: [], minSeverity: "info" };
    subscriptions[channel] = {
      types: [...current.types],
      min_severity: current.minSeverity as "info" | "warning" | "critical",
    };
  }
  return {
    channels: [...draft.channels],
    // 尾部斜杠由后端去掉再存；这里只去首尾空白，用户输入的原样交给它。
    base_url: draft.baseUrl.trim(),
    subscriptions,
    telegram: { chat_id: draft.telegramChatId.trim() },
    webhook: { url: draft.webhookUrl.trim() },
  };
}

/** 通道名的中文标签；未登记的通道名原样显示，不伪造解释。 */
export function channelLabel(channel: string): string {
  if (channel === "browser") return "浏览器";
  if (channel === "telegram") return "Telegram";
  if (channel === "webhook") return "Webhook";
  return channel;
}

/** 凭据状态：接口只给布尔，页面只能显示这两种说法。 */
export function credentialText(configured: boolean): string {
  return configured ? "已配置" : "未配置";
}

/** 接口返回的标的数组 → 输入框文本。 */
export function instrumentsToText(instruments: readonly string[]): string {
  return instruments.join(", ");
}

/** 输入框文本 → 标的数组；只去掉空白项，不改变用户键入的其它内容。 */
export function parseInstruments(text: string): string[] {
  return text
    .split(",")
    .map((item) => item.trim())
    .filter((item) => item !== "");
}
