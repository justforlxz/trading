/**
 * 自选异动规则的纯函数：标签、草稿 ↔ 模板/覆盖的换算、覆盖差异。
 *
 * 这里不取数、不算阈值：ATR 等价幅度、阈值百分比与就绪状态都由后端给出
 * （`/api/notify-rules/status`），前端只负责把用户的编辑动作算成一份新的规则文档，
 * 或者把接口字段变成可读文案。
 *
 * 覆盖语义（与后端 `app.alerts.notify_rules` 同一条）：`overrides[标的]` 里的
 * 同一 `template_id` **只替换给出的键**，没给出的键继续继承模板。因此「改一个标的的
 * 阈值」只写差出来的那些键，模板以后改了别的字段，这个标的仍然跟着变。
 */

import type { NotifyRuleStatusRow, NotifyRuleTemplate, NotifyRulesResponse } from "./api";

export type NotifyRulesDocument = NotifyRulesResponse;

export const KIND_OPTIONS: ReadonlyArray<{ value: string; label: string }> = [
  { value: "change_pct", label: "涨跌幅" },
  { value: "amplitude", label: "振幅" },
];

export const PERIOD_OPTIONS: readonly string[] = ["5m", "15m", "1h", "4h", "1d"];

export const DIRECTION_OPTIONS: ReadonlyArray<{ value: string; label: string }> = [
  { value: "both", label: "双向" },
  { value: "up", label: "仅上涨" },
  { value: "down", label: "仅下跌" },
];

export const THRESHOLD_MODE_OPTIONS: ReadonlyArray<{ value: string; label: string }> = [
  { value: "atr", label: "按 ATR 自动" },
  { value: "absolute", label: "手动填百分比" },
];

export const CHANNEL_OPTIONS: ReadonlyArray<{ value: string; label: string }> = [
  { value: "telegram", label: "Telegram" },
  { value: "browser", label: "浏览器" },
  { value: "webhook", label: "Webhook" },
];

const CHANNEL_LABELS: Record<string, string> = {
  telegram: "Telegram",
  browser: "浏览器",
  webhook: "Webhook",
};

export const GLOBAL_SCOPE = "global";

/** 弹窗里的可编辑值：数字一律以字符串承载，提交前由后端校验正数与范围。 */
export type RuleDraft = {
  scope: string;
  kind: string;
  period: string;
  direction: string;
  thresholdMode: string;
  atrMultiple: string;
  absolute: string;
  channels: string[];
  cooldownMinutes: string;
};

export const EMPTY_DOCUMENT: NotifyRulesDocument = {
  auto_threshold: true,
  atr_period: 20,
  atr_multiple: "1.5",
  templates: [],
  overrides: {},
};

/** 一条覆盖补丁：只带被覆盖的键，`template_id` 指向模板。 */
export type OverridePatch = {
  template_id: string;
} & Partial<Omit<NotifyRuleTemplate, "id">>;

export function defaultDraft(multiple = "1.5"): RuleDraft {
  return {
    scope: GLOBAL_SCOPE,
    kind: "change_pct",
    period: "5m",
    direction: "both",
    thresholdMode: "atr",
    atrMultiple: multiple,
    absolute: "3",
    channels: ["telegram", "browser"],
    cooldownMinutes: "10",
  };
}

export function kindLabel(kind: string): string {
  return KIND_OPTIONS.find((item) => item.value === kind)?.label ?? kind;
}

export function directionLabel(direction: string): string {
  return DIRECTION_OPTIONS.find((item) => item.value === direction)?.label ?? direction;
}

export function thresholdModeLabel(mode: string): string {
  return THRESHOLD_MODE_OPTIONS.find((item) => item.value === mode)?.label ?? mode;
}

export function channelText(channels: readonly string[]): string {
  if (channels.length === 0) return "无";
  return channels.map((channel) => CHANNEL_LABELS[channel] ?? channel).join(" · ");
}

/** 阈值的第一行：ATR 模式给「1.5 × ATR20」，手动模式给百分比。 */
export function thresholdText(row: NotifyRuleStatusRow, atrPeriod: number): string {
  if (row.threshold_mode === "atr") {
    const multiple = row.atr_multiple ?? "1.5";
    return `${multiple} × ATR${atrPeriod}`;
  }
  return row.absolute ? `${row.absolute}%` : "—";
}

/** 阈值的第二行：ATR 模式下换算出来的等价百分比，由后端算好。 */
export function thresholdEquivalent(row: NotifyRuleStatusRow): string | null {
  if (row.threshold_mode !== "atr") return null;
  if (row.threshold_state !== "ok" || !row.threshold_pct) return null;
  return `≈ ${row.threshold_pct}%`;
}

export function sourceLabel(row: NotifyRuleStatusRow): string {
  return row.source === "override" ? "覆盖" : "继承";
}

/** 阈值状态徽标：`ok` 不显示，另外两种各说各的原因。 */
export function thresholdStateText(state: string): string | null {
  if (state === "disabled") return "自动阈值已关闭";
  if (state === "no_atr") return "无法自动阈值";
  return null;
}

export function periodStateText(state: string): string {
  if (state === "waiting_close") return "等待收盘";
  if (state === "no_data") return "无该周期数据";
  if (state === "stale") return "数据滞后";
  return state;
}

export function atrStateText(state: string): string {
  return state === "no_daily" ? "无日线" : "正常";
}

export function templateById(
  document: NotifyRulesDocument,
  templateId: string,
): NotifyRuleTemplate | undefined {
  return document.templates.find((template) => template.id === templateId);
}

/** 读一条覆盖补丁：只认识契约里的键，其余忽略（后端已校验过，这里只做类型收窄）。 */
export function readOverride(entry: Record<string, unknown>): OverridePatch | null {
  const templateId = entry.template_id;
  if (typeof templateId !== "string" || templateId === "") return null;
  const patch: OverridePatch = { template_id: templateId };
  if (typeof entry.kind === "string") patch.kind = entry.kind;
  if (typeof entry.period === "string") patch.period = entry.period;
  if (typeof entry.direction === "string") patch.direction = entry.direction;
  if (typeof entry.threshold_mode === "string") patch.threshold_mode = entry.threshold_mode;
  if (typeof entry.atr_multiple === "string") patch.atr_multiple = entry.atr_multiple;
  if (typeof entry.absolute === "string") patch.absolute = entry.absolute;
  if (Array.isArray(entry.channels)) patch.channels = entry.channels.filter(isString);
  if (typeof entry.cooldown_minutes === "number") patch.cooldown_minutes = entry.cooldown_minutes;
  if (typeof entry.enabled === "boolean") patch.enabled = entry.enabled;
  return patch;
}

export function overridesFor(document: NotifyRulesDocument, instId: string): OverridePatch[] {
  const entries = document.overrides[instId] ?? [];
  return entries
    .map((entry) => readOverride(entry))
    .filter((patch): patch is OverridePatch => patch !== null);
}

/** 下一个可用的模板标识：`t1`、`t2`…；同名存在就往后跳。 */
export function nextTemplateId(document: NotifyRulesDocument): string {
  const used = new Set(document.templates.map((template) => template.id));
  let index = 1;
  while (used.has(`t${index}`)) index += 1;
  return `t${index}`;
}

export function draftFromTemplate(template: NotifyRuleTemplate): RuleDraft {
  return {
    scope: GLOBAL_SCOPE,
    kind: template.kind,
    period: template.period,
    direction: template.direction,
    thresholdMode: template.threshold_mode,
    atrMultiple: template.atr_multiple ?? "1.5",
    absolute: template.absolute ?? "3",
    channels: [...template.channels],
    cooldownMinutes: String(template.cooldown_minutes),
  };
}

export function draftFromRow(row: NotifyRuleStatusRow, atrMultiple: string): RuleDraft {
  return {
    scope: GLOBAL_SCOPE,
    kind: row.kind,
    period: row.period,
    direction: row.direction,
    thresholdMode: row.threshold_mode,
    atrMultiple: row.atr_multiple ?? atrMultiple,
    absolute: row.absolute ?? "3",
    channels: [...row.channels],
    cooldownMinutes: String(row.cooldown_minutes),
  };
}

function isString(value: unknown): value is string {
  return typeof value === "string";
}

/**
 * 草稿 → 模板字段（不含 `id` 与 `enabled`）。
 *
 * `atr_multiple` 与 `absolute` 两个都写：切到手动百分比时**不清空**倍数，切回 ATR
 * 时用户填过的数字还在。清空它等于把用户输入静默重置成默认值。
 */
export function templateFields(draft: RuleDraft): Omit<NotifyRuleTemplate, "id" | "enabled"> {
  return {
    kind: draft.kind,
    period: draft.period,
    direction: draft.direction,
    threshold_mode: draft.thresholdMode,
    atr_multiple: draft.atrMultiple.trim() || "1.5",
    absolute: draft.thresholdMode === "absolute" ? draft.absolute.trim() : null,
    channels: [...draft.channels],
    cooldown_minutes: Number(draft.cooldownMinutes) || 0,
  };
}

/**
 * 草稿与模板之间的差异：只保留改过的键，没改的继续继承。
 *
 * ATR 倍数的默认值来自模板；`absolute` 只在手动阈值时才比较，避免「ATR 模式下留着的
 * 旧百分比」被当成一处覆盖。
 */
export function overridePatch(
  template: NotifyRuleTemplate,
  draft: RuleDraft,
  extra: Partial<OverridePatch> = {},
): OverridePatch {
  const fields = templateFields(draft);
  const patch: OverridePatch = { template_id: template.id, ...extra };
  if (fields.kind !== template.kind) patch.kind = fields.kind;
  if (fields.period !== template.period) patch.period = fields.period;
  if (fields.direction !== template.direction) patch.direction = fields.direction;
  if (fields.threshold_mode !== template.threshold_mode) {
    patch.threshold_mode = fields.threshold_mode;
  }
  if (fields.threshold_mode === "atr" && fields.atr_multiple !== template.atr_multiple) {
    patch.atr_multiple = fields.atr_multiple;
  }
  if (fields.threshold_mode === "absolute" && fields.absolute !== template.absolute) {
    patch.absolute = fields.absolute;
  }
  if (fields.channels.join(",") !== template.channels.join(",")) {
    patch.channels = fields.channels;
  }
  if (fields.cooldown_minutes !== template.cooldown_minutes) {
    patch.cooldown_minutes = fields.cooldown_minutes;
  }
  return patch;
}

/** 写入一条覆盖：同一模板在该标的上只有一条，新的补丁替换旧的。 */
export function withOverride(
  document: NotifyRulesDocument,
  instId: string,
  patch: OverridePatch,
): NotifyRulesDocument {
  const entries = overridesFor(document, instId).filter(
    (entry) => entry.template_id !== patch.template_id,
  );
  const next = { ...document.overrides, [instId]: [...entries, patch] as Record<string, unknown>[] };
  return { ...document, overrides: next };
}

/** 删掉一条覆盖（「还原继承」）；该标的没有其它覆盖时整条键一起删掉。 */
export function withoutOverride(
  document: NotifyRulesDocument,
  instId: string,
  templateId: string,
): NotifyRulesDocument {
  const entries = overridesFor(document, instId).filter(
    (entry) => entry.template_id !== templateId,
  );
  const next: Record<string, Record<string, unknown>[]> = { ...document.overrides };
  if (entries.length === 0) {
    delete next[instId];
  } else {
    next[instId] = entries as Record<string, unknown>[];
  }
  return { ...document, overrides: next };
}

/** 新增规则：全局 = 一条模板；某标的 = 暂停的模板 + 该标的启用它的覆盖。 */
export function withNewRule(
  document: NotifyRulesDocument,
  draft: RuleDraft,
  instId?: string,
): NotifyRulesDocument {
  const id = nextTemplateId(document);
  const instrument = instId !== undefined && draft.scope !== GLOBAL_SCOPE;
  const template: NotifyRuleTemplate = {
    id,
    ...templateFields(draft),
    enabled: !instrument,
  };
  const added: NotifyRulesDocument = { ...document, templates: [...document.templates, template] };
  if (!instrument) return added;
  // 只在该标的上生效：模板默认暂停，用一条只翻 `enabled` 的覆盖把它在这个标的上打开。
  return withOverride(added, instId, { template_id: id, enabled: true });
}

/** 改一条规则：全局改模板本身；某标的写覆盖（只写差出来的键）。 */
export function withEditedRule(
  document: NotifyRulesDocument,
  templateId: string,
  draft: RuleDraft,
  instId?: string,
): NotifyRulesDocument {
  const template = templateById(document, templateId);
  if (template === undefined) return document;
  if (instId === undefined) {
    const templates = document.templates.map((item) =>
      item.id === templateId ? { ...item, ...templateFields(draft) } : item,
    );
    return { ...document, templates };
  }
  const patch = overridePatch(template, draft, draft.scope === GLOBAL_SCOPE ? {} : { enabled: true });
  return withOverride(document, instId, patch);
}

export function withTemplateEnabled(
  document: NotifyRulesDocument,
  templateId: string,
  enabled: boolean,
): NotifyRulesDocument {
  const templates = document.templates.map((template) =>
    template.id === templateId ? { ...template, enabled } : template,
  );
  return { ...document, templates };
}

/** 删掉模板，并把它在各标的上的覆盖一起清掉：留着指向不存在模板的覆盖会被后端拒绝。 */
export function withoutTemplate(
  document: NotifyRulesDocument,
  templateId: string,
): NotifyRulesDocument {
  const templates = document.templates.filter((template) => template.id !== templateId);
  const overrides: Record<string, Record<string, unknown>[]> = {};
  for (const instId of Object.keys(document.overrides)) {
    const kept = overridesFor(document, instId)
      .filter((entry) => entry.template_id !== templateId)
      .map((entry) => entry as Record<string, unknown>);
    if (kept.length > 0) overrides[instId] = kept;
  }
  return { ...document, templates, overrides };
}

/** 某标的的生效规则行（详情页表格），保持后端给模板的顺序。 */
export function rulesForInstrument(
  rows: readonly NotifyRuleStatusRow[],
  instId: string,
): NotifyRuleStatusRow[] {
  return rows.filter((row) => row.inst_id === instId);
}

/** 该标的的 ATR 行；没有就返回 `null`（界面按「无日线」显示）。 */
export function atrRowFor(
  instruments: readonly { inst_id: string }[],
  instId: string,
): { inst_id: string } | undefined {
  return instruments.find((row) => row.inst_id === instId);
}
