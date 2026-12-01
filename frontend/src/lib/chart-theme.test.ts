import { describe, expect, it } from "vitest";


import { chartPalette, hslTripletToHex, SERIES_COLORS, withAlpha } from "./chart-theme";

/** `index.css` 里浅色主题的变量值。 */
const LIGHT = {
  card: "0 0% 100%",
  foreground: "240 10% 8%",
  mutedForeground: "240 4% 46%",
  muted: "240 5% 96%",
  border: "240 6% 90%",
  ring: "240 5% 65%",
};

/** `index.css` 里暗色主题的变量值。 */
const DARK = {
  card: "240 8% 9%",
  foreground: "0 0% 96%",
  mutedForeground: "240 5% 64%",
  muted: "240 6% 14%",
  border: "240 5% 18%",
  ring: "240 5% 40%",
};

const HEX = /^#[0-9a-f]{6}$/;

describe("hslTripletToHex", () => {
  it("把 CSS 变量的 HSL 三段值转成 hex", () => {
    expect(hslTripletToHex("240 4% 46%")).toBe("#71717a");
    expect(hslTripletToHex("0 0% 100%")).toBe("#ffffff");
    expect(hslTripletToHex("0 0% 0%")).toBe("#000000");
    expect(hslTripletToHex("0 72% 51%")).toBe("#dc2828");
  });

  it("接受不带百分号与逗号分隔的写法", () => {
    expect(hslTripletToHex("240 4 46")).toBe(hslTripletToHex("240 4% 46%"));
    expect(hslTripletToHex("240, 4%, 46%")).toBe(hslTripletToHex("240 4% 46%"));
  });

  it("解析不出来时退回 fallback，不抛错", () => {
    expect(hslTripletToHex("")).toBe("#888888");
    expect(hslTripletToHex("240 4")).toBe("#888888");
    expect(hslTripletToHex("hsl(240 4% 46%)")).toBe("#888888");
    expect(hslTripletToHex("", "#000000")).toBe("#000000");
  });
});

describe("withAlpha", () => {
  it("hex 转 rgba", () => {
    expect(withAlpha("#10b981", 0.45)).toBe("rgba(16, 185, 129, 0.45)");
  });

  it("不是六位 hex 时原样返回", () => {
    expect(withAlpha("rgb(1, 2, 3)", 0.45)).toBe("rgb(1, 2, 3)");
  });
});

describe("chartPalette", () => {
  it("浅色与暗色都只输出 hex / rgba，不出现 hsl(", () => {
    for (const tokens of [LIGHT, DARK]) {
      const palette = chartPalette(tokens);
      for (const value of Object.values(palette)) {
        expect(value).not.toContain("hsl(");
        expect(HEX.test(value) || value.startsWith("rgba(")).toBe(true);
      }
    }
  });

  it("背景、文字、网格与十字光标取自主题变量", () => {
    const light = chartPalette(LIGHT);
    expect(light.background).toBe("#ffffff");
    expect(light.text).toBe(hslTripletToHex(LIGHT.mutedForeground));
    expect(light.grid).toBe(hslTripletToHex(LIGHT.border));
    expect(light.crosshair).toBe(hslTripletToHex(LIGHT.ring));

    const dark = chartPalette(DARK);
    expect(dark.background).toBe(hslTripletToHex(DARK.card));
    expect(dark.background).not.toBe(light.background);
    expect(dark.text).not.toBe(light.text);
  });

  it("涨跌绿红与均线用固定调色板，切主题不变", () => {
    const light = chartPalette(LIGHT);
    const dark = chartPalette(DARK);
    expect(light.up).toBe(SERIES_COLORS.up);
    expect(dark.up).toBe(SERIES_COLORS.up);
    expect(dark.down).toBe(SERIES_COLORS.down);
    expect(dark.ma20).toBe(SERIES_COLORS.ma20);
    expect(dark.ma60).toBe(SERIES_COLORS.ma60);
  });
});
