/**
 * 回测条件构造器：把「指标 / 运算符 / 值」拼成规则，界面上没有 JSON 输入框。
 *
 * 视觉与交互基线是 `backtest.html`「策略定义」视图（用户确认过的单文件原型）：进场、
 * 出场各一个圆角块，条件行 `[指标][运算符][值]`，组间用「全部满足 / 任一满足」切换，
 * 仓位写「每次投入 % 权益」。
 *
 * 下拉选项、参数默认值与输出列全部来自 `GET /api/indicators/conditions`；本组件不
 * 计算任何指标，只把用户的选择写成后端契约里的 `rule_json`。
 */

import type { ReactNode } from "react";

import { Button } from "../../components/ui/button";
import type { ConditionCatalogState } from "../../lib/condition-catalog";
import {
  LOGIC_OPTIONS,
  OPERATOR_OPTIONS,
  encodeIndicator,
  findIndicator,
  indicatorOptions,
  newCondition,
  paramsFor,
  refWithOption,
  type ConditionDraft,
  type ConditionOperator,
  type GroupDraft,
  type GroupLogic,
  type IndicatorOption,
  type StrategyRuleDraft,
} from "../../lib/strategy-builder";
import { cn } from "../../lib/utils";

const ROW_CONTROL =
  "h-7 rounded-md border border-input bg-transparent px-2 text-[11px] outline-none focus-visible:ring-2 focus-visible:ring-ring aria-[invalid=true]:border-destructive";
const ROW_INPUT = `${ROW_CONTROL} w-20 font-mono tabular-nums`;
const NUMBER_INPUT = `${ROW_CONTROL} w-16 font-mono tabular-nums`;

export type StrategyDefinitionFieldsProps = {
  catalogState: ConditionCatalogState;
  draft: StrategyRuleDraft;
  errors: Record<string, string>;
  onChange: (next: StrategyRuleDraft) => void;
};

function FieldError({ message, id }: { message: string | undefined; id: string }) {
  if (message === undefined) return null;
  return (
    <span id={id} className="text-[11px] leading-4 text-destructive dark:text-rose-400">
      {message}
    </span>
  );
}

function LogicToggle({
  label,
  value,
  onChange,
}: {
  label: string;
  value: GroupLogic;
  onChange: (next: GroupLogic) => void;
}) {
  return (
    <div role="group" aria-label={label} className="flex items-center gap-1">
      {LOGIC_OPTIONS.map((option) => (
        <button
          key={option.value}
          type="button"
          aria-pressed={value === option.value}
          className={cn(
            "h-7 rounded-md border px-2 text-[11px] transition-colors",
            value === option.value
              ? "bg-accent text-accent-foreground"
              : "text-muted-foreground hover:bg-accent/40",
          )}
          onClick={() => onChange(option.value)}
        >
          {option.label}
        </button>
      ))}
    </div>
  );
}

/** 指标下拉的选项：直接铺清单里的每一项，清单外的旧值也列出来提示用户改。 */
function IndicatorOptions({
  options,
  current,
}: {
  options: readonly IndicatorOption[];
  current: string;
}) {
  const known = options.some((option) => option.value === current);
  return (
    <>
      {known || current === "" ? null : (
        <option value={current}>{`${current}（不在后端清单里）`}</option>
      )}
      {options.map((option) => (
        <option key={option.value} value={option.value}>
          {option.label}
        </option>
      ))}
    </>
  );
}

function IndicatorSelect({
  options,
  current,
  ariaLabel,
  ariaInvalid,
  describedBy,
  variant,
  onSelect,
}: {
  options: readonly IndicatorOption[];
  current: string;
  ariaLabel: string;
  ariaInvalid?: boolean;
  describedBy?: string;
  variant: "indicator" | "right";
  onSelect: (option: IndicatorOption | undefined) => void;
}) {
  return (
    <select
      aria-label={ariaLabel}
      aria-invalid={ariaInvalid}
      aria-describedby={describedBy}
      className={ROW_CONTROL}
      value={current}
      onChange={(event) => onSelect(options.find((item) => item.value === event.target.value))}
    >
      {variant === "right" ? <option value="">数值</option> : null}
      <IndicatorOptions options={options} current={current} />
    </select>
  );
}

function ParamInputs({
  catalogState,
  indicator,
  params,
  prefix,
  errors,
  describedBy,
  onChange,
}: {
  catalogState: ConditionCatalogState;
  indicator: string;
  params: Record<string, string>;
  prefix: string;
  errors: Record<string, string>;
  describedBy?: string;
  onChange: (next: Record<string, string>) => void;
}) {
  if (catalogState.catalog === null) return null;
  const item = findIndicator(catalogState.catalog, indicator);
  if (item === undefined) return null;
  return (
    <>
      {item.params.map((spec) => {
        const invalid = errors[`${prefix}.${spec.name}`] !== undefined;
        const value = params[spec.name] ?? "";
        const update = (next: string) => onChange({ ...params, [spec.name]: next });
        // 枚举字符串参数（例如 KC 的中轨均线）的可选值是后端给的白名单：
        // 用下拉限制住，别让用户手打一个后端会拒的名字。
        if (spec.kind === "string" && (spec.options?.length ?? 0) > 0) {
          return (
            <label key={spec.name} className="flex items-center gap-1">
              <span className="text-muted-foreground">{spec.title}</span>
              <select
                aria-label={spec.title}
                aria-invalid={invalid}
                aria-describedby={describedBy}
                className={ROW_CONTROL}
                value={value}
                onChange={(event) => update(event.target.value)}
              >
                {(spec.options ?? []).map((option) => (
                  <option key={option} value={option}>
                    {option}
                  </option>
                ))}
              </select>
            </label>
          );
        }
        return (
          <label key={spec.name} className="flex items-center gap-1">
            <span className="text-muted-foreground">{spec.title}</span>
            <input
              className={ROW_INPUT}
              inputMode="decimal"
              aria-invalid={invalid}
              aria-describedby={describedBy}
              value={value}
              onChange={(event) => update(event.target.value)}
            />
          </label>
        );
      })}
    </>
  );
}

type ConditionRowProps = {
  catalogState: ConditionCatalogState;
  groupName: "entry" | "exit";
  index: number;
  row: ConditionDraft;
  errors: Record<string, string>;
  onChange: (next: ConditionDraft) => void;
  onRemove: () => void;
};

/** 左值：指标下拉 + 该指标的参数。 */
function LeftOperand({
  catalogState,
  options,
  value,
  ariaLabel,
  prefix,
  errors,
  describedBy,
  onChange,
}: {
  catalogState: ConditionCatalogState;
  options: readonly IndicatorOption[];
  value: ConditionDraft["left"];
  ariaLabel: string;
  prefix: string;
  errors: Record<string, string>;
  describedBy?: string;
  onChange: (next: ConditionDraft["left"]) => void;
}) {
  const catalog = catalogState.catalog;
  return (
    <>
      <IndicatorSelect
        options={options}
        current={encodeIndicator(value.indicator, value.output)}
        ariaLabel={ariaLabel}
        ariaInvalid={errors[`${prefix}.indicator`] !== undefined}
        describedBy={describedBy}
        variant="indicator"
        onSelect={(option) => {
          if (catalog === null || option === undefined) return;
          onChange(refWithOption(catalog, value, option));
        }}
      />
      <ParamInputs
        catalogState={catalogState}
        indicator={value.indicator}
        params={value.params}
        prefix={prefix}
        errors={errors}
        describedBy={describedBy}
        onChange={(params) => {
          const item = catalog === null ? undefined : findIndicator(catalog, value.indicator);
          onChange({ ...value, params: item === undefined ? params : paramsFor(item, params) });
        }}
      />
    </>
  );
}

/** 右值：常量输入框，或另一个指标的「下拉 + 参数」。 */
function RightOperand({
  catalogState,
  options,
  value,
  ariaLabel,
  valueAriaLabel,
  prefix,
  errors,
  describedBy,
  onChange,
}: {
  catalogState: ConditionCatalogState;
  options: readonly IndicatorOption[];
  value: ConditionDraft["right"];
  ariaLabel: string;
  valueAriaLabel: string;
  prefix: string;
  errors: Record<string, string>;
  describedBy?: string;
  onChange: (next: ConditionDraft["right"]) => void;
}) {
  const catalog = catalogState.catalog;
  const current =
    value.kind === "value" ? "" : encodeIndicator(value.indicator, value.output);

  return (
    <>
      <IndicatorSelect
        options={options}
        current={current}
        ariaLabel={ariaLabel}
        ariaInvalid={errors[`${prefix}.indicator`] !== undefined}
        describedBy={describedBy}
        variant="right"
        onSelect={(option) => {
          if (catalog === null) return;
          onChange(
            option === undefined
              ? { kind: "value", value: "" }
              : {
                  kind: "indicator",
                  ...refWithOption(
                    catalog,
                    value.kind === "indicator" ? value : { indicator: "", output: "", params: {} },
                    option,
                  ),
                },
          );
        }}
      />
      {value.kind === "value" ? (
        <input
          className={ROW_INPUT}
          inputMode="decimal"
          aria-label={valueAriaLabel}
          aria-invalid={errors[`${prefix}.value`] !== undefined}
          aria-describedby={describedBy}
          value={value.value}
          onChange={(event) => onChange({ kind: "value", value: event.target.value })}
        />
      ) : (
        <ParamInputs
          catalogState={catalogState}
          indicator={value.indicator}
          params={value.params}
          prefix={prefix}
          errors={errors}
          describedBy={describedBy}
          onChange={(params) => {
            const item = catalog === null ? undefined : findIndicator(catalog, value.indicator);
            onChange({
              ...value,
              params: item === undefined ? params : paramsFor(item, params),
            });
          }}
        />
      )}
    </>
  );
}

function RowErrors({ id, errors }: { id: string; errors: Array<[string, string]> }) {
  if (errors.length === 0) return null;
  return (
    <ul id={id} className="space-y-0.5">
      {errors.map(([key, message]) => (
        <li key={key}>
          <span className="text-[11px] leading-4 text-destructive dark:text-rose-400">
            {message}
          </span>
        </li>
      ))}
    </ul>
  );
}

function ConditionRow({
  catalogState,
  groupName,
  index,
  row,
  errors,
  onChange,
  onRemove,
}: ConditionRowProps) {
  const options = catalogState.catalog === null ? [] : indicatorOptions(catalogState.catalog);
  const prefix = `${groupName}.${index}`;
  const number = index + 1;
  const groupLabel = groupName === "entry" ? "进场" : "出场";
  const rowErrors = Object.entries(errors).filter(([key]) => key.startsWith(`${prefix}.`));
  const describedBy = rowErrors.length === 0 ? undefined : `${prefix}-errors`;

  return (
    <div className="space-y-1">
      <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
        <LeftOperand
          catalogState={catalogState}
          options={options}
          value={row.left}
          ariaLabel={`${groupLabel}第 ${number} 条条件的指标`}
          prefix={`${prefix}.left`}
          errors={errors}
          describedBy={describedBy}
          onChange={(left) => onChange({ ...row, left })}
        />
        <select
          aria-label={`第 ${number} 条条件的比较方式`}
          aria-describedby={describedBy}
          className={ROW_CONTROL}
          value={row.op}
          onChange={(event) => onChange({ ...row, op: event.target.value as ConditionOperator })}
        >
          {OPERATOR_OPTIONS.map((option) => (
            <option key={option.value} value={option.value}>
              {option.label}
            </option>
          ))}
        </select>
        <RightOperand
          catalogState={catalogState}
          options={options}
          value={row.right}
          ariaLabel={`第 ${number} 条条件的比较对象`}
          valueAriaLabel={`第 ${number} 条条件的比较值`}
          prefix={`${prefix}.right`}
          errors={errors}
          describedBy={describedBy}
          onChange={(right) => onChange({ ...row, right })}
        />
        <Button
          type="button"
          variant="ghost"
          size="sm"
          className="h-7 px-2 text-[11px] text-muted-foreground"
          onClick={onRemove}
        >
          删除
        </Button>
      </div>
      <RowErrors id={`${prefix}-errors`} errors={rowErrors} />
    </div>
  );
}

function ConditionGroupBlock({
  catalogState,
  groupName,
  title,
  group,
  errors,
  onChange,
  extra,
}: {
  catalogState: ConditionCatalogState;
  groupName: "entry" | "exit";
  title: string;
  group: GroupDraft;
  errors: Record<string, string>;
  onChange: (next: GroupDraft) => void;
  extra?: ReactNode;
}) {
  const catalog = catalogState.catalog;
  const addRow = () => {
    if (catalog === null) return;
    const [option] = indicatorOptions(catalog);
    if (option === undefined) return;
    onChange({ ...group, rows: [...group.rows, newCondition(catalog, option)] });
  };

  return (
    <div className="space-y-2 rounded-md border px-3 py-2.5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-sm font-medium">{title}</p>
        <LogicToggle
          label={`${title}的关系`}
          value={group.logic}
          onChange={(logic) => onChange({ ...group, logic })}
        />
      </div>
      {group.rows.length === 0 ? (
        <p className="text-[11px] text-muted-foreground">还没有条件。</p>
      ) : null}
      {group.rows.map((row, index) => (
        <ConditionRow
          key={`${groupName}-${index}`}
          catalogState={catalogState}
          groupName={groupName}
          index={index}
          row={row}
          errors={errors}
          onChange={(next) =>
            onChange({
              ...group,
              rows: group.rows.map((item, position) => (position === index ? next : item)),
            })
          }
          onRemove={() =>
            onChange({ ...group, rows: group.rows.filter((_, position) => position !== index) })
          }
        />
      ))}
      <FieldError message={errors[`${groupName}.rows`]} id={`${groupName}-rows-error`} />
      <Button
        type="button"
        variant="ghost"
        size="sm"
        className="h-7 px-2 text-[11px] text-muted-foreground"
        onClick={addRow}
      >
        + 添加条件
      </Button>
      {extra}
    </div>
  );
}

/** 出场在条件组之外的三项：止盈、止损、反向信号；三者都可留空。 */
function ExitExtras({
  draft,
  errors,
  onChange,
}: {
  draft: StrategyRuleDraft;
  errors: Record<string, string>;
  onChange: (patch: Partial<StrategyRuleDraft>) => void;
}) {
  const reverseValue =
    draft.reverseSignal === null ? "" : draft.reverseSignal ? "close" : "ignore";

  return (
    <div className="space-y-1 pt-1">
      <div className="grid gap-2 sm:grid-cols-3 text-[11px]">
        <label className="flex flex-col">
          <span className="flex items-center gap-1">
            <span className="text-muted-foreground">止盈</span>
            <input
              className={ROW_INPUT}
              inputMode="decimal"
              aria-label="止盈百分比"
              aria-invalid={errors["takeProfitPct"] !== undefined}
              aria-describedby="take-profit-error"
              value={draft.takeProfitPct}
              onChange={(event) => onChange({ takeProfitPct: event.target.value })}
            />
            <span className="text-muted-foreground">%</span>
          </span>
          <FieldError message={errors["takeProfitPct"]} id="take-profit-error" />
        </label>
        <label className="flex flex-col">
          <span className="flex items-center gap-1">
            <span className="text-muted-foreground">止损</span>
            <input
              className={ROW_INPUT}
              inputMode="decimal"
              aria-label="止损百分比"
              aria-invalid={errors["stopLossPct"] !== undefined}
              aria-describedby="stop-loss-error"
              value={draft.stopLossPct}
              onChange={(event) => onChange({ stopLossPct: event.target.value })}
            />
            <span className="text-muted-foreground">%</span>
          </span>
          <FieldError message={errors["stopLossPct"]} id="stop-loss-error" />
        </label>
        <label className="flex flex-col">
          <span className="flex items-center gap-1">
            <span className="text-muted-foreground">反向信号</span>
            <select
              className={ROW_CONTROL}
              aria-label="反向信号处理"
              value={reverseValue}
              onChange={(event) =>
                onChange({
                  reverseSignal:
                    event.target.value === "" ? null : event.target.value === "close",
                })
              }
            >
              {draft.reverseSignal === null ? <option value="">未声明</option> : null}
              <option value="close">平仓</option>
              <option value="ignore">忽略</option>
            </select>
          </span>
        </label>
      </div>
      {draft.reverseSignal === null ? (
        <p className="text-[11px] leading-4 text-muted-foreground">
          旧版本没有反向信号字段；保持「未声明」，保存时不会替它补值。
        </p>
      ) : null}
    </div>
  );
}

/** 策略定义主体：进场条件、出场（含止盈止损与反向信号）与仓位。 */
export function StrategyDefinitionFields({
  catalogState,
  draft,
  errors,
  onChange,
}: StrategyDefinitionFieldsProps) {
  const update = (patch: Partial<StrategyRuleDraft>) => onChange({ ...draft, ...patch });

  const status = (
    <>
      <p className="text-sm leading-5 text-muted-foreground">
        用条件拼出进出场规则，不用写 JSON。改规则会生成新版本，历史回测仍指向生成时的版本。
      </p>
      {catalogState.error === null ? null : (
        <p
          role="alert"
          className="rounded-md border border-destructive/40 px-3 py-2 text-sm text-destructive"
        >
          {catalogState.error}
        </p>
      )}
      {catalogState.loading ? (
        <p className="text-sm text-muted-foreground">指标清单加载中…</p>
      ) : null}
    </>
  );

  // 清单没读到就不渲染条件行：下拉选项只能来自后端，用空下拉或内置清单顶替都会骗人。
  if (catalogState.catalog === null) return <div className="space-y-4">{status}</div>;

  return (
    <div className="space-y-4">
      {status}

      <ConditionGroupBlock
        catalogState={catalogState}
        groupName="entry"
        title="进场条件"
        group={draft.entry}
        errors={errors}
        onChange={(entry) => update({ entry })}
      />

      <ConditionGroupBlock
        catalogState={catalogState}
        groupName="exit"
        title="出场"
        group={draft.exit}
        errors={errors}
        onChange={(exit) => update({ exit })}
        extra={<ExitExtras draft={draft} errors={errors} onChange={update} />}
      />

      <div className="flex flex-wrap items-center gap-2 text-[11px] text-muted-foreground">
        <span>仓位：每次投入</span>
        <input
          className={NUMBER_INPUT}
          inputMode="decimal"
          aria-label="每次投入比例"
          aria-invalid={errors["positionPct"] !== undefined}
          aria-describedby="position-pct-error"
          value={draft.positionPct}
          onChange={(event) => update({ positionPct: event.target.value })}
        />
        <span>% 权益</span>
        <FieldError message={errors["positionPct"]} id="position-pct-error" />
      </div>
    </div>
  );
}