import { describe, expect, it } from "vitest";

import { changedRules, draftFromConfig, ruleCopy, type RiskNotifyRule } from "./risk-notify";

const RULES: RiskNotifyRule[] = [
  {
    rule_id: "stop_missing",
    enabled: true,
    threshold: null,
  },
  {
    rule_id: "high_leverage",
    enabled: true,
    threshold: "3",
  },
  {
    rule_id: "margin_usage",
    enabled: false,
    threshold: "70",
  },
];

describe("通知规则文案", () => {
  it("五条规则都有中文标题与说明", () => {
    const ids = [
      "stop_missing",
      "stop_distance",
      "high_leverage",
      "single_instrument_weight",
      "margin_usage",
    ];
    for (const id of ids) {
      const copy = ruleCopy(id);
      expect(copy.title).not.toBe(id);
      expect(copy.description.length).toBeGreaterThan(0);
    }
  });

  it("未知规则原样显示 id，不显示空标题", () => {
    expect(ruleCopy("some_new_rule").title).toBe("some_new_rule");
  });

  it("未挂止损没有可调阈值", () => {
    expect(ruleCopy("stop_missing").unit).toBeNull();
    expect(ruleCopy("stop_distance").unit).toBe("倍 ATR");
  });
});

describe("草稿与提交内容", () => {
  it("草稿来自当前配置", () => {
    const draft = draftFromConfig(RULES);

    expect(draft.stop_missing.enabled).toBe(true);
    expect(draft.margin_usage.enabled).toBe(false);
    expect(draft.high_leverage.threshold).toBe("3");
  });

  it("没有改动就不提交任何规则", () => {
    expect(changedRules(RULES, draftFromConfig(RULES))).toEqual([]);
  });

  it("只提交改动过的规则", () => {
    const draft = draftFromConfig(RULES);
    draft.stop_missing.enabled = false;

    const updates = changedRules(RULES, draft);

    expect(updates).toHaveLength(1);
    expect(updates[0]).toEqual({ rule_id: "stop_missing", enabled: false });
  });

  it("阈值清空表示不修改，不会把空字符串写进配置", () => {
    const draft = draftFromConfig(RULES);
    draft.high_leverage.threshold = "   ";

    expect(changedRules(RULES, draft)).toEqual([]);
  });

  it("阈值改动会被正常提交", () => {
    const draft = draftFromConfig(RULES);
    draft.high_leverage.threshold = "5";

    expect(changedRules(RULES, draft)).toEqual([
      { rule_id: "high_leverage", threshold: "5" },
    ]);
  });

  it("提交内容里不出现渠道：渠道由通知订阅决定", () => {
    const draft = draftFromConfig(RULES);
    draft.high_leverage.enabled = false;

    expect(changedRules(RULES, draft)).toEqual([
      { rule_id: "high_leverage", enabled: false },
    ]);
  });
});
