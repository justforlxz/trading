import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { describe, expect, it } from "vitest";

import type { NotifyRuleStatusResponse } from "../../lib/api";
import { EMPTY_DOCUMENT, defaultDraft } from "../../lib/notify-rules";
import { InstrumentNotifyRulesView } from "../instrument-detail/notify-rules-card";
import { NotifyRulesView } from "../settings/notify-rules-card";

const STATUS: NotifyRuleStatusResponse = {
  auto_threshold: true,
  atr_period: 20,
  atr_multiple: "1.5",
  instruments: [
    {
      inst_id: "AAPL-USDT-SWAP",
      last_close: "351.5",
      atr: "6.8337",
      atr_pct: "1.94",
      equivalent_pct: "2.92",
      daily_bars: 273,
      daily_last_bar: "2026-11-30",
      state: "ok",
    },
    {
      inst_id: "MSFT-USDT-SWAP",
      last_close: null,
      atr: null,
      atr_pct: null,
      equivalent_pct: null,
      daily_bars: 0,
      daily_last_bar: null,
      state: "no_daily",
    },
  ],
  periods: [
    {
      inst_id: "AAPL-USDT-SWAP",
      period: "5m",
      state: "waiting_close",
      window_start: "2026-12-01T23:15:00Z",
      window_end: "2026-12-01T23:20:00Z",
      next_close_at: "2026-12-01T23:25:00Z",
    },
  ],
  rules: [
    {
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
      window_start: "2026-12-01T23:15:00Z",
      window_end: "2026-12-01T23:20:00Z",
      next_close_at: "2026-12-01T23:25:00Z",
    },
    {
      inst_id: "MSFT-USDT-SWAP",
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
      threshold_pct: null,
      threshold_state: "no_atr",
      metric_pct: null,
      period_state: "no_data",
      window_start: null,
      window_end: null,
      next_close_at: null,
    },
  ],
};

const DOCUMENT = {
  ...EMPTY_DOCUMENT,
  templates: [
    {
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
    },
    {
      id: "t2",
      kind: "amplitude",
      period: "1d",
      direction: "both",
      threshold_mode: "absolute",
      atr_multiple: "1.5",
      absolute: "3.0",
      channels: ["browser"],
      cooldown_minutes: 60,
      enabled: false,
    },
  ],
};

function settingsMarkup(): string {
  return renderToStaticMarkup(
    createElement(NotifyRulesView, {
      document: DOCUMENT,
      status: STATUS,
      atrPeriod: "20",
      atrMultiple: "1.5",
      autoThreshold: true,
      busy: false,
      error: null,
      notice: null,
      onAdd: () => {},
      onEdit: () => {},
      onToggle: () => {},
      onRemove: () => {},
      onAtrPeriodChange: () => {},
      onAtrMultipleChange: () => {},
      onAutoThresholdChange: () => {},
      onSaveThresholds: () => {},
    }),
  );
}

describe("设置页通知规则", () => {
  it("ATR 表逐标的给出收盘、ATR 与等价幅度", () => {
    const html = settingsMarkup();

    expect(html).toContain("AAPL-USDT-SWAP");
    expect(html).toContain("6.8337");
    expect(html).toContain("1.94%");
    expect(html).toContain("2.92%");
  });

  it("无日线的标的标黄并要求手动阈值", () => {
    const html = settingsMarkup();

    expect(html).toContain('data-atr-state="no_daily"');
    expect(html).toContain("无日线");
    // 标黄用的是成对的暗色变体，暗色下才能保持对比度。
    expect(html).toContain("dark:text-amber-400");
  });

  it("暂停的模板变灰并标「已暂停」", () => {
    const html = settingsMarkup();

    expect(html).toContain('data-template-state="paused"');
    expect(html).toContain("已暂停");
  });

  it("表格有横向滚动容器，不把页面撑宽", () => {
    const html = settingsMarkup();

    expect(html.match(/overflow-x-auto/g)?.length).toBeGreaterThanOrEqual(2);
  });
});

describe("详情页异动提醒", () => {
  const overridden = {
    ...STATUS.rules[0],
    source: "override",
    overridden_keys: ["threshold_mode", "absolute"],
    threshold_mode: "absolute",
    absolute: "3.0",
    threshold_pct: "3.00",
  };

  function markup(): string {
    return renderToStaticMarkup(
      createElement(InstrumentNotifyRulesView, {
        instId: "AAPL-USDT-SWAP",
        atr: STATUS.instruments[0],
        document: DOCUMENT,
        status: { ...STATUS, rules: [overridden] },
        busy: false,
        error: null,
        notice: null,
        onAdd: () => {},
        onEdit: () => {},
        onRestore: () => {},
      }),
    );
  }

  it("覆盖行带来源标记与还原入口", () => {
    const html = markup();

    expect(html).toContain('data-source="override"');
    expect(html).toContain("覆盖");
    expect(html).toContain("还原继承");
    expect(html).toContain("bg-amber-500/5");
  });

  it("无该周期数据的行直接标出来", () => {
    const html = renderToStaticMarkup(
      createElement(InstrumentNotifyRulesView, {
        instId: "MSFT-USDT-SWAP",
        atr: STATUS.instruments[1],
        document: DOCUMENT,
        status: STATUS,
        busy: false,
        error: null,
        notice: null,
        onAdd: () => {},
        onEdit: () => {},
        onRestore: () => {},
      }),
    );

    expect(html).toContain('data-period-state="no_data"');
    expect(html).toContain("无该周期数据");
    expect(html).toContain("无法自动阈值");
  });

  it("关掉自动阈值时该行标「自动阈值已关闭」", () => {
    const html = renderToStaticMarkup(
      createElement(InstrumentNotifyRulesView, {
        instId: "AAPL-USDT-SWAP",
        atr: STATUS.instruments[0],
        document: DOCUMENT,
        status: {
          ...STATUS,
          rules: [
            { ...STATUS.rules[0], threshold_state: "disabled", threshold_pct: null },
          ],
        },
        busy: false,
        error: null,
        notice: null,
        onAdd: () => {},
        onEdit: () => {},
        onRestore: () => {},
      }),
    );

    expect(html).toContain("自动阈值已关闭");
  });

  it("弹窗默认值来自当前标的", () => {
    expect(defaultDraft().scope).toBe("global");
  });
});
