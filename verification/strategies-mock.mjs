// 本地联调用 mock API（不属于交付物；仅用于前端浏览器验证，后端/DB 在本机不可用）。
import { createServer } from "node:http";

const PORT = 8000;
const NOW = "2026-12-19T02:00:00Z";

const USER = {
  id: "11111111-1111-4111-8111-111111111111",
  email: "1234@dev.com",
  display_name: "测试用户",
  email_verified: true,
  created_at: "2026-01-01T00:00:00Z",
  last_login_at: NOW,
};

const FEATURES = {
  feature_version: "features@1.1",
  rule_catalog_version: "rules@1.0",
  features: [],
  rule_types: [
    { rule_id: "R01", rule_type: "max_single_position_weight", feature_key: "holding.weight_mv_total", operator: "<=", scope: "daily", unit: "ratio", scale: 8, label: "单票权重上限（占总资产）", threshold_max_required: false, requires_rule_params: false },
    { rule_id: "R02", rule_type: "max_industry_weight", feature_key: "exposure.industry_top1", operator: "<=", scope: "daily", unit: "ratio", scale: 8, label: "行业权重上限（占 E_map）", threshold_max_required: false, requires_rule_params: false },
    { rule_id: "R04", rule_type: "position_ratio_range", feature_key: "exposure.position_ratio", operator: "between", scope: "daily", unit: "ratio", scale: 8, label: "仓位比例区间", threshold_max_required: true, requires_rule_params: false },
    { rule_id: "R08", rule_type: "stop_loss_execution", feature_key: "exit.stop_delay_days", operator: "<=", scope: "per_closed_trade", unit: "days", scale: 0, label: "止损触达后延迟退出天数上限", threshold_max_required: false, requires_rule_params: true },
    { rule_id: "R11", rule_type: "max_trades_per_month", feature_key: "period.month_max_buy_count", operator: "<=", scope: "period", unit: "count", scale: 0, label: "自然月买入笔数上限", threshold_max_required: false, requires_rule_params: false },
  ],
};

const RULES = [
  { rule_id: "r1", rule_key: "R01-1", rule_version: 1, rule_type: "max_single_position_weight", clause_key: "clause-1", status: "confirmed", threshold: { value: "15000000", scale: 8 }, threshold_max: null, unit: "ratio", sample_min: 3, rule_params: null, manual_edited: false, reconfirm_required: false, confirmed_at: "2026-12-10T00:00:00Z", source_version_id: "v3", source_quote: "单票不超过 15%", source_span: { start: 10, end: 19 }, confidence_ppm: 920000, created_at: NOW, updated_at: NOW },
  { rule_id: "r2", rule_key: "R02-1", rule_version: 1, rule_type: "max_industry_weight", clause_key: "clause-2", status: "confirmed", threshold: { value: "30000000", scale: 8 }, threshold_max: null, unit: "ratio", sample_min: 3, rule_params: null, manual_edited: false, reconfirm_required: false, confirmed_at: "2026-12-10T00:00:00Z", created_at: NOW, updated_at: NOW },
  { rule_id: "r3", rule_key: "R08-1", rule_version: 2, rule_type: "stop_loss_execution", clause_key: "clause-3", status: "draft", threshold: { value: "1", scale: 0 }, threshold_max: null, unit: "days", sample_min: 3, rule_params: { stop_pct: "-8", target_pct: "20", horizon_bars: "60" }, manual_edited: true, reconfirm_required: true, confirmed_at: null, created_at: NOW, updated_at: NOW },
];

const VERSION_MD = `# 组合暴露

- 单票不超过 15%
- 行业不超过 30%
- 现金不低于 10%

# 入场

- 买入前 20 日涨幅不超过 8%

# 退出

- 止损 -8%，目标 +20%，观察窗口 60 个交易日
- 最短持有 10 个交易日

# 过程

- 每月买入不超过 6 笔
- 每笔买入写明理由

> 示例/可调，不是投资建议。
`;

const VERSIONS = [
  { version_id: "v3", strategy_id: "s1", version_no: 3, content_sha256: "sha-3", content_bytes: 512, change_note: "把行业上限从 35% 调到 30%", extraction_status: "succeeded", created_at: "2026-12-10T00:00:00Z", content_md: VERSION_MD },
  { version_id: "v2", strategy_id: "s1", version_no: 2, content_sha256: "sha-2", content_bytes: 480, change_note: "补退出条件", extraction_status: "succeeded", created_at: "2026-12-01T00:00:00Z", content_md: VERSION_MD.replace("30%", "35%") },
  { version_id: "v1", strategy_id: "s1", version_no: 1, content_sha256: "sha-1", content_bytes: 420, change_note: null, extraction_status: "succeeded", created_at: "2026-11-20T00:00:00Z", content_md: "# 初版\n\n- 单票不超过 20%\n" },
];

function detail() {
  return {
    strategy_id: "s1",
    title: "低频持有策略",
    template_code: "low_frequency_v1",
    status: "active",
    current_version_no: 3,
    current_version_id: "v3",
    content_sha256: "sha-3",
    archived_at: null,
    version: 6,
    created_at: "2026-11-20T00:00:00Z",
    updated_at: "2026-12-10T00:00:00Z",
    current_version: VERSIONS[0],
    rule_counts: { draft: 1, confirmed: 2, rejected: 0, superseded: 0 },
    rules: RULES,
  };
}

const RUN = {
  run_id: "run1",
  strategy_id: "s1",
  strategy_version_id: "v3",
  period_start: "2026-01-01",
  period_end: "2026-03-31",
  status: "succeeded",
  engine_version: "strategy_engine@1.1.0",
  features_version: "features@1.1",
  inputs_hash: "9f1c2d3e4f5a6b7c8d9e0f1a2b3c4d5e6f7a8b9c0d1e2f3a4b5c6d7e8f9a0b1c",
  rules_hash: "rules-hash",
  rule_catalog_version: "rules@1.0",
  data_as_of: "2026-04-01",
  sector_as_of: "2026-04-01",
  holdings_built_through: "2026-03-31",
  force: false,
  cancel_requested: true,
  job_id: null,
  error_code: null,
  error_detail: null,
  started_at: "2026-04-01T00:00:01Z",
  finished_at: "2026-04-01T00:00:20Z",
  created_at: "2026-04-01T00:00:00Z",
  summary: { rules_total: 3, pass: 1, violation: 1, insufficient: 1, not_applicable: 0, M: 2, N: 1, rule_coverage: 67, data_coverage: 72, sample_n: 18, applicable_n: 25, engine_version: "strategy_engine@1.1.0", features_version: "features@1.1" },
};

const RESULTS = [
  { result_id: "res1", run_id: "run1", rule_id: "r1", verdict: "violation", measured: { value: "20150000", scale: 8 }, threshold: { value: "15000000", scale: 8 }, threshold_max: null, sample_n: 61, applicable_n: 61, sample_min: 3, evidence_summary: { max_weight: "0.2015" }, missing: [{ code: "HOLDINGS_STALE", count: 1 }], explanation_md: "该持仓在 2026-02-18 的权重大于规则阈值 0.15，证据见下方持仓与回合。", computed_at: "2026-04-01T00:00:10Z" },
  { result_id: "res2", run_id: "run1", rule_id: "r2", verdict: "pass", measured: { value: "22400000", scale: 8 }, threshold: { value: "30000000", scale: 8 }, threshold_max: null, sample_n: 61, applicable_n: 61, sample_min: 3, evidence_summary: {}, missing: [], explanation_md: null, computed_at: "2026-04-01T00:00:10Z" },
  { result_id: "res3", run_id: "run1", rule_id: "r3", verdict: "insufficient", measured: null, threshold: { value: "1", scale: 0 }, threshold_max: null, sample_n: 1, applicable_n: 10, sample_min: 3, evidence_summary: {}, missing: [{ code: "NO_BAR", count: 9 }], explanation_md: null, computed_at: "2026-04-01T00:00:10Z" },
];

const EVIDENCE = [
  { evidence_id: "e1", run_id: "run1", result_id: "res1", rank: 1, evidence_type: "holding", source_id: "600000", evidence_date: "2026-02-18", label: "持仓权重 0.2015", value: { value: "20150000", scale: 8 }, unit: "ratio", value_display: "20.15%", status: "ok", api_path: "/api/v1/holdings/daily?from=2026-02-18&to=2026-02-18", definition_version: "holdings@1.1", data_as_of: "2026-04-01" },
  { evidence_id: "e2", run_id: "run1", result_id: "res1", rank: 2, evidence_type: "round", source_id: "8c2e1f7a-0000-4000-8000-000000000001", evidence_date: "2026-02-18", label: "回合 R-1042", value: null, unit: null, value_display: null, status: "ok", api_path: "/api/v1/rounds/8c2e1f7a-0000-4000-8000-000000000001", definition_version: "rounds@1.0", data_as_of: "2026-04-01" },
];

const PERSONA = {
  snapshot: {
    persona_id: "p1",
    period_start: "2026-01-01",
    period_end: "2026-03-31",
    status: "partial",
    engine_version: "persona@1.0",
    features_version: "features@1.1",
    inputs_hash: "persona-hash",
    sample: { period_kind: "quarter", days: 61, entries: 9, exits: 6, rounds: 6, flags: 2, rule_measurable: 2, rule_data_coverage: 72 },
    dimensions: [
      { dimension: "position_level", label: "仓位水平", status: "ok", sample: { days: 61 }, main_tag: { code: "position_mid", dimension: "position_level", label: "仓位适中", definition: "按期间日均仓位分档" }, aux_tags: [], evidence: { avg_position_ratio: "0.62", data_coverage: "72%" } },
      { dimension: "concentration", label: "持仓集中度", status: "ok", sample: { days: 61 }, main_tag: { code: "conc_high", dimension: "concentration", label: "较集中", definition: "按 top1/top3 与 hhi_equity 分档" }, aux_tags: [{ code: "hhi_equity_high", dimension: "concentration", label: "HHI 偏高", definition: "权益 HHI 位于高档" }], evidence: { top1: "0.2015", top3: "0.48", hhi_equity: "0.13" } },
      { dimension: "cash_buffer", label: "现金缓冲", status: "insufficient", sample: { days: 4 }, main_tag: null, aux_tags: [], evidence: {} },
    ],
    tags: [
      { code: "position_mid", dimension: "position_level", label: "仓位适中", definition: "按期间日均仓位分档" },
      { code: "conc_high", dimension: "concentration", label: "较集中", definition: "按 top1/top3 与 hhi_equity 分档" },
    ],
    missing: [{ code: "PERSONA_SAMPLE_INSUFFICIENT", dimension: "cash_buffer" }],
    computed_at: "2026-04-02T00:00:00Z",
  },
  missing: [],
};

const TEMPLATES = [
  { code: "balanced_v1", name: "均衡配置", description: "分散持仓 + 现金缓冲，适合长期复盘。", applicable: "账户有 3 个以上行业、月交易 4~12 笔", rule_count_min: 8, rule_count_max: 12, content_sha256: "a1b2c3d4e5f6a7b8", content_md: "# 均衡配置\n\n- 单票不超过 15%\n", is_default: true },
  { code: "trend_following_v1", name: "趋势跟随", description: "以入场动量和止损执行为核心。", applicable: "中低频、愿意记录买入理由", rule_count_min: 8, rule_count_max: 12, content_sha256: "b1c2d3e4f5a6b7c8", is_default: false },
  { code: "low_frequency_v1", name: "低频持有", description: "少交易、长持有、重退出纪律。", applicable: "季度调仓、持仓集中", rule_count_min: 8, rule_count_max: 12, content_sha256: "c1d2e3f4a5b6c7d8", is_default: false },
];

const COMPARISON = {
  mode: "declared",
  strategy_id: "s1",
  conclusion: "在可判定规则上，A 的违背数少于 B；样本不足的规则不参与结论。",
  caliber_diff: ["B 的行业映射覆盖 48% 低于 A 的 72%，行业规则仅在 A 可判定。", "B 期间存在 1 天行情 blocked，相关日期不计入分母。"],
  items: [
    { key: "R01-1", label: "单票权重上限", unit: "ratio", a: { verdict: "pass", measured: { value: "14000000", scale: 8 }, threshold: { value: "15000000", scale: 8 }, threshold_max: null, sample_n: 61, applicable_n: 61, data_coverage: 100, rule_params: null, status: "ok" }, b: { verdict: "violation", measured: { value: "19800000", scale: 8 }, threshold: { value: "15000000", scale: 8 }, threshold_max: null, sample_n: 58, applicable_n: 60, data_coverage: 97, rule_params: null, status: "ok" }, delta: { value: "5800000", scale: 8 }, status: "ok", note: null },
    { key: "R08-1", label: "止损延迟天数", unit: "days", a: { verdict: "pass", measured: { value: "1", scale: 0 }, threshold: { value: "1", scale: 0 }, threshold_max: null, sample_n: 6, applicable_n: 6, data_coverage: 100, rule_params: { stop_pct: "-8", target_pct: "20", horizon_bars: "60" }, status: "ok" }, b: { verdict: "insufficient", measured: null, threshold: { value: "1", scale: 0 }, threshold_max: null, sample_n: 1, applicable_n: 6, data_coverage: 17, rule_params: { stop_pct: "-8", target_pct: "20", horizon_bars: "60" }, status: "insufficient" }, delta: null, status: "insufficient", note: "B 期间可判定样本不足 3 条" },
  ],
  summary: { mode: "declared" },
};

function send(res, status, body, headers = {}) {
  const payload = body === undefined ? "" : JSON.stringify(body);
  res.writeHead(status, { "Content-Type": "application/json", "Access-Control-Allow-Origin": "*", ...headers });
  res.end(payload);
}

function problem(res, status, code, userMessage, whatToDo) {
  send(res, status, {
    type: "about:blank",
    title: code,
    status,
    code,
    detail: userMessage,
    user_message: userMessage,
    what_to_do: whatToDo,
    retryable: false,
    request_id: "req_mock",
  });
}

async function readBody(req) {
  const chunks = [];
  for await (const chunk of req) chunks.push(chunk);
  if (chunks.length === 0) return {};
  try {
    return JSON.parse(Buffer.concat(chunks).toString("utf8"));
  } catch {
    return {};
  }
}

const server = createServer(async (req, res) => {
  const url = new URL(req.url ?? "/", "http://127.0.0.1");
  const path = url.pathname;
  const method = req.method ?? "GET";
  const body = method === "GET" ? {} : await readBody(req);
  const auth = req.headers.authorization ?? "";
  const empty = auth.includes("empty-token");

  if (method === "POST" && path === "/api/v1/auth/login") {
    const isDemo = body.email === "empty@demo.com";
    return send(
      res,
      200,
      { access_token: isDemo ? "empty-token" : "main-token", token_type: "Bearer", expires_in: 3600, user: { ...USER, email: body.email ?? USER.email } },
      { "Set-Cookie": `sa_refresh=${isDemo ? "empty" : "main"}; Path=/; HttpOnly; SameSite=Lax` },
    );
  }
  if (method === "POST" && path === "/api/v1/auth/refresh") {
    const cookie = req.headers.cookie ?? "";
    const isEmpty = cookie.includes("sa_refresh=empty");
    if (!cookie.includes("sa_refresh=")) return problem(res, 401, "TOKEN_EXPIRED", "登录已过期。", "请重新登录。");
    return send(res, 200, { access_token: isEmpty ? "empty-token" : "main-token", token_type: "Bearer", expires_in: 3600 });
  }
  if (method === "GET" && path === "/api/v1/auth/me") return send(res, 200, { user: USER, settings: {} });
  if (method === "GET" && path === "/api/v1/imports") return send(res, 200, { items: [], next_cursor: null });
  if (method === "GET" && path === "/api/v1/chat/capabilities") return send(res, 200, { domains: [], intents: [], tools: [], limits: {}, suggestions: [] });
  if (method === "GET" && path === "/api/v1/chat/conversation") return send(res, 200, { messages: [], pending_turn: null });

  if (path === "/api/v1/features") return send(res, 200, FEATURES);
  if (path === "/api/v1/strategy-templates") return send(res, 200, { items: TEMPLATES });

  if (path === "/api/v1/strategies" && method === "GET") {
    if (empty) return send(res, 200, { items: [], next_cursor: null });
    return send(res, 200, {
      items: [
        { strategy_id: "s1", title: "低频持有策略", template_code: "low_frequency_v1", status: "active", current_version_no: 3, current_version_id: "v3", content_sha256: "sha-3", archived_at: null, version: 6, created_at: "2026-11-20T00:00:00Z", updated_at: "2026-12-10T00:00:00Z" },
        { strategy_id: "s2", title: "趋势跟随（草稿）", template_code: "trend_following_v1", status: "draft", current_version_no: 1, current_version_id: "v2-1", content_sha256: "sha-x", archived_at: null, version: 1, created_at: "2026-12-01T00:00:00Z", updated_at: "2026-12-01T00:00:00Z" },
      ],
      next_cursor: null,
    });
  }
  if (path === "/api/v1/strategies" && method === "POST") {
    return send(res, 201, { ...detail(), strategy_id: "new1", title: body.title ?? "新策略", status: "draft", current_version_no: 1, version: 1 });
  }

  const strategyMatch = path.match(/^\/api\/v1\/strategies\/([^/]+)$/);
  if (strategyMatch) {
    const id = strategyMatch[1];
    if (id === "missing") return problem(res, 404, "NOT_FOUND", "策略不存在。", "返回策略中心重新选择。");
    if (method === "GET") return send(res, 200, detail());
    if (method === "PUT") return send(res, 200, { ...detail(), version: 7, current_version_no: 4 });
  }

  const actionMatch = path.match(/^\/api\/v1\/strategies\/([^/]+)\/(activate|archive|extract)$/);
  if (actionMatch && method === "POST") {
    if (actionMatch[2] === "extract") return send(res, 202, { job_id: "job_extract", version_id: "v3", status: "pending", type: "strategy_extract", links: { self: "/api/v1/jobs/job_extract", events: "/api/v1/jobs/job_extract/events" } });
    return send(res, 200, { ...detail(), status: actionMatch[2] === "archive" ? "archived" : "active", version: 7 });
  }

  const versionsMatch = path.match(/^\/api\/v1\/strategies\/([^/]+)\/versions$/);
  if (versionsMatch && method === "GET") return send(res, 200, { items: VERSIONS, next_cursor: null });
  const versionMatch = path.match(/^\/api\/v1\/strategies\/([^/]+)\/versions\/(\d+)$/);
  if (versionMatch && method === "GET") {
    const no = Number(versionMatch[2]);
    const found = VERSIONS.find((v) => v.version_no === no);
    if (!found) return problem(res, 404, "NOT_FOUND", "版本不存在。", "刷新版本列表。");
    return send(res, 200, found);
  }

  const rulesMatch = path.match(/^\/api\/v1\/strategies\/([^/]+)\/rules$/);
  if (rulesMatch) {
    if (method === "GET") {
      const status = url.searchParams.get("status");
      const items = status ? RULES.filter((r) => r.status === status) : RULES;
      return send(res, 200, { items, next_cursor: null });
    }
    if (method === "POST") {
      return send(res, 201, { ...RULES[0], rule_id: "r-new", rule_key: "R11-1", rule_type: body.rule_type, status: "draft", threshold: body.threshold, sample_min: body.sample_min });
    }
  }
  const ruleActionMatch = path.match(/^\/api\/v1\/strategies\/([^/]+)\/rules\/([^/]+)$/);
  if (ruleActionMatch && method === "PATCH") {
    const found = RULES.find((r) => r.rule_id === ruleActionMatch[2]) ?? RULES[0];
    return send(res, 200, { ...found, rule_version: found.rule_version + 1, status: "draft", reconfirm_required: true, ...body });
  }
  const ruleConfirmMatch = path.match(/^\/api\/v1\/strategies\/([^/]+)\/rules\/([^/]+)\/(confirm|reject)$/);
  if (ruleConfirmMatch && method === "POST") {
    const found = RULES.find((r) => r.rule_id === ruleConfirmMatch[2]) ?? RULES[0];
    return send(res, 200, { ...found, status: ruleConfirmMatch[3] === "confirm" ? "confirmed" : "rejected", confirmed_at: NOW });
  }

  if (path === "/api/v1/strategy-evaluations" && method === "GET") {
    return send(res, 200, {
      items: [
        RUN,
        { ...RUN, run_id: "run0", period_start: "2025-10-01", period_end: "2025-12-31", status: "cancelled", summary: {} },
        { ...RUN, run_id: "run-1", period_start: "2025-07-01", period_end: "2025-09-30", status: "failed", error_code: "STRATEGY_EVAL_NOT_READY", error_detail: "持仓未构建", summary: {} },
      ],
      next_cursor: null,
    });
  }
  if (path === "/api/v1/strategy-evaluations" && method === "POST") {
    if (body.period_start === "2025-01-01") return problem(res, 409, "STRATEGY_EVAL_NOT_READY", "评估未就绪：缺少已确认规则。", "先确认至少 1 条规则并激活策略。");
    return send(res, 202, { run_id: "run-new", status: "queued", reused: false, force: Boolean(body.force), inputs_hash: "new-hash", links: { self: "/api/v1/jobs/job_eval", events: "/api/v1/jobs/job_eval/events" } });
  }
  const runMatch = path.match(/^\/api\/v1\/strategy-evaluations\/([^/]+)$/);
  if (runMatch && method === "GET") {
    if (runMatch[1] === "run1") return send(res, 200, RUN);
    return send(res, 200, { ...RUN, run_id: runMatch[1], status: "running", summary: {} });
  }
  const cancelMatch = path.match(/^\/api\/v1\/strategy-evaluations\/([^/]+)\/cancel$/);
  if (cancelMatch && method === "POST") return send(res, 202, { ...RUN, run_id: cancelMatch[1], status: "cancelled" });
  const resultsMatch = path.match(/^\/api\/v1\/strategy-evaluations\/([^/]+)\/results$/);
  if (resultsMatch && method === "GET") {
    const verdict = url.searchParams.get("verdict");
    const items = verdict ? RESULTS.filter((r) => r.verdict === verdict) : RESULTS;
    return send(res, 200, { items, next_cursor: null });
  }
  const evidenceMatch = path.match(/^\/api\/v1\/strategy-evaluations\/([^/]+)\/evidence$/);
  if (evidenceMatch && method === "GET") {
    const resultId = url.searchParams.get("result_id");
    const items = resultId ? EVIDENCE.filter((e) => e.result_id === resultId) : EVIDENCE;
    return send(res, 200, { items, next_cursor: null });
  }

  if (path === "/api/v1/persona" && method === "GET") {
    if (empty) return send(res, 200, { snapshot: null, missing: [{ code: "PERSONA_NO_EVAL_RUN" }] });
    return send(res, 200, PERSONA);
  }
  if (path === "/api/v1/persona/history" && method === "GET") return send(res, 200, { items: [PERSONA.snapshot], next_cursor: null });
  if (path === "/api/v1/persona/rebuild" && method === "POST") return send(res, 202, { job_id: "job_persona", period_start: body.period_start, period_end: body.period_end, links: { self: "/api/v1/jobs/job_persona", events: "/api/v1/jobs/job_persona/events" } });

  if (path === "/api/v1/strategy-comparisons" && method === "GET") return send(res, 200, { ...COMPARISON, mode: url.searchParams.get("mode") ?? "declared" });

  const jobMatch = path.match(/^\/api\/v1\/jobs\/([^/]+)$/);
  if (jobMatch && method === "GET") return send(res, 200, { job_id: jobMatch[1], type: "strategy_extract", status: "succeeded", progress: 100, stage: "done", result_ref: null, created_at: NOW });

  return problem(res, 404, "NOT_FOUND", `mock 未实现：${method} ${path}`, "检查 mock 路由。");
});

server.listen(PORT, "127.0.0.1", () => console.log(`mock api on ${PORT}`));
