/**
 * 回测条件构造器的草稿模型与纯函数。
 *
 * 界面上的每一行条件都是这里的一个 `ConditionDraft`；提交前由 `validateDraft` 给出
 * 字段级错误，由 `buildRule` 拼成后端 `rule_json` 的契约形状。指标清单、参数默认值
 * 与输出列一律取自 `GET /api/indicators/conditions`，本模块不硬编码任何指标名。
 *
 * 指标计算不在这里发生：前端只负责把选择拼成规则，算法与校验都在后端。
 */

import type {
  ConditionCatalogResponse,
  ConditionIndicator,
  IndicatorParamSpec,
} from "./api";

/** 条件里的比较方式，与后端 `OPERATORS` 一一对应。 */
export type ConditionOperator = "lt" | "lte" | "gt" | "gte" | "cross_above" | "cross_below";

/** 一组条件之间的关系：全部满足 / 任一满足。 */
export type GroupLogic = "and" | "or";

/** 条件里的一个指标操作数：参数以输入框文本保存，提交时才转成数值。 */
export type IndicatorRef = {
  indicator: string;
  output: string;
  params: Record<string, string>;
};

/** 右值：常量，或另一个指标（例如「收盘价 大于 MA(20)」）。 */
export type RightOperand =
  | { kind: "value"; value: string }
  | ({ kind: "indicator" } & IndicatorRef);

export type ConditionDraft = {
  left: IndicatorRef;
  op: ConditionOperator;
  right: RightOperand;
};

export type GroupDraft = { logic: GroupLogic; rows: ConditionDraft[] };

/** 策略定义界面上与规则相关的全部输入；周期、方向等身份字段由表单自己保存。 */
export type StrategyRuleDraft = {
  entry: GroupDraft;
  exit: GroupDraft;
  takeProfitPct: string;
  stopLossPct: string;
  /** `null` 表示旧版本规则里没有这个字段，保存时原样不写，不替用户补默认值。 */
  reverseSignal: boolean | null;
  positionPct: string;
  /** 旧版本的仓位规则；保存时只覆盖 `weight`，其余字段（如 `max_positions`）沿用。 */
  positionSizingBase: Record<string, unknown> | null;
};

export type RuleMeta = { timeframe: string; direction: string };

export type BuiltRule = {
  rule: Record<string, unknown>;
  positionSizing: Record<string, unknown>;
};

export const OPERATOR_OPTIONS: ReadonlyArray<{ value: ConditionOperator; label: string }> = [
  { value: "lt", label: "小于" },
  { value: "lte", label: "小于等于" },
  { value: "gt", label: "大于" },
  { value: "gte", label: "大于等于" },
  { value: "cross_above", label: "上穿" },
  { value: "cross_below", label: "下穿" },
];

export const LOGIC_OPTIONS: ReadonlyArray<{ value: GroupLogic; label: string }> = [
  { value: "and", label: "全部满足" },
  { value: "or", label: "任一满足" },
];

/** 下拉里的一个可选项：一个指标的某一列输出。 */
export type IndicatorOption = {
  value: string;
  label: string;
  indicator: string;
  output: string;
};

const SEPARATOR = "::";

/** 选项值里同时带上指标与输出列，多输出指标因此能选到具体一列。 */
export function encodeIndicator(indicator: string, output: string): string {
  return `${indicator}${SEPARATOR}${output}`;
}

export function findIndicator(
  catalog: ConditionCatalogResponse,
  name: string,
): ConditionIndicator | undefined {
  return catalog.items.find((item) => item.indicator === name);
}

function defaultParamsText(specs: readonly IndicatorParamSpec[]): string {
  return specs.map((spec) => String(spec.default)).join(",");
}

/**
 * 指标下拉的全部选项：直接由清单生成，一个输出列一项。
 *
 * 单输出指标显示「RSI(14)」，多输出指标追加输出名（「MACD(12,26,9) · DIF」），
 * 这样左值能选到具体一列。标签里的参数只是默认值的展示，改参数不改标签。
 */
export function indicatorOptions(catalog: ConditionCatalogResponse): IndicatorOption[] {
  return catalog.items.flatMap((item) => {
    const base = defaultParamsText(item.params);
    const prefix = base === "" ? item.title : `${item.title}(${base})`;
    return item.outputs.map((output) => ({
      value: encodeIndicator(item.indicator, output.name),
      label: item.outputs.length > 1 ? `${prefix} · ${output.title}` : prefix,
      indicator: item.indicator,
      output: output.name,
    }));
  });
}

function defaultParams(item: ConditionIndicator): Record<string, string> {
  return Object.fromEntries(item.params.map((spec) => [spec.name, String(spec.default)]));
}

/** 按指标声明补齐参数：已有值优先，缺的用清单默认值。 */
export function paramsFor(
  item: ConditionIndicator,
  current: Record<string, string>,
): Record<string, string> {
  return Object.fromEntries(
    item.params.map((spec) => [spec.name, current[spec.name] ?? String(spec.default)]),
  );
}

/** 换指标或输出列时的新操作数：换指标用清单默认参数，只换输出列时保留已填参数。 */
export function refWithOption(
  catalog: ConditionCatalogResponse,
  current: IndicatorRef,
  option: IndicatorOption,
): IndicatorRef {
  const item = findIndicator(catalog, option.indicator);
  if (item === undefined) {
    return { indicator: option.indicator, output: option.output, params: {} };
  }
  const params =
    option.indicator === current.indicator
      ? paramsFor(item, current.params)
      : paramsFor(item, {});
  return { indicator: option.indicator, output: option.output, params };
}

/** 新建一行条件：左值取自清单选项，参数用清单默认值。 */
export function newCondition(
  catalog: ConditionCatalogResponse,
  option: IndicatorOption,
  op: ConditionOperator = "lt",
  value = "",
): ConditionDraft {
  const item = findIndicator(catalog, option.indicator);
  return {
    left: {
      indicator: option.indicator,
      output: option.output,
      params: item === undefined ? {} : defaultParams(item),
    },
    op,
    right: { kind: "value", value },
  };
}

/** 全新草稿：进场、出场各一行，指标取清单第一项，比较值留空等用户填。 */
export function defaultDraft(catalog: ConditionCatalogResponse): StrategyRuleDraft {
  const [option] = indicatorOptions(catalog);
  const rows = option === undefined ? [] : [newCondition(catalog, option)];
  const exitRows = option === undefined ? [] : [newCondition(catalog, option, "gt")];
  return {
    entry: { logic: "and", rows },
    exit: { logic: "or", rows: exitRows },
    takeProfitPct: "",
    stopLossPct: "",
    reverseSignal: true,
    positionPct: "10",
    positionSizingBase: null,
  };
}

/** 参数输入框文本 → 提交值：枚举字符串原样保留，数值按 kind 转成整数或浮点数。 */
function paramValue(spec: IndicatorParamSpec, text: string): number | string {
  const trimmed = text.trim();
  if (spec.kind === "string") return trimmed;
  const value = Number(trimmed);
  return spec.kind === "int" ? Math.trunc(value) : value;
}

function operandJson(
  catalog: ConditionCatalogResponse,
  ref: IndicatorRef,
): Record<string, unknown> {
  const item = findIndicator(catalog, ref.indicator);
  if (item === undefined) {
    return { indicator: ref.indicator, output: ref.output };
  }
  const params = Object.fromEntries(
    item.params.map((spec) => [
      spec.name,
      paramValue(spec, ref.params[spec.name] ?? String(spec.default)),
    ]),
  );
  return { indicator: item.indicator, output: ref.output, ...params };
}

function conditionJson(
  catalog: ConditionCatalogResponse,
  row: ConditionDraft,
): Record<string, unknown> {
  const right =
    row.right.kind === "value"
      ? { value: Number(row.right.value.trim()) }
      : operandJson(catalog, row.right);
  return { left: operandJson(catalog, row.left), op: row.op, right };
}

function groupJson(
  catalog: ConditionCatalogResponse,
  group: GroupDraft,
): Record<string, unknown> {
  return {
    logic: group.logic,
    conditions: group.rows.map((row) => conditionJson(catalog, row)),
  };
}

function optionalNumber(text: string): number | undefined {
  const trimmed = text.trim();
  return trimmed === "" ? undefined : Number(trimmed);
}

/**
 * 拼出提交体里的 `rule_json` 与 `position_sizing`。
 *
 * 两者必须一致：后端在同时收到顶层值与规则内嵌值时会逐字段比较。周期与方向也写进
 * 规则，与版本字段同源，读到规则本身就能回答「按什么周期、朝哪个方向」。
 */
export function buildRule(
  draft: StrategyRuleDraft,
  catalog: ConditionCatalogResponse,
  meta: RuleMeta,
): BuiltRule {
  const weight = Number((Number(draft.positionPct) / 100).toFixed(8));
  const base = draft.positionSizingBase ?? {};
  const declaredType = base["type"];
  const positionSizing: Record<string, unknown> = {
    ...base,
    type: typeof declaredType === "string" && declaredType !== "" ? declaredType : "equal_weight",
    weight,
  };

  const exit: Record<string, unknown> = groupJson(catalog, draft.exit);
  const takeProfit = optionalNumber(draft.takeProfitPct);
  if (takeProfit !== undefined) exit["take_profit_pct"] = takeProfit;
  const stopLoss = optionalNumber(draft.stopLossPct);
  if (stopLoss !== undefined) exit["stop_loss_pct"] = stopLoss;
  if (draft.reverseSignal !== null) exit["reverse_signal"] = draft.reverseSignal;

  return {
    rule: {
      timeframe: meta.timeframe,
      direction: meta.direction,
      entry: groupJson(catalog, draft.entry),
      exit,
      position_sizing: positionSizing,
    },
    positionSizing,
  };
}

function paramErrors(
  errors: Record<string, string>,
  keyPrefix: string,
  item: ConditionIndicator,
  params: Record<string, string>,
): void {
  for (const spec of item.params) {
    const text = (params[spec.name] ?? "").trim();
    const key = `${keyPrefix}.${spec.name}`;
    if (text === "") {
      errors[key] = `${spec.title}不能为空`;
      continue;
    }
    if (spec.kind === "string") {
      const options = spec.options ?? [];
      if (options.length > 0 && !options.includes(text)) {
        errors[key] = `${spec.title}只能是 ${options.join(" / ")}`;
      }
      continue;
    }
    const value = Number(text);
    if (!Number.isFinite(value)) {
      errors[key] = `${spec.title}必须是数值`;
      continue;
    }
    if (spec.kind === "int" && !Number.isInteger(value)) {
      errors[key] = `${spec.title}必须是整数`;
      continue;
    }
    const minimum = spec.minimum ?? null;
    const maximum = spec.maximum ?? null;
    if ((minimum !== null && value < minimum) || (maximum !== null && value > maximum)) {
      errors[key] = `${spec.title}必须在 ${minimum ?? "-∞"} 到 ${maximum ?? "+∞"} 之间`;
    }
  }
}

function indicatorErrors(
  errors: Record<string, string>,
  keyPrefix: string,
  catalog: ConditionCatalogResponse,
  ref: IndicatorRef,
): ConditionIndicator | undefined {
  const item = findIndicator(catalog, ref.indicator);
  if (item === undefined) {
    errors[`${keyPrefix}.indicator`] = `指标不在后端清单里：${ref.indicator}`;
    return undefined;
  }
  if (!item.outputs.some((output) => output.name === ref.output)) {
    errors[`${keyPrefix}.output`] = `输出列不在后端清单里：${ref.output}`;
    return undefined;
  }
  paramErrors(errors, keyPrefix, item, ref.params);
  return item;
}

function groupErrors(
  errors: Record<string, string>,
  groupName: "entry" | "exit",
  group: GroupDraft,
  catalog: ConditionCatalogResponse,
): void {
  if (group.rows.length === 0) {
    errors[`${groupName}.rows`] =
      groupName === "entry" ? "进场条件至少需要一条" : "出场条件至少需要一条";
    return;
  }
  group.rows.forEach((row, index) => {
    const prefix = `${groupName}.${index}`;
    indicatorErrors(errors, `${prefix}.left`, catalog, row.left);
    if (row.right.kind === "value") {
      const text = row.right.value.trim();
      if (text === "") {
        errors[`${prefix}.right.value`] = "比较值不能为空";
      } else if (!Number.isFinite(Number(text))) {
        errors[`${prefix}.right.value`] = "比较值必须是数值";
      }
      return;
    }
    indicatorErrors(errors, `${prefix}.right`, catalog, row.right);
  });
}

function positiveError(
  errors: Record<string, string>,
  key: string,
  label: string,
  text: string,
): void {
  const trimmed = text.trim();
  if (trimmed === "") return;
  const value = Number(trimmed);
  if (!Number.isFinite(value) || value <= 0) errors[key] = `${label}必须是正数`;
}

/** 提交前的字段级校验；键就是界面上的控件路径，空对象表示可以提交。 */
export function validateDraft(
  draft: StrategyRuleDraft,
  catalog: ConditionCatalogResponse,
): Record<string, string> {
  const errors: Record<string, string> = {};
  groupErrors(errors, "entry", draft.entry, catalog);
  groupErrors(errors, "exit", draft.exit, catalog);

  positiveError(errors, "takeProfitPct", "止盈", draft.takeProfitPct);
  positiveError(errors, "stopLossPct", "止损", draft.stopLossPct);

  const pct = draft.positionPct.trim();
  if (pct === "") {
    errors["positionPct"] = "请填写每次投入比例";
  } else if (!Number.isFinite(Number(pct)) || Number(pct) <= 0 || Number(pct) > 100) {
    errors["positionPct"] = "每次投入比例必须在 0 到 100 之间";
  }
  return errors;
}

function refFromJson(
  catalog: ConditionCatalogResponse,
  value: unknown,
): IndicatorRef | null {
  if (typeof value !== "object" || value === null) return null;
  const record = value as Record<string, unknown>;
  const name = record["indicator"];
  if (typeof name !== "string") return null;
  const item = findIndicator(catalog, name);
  const written = record["output"];
  const output =
    typeof written === "string"
      ? written
      : (item?.outputs[0]?.name ?? "");
  const params = item === undefined ? {} : paramsFor(item, textParams(record));
  return { indicator: name, output, params };
}

function textParams(record: Record<string, unknown>): Record<string, string> {
  const params: Record<string, string> = {};
  for (const [key, value] of Object.entries(record)) {
    if (key === "indicator" || key === "output") continue;
    if (typeof value === "number" || typeof value === "string") params[key] = String(value);
  }
  return params;
}

function conditionFromJson(
  catalog: ConditionCatalogResponse,
  value: unknown,
): ConditionDraft | null {
  if (typeof value !== "object" || value === null) return null;
  const record = value as Record<string, unknown>;
  const left = refFromJson(catalog, record["left"]);
  if (left === null) return null;
  const op = OPERATOR_OPTIONS.some((option) => option.value === record["op"])
    ? (record["op"] as ConditionOperator)
    : "lt";
  const rightValue = record["right"];
  let right: RightOperand = { kind: "value", value: "" };
  if (typeof rightValue === "object" && rightValue !== null) {
    const rightRecord = rightValue as Record<string, unknown>;
    if ("value" in rightRecord) {
      right = { kind: "value", value: String(rightRecord["value"] ?? "") };
    } else {
      const ref = refFromJson(catalog, rightRecord);
      if (ref !== null) right = { kind: "indicator", ...ref };
    }
  }
  return { left, op, right };
}

function groupFromJson(
  catalog: ConditionCatalogResponse,
  value: unknown,
  fallbackLogic: GroupLogic,
): GroupDraft {
  if (typeof value !== "object" || value === null) {
    return { logic: fallbackLogic, rows: [] };
  }
  const record = value as Record<string, unknown>;
  const logic: GroupLogic = record["logic"] === "or" ? "or" : record["logic"] === "and" ? "and" : fallbackLogic;
  const conditions = Array.isArray(record["conditions"]) ? record["conditions"] : [];
  return {
    logic,
    rows: conditions
      .map((condition) => conditionFromJson(catalog, condition))
      .filter((row): row is ConditionDraft => row !== null),
  };
}

function percentText(value: unknown): string {
  if (typeof value !== "number" || !Number.isFinite(value)) return "";
  return String(Number((value * 100).toFixed(4)));
}

function positiveText(value: unknown): string {
  return typeof value === "number" && Number.isFinite(value) ? String(value) : "";
}

/**
 * 把已有版本的规则回填成草稿，用于「创建新版本」。
 *
 * 读不懂的字段一律留空（由校验提示用户补），不猜也不悄悄改：清单里没有的指标保留
 * 原值，保存时会被 `validateDraft` 拦下，用户能看到是哪一项。
 */
export function draftFromRuleJson(
  rule: Record<string, unknown>,
  positionSizing: Record<string, unknown> | null,
  catalog: ConditionCatalogResponse,
): StrategyRuleDraft {
  const exitRules =
    typeof rule["exit"] === "object" && rule["exit"] !== null
      ? (rule["exit"] as Record<string, unknown>)
      : {};
  return {
    entry: groupFromJson(catalog, rule["entry"], "and"),
    exit: groupFromJson(catalog, rule["exit"], "or"),
    takeProfitPct: positiveText(exitRules["take_profit_pct"]),
    stopLossPct: positiveText(exitRules["stop_loss_pct"]),
    reverseSignal:
      typeof exitRules["reverse_signal"] === "boolean" ? exitRules["reverse_signal"] : null,
    positionPct: positionSizing === null ? "" : percentText(positionSizing["weight"]),
    positionSizingBase: positionSizing,
  };
}