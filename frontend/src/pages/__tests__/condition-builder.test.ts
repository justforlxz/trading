import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { describe, expect, it } from "vitest";

import type { ConditionCatalogResponse } from "../../lib/api";
import type { ConditionCatalogState } from "../../lib/condition-catalog";
import {
  buildRule,
  defaultDraft,
  draftFromRuleJson,
  indicatorOptions,
  type StrategyRuleDraft,
} from "../../lib/strategy-builder";
import {
  StrategyDefinitionFields,
  type StrategyDefinitionFieldsProps,
} from "../strategies/condition-builder";

/** 与后端 `GET /api/indicators/conditions` 同形状：单输出、多输出、有参数与无参数各覆盖。 */
const CATALOG: ConditionCatalogResponse = {
  items: [
    {
      indicator: "rsi",
      title: "RSI",
      summary: "相对强弱",
      outputs: [{ name: "rsi", title: "RSI" }],
      params: [
        { name: "period", title: "周期", kind: "int", default: 14, minimum: 1, maximum: 500 },
      ],
      min_bars: 15,
    },
    {
      indicator: "close",
      title: "收盘价",
      summary: "收盘价",
      outputs: [{ name: "close", title: "收盘价" }],
      params: [],
      min_bars: 1,
    },
    {
      indicator: "macd",
      title: "MACD",
      summary: "快慢均线之差",
      outputs: [
        { name: "macd", title: "DIF" },
        { name: "signal", title: "DEA" },
        { name: "hist", title: "柱" },
      ],
      params: [
        { name: "fast", title: "快线周期", kind: "int", default: 12, minimum: 1, maximum: 500 },
        { name: "slow", title: "慢线周期", kind: "int", default: 26, minimum: 1, maximum: 500 },
        { name: "signal", title: "信号线周期", kind: "int", default: 9, minimum: 1, maximum: 500 },
      ],
      min_bars: 34,
    },
    {
      indicator: "keltner",
      title: "肯特纳通道",
      summary: "均线与 ATR 通道",
      outputs: [
        { name: "upper", title: "上轨" },
        { name: "middle", title: "中轨" },
        { name: "lower", title: "下轨" },
      ],
      params: [
        { name: "period", title: "周期", kind: "int", default: 20, minimum: 1, maximum: 500 },
        {
          name: "ma_mode",
          title: "中轨均线",
          kind: "string",
          default: "ema",
          options: ["ema", "sma"],
        },
        { name: "mult", title: "通道倍数", kind: "float", default: 2, minimum: 0.1, maximum: 10 },
      ],
      min_bars: 20,
    },
  ],
};

const READY: ConditionCatalogState = { catalog: CATALOG, loading: false, error: null };

function render(
  overrides: Partial<StrategyDefinitionFieldsProps> = {},
  draft?: StrategyRuleDraft,
): string {
  const base: StrategyDefinitionFieldsProps = {
    catalogState: READY,
    draft: draft ?? defaultDraft(CATALOG),
    errors: {},
    onChange: () => undefined,
    ...overrides,
  };
  return renderToStaticMarkup(createElement(StrategyDefinitionFields, base));
}

describe("条件构造器", () => {
  it("下拉选项逐项来自后端清单，多输出指标能选到具体一列", () => {
    const html = render();
    const options = indicatorOptions(CATALOG);

    for (const option of options) {
      expect(html).toContain(`value="${option.value}"`);
      expect(html).toContain(option.label);
    }
    expect(html).toContain("value=\"macd::hist\"");
    expect(html).toContain("MACD(12,26,9) · 柱");
    // 清单之外的指标名不应出现：下拉没有写死任何选项。
    expect(html).not.toContain("布林带");
  });

  it("进场、出场各一组条件，组间关系可切换，且没有 JSON 输入框", () => {
    const html = render();

    expect(html).toContain("进场条件");
    expect(html).toContain("出场");
    expect(html.match(/aria-pressed="true"/g)?.length).toBe(2);
    expect(html).toContain("全部满足");
    expect(html).toContain("任一满足");
    expect(html).toContain("+ 添加条件");
    expect(html).not.toContain("<textarea");
    expect(html).not.toContain("规则 JSON");
  });

  it("出场带止盈、止损与反向信号，仓位写每次投入百分比", () => {
    const html = render();

    expect(html).toContain("止盈");
    expect(html).toContain("止损");
    expect(html).toContain("反向信号");
    expect(html).toContain("平仓");
    expect(html).toContain("忽略");
    expect(html).toContain("仓位：每次投入");
    expect(html).toContain('value="10"');
  });

  it("字段级错误直接渲染在对应控件旁边", () => {
    const html = render({ errors: { "entry.0.right.value": "比较值不能为空" } });

    expect(html).toContain("比较值不能为空");
    expect(html).toContain('aria-invalid="true"');
    expect(html).toContain('aria-describedby="entry.0-errors"');
  });

  it("已有版本的规则回填后按原值渲染", () => {
    const hydrated = draftFromRuleJson(
      {
        timeframe: "4h",
        direction: "short_only",
        entry: {
          logic: "or",
          conditions: [
            {
              left: { indicator: "macd", output: "hist", fast: 12, slow: 26, signal: 9 },
              op: "cross_below",
              right: { value: 0 },
            },
          ],
        },
        exit: {
          logic: "and",
          conditions: [
            {
              left: { indicator: "rsi", output: "rsi", period: 7 },
              op: "gt",
              right: { value: 70 },
            },
          ],
          take_profit_pct: 12,
          stop_loss_pct: 4,
          reverse_signal: false,
        },
      },
      { type: "equal_weight", weight: 0.2 },
      CATALOG,
    );

    const html = render({}, hydrated);
    expect(html).toContain("value=\"macd::hist\"");
    expect(html).toContain("value=\"cross_below\"");
    expect(html).toContain('value="7"');
    expect(html).toContain('value="12"');
    expect(html).toContain('value="4"');
    expect(html).toContain('value="20"');
    const built = buildRule(hydrated, CATALOG, { timeframe: "4h", direction: "short_only" });
    expect((built.rule.entry as { logic: string }).logic).toBe("or");
    expect((built.rule.exit as { logic: string }).logic).toBe("and");
  });

  it("旧版本没有反向信号字段时显示「未声明」并说明不会补值", () => {
    const hydrated = draftFromRuleJson(
      {
        entry: {
          logic: "and",
          conditions: [{ left: { indicator: "rsi" }, op: "lt", right: { value: 30 } }],
        },
        exit: {
          logic: "or",
          conditions: [{ left: { indicator: "rsi" }, op: "gt", right: { value: 70 } }],
        },
      },
      { type: "equal_weight", weight: 0.1 },
      CATALOG,
    );

    const html = render({}, hydrated);
    expect(hydrated.reverseSignal).toBeNull();
    expect(html).toContain('<option value="" selected="">未声明</option>');
    expect(html).toContain("旧版本没有反向信号字段");
    expect(html).not.toContain('<option value="close" selected="">');
  });

  it("旧版本没有仓位规则时仓位留空，由校验提示填写", () => {
    const hydrated = draftFromRuleJson(
      {
        entry: {
          logic: "and",
          conditions: [{ left: { indicator: "rsi" }, op: "lt", right: { value: 30 } }],
        },
        exit: {
          logic: "or",
          conditions: [{ left: { indicator: "rsi" }, op: "gt", right: { value: 70 } }],
        },
      },
      null,
      CATALOG,
    );

    const html = render({}, hydrated);
    expect(html).toMatch(/aria-label="每次投入比例"[^>]*value=""/);
  });

  it("清单读不到时不渲染选项，写清错误而不是用内置清单顶替", () => {
    const html = render({
      catalogState: { catalog: null, loading: false, error: "指标清单加载失败" },
    });

    expect(html).toContain("指标清单加载失败");
    expect(html).not.toContain("<option value=\"rsi::rsi\"");
  });
});


describe("字符串参数用下拉选择", () => {
  it("肯特纳的中轨均线渲染成下拉，选项就是后端给的白名单", () => {
    const draft = defaultDraft(CATALOG);
    draft.entry.rows[0] = {
      left: {
        indicator: "keltner",
        output: "upper",
        params: { period: "20", ma_mode: "ema", mult: "2" },
      },
      op: "gt",
      right: { kind: "value", value: "0" },
    };

    const html = render({}, draft);

    expect(html).toMatch(/<select[^>]*aria-label="中轨均线"/);
    expect(html).toContain('<option value="ema" selected="">ema</option>');
    expect(html).toContain('<option value="sma">sma</option>');
    // 数值参数仍然是输入框，不会被一起改成下拉。
    expect(html).toMatch(/aria-label="通道倍数"|中轨均线[\s\S]*通道倍数/);
  });
});

describe("比较方式包含等于", () => {
  it("比较方式下拉里有「大于等于」，ADX >= 30 因此可配", () => {
    const html = render();

    expect(html).toContain('<option value="gte">大于等于</option>');
    expect(html).toContain('<option value="lte">小于等于</option>');
  });
});
