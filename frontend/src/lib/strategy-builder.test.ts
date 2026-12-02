import { describe, expect, it } from "vitest";

import type { ConditionCatalogResponse } from "./api";
import {
  OPERATOR_OPTIONS,
  buildRule,
  defaultDraft,
  draftFromRuleJson,
  indicatorOptions,
  refWithOption,
  validateDraft,
  type ConditionDraft,
  type StrategyRuleDraft,
} from "./strategy-builder";

/** 与后端 `GET /api/indicators/conditions` 同形状的清单：单输出、多输出、带参数与无参数各一。 */
const CATALOG: ConditionCatalogResponse = {
  items: [
    {
      indicator: "rsi",
      title: "RSI",
      summary: "相对强弱",
      outputs: [{ name: "rsi", title: "RSI" }],
      params: [
        {
          name: "period",
          title: "周期",
          kind: "int",
          default: 14,
          minimum: 1,
          maximum: 500,
        },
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
      indicator: "sma",
      title: "MA",
      summary: "简单均线",
      outputs: [{ name: "sma", title: "均线" }],
      params: [
        {
          name: "period",
          title: "周期",
          kind: "int",
          default: 20,
          minimum: 1,
          maximum: 500,
        },
      ],
      min_bars: 21,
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
      indicator: "bollinger",
      title: "布林带",
      summary: "均线与标准差带",
      outputs: [
        { name: "upper", title: "上轨" },
        { name: "middle", title: "中轨" },
        { name: "lower", title: "下轨" },
      ],
      params: [
        { name: "period", title: "周期", kind: "int", default: 20, minimum: 1, maximum: 500 },
        { name: "multiplier", title: "倍数", kind: "float", default: 2, minimum: 0.1, maximum: 10 },
      ],
      min_bars: 21,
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
        { name: "atr_period", title: "ATR 周期", kind: "int", default: 20, minimum: 1, maximum: 500 },
        { name: "mult", title: "通道倍数", kind: "float", default: 2, minimum: 0.1, maximum: 10 },
      ],
      min_bars: 20,
    },
  ],
};

const META = { timeframe: "1d", direction: "long_only" } as const;

function rsiBelow(): ConditionDraft {
  return {
    left: { indicator: "rsi", output: "rsi", params: { period: "14" } },
    op: "lt",
    right: { kind: "value", value: "30" },
  };
}

function closeAboveMa(): ConditionDraft {
  return {
    left: { indicator: "close", output: "close", params: {} },
    op: "gt",
    right: {
      kind: "indicator",
      indicator: "sma",
      output: "sma",
      params: { period: "20" },
    },
  };
}

function rsiAbove(): ConditionDraft {
  return {
    left: { indicator: "rsi", output: "rsi", params: { period: "14" } },
    op: "gt",
    right: { kind: "value", value: "70" },
  };
}

function draft(overrides: Partial<StrategyRuleDraft> = {}): StrategyRuleDraft {
  return {
    entry: { logic: "and", rows: [rsiBelow(), closeAboveMa()] },
    exit: { logic: "or", rows: [rsiAbove()] },
    takeProfitPct: "10",
    stopLossPct: "5",
    reverseSignal: true,
    positionPct: "10",
    positionSizingBase: null,
    ...overrides,
  };
}

describe("指标选项来自后端清单", () => {
  it("每个指标输出一个选项，多输出指标逐个列出，标签用清单里的标题与默认参数", () => {
    const options = indicatorOptions(CATALOG);

    expect(options.map((option) => option.label)).toEqual([
      "RSI(14)",
      "收盘价",
      "MA(20)",
      "MACD(12,26,9) · DIF",
      "MACD(12,26,9) · DEA",
      "MACD(12,26,9) · 柱",
      "布林带(20,2) · 上轨",
      "布林带(20,2) · 中轨",
      "布林带(20,2) · 下轨",
      "肯特纳通道(20,ema,20,2) · 上轨",
      "肯特纳通道(20,ema,20,2) · 中轨",
      "肯特纳通道(20,ema,20,2) · 下轨",
    ]);
    expect(options.map((option) => [option.indicator, option.output])).toEqual([
      ["rsi", "rsi"],
      ["close", "close"],
      ["sma", "sma"],
      ["macd", "macd"],
      ["macd", "signal"],
      ["macd", "hist"],
      ["bollinger", "upper"],
      ["bollinger", "middle"],
      ["bollinger", "lower"],
      ["keltner", "upper"],
      ["keltner", "middle"],
      ["keltner", "lower"],
    ]);
    expect(new Set(options.map((option) => option.value)).size).toBe(options.length);
  });
});

describe("拼规则：AC1 的 RSI(14) < 30 且 收盘价 > MA(20)", () => {
  it("按后端契约生成完整请求体里的 rule_json 与 position_sizing", () => {
    const built = buildRule(draft(), CATALOG, META);

    expect(built.rule).toEqual({
      timeframe: "1d",
      direction: "long_only",
      entry: {
        logic: "and",
        conditions: [
          {
            left: { indicator: "rsi", output: "rsi", period: 14 },
            op: "lt",
            right: { value: 30 },
          },
          {
            left: { indicator: "close", output: "close" },
            op: "gt",
            right: { indicator: "sma", output: "sma", period: 20 },
          },
        ],
      },
      exit: {
        logic: "or",
        conditions: [
          {
            left: { indicator: "rsi", output: "rsi", period: 14 },
            op: "gt",
            right: { value: 70 },
          },
        ],
        take_profit_pct: 10,
        stop_loss_pct: 5,
        reverse_signal: true,
      },
      position_sizing: { type: "equal_weight", weight: 0.1 },
    });
    expect(built.positionSizing).toEqual({ type: "equal_weight", weight: 0.1 });
  });

  it("AC4：进场与出场各自记录 and / or", () => {
    const both = buildRule(
      draft({ entry: { logic: "or", rows: [rsiBelow()] }, exit: { logic: "and", rows: [] } }),
      CATALOG,
      META,
    );

    expect((both.rule.entry as { logic: string }).logic).toBe("or");
    expect((both.rule.exit as { logic: string }).logic).toBe("and");
  });

  it("AC3：RSI 周期改成 7 后规则里就是 7", () => {
    const edited = rsiBelow();
    edited.left.params = { period: "7" };
    const built = buildRule(draft({ entry: { logic: "and", rows: [edited] } }), CATALOG, META);

    const condition = (built.rule.entry as { conditions: Array<{ left: { period: number } }> })
      .conditions[0];
    expect(condition.left.period).toBe(7);
  });

  it("多输出指标写入选中的那一列", () => {
    const hist: ConditionDraft = {
      left: { indicator: "macd", output: "hist", params: { fast: "12", slow: "26", signal: "9" } },
      op: "cross_above",
      right: { kind: "value", value: "0" },
    };
    const built = buildRule(draft({ entry: { logic: "and", rows: [hist] } }), CATALOG, META);
    const condition = (
      built.rule.entry as { conditions: Array<{ left: { output: string }; op: string }> }
    ).conditions[0];

    expect(condition.left.output).toBe("hist");
    expect(condition.op).toBe("cross_above");
  });

  it("止盈止损留空时不出现在出场组里，反向信号选忽略时写 false", () => {
    const built = buildRule(
      draft({ takeProfitPct: " ", stopLossPct: "", reverseSignal: false }),
      CATALOG,
      META,
    );

    expect(built.rule.exit).toEqual({
      logic: "or",
      conditions: [
        {
          left: { indicator: "rsi", output: "rsi", period: 14 },
          op: "gt",
          right: { value: 70 },
        },
      ],
      reverse_signal: false,
    });
  });

  it("沿用旧版本的仓位规则：只覆盖 weight，保留已有字段", () => {
    const built = buildRule(
      draft({ positionPct: "25", positionSizingBase: { type: "equal_weight", max_positions: 3 } }),
      CATALOG,
      META,
    );

    expect(built.positionSizing).toEqual({ type: "equal_weight", max_positions: 3, weight: 0.25 });
  });
});

describe("切换指标与输出列", () => {
  it("只换输出列（DIF → DEA）时保留已填的参数", () => {
    const current = {
      indicator: "macd",
      output: "macd",
      params: { fast: "8", slow: "21", signal: "5" },
    };
    const dea = indicatorOptions(CATALOG).find((option) => option.value === "macd::signal");
    expect(dea).toBeDefined();

    expect(refWithOption(CATALOG, current, dea!)).toEqual({
      indicator: "macd",
      output: "signal",
      params: { fast: "8", slow: "21", signal: "5" },
    });
  });

  it("换成别的指标时用清单默认参数，不把上一个指标的取值带过去", () => {
    const current = { indicator: "rsi", output: "rsi", params: { period: "7" } };
    const ma = indicatorOptions(CATALOG).find((option) => option.value === "sma::sma");
    expect(ma).toBeDefined();

    expect(refWithOption(CATALOG, current, ma!)).toEqual({
      indicator: "sma",
      output: "sma",
      params: { period: "20" },
    });
  });
});

describe("提交前校验：字段级错误", () => {
  it("合法草稿没有错误", () => {
    expect(validateDraft(draft(), CATALOG)).toEqual({});
  });

  it("进场条件被清空时报到条件组上", () => {
    const errors = validateDraft(draft({ entry: { logic: "and", rows: [] } }), CATALOG);
    expect(errors).toEqual({ "entry.rows": "进场条件至少需要一条" });
  });

  it("出场条件被清空时报到条件组上", () => {
    const errors = validateDraft(draft({ exit: { logic: "or", rows: [] } }), CATALOG);
    expect(errors).toEqual({ "exit.rows": "出场条件至少需要一条" });
  });

  it("比较值为空时报到那一行的值字段", () => {
    const empty = rsiBelow();
    empty.right = { kind: "value", value: "" };
    const errors = validateDraft(draft({ entry: { logic: "and", rows: [empty, closeAboveMa()] } }), CATALOG);

    expect(errors).toEqual({ "entry.0.right.value": "比较值不能为空" });
  });

  it("指标参数被清空时报到那个参数，越界也报出来", () => {
    const blank = rsiBelow();
    blank.left.params = { period: "" };
    const tooBig = closeAboveMa();
    tooBig.right = { kind: "indicator", indicator: "sma", output: "sma", params: { period: "900" } };

    const errors = validateDraft(
      draft({ entry: { logic: "and", rows: [blank, tooBig] } }),
      CATALOG,
    );

    expect(errors).toEqual({
      "entry.0.left.period": "周期不能为空",
      "entry.1.right.period": "周期必须在 1 到 500 之间",
    });
  });

  it("每次投入比例必须填、且落在 0 到 100 之间", () => {
    expect(validateDraft(draft({ positionPct: "" }), CATALOG)).toEqual({
      positionPct: "请填写每次投入比例",
    });
    expect(validateDraft(draft({ positionPct: "0" }), CATALOG)).toEqual({
      positionPct: "每次投入比例必须在 0 到 100 之间",
    });
  });

  it("止盈止损填了就必须是正数", () => {
    expect(validateDraft(draft({ takeProfitPct: "0", stopLossPct: "-3" }), CATALOG)).toEqual({
      takeProfitPct: "止盈必须是正数",
      stopLossPct: "止损必须是正数",
    });
  });

  it("清单里没有的指标被拦下", () => {
    const unknown = rsiBelow();
    unknown.left = { indicator: "kdj", output: "k", params: {} };
    const errors = validateDraft(draft({ entry: { logic: "and", rows: [unknown] } }), CATALOG);

    expect(errors).toEqual({ "entry.0.left.indicator": "指标不在后端清单里：kdj" });
  });
});

describe("已有版本回填", () => {
  it("拼出来的规则能原样回填再拼一次", () => {
    const built = buildRule(draft(), CATALOG, META);
    const hydrated = draftFromRuleJson(built.rule, built.positionSizing, CATALOG);

    expect(buildRule(hydrated, CATALOG, META)).toEqual(built);
  });

  it("仓位权重换算成百分数，旧字段保留", () => {
    const hydrated = draftFromRuleJson({}, { type: "equal_weight", weight: 0.4, max_positions: 2 }, CATALOG);

    expect(hydrated.positionPct).toBe("40");
    expect(hydrated.positionSizingBase).toEqual({
      type: "equal_weight",
      weight: 0.4,
      max_positions: 2,
    });
  });

  it("缺输出列的单输出指标补齐输出，缺的参数补默认值", () => {
    const hydrated = draftFromRuleJson(
      {
        entry: {
          logic: "and",
          conditions: [
            { left: { indicator: "rsi" }, op: "lt", right: { value: 30 } },
            { left: { indicator: "close" }, op: "gt", right: { indicator: "sma" } },
          ],
        },
        exit: { logic: "or", conditions: [{ left: { indicator: "rsi" }, op: "gt", right: { value: 70 } }] },
      },
      { type: "equal_weight", weight: 0.1 },
      CATALOG,
    );

    expect(hydrated.entry.rows[0].left).toEqual({
      indicator: "rsi",
      output: "rsi",
      params: { period: "14" },
    });
    expect(hydrated.entry.rows[1].right).toEqual({
      kind: "indicator",
      indicator: "sma",
      output: "sma",
      params: { period: "20" },
    });
    expect(validateDraft(hydrated, CATALOG)).toEqual({});
  });

  it("旧版本没有仓位规则时留空，不编造 10%", () => {
    const hydrated = draftFromRuleJson(
      {
        entry: { logic: "and", conditions: [{ left: { indicator: "rsi" }, op: "lt", right: { value: 30 } }] },
        exit: { logic: "or", conditions: [{ left: { indicator: "rsi" }, op: "gt", right: { value: 70 } }] },
      },
      null,
      CATALOG,
    );

    expect(hydrated.positionPct).toBe("");
    expect(hydrated.positionSizingBase).toBeNull();
    expect(validateDraft(hydrated, CATALOG)).toEqual({ positionPct: "请填写每次投入比例" });
  });

  it("旧版本没有反向信号字段时保持未声明，保存时原样不写", () => {
    const hydrated = draftFromRuleJson(
      {
        entry: { logic: "and", conditions: [{ left: { indicator: "rsi" }, op: "lt", right: { value: 30 } }] },
        exit: { logic: "or", conditions: [{ left: { indicator: "rsi" }, op: "gt", right: { value: 70 } }] },
      },
      { type: "equal_weight", weight: 0.1 },
      CATALOG,
    );

    expect(hydrated.reverseSignal).toBeNull();
    const built = buildRule(hydrated, CATALOG, META);
    expect(built.rule.exit).not.toHaveProperty("reverse_signal");
  });

  it("反向信号显式写过就原样保留（true 与 false 都不丢）", () => {
    for (const flag of [true, false]) {
      const hydrated = draftFromRuleJson(
        {
          entry: { logic: "and", conditions: [{ left: { indicator: "rsi" }, op: "lt", right: { value: 30 } }] },
          exit: {
            logic: "or",
            conditions: [{ left: { indicator: "rsi" }, op: "gt", right: { value: 70 } }],
            reverse_signal: flag,
          },
        },
        { type: "equal_weight", weight: 0.1 },
        CATALOG,
      );

      expect(hydrated.reverseSignal).toBe(flag);
      const built = buildRule(hydrated, CATALOG, META);
      expect(built.rule.exit).toMatchObject({ reverse_signal: flag });
    }
  });

  it("全新草稿用清单里的第一个指标，值留空等用户填", () => {
    const fresh = defaultDraft(CATALOG);

    expect(fresh.entry.rows).toHaveLength(1);
    expect(fresh.entry.rows[0].left.indicator).toBe("rsi");
    expect(fresh.exit.rows[0].right).toEqual({ kind: "value", value: "" });
    expect(validateDraft(fresh, CATALOG)).toMatchObject({
      "entry.0.right.value": "比较值不能为空",
      "exit.0.right.value": "比较值不能为空",
    });
  });
});


describe("同一指标出现多次与字符串参数", () => {
  it("两条肯特纳条件各自带自己的 mult，参数互不串", () => {
    const built = buildRule(
      draft({
        entry: {
          logic: "and",
          rows: [
            {
              left: {
                indicator: "keltner",
                output: "upper",
                params: { period: "20", ma_mode: "ema", atr_period: "20", mult: "2.25" },
              },
              op: "gt",
              right: { kind: "value", value: "0" },
            },
            {
              left: {
                indicator: "keltner",
                output: "upper",
                params: { period: "20", ma_mode: "sma", atr_period: "10", mult: "3.25" },
              },
              op: "gt",
              right: { kind: "value", value: "0" },
            },
          ],
        },
      }),
      CATALOG,
      META,
    );

    const conditions = (built.rule.entry as { conditions: Array<{ left: unknown }> }).conditions;
    expect(conditions[0].left).toEqual({
      indicator: "keltner",
      output: "upper",
      period: 20,
      ma_mode: "ema",
      atr_period: 20,
      mult: 2.25,
    });
    expect(conditions[1].left).toEqual({
      indicator: "keltner",
      output: "upper",
      period: 20,
      ma_mode: "sma",
      atr_period: 10,
      mult: 3.25,
    });
  });

  it("字符串参数按字符串提交，不被当成数值 0", () => {
    const built = buildRule(
      draft({
        entry: {
          logic: "and",
          rows: [
            {
              left: {
                indicator: "keltner",
                output: "lower",
                params: { period: "20", ma_mode: "sma", atr_period: "20", mult: "2" },
              },
              op: "lt",
              right: { kind: "value", value: "0" },
            },
          ],
        },
      }),
      CATALOG,
      META,
    );

    const left = (built.rule.entry as { conditions: Array<{ left: Record<string, unknown> }> })
      .conditions[0].left;
    expect(left["ma_mode"]).toBe("sma");
    expect(typeof left["mult"]).toBe("number");
  });

  it("字符串参数不在白名单里时给出字段级错误", () => {
    const errors = validateDraft(
      draft({
        entry: {
          logic: "and",
          rows: [
            {
              left: {
                indicator: "keltner",
                output: "upper",
                params: { period: "20", ma_mode: "wilder", atr_period: "20", mult: "2" },
              },
              op: "gt",
              right: { kind: "value", value: "0" },
            },
          ],
        },
      }),
      CATALOG,
    );

    expect(errors["entry.0.left.ma_mode"]).toContain("ema");
  });

  it("保存后读回：两条肯特纳条件的参数逐项保留", () => {
    const saved = draft({
      entry: {
        logic: "and",
        rows: [
          {
            left: {
              indicator: "keltner",
              output: "upper",
              params: { period: "20", ma_mode: "ema", atr_period: "20", mult: "2.25" },
            },
            op: "gt",
            right: { kind: "value", value: "0" },
          },
          {
            left: {
              indicator: "keltner",
              output: "upper",
              params: { period: "14", ma_mode: "sma", atr_period: "7", mult: "3.25" },
            },
            op: "gt",
            right: { kind: "value", value: "0" },
          },
        ],
      },
    });

    const built = buildRule(saved, CATALOG, META);
    const hydrated = draftFromRuleJson(built.rule, built.positionSizing, CATALOG);

    expect(hydrated.entry.rows.map((row) => row.left.params)).toEqual([
      { period: "20", ma_mode: "ema", atr_period: "20", mult: "2.25" },
      { period: "14", ma_mode: "sma", atr_period: "7", mult: "3.25" },
    ]);
  });
});

describe("大于等于 / 小于等于", () => {
  it("比较方式下拉里同时有包含相等的两种写法", () => {
    expect(OPERATOR_OPTIONS.map((option) => [option.value, option.label])).toEqual([
      ["lt", "小于"],
      ["lte", "小于等于"],
      ["gt", "大于"],
      ["gte", "大于等于"],
      ["cross_above", "上穿"],
      ["cross_below", "下穿"],
    ]);
  });

  it("ADX >= 30 原样写进规则，读回仍是 gte", () => {
    const saved = draft({
      entry: {
        logic: "and",
        rows: [
          {
            left: { indicator: "adx", output: "adx", params: { period: "14" } },
            op: "gte",
            right: { kind: "value", value: "30" },
          },
        ],
      },
    });

    const built = buildRule(saved, CATALOG, META);
    const condition = (
      built.rule.entry as { conditions: Array<{ op: string; right: unknown }> }
    ).conditions[0];
    expect(condition.op).toBe("gte");
    expect(condition.right).toEqual({ value: 30 });

    const hydrated = draftFromRuleJson(built.rule, built.positionSizing, CATALOG);
    expect(hydrated.entry.rows[0].op).toBe("gte");
  });
});
