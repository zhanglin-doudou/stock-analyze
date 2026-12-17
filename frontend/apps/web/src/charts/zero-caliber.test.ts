import { describe, expect, it } from "vitest";
import { Linter } from "eslint";
// eslint.config.js 是纯 JS 无类型声明，这里只把它当 flat config 数组喂给 Linter。
// @ts-expect-error 配置文件无类型声明
import flatConfig from "../../eslint.config.js";

/**
 * 零口径门禁（Phase 1 起替代“只扫 2 个单文件”的旧断言）：
 * 扫描 src 下所有 ts/tsx 源码：禁止 parseFloat / parseInt / Number( / toFixed，
 * 唯一豁免 `charts/geometry.ts`（像素投影白名单）与测试文件。
 *
 * 2026-12-17 起增加规则级断言：直接用 ESLint Linter 跑 `eslint.config.js` 的 flat config，
 * 验证「口径字段算术 / 结论拼接 / 裸 fetch / 裸术语」四条规则真的生效，并锁住豁免边界。
 * 注意：本测试自身不能出现在扫描结果里。
 */
const sources = import.meta.glob("../**/*.{ts,tsx}", {
  query: "?raw",
  import: "default",
  eager: true,
}) as Record<string, string>;

/** glob 的相对 key 在本目录下是 "./geometry.ts"，在 build 下可能是 "../charts/geometry.ts"。 */
function isGeometryWhitelist(path: string): boolean {
  return path === "./geometry.ts" || path.endsWith("/charts/geometry.ts");
}
const FORBIDDEN = /\b(?:parseFloat|parseInt|Number\s*\(|toFixed)\b/g;

describe("零口径门禁", () => {
  it("业务源码不得解析/格式化业务数值（geometry 白名单除外）", () => {
    const violations: string[] = [];
    for (const [path, source] of Object.entries(sources)) {
      if (path.includes(".test.") || isGeometryWhitelist(path)) continue;
      const matches = source.match(FORBIDDEN);
      if (matches) violations.push(`${path}: ${[...new Set(matches)].join(", ")}`);
    }
    expect(violations).toEqual([]);
  });

  it("白名单模块确实存在且只做几何映射", () => {
    const geometryKey = Object.keys(sources).find(isGeometryWhitelist);
    expect(geometryKey).toBeTruthy();
    // 反向断言：geometry 里允许 Number(，防止门禁误扫导致失效
    expect(sources[geometryKey as string]).toMatch(/Number\(/);
  });
});

const linter = new Linter({ configType: "flat" });

/** 只收集零口径两条规则命中的错误消息，忽略其它 lint 规则。 */
function lintRules(code: string, filename: string): string[] {
  const zeroCaliber = new Set(["no-restricted-syntax", "no-restricted-globals"]);
  return linter
    .verify(code, flatConfig as Linter.Config[], { filename })
    .filter((message) => message.severity === 2 && zeroCaliber.has(message.ruleId ?? ""))
    .map((message) => `${message.ruleId}: ${message.message}`);
}

describe("零口径 ESLint 规则（eslint.config.js）", () => {
  it("口径字段参与算术必须报错（页面层 + 图表层）", () => {
    const page = lintRules("const total = row.amount + other.amount;", "src/pages/Probe.tsx");
    expect(page.some((m) => m.includes("禁止在前端做算术"))).toBe(true);

    const chart = lintRules("const half = point.value_pct / 2;", "src/charts/Probe.tsx");
    expect(chart.some((m) => m.includes("禁止在前端做算术"))).toBe(true);

    // 指标值单元格 `row.value` 同样属于口径字段（`value` 只在表单事件对象上才放开）。
    const metricValue = lintRules("const next = row.value + 1;", "src/pages/Probe.tsx");
    expect(metricValue.some((m) => m.includes("禁止在前端做算术"))).toBe(true);
  });

  it("纯前端算术（索引 / 样式 / 日期 / 表单 value）不得误报", () => {
    const code = [
      "const next = index + 1;",
      "const width = months * 12;",
      "const year = now.getFullYear() - 1;",
      "const typed = event.target.value + suffix;",
    ].join("\n");
    expect(lintRules(code, "src/pages/Probe.tsx").filter((m) => m.includes("算术"))).toEqual([]);
  });

  it("模板字符串拼结论必须报错，format 模块豁免", () => {
    const code = "export const text = (row: { win_rate_pct: string }) => `胜率 ${row.win_rate_pct}`;";
    expect(lintRules(code, "src/pages/Probe.tsx").some((m) => m.includes("模板字符串"))).toBe(true);
    expect(lintRules(code, "src/ui/format.ts")).toEqual([]);
  });

  it("字符串相加拼结论必须报错", () => {
    const code = 'const text = "超额收益 " + row.pct;';
    expect(lintRules(code, "src/pages/Probe.tsx").some((m) => m.includes("字符串相加"))).toBe(true);
  });

  it("裸 fetch / XMLHttpRequest 必须报错", () => {
    const messages = lintRules(
      'void fetch("/api");\nvoid window.fetch("/api");\nvoid new XMLHttpRequest();',
      "src/pages/Probe.tsx",
    );
    expect(messages.filter((m) => m.includes("裸 fetch")).length).toBeGreaterThanOrEqual(3);
  });

  it("裸术语 / 裸后端编码写进 JSX 文本必须报错", () => {
    const term = lintRules("export const el = <span>最大回撤</span>;", "src/pages/Probe.tsx");
    expect(term.some((m) => m.includes("裸术语"))).toBe(true);

    const code = lintRules("export const el = <span>max_drawdown</span>;", "src/pages/Probe.tsx");
    expect(code.some((m) => m.includes("裸术语"))).toBe(true);
  });

  it("豁免边界：geometry 与测试文件不跑零口径规则", () => {
    expect(lintRules('const x = Number("1.5");', "src/charts/geometry.ts")).toEqual([]);
    expect(lintRules("const total = row.amount + 1;", "src/pages/Probe.test.tsx")).toEqual([]);
  });
});
