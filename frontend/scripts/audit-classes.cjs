#!/usr/bin/env node
/**
 * 类名存在性检查：详情页用到的每一个 Tailwind 类，都必须真的出现在构建产物里。
 *
 * 背景：`design.md` §3 已经写明 Tailwind 只扫描 `frontend/index.html` 与
 * `frontend/src/**`，写在别处的类名不会进 CSS——写了不报错，只是静默失效。
 * 这个脚本把「静默失效」变成 CI 红：遍历页面与其组件树里 `className` 的字符串
 * 字面量，按 Tailwind 的转义规则拼出完整选择器，在 `dist/assets/*.css` 里逐个查，
 * 缺一个就退出码 1。
 *
 * 判据是「完整选择器 + 边界」：`.p-2` 不能命中 `.p-2\.5{}`，`.max-w-md` 不能命中
 * `.sm\:max-w-md{}`。
 *
 * 用法：
 *   pnpm --dir frontend build
 *   node scripts/audit-classes.cjs            # 默认检查详情页这一组文件
 *   node scripts/audit-classes.cjs --file src/pages/instrument-detail.tsx
 *
 * 退出码：0 全部存在；1 有缺失或找不到构建产物。
 */

"use strict";

const { readFileSync, readdirSync, existsSync } = require("node:fs");
const { join, resolve, relative } = require("node:path");

const ROOT = resolve(__dirname, "..");
const DIST = join(ROOT, "dist", "assets");

/** 详情页及其组件树：页面本身、它引用的区块组件、共享 UI 基件与图表。 */
const DEFAULT_FILES = [
  "src/pages/instrument-detail.tsx",
  "src/pages/instrument-detail/advice-card.tsx",
  "src/pages/instrument-detail/alerts-card.tsx",
  "src/pages/instrument-detail/indicator-params.tsx",
  "src/pages/instrument-detail/notify-rules-card.tsx",
  "src/pages/instrument-detail/summary-cards.tsx",
  "src/pages/strategies/backtest-launch-form.tsx",
  "src/components/chart/candlestick-chart.tsx",
  "src/components/notify-rules/rule-dialog.tsx",
  "src/components/ui/alert-list.tsx",
  "src/components/ui/button.tsx",
  "src/components/ui/card.tsx",
  "src/components/ui/dialog.tsx",
  "src/components/ui/stream-status.tsx",
  // 这几个 lib 返回类名字符串（状态色、提醒级别色），也是页面实际渲染的类。
  "src/lib/advice.ts",
  "src/lib/alerts.ts",
  "src/lib/display.ts",
  "src/lib/notify-rules.ts",
  "src/lib/positions.ts",
];

/** Tailwind 只转义 ASCII 字母、数字、`-` 与 `_` 以外的字符；其余一律加反斜杠。 */
function escapeSelector(token) {
  let out = "";
  for (const char of token) {
    out += /[A-Za-z0-9_-]/.test(char) ? char : `\\${char}`;
  }
  return out;
}


/**
 * 不带连字符的单个词也可能是类名（`flex`、`hidden`），但也可能是比较用的字面量
 * （`tone === "stale"`、`direction === "up"`）。这里只放行项目里真用到的单词工具类，
 * 其余没有连字符、也没有变体前缀的词按普通字符串跳过。
 */
const SINGLE_WORD_UTILITIES = new Set([
  "antialiased",
  "block",
  "border",
  "capitalize",
  "contents",
  "container",
  "filter",
  "fixed",
  "flex",
  "grid",
  "grow",
  "hidden",
  "inline",
  "inline-block",
  "inline-flex",
  "italic",
  "relative",
  "shrink",
  "static",
  "sticky",
  "table",
  "transform",
  "truncate",
  "underline",
  "uppercase",
]);

/** 类名的形状判定：有连字符、有变体前缀，或是一个单词工具类。 */
function isCandidate(token) {
  if (/[{}<>"'$]/.test(token)) return false;
  return token.includes("-") || token.includes(":") || SINGLE_WORD_UTILITIES.has(token);
}
/** 完整选择器的边界：`{` 开始规则、`,` 并列、`:` 伪类、空格/`>`/`~`/`+` 组合符。 */
const BOUNDARY = new Set(["{", ",", ":", " ", ">", "~", "+"]);

function cssHasSelector(css, selector) {
  let from = 0;
  for (;;) {
    const index = css.indexOf(selector, from);
    if (index < 0) return false;
    const next = css[index + selector.length];
    if (next === undefined || BOUNDARY.has(next)) return true;
    from = index + 1;
  }
}

/**
 * 从一个文件里取出 `className` 表达式内的字符串字面量。
 *
 * 只认 `className=` 之后的部分，避免把普通文案当成类名。表达式按花括号配对截取，
 * 里面出现的 `"..."` / `'...'` / 不含 `${}` 的模板字符串都算候选。
 */
function classTokens(source) {
  const tokens = new Set();
  const marker = "className=";
  let cursor = 0;
  for (;;) {
    const at = source.indexOf(marker, cursor);
    if (at < 0) break;
    let index = at + marker.length;
    let expression = "";
    let literals = [];
    const quote = source[index];
    if (quote === '"' || quote === "'") {
      const end = source.indexOf(quote, index + 1);
      if (end < 0) break;
      // 静态写法 `className="a b"`：整串就是类名，不需要再找引号。
      literals = [source.slice(index + 1, end)];
      cursor = end + 1;
    } else if (quote === "{") {
      let depth = 0;
      let end = index;
      for (; end < source.length; end += 1) {
        const char = source[end];
        if (char === "{") depth += 1;
        else if (char === "}") {
          depth -= 1;
          if (depth === 0) break;
        }
      }
      expression = source.slice(index + 1, end);
      literals = stringLiterals(expression);
      cursor = end + 1;
    } else {
      cursor = index;
      continue;
    }
    for (const literal of literals) {
      for (const token of literal.split(/\s+/)) {
        if (token === "" || token.includes("${")) continue;
        if (isCandidate(token)) tokens.add(token);
      }
    }
  }
  return tokens;
}

/** 抽出表达式里的字符串字面量；带 `${}` 的模板字符串整体跳过（无法静态判定）。 */
function stringLiterals(expression) {
  const literals = [];
  for (let index = 0; index < expression.length; index += 1) {
    const quote = expression[index];
    if (quote !== '"' && quote !== "'" && quote !== "`") continue;
    let end = index + 1;
    let body = "";
    let dynamic = false;
    for (; end < expression.length; end += 1) {
      const char = expression[end];
      if (char === "\\") {
        body += expression[end + 1] ?? "";
        end += 1;
        continue;
      }
      if (char === quote) break;
      if (quote === "`" && char === "$" && expression[end + 1] === "{") dynamic = true;
      body += char;
    }
    if (!dynamic) literals.push(body);
    index = end;
  }
  return literals;
}

function readCss() {
  if (!existsSync(DIST)) {
    console.error(`找不到构建产物：${relative(ROOT, DIST)}。先跑 pnpm --dir frontend build。`);
    process.exit(1);
  }
  const files = readdirSync(DIST).filter((name) => name.endsWith(".css"));
  if (files.length === 0) {
    console.error(`构建产物里没有 CSS：${relative(ROOT, DIST)}。先跑 pnpm --dir frontend build。`);
    process.exit(1);
  }
  return files.map((name) => readFileSync(join(DIST, name), "utf8")).join("\n");
}

function parseFiles(argv) {
  const files = [];
  for (let index = 0; index < argv.length; index += 1) {
    if (argv[index] === "--file") {
      index += 1;
      if (argv[index]) files.push(argv[index]);
    }
  }
  return files.length > 0 ? files : DEFAULT_FILES;
}

function main() {
  const css = readCss();
  const files = parseFiles(process.argv.slice(2));
  const missing = [];
  let checked = 0;

  for (const file of files) {
    const path = join(ROOT, file);
    if (!existsSync(path)) {
      missing.push(`${file}：文件不存在`);
      continue;
    }
    const tokens = classTokens(readFileSync(path, "utf8"));
    for (const token of tokens) {
      checked += 1;
      if (!cssHasSelector(css, `.${escapeSelector(token)}`)) {
        missing.push(`${file}：${token}`);
      }
    }
  }

  if (missing.length > 0) {
    console.error(`类名存在性检查失败：${missing.length} 个类在构建产物里找不到`);
    for (const entry of missing) console.error(`  - ${entry}`);
    console.error(
      "这些类不会生效。确认拼写正确，或按 .agents/spec/design/design.md §3 换成已生成的类/内联样式。",
    );
    process.exit(1);
  }

  console.log(`类名存在性检查通过：${files.length} 个文件、${checked} 处类名引用全部命中构建产物。`);
}

main();
