import type {
  AssetBuildState,
  PersonaDimension,
  PersonaSample,
  PersonaSummary,
  ScaledValue,
} from "@sa/api-client";
import { formatScaled } from "../strategies/format";
import { personaEvidenceHelp } from "./personaHelp";

/** 人物画像页纯展示辅助（零口径：只搬运后端字段/格式化标度整数，不做业务计算）。 */

export const PERSONA_KIND_LABELS: Record<string, string> = {
  half: "半年度",
  year: "年度",
  month: "月度",
  custom: "自定义",
};

/** 样本摘要（后端计数字段，前端不计算）。 */
export function personaSampleRows(sample: PersonaSample): Array<[string, string]> {
  return [
    ["期间类型", PERSONA_KIND_LABELS[sample.period_kind] ?? sample.period_kind],
    ["交易日", String(sample.days)],
    ["买入笔数", String(sample.entries)],
    ["清仓笔数", String(sample.exits)],
    ["回合数", String(sample.rounds)],
    ["旗标数", String(sample.flags)],
    ["可判定规则", String(sample.rule_measurable)],
    ["规则数据覆盖", `${sample.rule_data_coverage}%`],
  ];
}

const PERSONA_PERCENT_KEYS = new Set(["pass_pct", "rule_coverage", "data_coverage"]);

/** 画像维度值：`*_units` 按 evidence.scale 格式化为小数；null 显式 `—`，不展示裸整数。 */
function personaFactValue(key: string, value: unknown, scale: number): string {
  if (value === null || value === undefined) return "—";
  if (typeof value === "boolean") return value ? "是" : "否";
  if (typeof value === "number") {
    if (key.endsWith("_units") && Number.isInteger(value)) {
      return formatScaled({ value: String(value), scale } as ScaledValue);
    }
    return PERSONA_PERCENT_KEYS.has(key) ? `${value}%` : String(value);
  }
  if (typeof value === "string") return value;
  return "—";
}

export interface PersonaFactRow {
  label: string;
  value: string;
  help: string | null;
}

/** 维度卡样本标签：可展示时只给样本数，样本不足时同时给出门槛下限。 */
export function personaSampleLabel(
  sample: Record<string, unknown>,
  status: "ok" | "insufficient",
): string {
  const n = typeof sample["n"] === "number" ? String(sample["n"]) : "—";
  const min = typeof sample["min"] === "number" ? String(sample["min"]) : "—";
  return status === "ok" ? `样本数${n}` : `样本数${n}，不足${min}`;
}

/** 维度证据 → 可读键值行（文档缺行的字段不渲染）。 */
export function personaFactRows(evidence: Record<string, unknown>): PersonaFactRow[] {
  const scale = typeof evidence["scale"] === "number" ? evidence["scale"] : 8;
  const rows: PersonaFactRow[] = [];
  for (const [key, value] of Object.entries(evidence)) {
    if (key === "scale") continue;
    const doc = personaEvidenceHelp(key);
    if (!doc) continue;
    rows.push({
      label: doc.name,
      value: personaFactValue(key, value, scale),
      help: doc.question ? doc.description : null,
    });
  }
  return rows;
}

const ASSET_BUILD_STATE_LABELS: Record<string, string> = {
  missing: "未构建",
  current: "最新",
  stale: "待更新",
  blocked: "阻断",
};

const ASSET_BUILD_LAST_STATUS_LABELS: Record<string, string> = {
  ok: "正常",
  degraded: "降级",
  blocked: "阻断",
};

/** 资产构建状态回显（画像页数据源缺口卡；完整版在 `/assets`）。只搬运后端字段。 */
export function assetBuildSummary(build: AssetBuildState): string {
  const state = ASSET_BUILD_STATE_LABELS[build.state] ?? build.state;
  const parts = [`资产表状态：${state}`];
  if (build.last_built_through) parts.push(`数据截至 ${build.last_built_through}`);
  const lastStatus = build.last_status
    ? ASSET_BUILD_LAST_STATUS_LABELS[build.last_status] ?? build.last_status
    : "未构建";
  parts.push(`最近构建：${lastStatus}`);
  return parts.join(" · ");
}

/** 最近构建状态非 `ok`（未构建也算）时需要引导到资产页看详情。 */
export function assetBuildNeedsDetail(build: AssetBuildState): boolean {
  return build.last_status !== "ok";
}

export interface PersonaTagGroup {
  id: "structure" | "entry" | "exit" | "rule";
  title: string;
  dims: readonly string[];
}

/** 总体概览四行标签的固定归行（设计预览 v2 §2）。 */
export const PERSONA_TAG_GROUPS: readonly PersonaTagGroup[] = [
  { id: "structure", title: "仓位与结构", dims: ["position_level", "concentration", "industry_structure"] },
  { id: "entry", title: "入场与决策", dims: ["entry_timing", "decision_bias"] },
  {
    id: "exit",
    title: "退出与持有",
    dims: ["loss_exit_style", "profit_exit_style", "holding_patience", "risk_profile"],
  },
  { id: "rule", title: "知行一致度", dims: ["rule_consistency"] },
];

export interface PersonaDimensionChange {
  dimension: string;
  label: string;
  from: string;
  to: string;
}

function dimensionTagLabel(dimension: PersonaDimension | undefined): string {
  if (!dimension) return "—";
  if (dimension.main_tag) return dimension.main_tag.label;
  return dimension.status === "insufficient" ? "样本不足" : "无主标签";
}

/** 当前快照与上期同期间类型快照的主标签变化（纯展示，无数字计算）。 */
export function personaDimensionChanges(
  current: PersonaSummary,
  previous: PersonaSummary,
): PersonaDimensionChange[] {
  const prevByKey = new Map(previous.dimensions.map((dim) => [dim.dimension, dim]));
  const changes: PersonaDimensionChange[] = [];
  for (const dim of current.dimensions) {
    const prev = prevByKey.get(dim.dimension);
    const from = dimensionTagLabel(prev);
    const to = dimensionTagLabel(dim);
    if (from !== to) {
      changes.push({ dimension: dim.dimension, label: dim.label, from, to });
    }
  }
  return changes;
}
