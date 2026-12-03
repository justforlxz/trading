import { useEffect, useState } from "react";

import { Button } from "../../components/ui/button";
import type { IndicatorDefinition, IndicatorParamValue } from "../../lib/api";
import { PANE_INDICATORS, OVERLAY_INDICATOR, type IndicatorParams } from "../../lib/chart-panes";

export type IndicatorParamsFormProps = {
  /** `/api/indicators` 的声明：参数名、默认值与上下限都来自这里。 */
  catalog: readonly IndicatorDefinition[];
  /** 当前生效的参数（已在默认值上补齐）。 */
  params: IndicatorParams;
  saving: boolean;
  error: string | null;
  onApply: (next: IndicatorParams) => void;
};

/** 界面上可调的三个指标：两个副图 + 主图叠加的布林带。 */
const EDITABLE = [...PANE_INDICATORS, OVERLAY_INDICATOR];

/** 一份草稿：键是 `指标名.参数名`，值是输入框里的原文。 */
type Draft = Record<string, string>;

function draftOf(params: IndicatorParams): Draft {
  const draft: Draft = {};
  for (const name of EDITABLE) {
    for (const [param, value] of Object.entries(params[name] ?? {})) {
      draft[`${name}.${param}`] = String(value);
    }
  }
  return draft;
}

/**
 * 指标参数面板：选项、默认值与上下限全部来自 `/api/indicators`，前端不写死周期。
 *
 * 点「应用」才提交：每敲一个键就重算指标会把接口打满，也会让曲线在输入过程中乱跳。
 * 提交后由页面写进设置文档并重新取序列，刷新页面从设置里读回来，不进 localStorage。
 */
export function IndicatorParamsForm({
  catalog,
  params,
  saving,
  error,
  onApply,
}: IndicatorParamsFormProps) {
  const [draft, setDraft] = useState<Draft>(() => draftOf(params));
  const [localError, setLocalError] = useState<string | null>(null);

  // 保存成功、换标的或默认值变化后，草稿跟随生效值。
  useEffect(() => {
    setDraft(draftOf(params));
  }, [params]);

  const definitions = EDITABLE.map((name) =>
    catalog.find((definition) => definition.name === name),
  ).filter((definition): definition is IndicatorDefinition => definition !== undefined);

  if (definitions.length === 0) {
    return (
      <p className="text-xs text-muted-foreground">
        指标目录未取到，副图使用后端默认参数；参数暂不可调。
      </p>
    );
  }

  const submit = () => {
    const next: IndicatorParams = {};
    for (const definition of definitions) {
      const values: Record<string, IndicatorParamValue> = {};
      for (const param of definition.params) {
        const raw = draft[`${definition.name}.${param.name}`] ?? "";
        const parsed = param.kind === "int" ? Number.parseInt(raw, 10) : Number.parseFloat(raw);
        if (!Number.isFinite(parsed)) {
          setLocalError(`${definition.title} 的「${param.title}」需要一个数字`);
          return;
        }
        if (param.minimum !== null && param.minimum !== undefined && parsed < param.minimum) {
          setLocalError(`${definition.title} 的「${param.title}」不能小于 ${param.minimum}`);
          return;
        }
        if (param.maximum !== null && param.maximum !== undefined && parsed > param.maximum) {
          setLocalError(`${definition.title} 的「${param.title}」不能大于 ${param.maximum}`);
          return;
        }
        values[param.name] = parsed;
      }
      next[definition.name] = values;
    }
    setLocalError(null);
    onApply(next);
  };

  return (
    <details className="rounded-md border bg-muted/20 px-3 py-2" data-testid="indicator-params">
      <summary className="cursor-pointer text-xs font-medium text-muted-foreground">指标参数</summary>
      <div className="mt-3 flex flex-wrap items-end gap-x-4 gap-y-3">
        {definitions.map((definition) => (
          <div key={definition.name} className="flex flex-wrap items-end gap-2">
            <span className="text-xs font-medium">{definition.title}</span>
            {definition.params.map((param) => (
              <label key={param.name} className="flex flex-col gap-1 text-[11px] text-muted-foreground">
                <span>{param.title}</span>
                <input
                  type="number"
                  inputMode="numeric"
                  value={draft[`${definition.name}.${param.name}`] ?? ""}
                  min={param.minimum ?? undefined}
                  max={param.maximum ?? undefined}
                  step={param.kind === "int" ? 1 : "any"}
                  onChange={(event) => {
                    const key = `${definition.name}.${param.name}`;
                    const value = event.target.value;
                    setDraft((current) => ({ ...current, [key]: value }));
                  }}
                  className="h-8 w-20 rounded-md border border-input bg-transparent px-2 font-mono text-xs tabular-nums outline-none focus-visible:ring-2 focus-visible:ring-ring"
                  aria-label={`${definition.title} ${param.title}`}
                />
              </label>
            ))}
          </div>
        ))}
        <Button type="button" size="sm" disabled={saving} onClick={submit}>
          {saving ? "保存中…" : "应用"}
        </Button>
      </div>
      {(localError ?? error) !== null ? (
        <p role="alert" className="mt-2 text-xs text-destructive">
          {localError ?? error}
        </p>
      ) : (
        <p className="mt-2 text-[11px] text-muted-foreground">
          参数取自后端指标目录，保存后写在设置里，刷新页面仍然生效。
        </p>
      )}
    </details>
  );
}
