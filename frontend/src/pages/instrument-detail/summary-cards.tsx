/**
 * 详情页上方的两条事实带：
 *
 * - 「我的持仓」是全宽信息带（原型 detail-v8 第 1 块，54px），只回答有没有仓、成本多少；
 * - 「分析指标」是右栏末卡（第 6 块），两列五行，把散在旧版五张卡里的读数收成一张。
 *
 * 两块都只做展示：数值来自 `/api/positions/cards` 与 `/api/instruments/{id}/analysis`，
 * 盈亏、收益率、相关系数一律用后端算好的值，不在组件里二次计算。
 */

import { Card } from "../../components/ui/card";
import { numberText, percentText, textTone } from "../../lib/display";
import { instFormLabel, pnlText, positionSideLabel, uplRatioText } from "../../lib/positions";
import type {
  InstrumentAnalysisIndicators,
  InstrumentAnalysisLevels,
} from "../../lib/api";
import type { PositionCard } from "../../lib/positions";
import { cn } from "../../lib/utils";


export function HoldingsBand({
  card,
  loading,
  error,
}: {
  card: PositionCard | null;
  loading: boolean;
  error: string | null;
}) {
  return (
    <Card data-section="instrument-holdings">
      <div className="flex flex-wrap items-center gap-x-5 gap-y-2 px-4 py-3">
        <div className="flex items-center gap-2">
          <span className="rounded border px-1.5 py-0.5 text-[10px] font-semibold tracking-wide text-muted-foreground">
            持仓
          </span>
          {card ? (
            <>
              <span className="text-sm font-medium">
                {[instFormLabel(card.inst_type), card.display_symbol].filter(Boolean).join(" ")}
              </span>
              <span className="font-mono tabular-nums text-[11px] text-muted-foreground">
                {positionSideLabel(card.pos_side)} {card.size}
              </span>
            </>
          ) : (
            <span className="text-sm text-muted-foreground">
              {loading ? "正在读取持仓…" : "当前无持仓"}
            </span>
          )}
        </div>

        {card ? (
          <>
            <BandFact label="成本" value={card.avg_px} />
            <BandFact label="浮盈亏" value={pnlText(card.upl)} tone={textTone(card.upl)} />
            <BandFact
              label="收益率"
              value={uplRatioText(card.upl_ratio)}
              tone={textTone(card.upl_ratio)}
            />
            <BandFact label="杠杆" value={card.lever == null ? "—" : `${card.lever}×`} />
            <BandFact label="标记价" value={card.mark_px ?? "—"} />
          </>
        ) : null}

        {error ? (
          <span className="text-[11px] text-rose-700 dark:text-rose-400">{error}</span>
        ) : null}
      </div>
    </Card>
  );
}

function BandFact({ label, value, tone }: { label: string; value: string; tone?: string }) {
  return (
    <div className="flex items-baseline gap-1.5">
      <span className="text-[11px] text-muted-foreground">{label}</span>
      <span className={cn("font-mono tabular-nums text-sm", tone)}>{value}</span>
    </div>
  );
}

type Metric = { label: string; value: string; tone?: string };


/**
 * 右栏的「读数」：后端生成的中文判读句子。
 *
 * 原来它占满一整行；原型 detail-v8 的右栏高度比左边 K 线短，把这部分放进右栏既补足
 * 了有用信息，也让两列底边对齐（见 `design.md` §5.5）。
 */
export function ReadingsCard({ readings }: { readings: readonly string[] | null }) {
  return (
    <Card data-section="instrument-readings">
      <div className="flex items-baseline justify-between gap-2 px-3 pt-3 pb-2">
        <h2 className="text-sm font-semibold tracking-tight">读数</h2>
        <span className="text-[11px] text-muted-foreground">
          {readings ? `${readings.length} 条` : "未生成"}
        </span>
      </div>
      <div className="flex flex-col gap-2 px-3 pb-3">
        {readings && readings.length > 0 ? (
          readings.map((sentence) => (
            <p key={sentence} className="text-[11px] leading-5 text-foreground/85">
              {sentence}
            </p>
          ))
        ) : (
          <p className="text-[11px] text-muted-foreground">未生成</p>
        )}
      </div>
    </Card>
  );
}
/** 右栏末卡：两列五行，每格一个标签 + 一个数值。 */
export function AnalysisMetricsCard({
  indicators,
  levels,
  changePct,
  benchmark,
  barLabel,
  candleCount,
}: {
  indicators: InstrumentAnalysisIndicators | null;
  levels: InstrumentAnalysisLevels | null;
  changePct: string | null;
  benchmark: { instId: string; coefficient: string | null } | null;
  barLabel: string;
  candleCount: number;
}) {
  const trend = indicators?.trend;
  const momentum = indicators?.momentum;
  const volatility = indicators?.volatility;
  const volume = indicators?.volume;
  const metrics: Metric[] = [
    { label: "MA20 / MA60", value: `${numberText(trend?.ma20)} / ${numberText(trend?.ma60)}` },
    { label: "RSI14", value: numberText(momentum?.rsi14) },
    { label: "MACD", value: numberText(momentum?.macd, 4) },
    { label: "ATR(14)", value: numberText(volatility?.atr14, 4) },
    { label: "20 日高 / 低", value: `${numberText(levels?.high20)} / ${numberText(levels?.low20)}` },
    { label: "成交量", value: numberText(volume?.current, 0) },
    { label: "相对成交量", value: numberText(volume?.relative) },
    { label: "涨跌", value: percentText(changePct), tone: textTone(changePct) },
    {
      label: benchmark ? `对 ${benchmark.instId} 相关` : "对基准相关",
      value: benchmark?.coefficient == null ? "未生成" : numberText(benchmark.coefficient),
      tone: benchmark?.coefficient == null ? undefined : textTone(benchmark.coefficient),
    },
    { label: "数据覆盖", value: candleCount > 0 ? `${barLabel} ${candleCount} 根` : "尚未同步" },
  ];

  return (
    <Card data-section="instrument-metrics">
      <h2 className="px-3 pt-3 pb-2 text-sm font-semibold tracking-tight">分析指标</h2>
      <dl className="grid grid-cols-2 gap-x-3 gap-y-2 px-3 pb-3">
        {metrics.map((metric) => (
          <div key={metric.label} className="min-w-0">
            <dt className="truncate text-[11px] text-muted-foreground">{metric.label}</dt>
            <dd className={cn("truncate font-mono tabular-nums text-xs", metric.tone)}>
              {metric.value}
            </dd>
          </div>
        ))}
      </dl>
    </Card>
  );
}
