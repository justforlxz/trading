/**
 * 副图与叠加指标的数据整理。
 *
 * 这里只做「把接口给的指标序列对齐到 K 线时间轴」和「把目录里的参数与用户存过的
 * 参数合成一份」两件事：指标数值一律来自 `/api/indicators/series`，前端不自己算
 * MACD / RSI / 布林带（回测里已经有一份指标引擎，两份实现必然算出两个值）。
 *
 * 参数一律由 `/api/indicators` 声明（名字、默认值、上下限），本模块不写死周期：
 * 目录里没有的指标不发请求，目录里没有的参数不提交。
 */

import type { IndicatorDefinition, IndicatorParamValue, IndicatorSeries } from "./api";
import { chartTimestamp } from "./chart-view";

/** 两个副图用到的指标名，顺序即渲染顺序（最后一个在底部，拿到时间轴）。 */
export const PANE_INDICATORS = ["macd", "rsi"] as const;

/** 主图叠加的布林带。 */
export const OVERLAY_INDICATOR = "bollinger";

/** 一个副图指标：曲线列与柱状列，列名就是 `/indicators/series` 的输出字段。 */
export type PaneSpec = { key: (typeof PANE_INDICATORS)[number]; lines: string[]; bar: string | null };

export const PANE_SPECS: PaneSpec[] = [
  { key: "macd", lines: ["macd", "signal"], bar: "hist" },
  { key: "rsi", lines: ["rsi"], bar: null },
];

/** 布林带的三条线，顺序即上轨、中轨、下轨。 */
export const BOLLINGER_COLUMNS = ["upper", "middle", "lower"] as const;

/** 图表要取的指标清单：两个副图 + 主图叠加。 */
export const CHART_INDICATOR_NAMES: string[] = [...PANE_INDICATORS, OVERLAY_INDICATOR];

/** 指标名 → 图例前缀；只是显示用，不参与计算。 */
const INDICATOR_LABELS: Record<string, string> = {
  macd: "MACD",
  rsi: "RSI",
  bollinger: "BOLL",
};

/** 指标名 → 参数表；键是目录里的指标名，值是目录里声明的参数名。 */
export type IndicatorParams = Record<string, Record<string, IndicatorParamValue>>;

/**
 * 目录里的声明 → 参数默认值。
 *
 * `stored` 是设置文档里存过的参数（`display.indicator_params`）。只取目录里存在的
 * 指标与参数，其余一律忽略：存进去的旧名字不再发给接口，否则整张图都会 422。
 */
export function resolveIndicatorParams(
  catalog: readonly IndicatorDefinition[],
  stored: Record<string, Record<string, IndicatorParamValue>> | undefined,
): IndicatorParams {
  const resolved: IndicatorParams = {};
  for (const definition of catalog) {
    if (!CHART_INDICATOR_NAMES.includes(definition.name)) continue;
    const values: Record<string, IndicatorParamValue> = {};
    for (const param of definition.params) {
      values[param.name] = stored?.[definition.name]?.[param.name] ?? param.default;
    }
    resolved[definition.name] = values;
  }
  return resolved;
}

/**
 * 参数表 → 接口的 `params` 通道；没有参数的指标不发空对象。
 *
 * 接口要求 `params` 里的键必须是本次 `names` 里的指标，多一个就整体 422。
 */
export function requestParams(params: IndicatorParams): IndicatorParams {
  const requested: IndicatorParams = {};
  for (const [name, values] of Object.entries(params)) {
    if (Object.keys(values).length > 0) requested[name] = values;
  }
  return requested;
}

/** 图例标题：指标名 + 当前参数（按目录声明的顺序），例如 `MACD 12,26,9`。 */
export function indicatorTitle(
  definition: IndicatorDefinition,
  params: Record<string, IndicatorParamValue>,
): string {
  const label = INDICATOR_LABELS[definition.name] ?? definition.name.toUpperCase();
  if (definition.params.length === 0) return label;
  const values = definition.params.map((param) => String(params[param.name] ?? param.default));
  return `${label} ${values.join(",")}`;
}

/** 按指标名取一条序列；没有这个指标时返回 `undefined`。 */
export function seriesByName(
  series: readonly IndicatorSeries[],
  name: string,
): IndicatorSeries | undefined {
  return series.find((row) => row.name === name);
}

/** 对齐后的副图一行：时间与每一列的数值，未定义的位置是 `null`。 */
export type IndicatorRow = { time: number; values: Record<string, number | null> };

/**
 * 指标序列 → 与主图时间轴逐根对齐的行。
 *
 * 逻辑下标必须与主图一致，三张图的时间轴才可能联动：指标的前 N 根（热身期）与
 * 停在最后一个收盘价之前的点都保留成 `null`，不能直接丢掉，否则副图会整体左移，
 * 同一个逻辑下标在两个图上指向不同的 K 线。
 */
export function indicatorRows(
  points: IndicatorSeries["points"] | undefined,
  columns: readonly string[],
  times: readonly number[],
): IndicatorRow[] {
  const byTime = new Map<number, Record<string, string | null>>();
  for (const point of points ?? []) {
    const stamp = chartTimestamp(point.time);
    if (stamp === null) continue;
    byTime.set(stamp, point.values);
  }
  return times.map((time) => {
    const values = byTime.get(time);
    const row: Record<string, number | null> = {};
    for (const column of columns) {
      const raw = values?.[column];
      const parsed = raw === null || raw === undefined ? Number.NaN : Number(raw);
      row[column] = Number.isFinite(parsed) ? parsed : null;
    }
    return { time, values: row };
  });
}
