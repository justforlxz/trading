/**
 * 详情页「AI 建议」紧凑卡（原型 detail-v8 的右栏首卡，约 180px）。
 *
 * 纯展示：数据由页面数据层调用 `POST /api/instruments/{id}/advice` 取回后传进来，
 * 组件本身不发请求。入场区间该不该动手只看服务端的 `entry_status`，不在这里比较价格。
 *
 * 卡内边距比 `Card` 默认的 `p-6` 小：这张卡是右栏的 54px 级信息卡，用 24px 内边距
 * 会把它撑到 260px 以上，与 K 线那一列对不齐。详见 `.agents/spec/design/design.md`
 * 的「详情页紧凑卡」一节。
 */

import { useState } from "react";

import { Card } from "../../components/ui/card";
import {
  ADVICE_SENTIMENT_LABELS,
  ADVICE_SENTIMENT_TONES,
  adviceActionLabel,
  adviceActionTone,
  adviceEntryHint,
  advicePositionText,
  adviceStampText,
  confidenceText,
  entryRangeText,
  riskRewardText,
  type AdviceCardState,
} from "../../lib/advice";
import { formatUtcTime } from "../../lib/display";
import { cn } from "../../lib/utils";

const TONE_MUTED = "text-muted-foreground";
const TONE_UP = "text-emerald-700 dark:text-emerald-400";
const TONE_DOWN = "text-rose-700 dark:text-rose-400";


function hintTone(status: string): string {
  if (status === "in_range") return TONE_UP;
  if (status === "unknown") return TONE_MUTED;
  return "text-amber-700 dark:text-amber-400";
}

function Fact({ label, value, tone }: { label: string; value: string; tone?: string }) {
  return (
    <div className="min-w-0">
      <dt className="text-[11px] text-muted-foreground">{label}</dt>
      <dd className={cn("truncate font-mono tabular-nums text-sm", tone)}>{value}</dd>
    </div>
  );
}

export type AdviceCardProps = {
  state: AdviceCardState;
  refreshing: boolean;
  positionCost: string | null;
  onRefresh: () => void;
};

export function AdviceCard({ state, refreshing, positionCost, onRefresh }: AdviceCardProps) {
  const [whyOpen, setWhyOpen] = useState(false);

  return (
    <Card data-section="instrument-advice">
      <div className="flex items-baseline justify-between gap-2 px-3 pt-3 pb-2">
        <div className="flex min-w-0 flex-wrap items-center gap-2">
          <h2 className="text-sm font-semibold tracking-tight">AI 建议</h2>
          {state.kind === "ready" ? (
            <>
              <span
                className={cn(
                  "rounded-full border px-2 py-0.5 text-[11px] font-medium",
                  adviceActionTone(state.response.advice.action),
                )}
              >
                {adviceActionLabel(state.response.advice.action)}
              </span>
              {confidenceText(state.response.advice.confidence) ? (
                <span className="font-mono tabular-nums text-[11px] text-muted-foreground">
                  {confidenceText(state.response.advice.confidence)}
                </span>
              ) : null}
              {advicePositionText(state.response.context, positionCost) ? (
                <span className="truncate text-[11px] text-muted-foreground">
                  {advicePositionText(state.response.context, positionCost)}
                </span>
              ) : null}
            </>
          ) : null}
        </div>
        <button
          type="button"
          aria-label="重新分析"
          disabled={refreshing || state.kind === "loading"}
          onClick={onRefresh}
          className={cn(
            "inline-flex h-6 shrink-0 items-center rounded-md border px-1.5 text-[11px] hover:bg-accent disabled:opacity-50",
            refreshing && "opacity-50",
          )}
        >
          ↻
        </button>
      </div>

      {state.kind === "loading" ? (
        <p role="status" className="px-3 pb-3 text-[11px] text-muted-foreground">
          正在取分析结果…
        </p>
      ) : null}

      {state.kind === "error" ? (
        <p role="alert" className="px-3 pb-3 text-[11px] text-rose-700 dark:text-rose-400">
          分析失败，可重试
          <span className="ml-2 text-muted-foreground">{state.message}</span>
        </p>
      ) : null}

      {state.kind === "ready" ? (
        <ReadyBody
          response={state.response}
          refreshing={refreshing}
          whyOpen={whyOpen}
          onToggleWhy={() => setWhyOpen((open) => !open)}
        />
      ) : null}
    </Card>
  );
}

function ReadyBody({
  response,
  refreshing,
  whyOpen,
  onToggleWhy,
}: {
  response: Extract<AdviceCardState, { kind: "ready" }>["response"];
  refreshing: boolean;
  whyOpen: boolean;
  onToggleWhy: () => void;
}) {
  const { advice, context, entry_status: entryStatus } = response;
  const sentiment = advice.sentiment;
  const reward = riskRewardText(response.risk_reward);
  return (
    <>
      <dl className="grid grid-cols-2 gap-x-3 gap-y-2 px-3 pb-2">
        <Fact label="入场" value={entryRangeText(advice.entry_low, advice.entry_high)} />
        <Fact label="盈亏比" value={reward} />
        <Fact label="止损" value={advice.stop_price ?? "—"} tone={TONE_DOWN} />
        <Fact label="目标" value={advice.target_price ?? "—"} tone={TONE_UP} />
        <div className="min-w-0">
          <dt className="text-[11px] text-muted-foreground">情绪</dt>
          <dd
            className={cn(
              "truncate text-[11px] font-medium",
              sentiment ? ADVICE_SENTIMENT_TONES[sentiment] : TONE_MUTED,
            )}
          >
            {sentiment ? ADVICE_SENTIMENT_LABELS[sentiment] : "无新闻"}
            {advice.sentiment_score ? ` ${advice.sentiment_score}` : ""}
          </dd>
        </div>
        <div className="min-w-0">
          <dt className="text-[11px] text-muted-foreground">更新</dt>
          <dd className="truncate font-mono tabular-nums text-[11px] text-muted-foreground">
            {adviceStampText(refreshing, response.generated_at, response.elapsed_ms)}
          </dd>
        </div>
      </dl>

      <p className={cn("px-3 pb-2 text-[11px]", hintTone(entryStatus))}>
        {adviceEntryHint(entryStatus, context, advice.entry_low, advice.entry_high)}
      </p>

      <div className="border-t px-3 py-1.5">
        <button
          type="button"
          aria-expanded={whyOpen}
          onClick={onToggleWhy}
          className="text-[11px] text-muted-foreground hover:underline"
        >
          {whyOpen ? "收起 ▴" : "理由与依据 ▾"}
        </button>
      </div>

      {whyOpen ? (
        <div className="border-t px-3 py-2">
          <ul className="flex flex-col gap-1">
            {advice.reasons.map((reason) => (
              <li key={reason} className="text-[11px]">
                · {reason}
              </li>
            ))}
          </ul>
          {response.news_refs.length > 0 ? (
            <ul className="mt-1.5 flex flex-col gap-0.5">
              {response.news_refs.map((item) => (
                <li key={`${item.index}-${item.url}`} className="text-[10px] text-muted-foreground">
                  [{item.index}] {item.title}
                  {item.published ? ` · ${item.published}` : ""}
                </li>
              ))}
            </ul>
          ) : null}
          <p className="mt-1.5 text-[10px] text-muted-foreground">
            数据时间 {formatUtcTime(response.as_of)} · 模型 {response.model}
            {response.cached ? " · 命中缓存" : ""}
          </p>
        </div>
      ) : null}
    </>
  );
}
