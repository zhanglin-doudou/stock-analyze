import type {
  AssetBuildState,
  ComparisonSide,
  PersonaSummary,
  ScaledValue,
  StrategyDocStatus,
  StrategyEvalRun,
  StrategyEvalStatus,
  StrategyExtractionStatus,
  StrategyRule,
  StrategyRuleStatus,
  StrategyVerdict,
} from "@sa/api-client";

/**
 * 认知策略页面的纯展示辅助。
 *
 * 零口径：这里只做「契约字符串 → 可读文本」的搬运，不解析、不聚合、不四舍五入；
 * `ScaledOut.value` 是后端 `*_units` 十进制整数字符串，`scale` 是小数位，
 * 展示时按字符串插入小数点（不做数值解析）。
 */

/** PRD v2.4 §11.6：取消请求已提交但任务未停时的固定文案。 */
export const CANCEL_REQUESTED_COPY =
  "取消请求已提交，任务将在安全点停止；已提交结果不会回滚。";

/** PRD v2.4 §11.6：admin 读取用户策略的 403 文案（不沿用「交易明细」文案）。 */
export const ADMIN_STRATEGY_FORBIDDEN_COPY = "管理员账号不能查看该策略数据。";
export const ADMIN_STRATEGY_FORBIDDEN_ACTION = "用数据所有者账号访问。";

/**
 * 置信度分档（设计 §6.2：`confidence_ppm < 850000` 只进人工复核）。
 * 这里只做阈值比较与文案映射，ppm 原值照常展示，不换算百分比。
 */
export function confidenceTier(ppm: number): { label: "高" | "中" | "低"; tone: "ok" | "warn" | "danger" } {
  if (ppm >= 850_000) return { label: "高", tone: "ok" };
  if (ppm >= 700_000) return { label: "中", tone: "warn" };
  return { label: "低", tone: "danger" };
}

/**
 * 按后端 code point 偏移截取原文片段（span 高亮只用后端 offset，不前端重算）。
 * 只带少量上下文，避免把整篇正文塞进规则卡。
 */
export function spanExcerpt(
  text: string,
  start: number,
  end: number,
  context = 60,
): { before: string; hit: string; after: string } | null {
  if (!Number.isInteger(start) || !Number.isInteger(end) || start < 0 || end <= start) return null;
  const points = Array.from(text);
  if (end > points.length) return null;
  const from = Math.max(0, start - context);
  const to = Math.min(points.length, end + context);
  return {
    before: points.slice(from, start).join(""),
    hit: points.slice(start, end).join(""),
    after: points.slice(end, to).join(""),
  };
}

/** 标度整数 → 十进制字符串（如 `value="15000000", scale=8` → `0.15`）。 */
export function formatScaled(scaled: ScaledValue | null | undefined): string {
  if (!scaled) return "—";
  const raw = scaled.value.trim();
  let sign = "";
  let digits = raw;
  if (digits.startsWith("-")) {
    sign = "-";
    digits = digits.slice(1);
  } else if (digits.startsWith("+")) {
    digits = digits.slice(1);
  }
  if (!/^\d+$/.test(digits)) return raw;
  if (scaled.scale <= 0) return `${sign}${digits}`;
  let padded = digits;
  while (padded.length <= scaled.scale) padded = `0${padded}`;
  const cut = padded.length - scaled.scale;
  const text = `${padded.slice(0, cut)}.${padded.slice(cut)}`;
  const trimmed = text.replace(/0+$/, "").replace(/\.$/, "");
  return `${sign}${trimmed === "" ? "0" : trimmed}`;
}

/** 单位文案；`ratio` 用小数表达（0.15 即 15%），前端不做 ×100。 */
export function unitLabel(unit: string): string {
  if (unit === "ratio") return "比例（小数）";
  if (unit === "count") return "笔";
  if (unit === "days") return "天";
  return unit;
}

/** 阈值展示：数值 + 单位，如 `0.15 · 比例（小数）`。 */
export function formatThreshold(
  threshold: ScaledValue | null | undefined,
  unit: string,
  thresholdMax?: ScaledValue | null,
): string {
  const lower = formatScaled(threshold);
  if (thresholdMax) return `${lower} ~ ${formatScaled(thresholdMax)} · ${unitLabel(unit)}`;
  return `${lower} · ${unitLabel(unit)}`;
}

/** 规则作用域文案（后端枚举值只做显示映射）。 */
export function scopeLabel(scope: string): string {
  if (scope === "daily") return "每日";
  if (scope === "per_closed_trade") return "每笔清仓回合";
  if (scope === "period") return "评估期间";
  return scope;
}

/** R08 的 `rule_params`（其它规则类型后端禁止携带）。 */
export function ruleParamsRows(
  rule: Pick<StrategyRule, "rule_params">,
): Array<{ label: string; value: string }> {
  const params = rule.rule_params;
  if (!params) return [];
  const labels: Record<string, string> = {
    stop_pct: "止损线（%）",
    target_pct: "目标线（%）",
    horizon_bars: "观察窗口（交易日）",
  };
  return Object.entries(params).map(([key, value]) => ({
    label: labels[key] ?? key,
    value: value == null ? "—" : String(value),
  }));
}

/** 文档状态文案。 */
export function docStatusLabel(status: StrategyDocStatus | string): string {
  if (status === "draft") return "草稿";
  if (status === "active") return "已激活";
  if (status === "archived") return "已归档";
  return status;
}

export function extractionStatusLabel(status: StrategyExtractionStatus | string): string {
  if (status === "none") return "未抽取";
  if (status === "pending") return "抽取中";
  if (status === "succeeded") return "抽取完成";
  if (status === "failed") return "抽取失败";
  return status;
}

/** 抽取拒绝码（`extraction_summary.rejected_reasons` 的键，是响应字段不是错误码）。 */
const REJECT_REASON_LABELS: Record<string, string> = {
  INVALID_SCHEMA: "clause 字段不完整或含多余字段",
  SPAN_MISMATCH: "原文定位（span/quote）不一致",
  UNKNOWN_RULE_TYPE: "规则类型不在目录内",
  INVALID_THRESHOLD: "阈值格式或范围非法",
  INVALID_SAMPLE_MIN: "样本下限非法（1~1000）",
  INVALID_RULE_PARAMS: "R08 参数非法（止损为负、目标为正、窗口为正）",
  DUPLICATE_CLAUSE_KEY: "clause_key 重复（保留置信度高者）",
};

export function rejectReasonLabel(code: string): string {
  return REJECT_REASON_LABELS[code] ?? code;
}

export function extractionErrorLabel(code: string): string {
  if (code === "LLM_TIMEOUT") return "模型调用超时";
  if (code === "LLM_UNAVAILABLE") return "模型不可用或未配置";
  if (code === "EXTRACTION_BAD_RESPONSE") return "模型返回非 JSON 或抽取异常";
  if (code === "EXTRACTION_INVALID_SCHEMA") return "抽取结果 schema 校验失败";
  if (code === "EXTRACTION_VERSION_MISSING") return "版本不存在或已被删除";
  return code;
}

/** 抽取汇总回显视图；缺关键计数时返回 null（不补 0）。 */
export interface ExtractionSummaryView {
  clausesTotal: number;
  accepted: number;
  rejected: number;
  needsReview: number | undefined;
  reasons: Array<{ code: string; count: number }>;
}

function countField(raw: Record<string, unknown>, key: string): number | undefined {
  const value = raw[key];
  return typeof value === "number" ? value : undefined;
}

/** 只读后端 `extraction_summary`：计数与拒绝原因原样搬运，不聚合、不换算。 */
export function extractionSummaryView(
  summary: Record<string, unknown> | null | undefined,
): ExtractionSummaryView | null {
  if (!summary) return null;
  const clausesTotal = countField(summary, "clauses_total");
  const accepted = countField(summary, "accepted");
  const rejected = countField(summary, "rejected");
  if (clausesTotal === undefined || accepted === undefined || rejected === undefined) return null;
  const rawReasons = summary["rejected_reasons"];
  const reasons =
    rawReasons && typeof rawReasons === "object" && !Array.isArray(rawReasons)
      ? Object.entries(rawReasons as Record<string, unknown>)
          .filter((entry): entry is [string, number] => typeof entry[1] === "number")
          .map(([code, count]) => ({ code, count }))
          .sort((a, b) => b.count - a.count)
      : [];
  return {
    clausesTotal,
    accepted,
    rejected,
    needsReview: countField(summary, "needs_review"),
    reasons,
  };
}

export function ruleStatusLabel(status: StrategyRuleStatus | string): string {
  if (status === "draft") return "待确认";
  if (status === "confirmed") return "已确认";
  if (status === "rejected") return "已拒绝";
  if (status === "superseded") return "已替代";
  return status;
}

export function evalStatusLabel(status: StrategyEvalStatus | string): string {
  if (status === "queued") return "排队中";
  if (status === "running") return "运行中";
  if (status === "succeeded") return "已完成";
  if (status === "failed") return "失败";
  if (status === "cancelled") return "已取消";
  return status;
}

export function verdictLabel(verdict: StrategyVerdict | string): string {
  if (verdict === "pass") return "符合";
  if (verdict === "violation") return "违背";
  if (verdict === "insufficient") return "样本不足";
  if (verdict === "not_applicable") return "不适用";
  return verdict;
}

export function verdictTone(verdict: StrategyVerdict | string): "ok" | "danger" | "warn" | "muted" {
  if (verdict === "pass") return "ok";
  if (verdict === "violation") return "danger";
  if (verdict === "insufficient") return "warn";
  return "muted";
}

export function sideStatusLabel(side: ComparisonSide): string {
  return side.status === "insufficient" ? "样本不足" : "可判定";
}

/** `run.summary` 固定键的数值读取（后端整数；缺失返回 undefined，不补 0）。 */
export function summaryNumber(run: StrategyEvalRun, key: string): number | undefined {
  const value = run.summary?.[key];
  return typeof value === "number" ? value : undefined;
}

/** 画像样本摘要（后端计数字段，前端不计算）。 */
export function personaSampleRows(sample: PersonaSummary["sample"]): Array<[string, string]> {
  const kindLabels: Record<string, string> = {
    month: "月度",
    quarter: "季度",
    year: "年度",
    custom: "自定义",
  };
  return [
    ["期间类型", kindLabels[sample.period_kind] ?? sample.period_kind],
    ["交易日", String(sample.days)],
    ["买入笔数", String(sample.entries)],
    ["清仓笔数", String(sample.exits)],
    ["回合数", String(sample.rounds)],
    ["旗标数", String(sample.flags)],
    ["可判定规则", String(sample.rule_measurable)],
    ["规则数据覆盖", `${sample.rule_data_coverage}%`],
  ];
}

/** 画像维度证据字段的中文标签（后端键名固定；未知键不展示，避免裸 snake_case）。 */
const PERSONA_FACT_LABELS: Record<string, string> = {
  avg_position_ratio_units: "平均仓位（比例）",
  avg_hhi_equity_units: "平均 HHI（权益）",
  avg_top1_equity_units: "平均第一大持仓权重",
  avg_industry_top1_units: "平均第一大行业权重",
  industry_rows: "行业有效行数",
  avg_cash_ratio_units: "平均现金比例",
  avg_ret_20d_pre_units: "买入前 20 日平均涨跌",
  avg_dist_high_20_units: "买入时距 20 日高点",
  avg_up_streak_pre: "买入前平均连涨天数",
  median_days_to_stop: "止损延迟中位数（天）",
  loss_n: "亏损卖出样本",
  target_hits: "目标价命中笔数",
  early_hits: "提前止盈笔数",
  profit_n: "盈利卖出样本",
  median_holding_days: "持有天数中位数",
  M: "可判定规则 M",
  N: "符合规则 N",
  pass_pct: "规则符合率",
  rule_coverage: "规则覆盖率",
  data_coverage: "数据覆盖率",
};

/** 后端已是整数百分比的键；展示时只补 `%`，不做换算。 */
const PERSONA_PERCENT_KEYS = new Set(["pass_pct", "rule_coverage", "data_coverage"]);

const PERSONA_SAMPLE_LABELS: Record<string, string> = {
  n: "样本数",
  min: "最小样本",
};

/** 画像维度值：`*_units` 按 evidence.scale 格式化为小数；null 显式 `—`，不展示裸整数。 */
function personaFactValue(key: string, value: unknown, scale: number): string {
  if (value === null || value === undefined) return "—";
  if (typeof value === "boolean") return value ? "是" : "否";
  if (typeof value === "number") {
    if (key.endsWith("_units") && Number.isInteger(value)) {
      return formatScaled({ value: String(value), scale });
    }
    return PERSONA_PERCENT_KEYS.has(key) ? `${value}%` : String(value);
  }
  if (typeof value === "string") return value;
  return "—";
}

/** 画像维度样本/证据 → 可读键值行；只渲染已知字段。 */
export function personaFactRows(
  sample: Record<string, unknown>,
  evidence: Record<string, unknown>,
): Array<[string, string]> {
  const scale = typeof evidence["scale"] === "number" ? evidence["scale"] : 8;
  const rows: Array<[string, string]> = [];
  for (const [key, value] of Object.entries(sample)) {
    const label = PERSONA_SAMPLE_LABELS[key];
    if (label) rows.push([label, personaFactValue(key, value, scale)]);
  }
  for (const [key, value] of Object.entries(evidence)) {
    if (key === "scale") continue;
    const label = PERSONA_FACT_LABELS[key];
    if (label) rows.push([label, personaFactValue(key, value, scale)]);
  }
  return rows;
}

/** 证据深链：只跳转现有页面；无法定位时返回 null（展示 api_path 原文）。 */
export function evidenceLink(type: string, sourceId: string): string | null {
  if (type === "round") return `/rounds/${encodeURIComponent(sourceId)}`;
  if (type === "metric") return `/metrics/${encodeURIComponent(sourceId)}`;
  if (type === "holding" || type === "exposure") return "/assets";
  if (type === "trade" || type === "trade_context" || type === "trade_position_snapshot") {
    return "/trades";
  }
  return null;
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

/** 缺失码文案（响应字段，不是错误码）。 */
export function missingCodeLabel(code: string): string {
  const labels: Record<string, string> = {
    BUY_REASON_MISSING: "买入理由缺失（ledger.trade.note 为空）",
    HOLDINGS_STALE: "持仓数据非最新",
    SECTOR_COVERAGE_INSUFFICIENT: "行业映射覆盖不足",
    PERSONA_NO_EVAL_RUN: "缺少覆盖该期间的认知策略规则评估",
    PERSONA_NO_CONFIRMED_RULES: "没有已确认的规则",
    PERSONA_NO_EXPOSURE_DATA: "该期间还没有资产/持仓数据，请先重建资产",
    PERSONA_SNAPSHOT_NOT_BUILT: "该期间还没有画像快照，请点「重建」生成",
    PERSONA_NO_LEDGER_DATA: "还没有账单流水，画像缺少交易样本",
    PERSONA_LEDGER_COVERAGE_INCOMPLETE: "账单未覆盖整个期间，画像可能缺样本",
    PERSONA_NO_TRADE_CONTEXT: "逐笔上下文还没有构建，入场/退出维度缺数据源",
    PERSONA_NO_TRADE_FLAGS: "该期间还没有账单旗标，决策倾向/风险特征维度缺数据源",
    PERSONA_SAMPLE_INSUFFICIENT: "画像样本不足",
    SECTOR_CLASSIFICATION_LOOKAHEAD: "行业分类使用了最早可用快照",
  };
  return labels[code] ?? code;
}
