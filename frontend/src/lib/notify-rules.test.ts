import { describe, expect, it } from "vitest";

import type { NotifyRuleStatusRow, NotifyRuleTemplate } from "./api";
import {
  EMPTY_DOCUMENT,
  channelText,
  defaultDraft,
  nextTemplateId,
  overridePatch,
  periodStateText,
  readOverride,
  sourceLabel,
  templateFields,
  thresholdEquivalent,
  thresholdStateText,
  thresholdText,
  withEditedRule,
  withNewRule,
  withoutOverride,
  withoutTemplate,
  type NotifyRulesDocument,
} from "./notify-rules";

const TEMPLATE: NotifyRuleTemplate = {
  id: "t1",
  kind: "change_pct",
  period: "5m",
  direction: "both",
  threshold_mode: "atr",
  atr_multiple: "1.5",
  absolute: null,
  channels: ["telegram", "browser"],
  cooldown_minutes: 10,
  enabled: true,
};

function documentWith(template: NotifyRuleTemplate = TEMPLATE): NotifyRulesDocument {
  return { ...EMPTY_DOCUMENT, templates: [{ ...template }] };
}

function row(overrides: Partial<NotifyRuleStatusRow> = {}): NotifyRuleStatusRow {
  return {
    inst_id: "AAPL-USDT-SWAP",
    template_id: "t1",
    kind: "change_pct",
    period: "5m",
    direction: "both",
    threshold_mode: "atr",
    atr_multiple: "1.5",
    absolute: null,
    channels: ["telegram", "browser"],
    cooldown_minutes: 10,
    enabled: true,
    source: "inherit",
    overridden_keys: [],
    threshold_pct: "2.92",
    threshold_state: "ok",
    metric_pct: "-0.41",
    period_state: "waiting_close",
    ...overrides,
  };
}

describe("新增规则", () => {
  it("全局规则只加一条模板", () => {
    const next = withNewRule(EMPTY_DOCUMENT, defaultDraft());

    expect(next.templates).toHaveLength(1);
    expect(next.templates[0].enabled).toBe(true);
    expect(next.overrides).toEqual({});
  });

  it("某标的的规则 = 暂停的模板 + 该标的启用它的覆盖", () => {
    const next = withNewRule(EMPTY_DOCUMENT, { ...defaultDraft(), scope: "ASTS-USDT-SWAP" }, "ASTS-USDT-SWAP");

    expect(next.templates[0].enabled).toBe(false);
    expect(next.overrides["ASTS-USDT-SWAP"]).toEqual([
      { template_id: "t1", enabled: true },
    ]);
  });

  it("标识按 t1、t2 递增", () => {
    const once = withNewRule(EMPTY_DOCUMENT, defaultDraft());

    expect(nextTemplateId(once)).toBe("t2");
    expect(withNewRule(once, defaultDraft()).templates[1].id).toBe("t2");
  });
});

describe("修改规则", () => {
  it("全局改模板本身，其它分组不动", () => {
    const next = withEditedRule(documentWith(), "t1", {
      ...defaultDraft(),
      period: "15m",
      cooldownMinutes: "30",
    });

    expect(next.templates[0].period).toBe("15m");
    expect(next.templates[0].cooldown_minutes).toBe(30);
    expect(next.overrides).toEqual({});
  });

  it("改某标的只写差出来的键，其它键继续继承", () => {
    const next = withEditedRule(
      documentWith(),
      "t1",
      { ...defaultDraft(), thresholdMode: "absolute", absolute: "3.0" },
      "ASTS-USDT-SWAP",
    );

    expect(next.overrides["ASTS-USDT-SWAP"]).toEqual([
      { template_id: "t1", threshold_mode: "absolute", absolute: "3.0" },
    ]);
    // 模板本身不受影响。
    expect(next.templates[0].threshold_mode).toBe("atr");
  });

  it("同一标的上再改一次是替换，不是新增第二条覆盖", () => {
    const once = withEditedRule(documentWith(), "t1", { ...defaultDraft(), period: "1h" }, "ASTS-USDT-SWAP");
    const twice = withEditedRule(once, "t1", { ...defaultDraft(), period: "4h" }, "ASTS-USDT-SWAP");

    expect(twice.overrides["ASTS-USDT-SWAP"]).toHaveLength(1);
    expect(twice.overrides["ASTS-USDT-SWAP"][0].period).toBe("4h");
  });

  it("没有任何差异时不写覆盖", () => {
    const patch = overridePatch(TEMPLATE, defaultDraft());

    expect(patch).toEqual({ template_id: "t1" });
  });

  it("详情页改某标的会多写一条「启用」，这是 UI 实际调用的分支", () => {
    // 详情页的 openEdit 总是把 scope 设成 instId；「只在这个标的生效」靠 enabled 覆盖。
    const patch = overridePatch(TEMPLATE, { ...defaultDraft(), scope: "ASTS-USDT-SWAP" }, {
      enabled: true,
    });

    expect(patch).toEqual({ template_id: "t1", enabled: true });
  });

  it("切到手动百分比不清空 ATR 倍数", () => {
    const fields = templateFields({
      ...defaultDraft("2.5"),
      thresholdMode: "absolute",
      absolute: "3",
    });

    expect(fields.atr_multiple).toBe("2.5");
    expect(fields.absolute).toBe("3");
  });
});

describe("覆盖的清理", () => {
  it("还原继承删掉这条覆盖，键也一起消失", () => {
    const withOne = withEditedRule(
      documentWith(),
      "t1",
      { ...defaultDraft(), period: "1h" },
      "ASTS-USDT-SWAP",
    );

    const restored = withoutOverride(withOne, "ASTS-USDT-SWAP", "t1");

    expect(restored.overrides).toEqual({});
    expect(restored.templates[0].period).toBe("5m");
  });

  it("删模板时连带删掉指向它的覆盖", () => {
    const withOne = withEditedRule(
      documentWith(),
      "t1",
      { ...defaultDraft(), period: "1h" },
      "ASTS-USDT-SWAP",
    );

    const removed = withoutTemplate(withOne, "t1");

    expect(removed.templates).toEqual([]);
    expect(removed.overrides).toEqual({});
  });
});

describe("覆盖补丁的读取", () => {
  it("只认识契约里的键", () => {
    const patch = readOverride({ template_id: "t1", absolute: "3", bogus: 1 });

    expect(patch).toEqual({ template_id: "t1", absolute: "3" });
  });

  it("没有 template_id 的条目被忽略", () => {
    expect(readOverride({ absolute: "3" })).toBeNull();
  });
});

describe("文案", () => {
  it("ATR 阈值显示倍数与等价幅度", () => {
    expect(thresholdText(row(), 20)).toBe("1.5 × ATR20");
    expect(thresholdEquivalent(row())).toBe("≈ 2.92%");
  });

  it("手动阈值直接给百分比", () => {
    const absolute = row({ threshold_mode: "absolute", absolute: "3.0" });

    expect(thresholdText(absolute, 20)).toBe("3.0%");
    expect(thresholdEquivalent(absolute)).toBeNull();
  });

  it("阈值状态各有说法：关掉自动阈值与没有日线不能混为一谈", () => {
    expect(thresholdStateText("ok")).toBeNull();
    expect(thresholdStateText("disabled")).toBe("自动阈值已关闭");
    expect(thresholdStateText("no_atr")).toBe("无法自动阈值");
  });

  it("没有日线时不给等价幅度", () => {
    const noAtr = row({ threshold_state: "no_atr", threshold_pct: null });

    expect(thresholdEquivalent(noAtr)).toBeNull();
  });

  it("来源、渠道与周期状态都有中文说法", () => {
    expect(sourceLabel(row())).toBe("继承");
    expect(sourceLabel(row({ source: "override", overridden_keys: ["absolute"] }))).toBe("覆盖");
    expect(channelText(["telegram", "browser"])).toBe("Telegram · 浏览器");
    expect(periodStateText("waiting_close")).toBe("等待收盘");
    expect(periodStateText("no_data")).toBe("无该周期数据");
  });
});
