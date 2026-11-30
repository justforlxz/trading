import { useEffect, useMemo, useState, type FormEvent } from "react";

import { Button } from "../../components/ui/button";
import {
  createBacktest,
  planCandleBackfill,
  type BacktestBatchResponse,
  type BacktestCosts,
  type BacktestDataSource,
  type CandleBackfillPlan,
  type StrategyVersionDetail,
} from "../../lib/api";
import {
  BAR_CHOICES,
  RANGE_PRESETS,
  availabilityNote,
  normaliseDays,
  planCostText,
  planItemOf,
  planSummary,
  rangeWindow,
  recommendedBar,
  sharedDataSource,
  type BackfillBar,
} from "../../lib/backtest-entry";
import {
  BACKTEST_DATA_SOURCE_OPTIONS,
  EXECUTION_MODEL_OPTIONS,
  directionLabel,
  versionLabel,
  type ExecutionModel,
} from "../../lib/strategies";
import { cn } from "../../lib/utils";

const INPUT_CLASS =
  "h-9 w-full rounded-md border border-input bg-transparent px-3 text-sm outline-none focus-visible:ring-2 focus-visible:ring-ring";
const LABEL_CLASS = "space-y-1.5 text-sm";
const CHIP_CLASS = "rounded-full border px-3 py-1 text-xs transition-colors";

/** 默认区间：1 月。周期随之推荐为 1 小时，是策略版本最常见的周期。 */
const DEFAULT_DAYS = 30;

type LaunchFields = {
  initialCapital: string;
  positionSize: string;
  maxPositionPct: string;
  quoteCurrency: string;
  fundingEnabled: boolean;
  executionModel: ExecutionModel;
  costs: BacktestCosts;
};

function launchFieldsFrom(): LaunchFields {
  return {
    initialCapital: "",
    positionSize: "",
    maxPositionPct: "",
    quoteCurrency: "USDT",
    fundingEnabled: true,
    executionModel: "next_open",
    costs: { maker_fee_bps: "", taker_fee_bps: "", slippage_bps: "", spread_bps: "" },
  };
}

function messageOf(reason: unknown, fallback: string): string {
  return reason instanceof Error ? reason.message : fallback;
}

export function Notice({ tone, children }: { tone: "error" | "info"; children: string }) {
  return (
    <p
      role={tone === "error" ? "alert" : "status"}
      className={cn(
        "rounded-md border px-3 py-2 text-sm",
        tone === "error" ? "border-destructive/40 text-destructive" : "text-muted-foreground",
      )}
    >
      {children}
    </p>
  );
}

export type BacktestLaunchFormProps = {
  versions: StrategyVersionDetail[];
  initialVersionId?: string;
  runSource: BacktestDataSource;
  onRunSourceChange: (source: BacktestDataSource) => void;
  onLaunched: (batch: BacktestBatchResponse) => void;
  /** 详情页固定为当前标的；策略页与回测页不传，按版本标的集合勾选。 */
  lockedInstrumentId?: string;
  /** 策略页显示「N 条该策略回测记录」；详情页没有该列表，不传。 */
  runCount?: number;
  dataSourceLabel?: string;
  submitLabel?: string;
};

/**
 * 回测入口：策略版本 + 标的多选 + 区间五档（含自定义天数）+ 周期（按区间推荐、可手动改）
 * 与回填成本预览。策略页、标的详情页与回测页共用这一个入口。
 *
 * 只提交接口需要的输入；回填根数、上游次数与「最早可用时间」全部来自
 * `POST /api/backtests/candle-plans`，收益、回撤等派生值由后端返回，这里不做计算。
 *
 * 周期与版本必须一致（后端硬性校验），因此周期选择决定「可选哪些版本」：没有该周期
 * 版本的档位是禁用的，而不是让用户点下去再收到 400。
 */
export function BacktestLaunchForm({
  versions,
  initialVersionId,
  runSource,
  onRunSourceChange,
  onLaunched,
  lockedInstrumentId,
  runCount,
  dataSourceLabel = "数据源（筛选历史记录；发起时按标的类别解析）",
  submitLabel = "发起回测",
}: BacktestLaunchFormProps) {
  const [days, setDays] = useState(DEFAULT_DAYS);
  const [customDays, setCustomDays] = useState("");
  const [bar, setBar] = useState<BackfillBar>(recommendedBar(DEFAULT_DAYS));
  const [versionId, setVersionId] = useState(initialVersionId ?? versions[0]?.version_id ?? "");
  const [selectedInstruments, setSelectedInstruments] = useState<string[]>([]);
  const [fields, setFields] = useState<LaunchFields>(launchFieldsFrom);
  const [plan, setPlan] = useState<CandleBackfillPlan | null>(null);
  const [planError, setPlanError] = useState<string | null>(null);
  const [planLoading, setPlanLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  // 区间只按「今天」换算一次：同一次填写里区间不该在半夜跳一天。
  const today = useMemo(() => new Date(), []);
  const window = rangeWindow(days, today);
  const recommended = recommendedBar(days);

  const versionsForBar = versions.filter((item) => item.timeframe === bar);
  const version = versionsForBar.find((item) => item.version_id === versionId) ?? null;

  useEffect(() => {
    const candidates = versions.filter((item) => item.timeframe === bar);
    setVersionId((current) => {
      if (initialVersionId && candidates.some((item) => item.version_id === initialVersionId)) {
        return initialVersionId;
      }
      if (candidates.some((item) => item.version_id === current)) return current;
      return candidates[0]?.version_id ?? "";
    });
  }, [initialVersionId, versions, bar]);

  useEffect(() => {
    setSelectedInstruments(
      version === null
        ? []
        : lockedInstrumentId
          ? [lockedInstrumentId]
          : [...version.instrument_ids],
    );
  }, [version, lockedInstrumentId]);

  useEffect(() => {
    if (selectedInstruments.length === 0) {
      setPlan(null);
      setPlanError(null);
      return;
    }
    let active = true;
    setPlanLoading(true);
    planCandleBackfill({
      instrument_ids: selectedInstruments,
      bar,
      start_date: window.startDate,
      end_date: window.endDate,
      // `okx` 让后端按标的类别解析成 okx_spot / okx_swap：预览要报的是真实要读的那份行情。
      data_source: "okx",
    })
      .then((value) => {
        if (!active) return;
        setPlan(value);
        setPlanError(null);
      })
      .catch((reason: unknown) => {
        if (!active) return;
        setPlan(null);
        setPlanError(messageOf(reason, "回填计划读取失败"));
      })
      .finally(() => {
        if (active) setPlanLoading(false);
      });
    return () => {
      active = false;
    };
  }, [selectedInstruments, bar, window.startDate, window.endDate]);

  const update = (patch: Partial<LaunchFields>) =>
    setFields((current) => ({ ...current, ...patch }));

  const updateCost = (key: keyof BacktestCosts, value: string) =>
    setFields((current) => ({ ...current, costs: { ...current.costs, [key]: value } }));

  const toggleInstrument = (instId: string, checked: boolean) =>
    setSelectedInstruments((current) =>
      checked ? [...current, instId] : current.filter((item) => item !== instId),
    );

  /** 区间变了就让周期跟着推荐走；没有该周期的版本时保留当前选择，不把用户扔进空档位。 */
  const chooseDays = (next: number) => {
    const span = normaliseDays(next);
    setDays(span);
    const suggested = recommendedBar(span);
    if (versions.some((item) => item.timeframe === suggested)) setBar(suggested);
  };

  const chooseCustomDays = (raw: string) => {
    setCustomDays(raw);
    const parsed = Number(raw);
    if (raw.trim() === "" || !Number.isFinite(parsed) || parsed < 1) return;
    chooseDays(parsed);
  };

  const instrumentReady =
    version !== null &&
    (lockedInstrumentId === undefined || version.instrument_ids.includes(lockedInstrumentId));

  /** 一次回测只允许一个数据源：标的跨现货与永续时，计划给不出共同来源。 */
  const launchSource = plan === null ? null : sharedDataSource(plan);

  const ready =
    instrumentReady &&
    selectedInstruments.length > 0 &&
    launchSource !== null &&
    fields.initialCapital.trim() !== "" &&
    fields.positionSize.trim() !== "" &&
    fields.maxPositionPct.trim() !== "" &&
    fields.costs.maker_fee_bps.trim() !== "" &&
    fields.costs.taker_fee_bps.trim() !== "" &&
    fields.costs.slippage_bps.trim() !== "" &&
    fields.costs.spread_bps.trim() !== "" &&
    fields.quoteCurrency.trim() !== "";

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (!ready || version === null || launchSource === null || busy) return;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const batch = await createBacktest({
        strategy_version_id: version.version_id,
        targets: { mode: "list", inst_ids: selectedInstruments, group: null },
        bar: version.timeframe,
        start_date: window.startDate,
        end_date: window.endDate,
        initial_capital: fields.initialCapital.trim(),
        quote_currency: fields.quoteCurrency.trim(),
        position_size: fields.positionSize.trim(),
        max_position_pct: fields.maxPositionPct.trim(),
        costs: fields.costs,
        funding_enabled: fields.fundingEnabled,
        execution_model: fields.executionModel,
        data_source: launchSource,
      });
      setNotice(
        `已创建 ${batch.run_ids.length} 条回测记录；等权组合净值由接口返回，页面不做二次计算。`,
      );
      onLaunched(batch);
    } catch (reason: unknown) {
      setError(messageOf(reason, "发起回测失败"));
    } finally {
      setBusy(false);
    }
  };

  return (
    <form className="grid gap-4" onSubmit={(event) => void submit(event)}>
      {error ? <Notice tone="error">{error}</Notice> : null}
      {notice ? <Notice tone="info">{notice}</Notice> : null}

      <div className="grid gap-4 sm:grid-cols-2">
        <label className={LABEL_CLASS}>
          <span className="text-muted-foreground">策略版本（周期 {bar}）</span>
          <select
            className={INPUT_CLASS}
            value={versionId}
            onChange={(event) => setVersionId(event.target.value)}
            disabled={versionsForBar.length === 0}
          >
            {versionsForBar.length === 0 ? (
              <option value="">该周期没有策略版本</option>
            ) : null}
            {versionsForBar.map((item) => (
              <option key={item.version_id} value={item.version_id}>
                {versionLabel(item.version)} · {item.timeframe} · {directionLabel(item.direction)} ·{" "}
                {item.version_id}
              </option>
            ))}
          </select>
        </label>
        <label className={LABEL_CLASS}>
          <span className="text-muted-foreground">{dataSourceLabel}</span>
          <select
            className={INPUT_CLASS}
            value={runSource}
            onChange={(event) => onRunSourceChange(event.target.value as BacktestDataSource)}
          >
            {BACKTEST_DATA_SOURCE_OPTIONS.map((option) => (
              <option key={option.value} value={option.value}>
                {option.label}
              </option>
            ))}
          </select>
        </label>
      </div>

      <fieldset className="space-y-2">
        <legend className="text-sm text-muted-foreground">时间范围</legend>
        <div className="flex flex-wrap items-center gap-2">
          {RANGE_PRESETS.map((preset) => (
            <button
              key={preset.key}
              type="button"
              aria-pressed={days === preset.days}
              onClick={() => {
                setCustomDays("");
                chooseDays(preset.days);
              }}
              className={cn(
                CHIP_CLASS,
                days === preset.days
                  ? "bg-accent text-accent-foreground"
                  : "text-muted-foreground hover:bg-accent hover:text-accent-foreground",
              )}
            >
              {preset.label}
            </button>
          ))}
          <label className="flex items-center gap-2 text-xs text-muted-foreground">
            <span>自定义</span>
            <input
              className="h-8 w-20 rounded-md border border-input bg-transparent px-2 text-sm outline-none focus-visible:ring-2 focus-visible:ring-ring"
              inputMode="numeric"
              value={customDays}
              placeholder={String(days)}
              aria-label="自定义天数"
              onChange={(event) => chooseCustomDays(event.target.value)}
            />
            <span>天</span>
          </label>
        </div>
        <p className="text-xs text-muted-foreground" data-testid="backtest-window">
          {window.startDate} ~ {window.endDate}（含首含尾共 {days} 天，UTC 业务日）
        </p>
      </fieldset>

      <fieldset className="space-y-2">
        <legend className="text-sm text-muted-foreground">周期</legend>
        <div className="flex flex-wrap items-center gap-2">
          {BAR_CHOICES.map((choice) => {
            const available = versions.some((item) => item.timeframe === choice.value);
            const selected = bar === choice.value;
            return (
              <button
                key={choice.value}
                type="button"
                aria-pressed={selected}
                disabled={!available}
                title={available ? undefined : "没有该周期的策略版本"}
                onClick={() => setBar(choice.value)}
                className={cn(
                  CHIP_CLASS,
                  selected
                    ? "bg-accent text-accent-foreground"
                    : "text-muted-foreground hover:bg-accent hover:text-accent-foreground",
                  available ? null : "opacity-50",
                )}
              >
                {choice.label}
                {choice.value === recommended ? (
                  <span className="ml-1 text-[10px] text-sky-700 dark:text-sky-300">推荐</span>
                ) : null}
              </button>
            );
          })}
        </div>
        <p className="text-xs text-muted-foreground">
          {versions.length === 0
            ? "还没有策略版本；先在「策略与回测」里建一个。"
            : `区间 ${days} 天推荐 ${recommended}；周期必须与策略版本一致，没有该周期版本的档位不可选。`}
        </p>
      </fieldset>

      <fieldset className="space-y-2">
        <legend className="text-sm text-muted-foreground">回测标的</legend>
        {lockedInstrumentId ? (
          <p className="text-sm text-muted-foreground">
            固定为当前详情页的 <span className="font-mono">{lockedInstrumentId}</span>
            ；只对当前标的运行。
          </p>
        ) : version === null || version.instrument_ids.length === 0 ? (
          <p className="text-sm text-muted-foreground">
            该版本还没有标的。先在「调整标的」里补充标的。
          </p>
        ) : (
          <ul className="flex flex-wrap gap-2">
            {version.instrument_ids.map((instId) => {
              const item = plan === null ? null : planItemOf(plan, instId);
              return (
                <li key={instId}>
                  <label className="flex items-center gap-2 rounded-full border px-3 py-1 text-xs">
                    <input
                      type="checkbox"
                      checked={selectedInstruments.includes(instId)}
                      onChange={(event) => toggleInstrument(instId, event.target.checked)}
                    />
                    <span className="font-mono">{instId}</span>
                    {item === null ? null : (
                      <span
                        className={cn(
                          "text-[11px]",
                          item.bars_needed === 0
                            ? "text-muted-foreground"
                            : "text-amber-700 dark:text-amber-400",
                        )}
                        data-testid={`availability-${instId}`}
                      >
                        {availabilityNote(item)}
                      </span>
                    )}
                  </label>
                </li>
              );
            })}
          </ul>
        )}
        {lockedInstrumentId && !instrumentReady ? (
          <p className="text-sm text-destructive">该策略版本不包含当前标的，请选择其他版本。</p>
        ) : null}
        <p className="text-xs" data-testid="backtest-plan-cost">
          {planLoading
            ? "正在计算回填成本…"
            : planError !== null
              ? `回填计划读取失败：${planError}`
              : plan === null
                ? "勾选标的后显示回填成本。"
                : planCostText(planSummary(plan))}
        </p>
        {plan !== null && launchSource === null ? (
          <p className="text-sm text-destructive">
            所选标的跨现货与永续两类，一次回测只允许一个数据源；请分开跑。
          </p>
        ) : null}
      </fieldset>

      <div className="grid gap-4 sm:grid-cols-3">
        <label className={LABEL_CLASS}>
          <span className="text-muted-foreground">初始资金</span>
          <input
            className={INPUT_CLASS}
            inputMode="decimal"
            value={fields.initialCapital}
            onChange={(event) => update({ initialCapital: event.target.value })}
            required
          />
        </label>
        <label className={LABEL_CLASS}>
          <span className="text-muted-foreground">单标的投入上限（计价货币）</span>
          <input
            className={INPUT_CLASS}
            inputMode="decimal"
            value={fields.positionSize}
            onChange={(event) => update({ positionSize: event.target.value })}
            required
          />
        </label>
        <label className={LABEL_CLASS}>
          <span className="text-muted-foreground">单标的仓位上限（0 到 1 的比例）</span>
          <input
            className={INPUT_CLASS}
            inputMode="decimal"
            value={fields.maxPositionPct}
            onChange={(event) => update({ maxPositionPct: event.target.value })}
            required
          />
        </label>
      </div>

      <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
        <label className={LABEL_CLASS}>
          <span className="text-muted-foreground">挂单手续费（bps）</span>
          <input
            className={INPUT_CLASS}
            inputMode="decimal"
            value={fields.costs.maker_fee_bps}
            onChange={(event) => updateCost("maker_fee_bps", event.target.value)}
            required
          />
        </label>
        <label className={LABEL_CLASS}>
          <span className="text-muted-foreground">吃单手续费（bps）</span>
          <input
            className={INPUT_CLASS}
            inputMode="decimal"
            value={fields.costs.taker_fee_bps}
            onChange={(event) => updateCost("taker_fee_bps", event.target.value)}
            required
          />
        </label>
        <label className={LABEL_CLASS}>
          <span className="text-muted-foreground">滑点（bps）</span>
          <input
            className={INPUT_CLASS}
            inputMode="decimal"
            value={fields.costs.slippage_bps}
            onChange={(event) => updateCost("slippage_bps", event.target.value)}
            required
          />
        </label>
        <label className={LABEL_CLASS}>
          <span className="text-muted-foreground">买卖价差（bps）</span>
          <input
            className={INPUT_CLASS}
            inputMode="decimal"
            value={fields.costs.spread_bps}
            onChange={(event) => updateCost("spread_bps", event.target.value)}
            required
          />
        </label>
      </div>

      <div className="grid gap-4 sm:grid-cols-3">
        <label className={LABEL_CLASS}>
          <span className="text-muted-foreground">计价货币</span>
          <input
            className={INPUT_CLASS}
            value={fields.quoteCurrency}
            onChange={(event) => update({ quoteCurrency: event.target.value })}
            required
          />
        </label>
        <label className={LABEL_CLASS}>
          <span className="text-muted-foreground">执行模型</span>
          <select
            className={INPUT_CLASS}
            value={fields.executionModel}
            onChange={(event) =>
              update({ executionModel: event.target.value as ExecutionModel })
            }
          >
            {EXECUTION_MODEL_OPTIONS.map((option) => (
              <option key={option.value} value={option.value}>
                {option.label}
              </option>
            ))}
          </select>
        </label>
        <label className="flex items-center gap-2 self-end rounded-md border px-3 py-2 text-sm">
          <input
            type="checkbox"
            checked={fields.fundingEnabled}
            onChange={(event) => update({ fundingEnabled: event.target.checked })}
          />
          <span>永续计入资金费</span>
        </label>
      </div>

      <p className="rounded-md border px-3 py-2 text-xs text-muted-foreground">
        将使用{" "}
        {version === null
          ? "（尚未选择版本）"
          : `${versionLabel(version.version)}（${version.version_id}），周期 ${version.timeframe}，区间 ${window.startDate} ~ ${window.endDate}，数据源 ${launchSource ?? "（按标的类别解析）"}`}
        。该描述与提交的请求一致，便于回看时确认用的是哪一版。
      </p>

      <div className="flex items-center justify-between gap-3">
        <span className="text-xs text-muted-foreground">
          {runCount !== undefined ? `${runCount} 条该策略回测记录` : ""}
        </span>
        <Button type="submit" disabled={!ready || busy}>
          {busy ? "提交中…" : submitLabel}
        </Button>
      </div>
    </form>
  );
}
