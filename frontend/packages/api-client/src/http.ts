// 轻量 fetch 封装：Bearer 注入、RFC 7807 解析、401 刷新重放、全部一期端点。
//
// DTO 不再在本文件手写：统一来自 ./contract（generated SDK 类型接入层）。
// 后端契约字段变化会通过 contract.ts 的编译期断言在 `tsc` 阶段暴露。

import type {
  AssetBuildAccepted,
  AssetBuildFailed,
  AssetBuildIn,
  AssetChart,
  AssetPage,
  AuditLogPage,
  AuthTokens,
  Attribution,
  BatchList,
  BenchmarkSearchOut,
  BenchmarkSettingsIn,
  BillDataResetOut,
  ChatCapabilitiesOut,
  ChatConversationOut,
  ChatEventsOut,
  ChatMessageIn,
  ChatMessageOut,
  ChatReplayOut,
  ChatSessionOut,
  ChatStopOut,
  ChatTraceOut,
  CommitImportBody,
  CreateTokenBody,
  DashboardOut,
  DashboardTradeFlagsOut,
  ErrorCatalogOut,
  FeatureCatalog,
  HealthOut,
  ImportBatch,
  ImportMappingIn,
  ImportTemplatePage,
  ImportTypesIn,
  Job,
  JobAccepted,
  JobList,
  JobStatus,
  LoginIn,
  LoginResponse,
  MeOut,
  MetricBatch,
  MetricCatalog,
  MetricDrilldown,
  MetricExplain,
  Nav,
  OversellRevisionIn,
  OversellRevisionMutationOut,
  OversellRevisionOut,
  PasswordResetIn,
  ProfilePatchIn,
  PatCreateResponse,
  PersonaOut,
  PersonaPage,
  PersonaRebuildAccepted,
  PersonaRebuildIn,
  PersonaShareCreatedOut,
  PersonaShareCreateIn,
  PersonaShareMetaOut,
  SharedPersonaOut,
  ShareScreenshotIn,
  TradeContextBuildAccepted,
  Preview,
  PreviewOptions,
  Problem,
  ProblemFieldError,
  QuarantinePage,
  ReadyOut,
  RebuildPeriodBody,
  RebuildRoundsBody,
  RefreshOut,
  RegisterIn,
  RegisterResponse,
  RestoreResult,
  SendEmailCodeIn,
  SendEmailCodeOut,
  RevokeResult,
  Round,
  RoundFillPage,
  RoundInsightDetail,
  RoundInsightsPage,
  RoundInsightsRefreshIn,
  RoundInsightsRefreshOut,
  RoundPage,
  ReportAcceptedOut,
  ReportAutoStatusOut,
  ReportCreateIn,
  ReportDetailOut,
  ReportListOut,
  ReportShareMetaOut,
  PromptTemplateOut,
  PromptTemplatePutIn,
  SharedReportOut,
  SectorCatalogPage,
  VerificationPolicy,
  SectorsOverview,
  SettingsOut,
  SettingsPatchIn,
  StrategyComparison,
  StrategyCreateIn,
  StrategyDetail,
  StrategyEvalAccepted,
  StrategyEvalCreateIn,
  StrategyEvalEvidencePage,
  StrategyEvalPage,
  StrategyEvalResultPage,
  StrategyEvalRun,
  StrategyExtractAccepted,
  StrategyPage,
  StrategyRule,
  StrategyRuleCreateIn,
  StrategyRulePage,
  StrategyRulePatchIn,
  StrategyTemplatePage,
  StrategyUpdateIn,
  StrategyVersionDetail,
  StrategyVersionPage,
  TokenList,
  TradeFlagRebuildAccepted,
  TradeFlagRebuildIn,
  TradeFlagRebuildStatusOut,
  TradeHistoryPage,
  TradeMutationOut,
  TradeMutationResult,
  TradePage,
  TradePageDocument,
  TradePatchIn,
  TradeReason,
  TradeReasonIn,
  UserBrief,
  VersionOut,
} from "./contract";

// 对外保持原有导出名（`import type { Trade } from "@sa/api-client"` 不受影响）。
export type * from "./contract";

export function isProblem(value: unknown): value is Problem {
  if (typeof value !== "object" || value === null) return false;
  const v = value as Record<string, unknown>;
  return typeof v.code === "string" && typeof v.status === "number";
}

/** 所有非 2xx（含网络失败）统一以此异常抛出，UI 直接渲染其 problem。 */
export class ApiProblemError extends Error {
  readonly problem: Problem;
  readonly status: number;
  readonly code: string;
  readonly user_message: string;
  readonly what_to_do: string;
  readonly retryable: boolean;
  readonly requestId: string;
  readonly errors: ProblemFieldError[];

  constructor(problem: Problem) {
    super(problem.user_message || problem.title || problem.code);
    this.name = "ApiProblemError";
    this.problem = problem;
    this.status = problem.status;
    this.code = problem.code;
    this.user_message = problem.user_message;
    this.what_to_do = problem.what_to_do;
    this.retryable = problem.retryable;
    this.requestId = problem.request_id;
    this.errors = problem.errors ?? [];
  }
}

export function isApiProblemError(value: unknown): value is ApiProblemError {
  return value instanceof ApiProblemError;
}

export interface Tokens {
  /** access 仅存内存；refresh 由后端 HttpOnly cookie 承载，JS 不可见。 */
  access: string | null;
}

export type JobEventName = "progress" | "done" | "error" | "reconnect";

export interface JobProgressData {
  job_id: string;
  progress: number;
  stage: string;
  message?: string;
  at?: string;
}

export interface JobDoneData {
  job_id: string;
  status: JobStatus;
  result_ref?: string | null;
}

export interface JobErrorData {
  job_id: string;
  error: Problem;
}

export interface JobEvent {
  id?: string;
  event: JobEventName;
  data: unknown;
}

/** API-129 报告生成进度 SSE 的事件名（与 jobs SSE 同源，但多了 `meta`/`step`）。 */
export type ReportEventName = "meta" | "step" | "progress" | "done" | "error";

export interface ReportMetaData {
  report_id: string;
  type: "monthly" | "annual";
  period: string;
  status: string;
  turn_id: string | null;
  job_id: string | null;
  latest_message: string | null;
  timeline_version?: number;
}

export interface ReportStepData {
  report_id: string;
  period: string;
  seq: number;
  kind: string;
  phase?: string | null;
  payload?: Record<string, unknown> | null;
  message?: string | null;
  latest_message?: string | null;
  status?: string | null;
  at?: string | null;
}

export interface ReportProgressData {
  report_id: string;
  period: string;
  seq?: number;
  progress?: number | null;
  stage?: string | null;
  message?: string | null;
  latest_message?: string | null;
  status?: string | null;
  at?: string | null;
}

export interface ReportDoneData {
  report_id: string;
  period: string;
  status: string;
  turn_id?: string | null;
  data_as_of?: string | null;
  message?: string | null;
  latest_message?: string | null;
  at?: string | null;
}

export interface ReportErrorData {
  report_id: string;
  period: string;
  status?: string | null;
  code: string;
  user_message?: string | null;
  what_to_do?: string | null;
  retryable?: boolean;
  detail?: string | null;
  error?: string | null;
  message?: string | null;
  latest_message?: string | null;
  at?: string | null;
}

export interface ReportEvent {
  id?: string;
  event: ReportEventName;
  data: unknown;
}

export interface ListTradesQuery {
  limit?: number;
  cursor?: string;
  sort?: string;
  from?: string;
  to?: string;
  code?: string;
  side?: string;
  /** 账单分类：`buy` 含打新中签 `new_stock`，`sell`/`interest`/`dividend` 等按分类过滤。 */
  category?: string;
  batch_id?: string;
  include_deleted?: boolean;
  fields?: string;
  include_total?: boolean;
}

/** API-029 回合列表查询（区间作用于 `COALESCE(close_date, open_date)`，半开区间由调用方决定）。 */
export interface ListRoundsQuery {
  limit?: number;
  cursor?: string;
  security_code?: string;
  status?: string;
  from?: string;
  to?: string;
}

/** API-061 任务列表查询（status 逗号分隔）。 */
export interface ListJobsQuery {
  status?: string;
  limit?: number;
  cursor?: string;
}

/** API-032 净值查询（period=YYYY-MM 或 from/to 二选一；本期 granularity 仅 daily）。 */
export interface GetNavQuery {
  period?: string;
  from?: string;
  to?: string;
  benchmark?: string;
  granularity?: "daily";
}

/** API-081 资产表查询（日期过滤为闭区间 `[from, to]`；status ∈ ok/blocked/degraded）。 */
export interface ListAssetsQuery {
  limit?: number;
  cursor?: string;
  from?: string;
  to?: string;
  status?: string;
  sort?: string;
}

/** API-033 指标批量查询（period=YYYY-MM 或 from/to；ids 逗号分隔，与 domain 二选一）。 */
export interface GetMetricsQuery {
  ids?: string;
  domain?: string;
  period?: string;
  benchmark?: string;
  include_exploratory?: boolean;
}

/** API-034 指标解释（meaning / method / 样本门槛；period 必填）。 */
export interface GetMetricExplainQuery {
  period: string;
  benchmark?: string;
}

/** API-035 指标下钻明细（样本行；游标分页）。 */
export interface GetMetricDrilldownQuery {
  period: string;
  benchmark?: string;
  round_id?: string;
  security_code?: string;
  limit?: number;
  cursor?: string;
}

export interface CursorQuery {
  [key: string]: QueryValue;
  limit?: number;
  cursor?: string;
}

/** API-065 本人审计查询：`from`/`to` 为 RFC3339 UTC（半开区间），游标分页。 */
export interface AuditLogQuery {
  action?: string;
  target_type?: string;
  from?: string;
  to?: string;
  limit?: number;
  cursor?: string;
}

/** API-087 板块概览查询（taxonomy 必填；未给 as_of → 最新；level/parent 做树形下钻）。 */
export interface SectorsOverviewQuery {
  taxonomy: "industry" | "concept";
  as_of?: string;
  level?: number;
  parent?: string;
  benchmark?: string;
  limit?: number;
}

/** API-036 五因子归因查询（period=YYYY-MM；`benchmark` 仅 brinson 模型用）。 */
export interface GetAttributionQuery {
  period: string;
  model?: "five_factor" | "brinson_industry";
  benchmark?: string;
  classification_lookahead?: "deny" | "allow";
}

/** API-092 回合洞察列表查询（`flag` 词表见设计 §6.3；period 省略 = 当前月）。 */
export interface ListRoundInsightsQuery {
  period?: string;
  bucket?: string;
  flag?: string[];
  has_reason?: boolean;
  reason_code?: string;
  security_code?: string;
  /** 证券类型多选：stock / fund / convertible_bond / other；缺省不过滤。 */
  security_type?: string[];
  sort?: string;
  sort_dir?: "asc" | "desc";
  include_summary?: boolean;
  limit?: number;
  cursor?: string;
}

/** API-088 板块目录查询（公共数据；level/parent/q 过滤 + 游标分页）。 */
export interface ListSectorsQuery {
  taxonomy?: "industry" | "concept";
  level?: number;
  parent?: string;
  q?: string;
  active_only?: boolean;
  limit?: number;
  cursor?: string;
}

export type QueryValue = string | number | boolean | null | undefined;
export type Query = Record<string, QueryValue>;

export interface ClientOptions {
  baseUrl: string;
  /** 返回当前 access（内存）；refresh 走 HttpOnly cookie，JS 不可读。 */
  getToken?: () => Tokens;
  /** refresh 轮换成功后回写新 access（可选）。 */
  onTokens?: (tokens: AuthTokens) => void;
  /** 无法刷新（或刷新失败）时触发，宿主应清会话并跳登录。 */
  onUnauthorized?: () => void;
  /** 跨源部署（如 Electron）可设 "include"；同源默认 "same-origin" 即会带 cookie。 */
  credentials?: RequestCredentials;
  /** 便于测试注入。 */
  fetchImpl?: typeof fetch;
}

export interface RequestOptions {
  path: string;
  method?: string;
  query?: Query;
  body?: unknown;
  formData?: FormData;
  signal?: AbortSignal;
  headers?: Record<string, string>;
  omitAuth?: boolean;
  /** true 时忽略 baseUrl，按根路径（/healthz 等）请求。 */
  root?: boolean;
  ifMatch?: string;
  idempotencyKey?: string;
  accept?: string;
  /** true 时 401 不触发全局登出回调（公开分享页按需保存图片时自行引导登录）。 */
  skipUnauthorizedHandler?: boolean;
}

const REFRESHABLE_CODES = new Set(["TOKEN_EXPIRED", "TOKEN_REVOKED", "TOKEN_REUSED"]);

function buildUrl(baseUrl: string, path: string, query?: Query): string {
  const base = `${baseUrl.replace(/\/$/, "")}${path}`;
  if (!query) return base;
  const qs = new URLSearchParams();
  for (const [key, value] of Object.entries(query)) {
    if (value === undefined || value === null) continue;
    qs.set(key, String(value));
  }
  const s = qs.toString();
  return s ? `${base}${base.includes("?") ? "&" : "?"}${s}` : base;
}

async function parseJson<T>(res: Response): Promise<T> {
  if (res.status === 204) return undefined as T;
  const text = await res.text();
  if (!text) return undefined as T;
  const contentType = res.headers.get("Content-Type") ?? "";
  if (!contentType.includes("json")) return text as unknown as T;
  return JSON.parse(text) as T;
}

async function readProblem(res: Response): Promise<Problem> {
  let payload: unknown;
  try {
    payload = await res.json();
  } catch {
    payload = undefined;
  }
  const p = isProblem(payload) ? payload : undefined;
  // 网关/nginx 413 兜底（非 RFC 7807 HTML 或旧网关）：明确提示请求体超限，而非笼统「请求失败」。
  if (!p && res.status === 413) {
    return {
      type: "about:blank",
      title: "Payload Too Large",
      status: 413,
      detail: "请求体超过网关 3MB 上限",
      code: "PAYLOAD_TOO_LARGE",
      user_message: "上传内容超过 3MB 限制，请压缩或拆分文件后重试。",
      what_to_do: "请将文件压缩至 3MB 以内后重新上传。",
      retryable: false,
      request_id: res.headers.get("X-Request-Id") ?? "",
    };
  }
  return {
    type: p?.type ?? "about:blank",
    title: p?.title ?? res.statusText ?? "Request failed",
    status: p?.status ?? res.status,
    detail: p?.detail ?? res.statusText ?? "",
    instance: p?.instance,
    code: p?.code ?? `HTTP_${res.status}`,
    user_message: p?.user_message ?? `请求失败（HTTP ${res.status}）。`,
    what_to_do: p?.what_to_do ?? "请稍后重试；若持续失败，请携带 request_id 联系支持。",
    retryable: p?.retryable ?? res.status >= 500,
    request_id: p?.request_id ?? res.headers.get("X-Request-Id") ?? "",
    errors: p?.errors,
  };
}

function networkProblem(detail: string): Problem {
  return {
    type: "about:blank",
    title: "Network error",
    status: 0,
    detail,
    code: "NETWORK_ERROR",
    user_message: "网络连接失败。",
    what_to_do: "确认网络可用、后端服务已启动（make api），然后重试。",
    retryable: true,
    request_id: "",
  };
}

/** 生成一个可用于 Idempotency-Key 的随机串。 */
export function newIdempotencyKey(): string {
  const c = globalThis.crypto;
  if (c && typeof c.randomUUID === "function") return c.randomUUID();
  return `key_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 12)}`;
}

export function createClient(options: ClientOptions) {
  const baseUrl = options.baseUrl;
  const fetchImpl = options.fetchImpl ?? globalThis.fetch.bind(globalThis);
  const getToken = options.getToken ?? ((): Tokens => ({ access: null }));
  const credentials = options.credentials ?? "same-origin";

  function rootBase(): string {
    try {
      return new URL("/", baseUrl).toString().replace(/\/$/, "");
    } catch {
      return "";
    }
  }

  let refreshInFlight: Promise<AuthTokens | null> | null = null;

  /** 用 HttpOnly cookie 换新 access；失败返回 null（不触发 onUnauthorized）。 */
  async function doRefresh(): Promise<AuthTokens | null> {
    if (!refreshInFlight) {
      refreshInFlight = (async (): Promise<AuthTokens | null> => {
        try {
          const res = await fetchImpl(buildUrl(baseUrl, "/auth/refresh"), {
            method: "POST",
            headers: { Accept: "application/json" },
            credentials,
          });
          if (!res.ok) return null;
          const tokens = await parseJson<RefreshOut>(res);
          options.onTokens?.(tokens);
          return tokens;
        } catch {
          return null;
        } finally {
          refreshInFlight = null;
        }
      })();
    }
    return refreshInFlight;
  }

  /**
   * 在途 GET 合并：同一 URL + 同一身份（Authorization/Accept/If-Match）的读请求
   * 只发一次网络请求，其余调用方复用同一个 Promise。
   *
   * 只合并「并发在途」，请求一结束即出表，不做任何结果缓存 —— 因此刷新/翻页
   * 等后续调用仍会真实发请求。React 18 StrictMode 开发态会把 effect 挂载执行两次
   * （commitDoubleInvokeEffectsInDEV），页面用 useEffect 拉数据时这里负责把两次
   * 合并成一次，而不是在组件里加 ref 守卫去绕开 effect 语义。
   */
  const inflightGets = new Map<string, Promise<{ data: unknown; headers: Headers }>>();

  async function send<T>(req: RequestOptions, retried = false): Promise<{ data: T; headers: Headers }> {
    const url = buildUrl(req.root ? rootBase() : baseUrl, req.path, req.query);
    const headers = new Headers(req.headers);
    headers.set("Accept", req.accept ?? "application/json");
    const token = getToken();
    if (!req.omitAuth && token.access) headers.set("Authorization", `Bearer ${token.access}`);
    if (req.ifMatch) headers.set("If-Match", req.ifMatch);
    if (req.idempotencyKey) headers.set("Idempotency-Key", req.idempotencyKey);

    let body: BodyInit | undefined;
    if (req.formData) {
      body = req.formData;
    } else if (req.body !== undefined) {
      headers.set("Content-Type", "application/json");
      body = JSON.stringify(req.body);
    }

    const method = req.method ?? "GET";
    // 只合并无 body 的 GET；401 刷新后的重放（retried）不再进入合并表，避免复用自己。
    const coalescable = method === "GET" && body === undefined && !retried;
    if (!coalescable) return perform<T>(req, url, headers, body, retried);

    const key = [
      url,
      headers.get("Authorization") ?? "",
      headers.get("Accept") ?? "",
      headers.get("If-Match") ?? "",
    ].join("\u0000");
    const pending = inflightGets.get(key);
    if (pending) return pending as Promise<{ data: T; headers: Headers }>;

    const task = perform<T>(req, url, headers, body, retried);
    inflightGets.set(key, task as Promise<{ data: unknown; headers: Headers }>);
    try {
      return await task;
    } finally {
      if (inflightGets.get(key) === (task as Promise<{ data: unknown; headers: Headers }>)) {
        inflightGets.delete(key);
      }
    }
  }

  async function perform<T>(
    req: RequestOptions,
    url: string,
    headers: Headers,
    body: BodyInit | undefined,
    retried: boolean,
  ): Promise<{ data: T; headers: Headers }> {
    let res: Response;
    try {
      res = await fetchImpl(url, {
        method: req.method ?? "GET",
        headers,
        body,
        signal: req.signal,
        credentials,
      });
    } catch (err) {
      throw new ApiProblemError(networkProblem(err instanceof Error ? err.message : String(err)));
    }

    if (res.status === 304) return { data: undefined as T, headers: res.headers };
    if (res.ok) return { data: await parseJson<T>(res), headers: res.headers };

    const problem = await readProblem(res);
    if (res.status === 401 && !retried && REFRESHABLE_CODES.has(problem.code)) {
      const refreshed = await doRefresh();
      if (refreshed) return send<T>(req, true);
    }
    if (res.status === 401 && !req.skipUnauthorizedHandler) options.onUnauthorized?.();
    throw new ApiProblemError(problem);
  }

  async function stream(req: RequestOptions, retried = false): Promise<Response> {
    const url = buildUrl(req.root ? rootBase() : baseUrl, req.path, req.query);
    const headers = new Headers(req.headers);
    headers.set("Accept", req.accept ?? "text/event-stream");
    const token = getToken();
    if (!req.omitAuth && token.access) headers.set("Authorization", `Bearer ${token.access}`);
    if (req.ifMatch) headers.set("If-Match", req.ifMatch);
    if (req.idempotencyKey) headers.set("Idempotency-Key", req.idempotencyKey);

    let body: BodyInit | undefined;
    if (req.formData) {
      body = req.formData;
    } else if (req.body !== undefined) {
      headers.set("Content-Type", "application/json");
      body = JSON.stringify(req.body);
    }

    let res: Response;
    try {
      res = await fetchImpl(url, {
        method: req.method ?? "GET",
        headers,
        body,
        signal: req.signal,
        credentials,
      });
    } catch (err) {
      throw new ApiProblemError(networkProblem(err instanceof Error ? err.message : String(err)));
    }
    if (res.ok) return res;

    const problem = await readProblem(res);
    if (res.status === 401 && !retried && REFRESHABLE_CODES.has(problem.code)) {
      const refreshed = await doRefresh();
      if (refreshed) return stream(req, true);
    }
    if (res.status === 401 && !req.skipUnauthorizedHandler) options.onUnauthorized?.();
    throw new ApiProblemError(problem);
  }

  /** API-172：返回图片/二进制（错误仍走 RFC 7807 problem+json）。 */
  async function blob(req: RequestOptions, retried = false): Promise<Blob> {
    const url = buildUrl(req.root ? rootBase() : baseUrl, req.path, req.query);
    const headers = new Headers(req.headers);
    headers.set("Accept", req.accept ?? "application/octet-stream");
    const token = getToken();
    if (!req.omitAuth && token.access) headers.set("Authorization", `Bearer ${token.access}`);
    if (req.ifMatch) headers.set("If-Match", req.ifMatch);
    if (req.idempotencyKey) headers.set("Idempotency-Key", req.idempotencyKey);

    let body: BodyInit | undefined;
    if (req.formData) {
      body = req.formData;
    } else if (req.body !== undefined) {
      headers.set("Content-Type", "application/json");
      body = JSON.stringify(req.body);
    }

    let res: Response;
    try {
      res = await fetchImpl(url, {
        method: req.method ?? "GET",
        headers,
        body,
        signal: req.signal,
        credentials,
      });
    } catch (err) {
      throw new ApiProblemError(networkProblem(err instanceof Error ? err.message : String(err)));
    }
    if (res.ok) return res.blob();

    const problem = await readProblem(res);
    if (res.status === 401 && !retried && REFRESHABLE_CODES.has(problem.code)) {
      const refreshed = await doRefresh();
      if (refreshed) return blob(req, true);
    }
    if (res.status === 401 && !req.skipUnauthorizedHandler) options.onUnauthorized?.();
    throw new ApiProblemError(problem);
  }

  const auth = {
    register(body: RegisterIn) {
      return send<RegisterResponse>({ path: "/auth/register", method: "POST", body, omitAuth: true }).then((r) => r.data);
    },
    login(body: LoginIn) {
      return send<LoginResponse>({ path: "/auth/login", method: "POST", body, omitAuth: true }).then((r) => r.data);
    },
    /** API-003：refresh 只走 HttpOnly cookie，前端不持有也不传递 refresh token。 */
    refresh() {
      return doRefresh();
    },
    logout() {
      return send<void>({ path: "/auth/logout", method: "POST" }).then(() => undefined);
    },
    me() {
      // API-005 的路径是 /auth/me（此前误写 /account/me，由契约测试防回归）。
      return send<MeOut>({ path: "/auth/me" }).then((r) => r.data);
    },
    updateMe(body: ProfilePatchIn) {
      return send<UserBrief>({ path: "/auth/me", method: "PATCH", body }).then((r) => r.data);
    },
    getVerificationPolicy() {
      return send<VerificationPolicy>({
        path: "/auth/verification-policy",
        method: "GET",
        omitAuth: true,
      }).then((r) => r.data);
    },
    sendEmailCode(body: SendEmailCodeIn) {
      return send<SendEmailCodeOut>({
        path: "/auth/email-codes",
        method: "POST",
        body,
        omitAuth: true,
      }).then((r) => r.data);
    },
    resetPassword(body: PasswordResetIn) {
      return send<void>({
        path: "/auth/password-reset",
        method: "POST",
        body,
        omitAuth: true,
      }).then(() => undefined);
    },
  };

  // 会话恢复：页面刷新后内存 access 丢失，用 HttpOnly cookie 静默换回。
  const session = {
    async restore(): Promise<boolean> {
      if (getToken().access) return true;
      const renewed = await doRefresh();
      return renewed !== null && Boolean(renewed.access_token);
    },
  };

  const tokens = {
    list(query: CursorQuery = {}) {
      return send<TokenList>({ path: "/tokens", query }).then((r) => r.data);
    },
    create(body: CreateTokenBody) {
      return send<PatCreateResponse>({ path: "/tokens", method: "POST", body }).then((r) => r.data.token);
    },
    revoke(tokenId: string) {
      return send<void>({ path: `/tokens/${tokenId}`, method: "DELETE" }).then(() => undefined);
    },
  };

  // API-055 / API-096：用户偏好（四组生效值）。GET 支持 If-None-Match → 304。
  const settings = {
    async get(opts: { etag?: string } = {}) {
      const r = await send<SettingsOut>({
        path: "/settings",
        headers: opts.etag ? { "If-None-Match": opts.etag } : undefined,
      });
      return { settings: r.data, etag: r.headers.get("ETag"), notModified: r.data === undefined };
    },
    async patch(body: SettingsPatchIn, opts: { version: number; idempotencyKey?: string }) {
      const r = await send<SettingsOut>({
        path: "/settings",
        method: "PATCH",
        body,
        ifMatch: `W/"${opts.version}"`,
        idempotencyKey: opts.idempotencyKey,
      });
      return { settings: r.data, etag: r.headers.get("ETag") };
    },
    /** API-056：设置用户收益基准（CAS + 幂等；null 恢复默认由调用方传默认 id）。 */
    async putBenchmark(
      body: BenchmarkSettingsIn,
      opts: { version: number; idempotencyKey?: string },
    ) {
      const r = await send<SettingsOut>({
        path: "/settings/benchmark",
        method: "PUT",
        body,
        ifMatch: `W/"${opts.version}"`,
        idempotencyKey: opts.idempotencyKey,
      });
      return {
        settings: r.data,
        etag: r.headers.get("ETag"),
        changed: r.headers.get("X-Settings-Changed") === "true",
      };
    },
    /** API-111：账单旗标是否需要重建 + 库内旗标统计（纯读）。 */
    tradeFlagRebuildStatus() {
      return send<TradeFlagRebuildStatusOut>({
        path: "/settings/trade-flags/status",
      }).then((r) => r.data);
    },
    /** API-097：按当前生效阈值重建账单旗标（异步 202；同 scope 在途单飞复用）。 */
    rebuildTradeFlags(body: TradeFlagRebuildIn, idempotencyKey: string) {
      return send<TradeFlagRebuildAccepted>({
        path: "/settings/trade-flags/rebuild",
        method: "POST",
        body,
        idempotencyKey,
      }).then((r) => r.data);
    },
    /** API-110：清空本人 ledger/review 账单数据（不可撤销；幂等重放返回首次计数）。 */
    resetBillData(idempotencyKey: string) {
      return send<BillDataResetOut>({
        path: "/settings/reset-bill-data",
        method: "POST",
        idempotencyKey,
      }).then((r) => r.data);
    },
  };

  const benchmarks = {
    /** API-163：按代码/名称搜索可作基准的目录项（只读本地目录，含降级状态）。 */
    search(params: { q: string; limit?: number; kinds?: string; window?: number }) {
      return send<BenchmarkSearchOut>({
        path: "/benchmarks/search",
        query: params,
      }).then((r) => r.data);
    },
  };

  const imports = {
    preview(file: File, opts: PreviewOptions = {}) {
      const form = new FormData();
      form.append("file", file);
      if (opts.date_format) form.append("date_format", opts.date_format);
      if (opts.broker) form.append("broker", opts.broker);
      if (opts.reuse_template !== undefined) {
        form.append("reuse_template", String(opts.reuse_template));
      }
      if (opts.template_id) form.append("template_id", opts.template_id);
      return send<Preview>({
        path: "/imports/preview",
        method: "POST",
        formData: form,
      }).then((r) => r.data);
    },
    /** API-106：刷新预览（不重算映射/类型，直接读落库状态）。 */
    getPreview(previewId: string) {
      return send<Preview>({ path: `/imports/previews/${previewId}` }).then((r) => r.data);
    },
    /** API-098：保存列映射并重跑类型分析（`If-Match` 传当前 mapping_version）。 */
    saveMapping(previewId: string, body: ImportMappingIn, ifMatch: string) {
      return send<Preview>({
        path: `/imports/previews/${previewId}/mapping`,
        method: "PUT",
        body,
        ifMatch,
      }).then((r) => r.data);
    },
    /** API-099：保存类型确认（全部确认后预览进入 ready）。 */
    saveTypes(previewId: string, body: ImportTypesIn, ifMatch: string) {
      return send<Preview>({
        path: `/imports/previews/${previewId}/types`,
        method: "PUT",
        body,
        ifMatch,
      }).then((r) => r.data);
    },
    /** API-100：本人列映射模板列表。 */
    listTemplates(query: CursorQuery = {}) {
      return send<ImportTemplatePage>({ path: "/imports/templates", query }).then((r) => r.data);
    },
    /** API-101：删除本人模板（origin 撤销/手动重配用）。 */
    deleteTemplate(templateId: string) {
      return send<void>({ path: `/imports/templates/${templateId}`, method: "DELETE" }).then(
        (r) => r.data,
      );
    },
    commit(body: CommitImportBody, idempotencyKey: string) {
      return send<JobAccepted>({ path: "/imports", method: "POST", body, idempotencyKey }).then((r) => r.data);
    },
    listBatches(query: CursorQuery = {}) {
      return send<BatchList>({ path: "/imports", query }).then((r) => r.data);
    },
    getBatch(batchId: string) {
      return send<ImportBatch>({ path: `/imports/${batchId}` }).then((r) => r.data);
    },
    /** API-015：撤销批次（同步 200，返回回退行数计数）。 */
    revoke(batchId: string, body: { reason?: string } = {}) {
      return send<RevokeResult>({ path: `/imports/${batchId}/revoke`, method: "POST", body }).then((r) => r.data);
    },
    quarantine(batchId: string, query: CursorQuery & { reason_code?: string } = {}) {
      return send<QuarantinePage>({ path: `/imports/${batchId}/quarantine`, query }).then((r) => r.data);
    },
  };

  const jobs = {
    get(jobId: string) {
      return send<Job>({ path: `/jobs/${jobId}` }).then((r) => r.data);
    },
    /** API-061：本人任务列表（含积压）；回合页用它判断自动重建是否仍在跑。 */
    list(query: ListJobsQuery = {}) {
      return send<JobList>({
        path: "/jobs",
        query: { status: query.status, limit: query.limit, cursor: query.cursor },
      }).then((r) => r.data);
    },
    cancel(jobId: string) {
      return send<Job>({ path: `/jobs/${jobId}/cancel`, method: "POST" }).then((r) => r.data);
    },
    /** API-083：按月一键编排 rounds → assets → nav → metrics（202；同 period 单飞）。 */
    rebuildPeriod(body: RebuildPeriodBody, idempotencyKey: string) {
      return send<JobAccepted>({
        path: "/jobs/rebuild-period",
        method: "POST",
        body,
        idempotencyKey,
      }).then((r) => r.data);
    },
    /** SSE 进度流：支持 Last-Event-ID 断线续传（浏览器 EventSource 无法带 Bearer，故用 fetch 流）。 */
    async *events(
      jobId: string,
      streamOptions: { lastEventId?: string; signal?: AbortSignal } = {},
    ): AsyncGenerator<JobEvent, void, void> {
      const headers = new Headers({ Accept: "text/event-stream" });
      const token = getToken();
      if (token.access) headers.set("Authorization", `Bearer ${token.access}`);
      if (streamOptions.lastEventId) headers.set("Last-Event-ID", streamOptions.lastEventId);

      let res: Response;
      try {
        res = await fetchImpl(buildUrl(baseUrl, `/jobs/${jobId}/events`), { headers, signal: streamOptions.signal });
      } catch (err) {
        throw new ApiProblemError(networkProblem(err instanceof Error ? err.message : String(err)));
      }
      if (res.status === 401) options.onUnauthorized?.();
      if (!res.ok) throw new ApiProblemError(await readProblem(res));

      for await (const frame of readSseFrames(res)) {
        yield { id: frame.id || undefined, event: frame.event as JobEventName, data: frame.data };
      }
    },
  };

  const trades = {
    async list(query: ListTradesQuery = {}): Promise<TradePage> {
      // 契约 TradePage + 客户端附加的 meta（data_as_of 来自响应体最近有效流水业务日）。
      const { data, headers } = await send<
        TradePageDocument & { data_as_of?: string | null }
      >({
        path: "/trades",
        query: {
          limit: query.limit,
          cursor: query.cursor,
          sort: query.sort,
          trade_date_from: query.from,
          trade_date_to: query.to,
          security_code: query.code,
          side: query.side,
          category: query.category,
          batch_id: query.batch_id,
          include_deleted: query.include_deleted,
          fields: query.fields,
          include_total: query.include_total,
        },
      });
      const nextCursor = data.next_cursor ?? null;
      return {
        items: data.items ?? [],
        next_cursor: nextCursor,
        has_more: data.has_more ?? nextCursor !== null,
        meta: { data_as_of: data.data_as_of ?? "" },
        etag: headers.get("ETag"),
      };
    },
    async patch(tradeId: string, body: TradePatchIn, opts: { version: number; idempotencyKey: string }): Promise<TradeMutationResult> {
      // API-018 响应体是 TradeMutationOut { trade, affected_metrics }，不是裸 TradeOut。
      const { data, headers } = await send<TradeMutationOut>({
        path: `/trades/${tradeId}`,
        method: "PATCH",
        body,
        ifMatch: `"${opts.version}"`,
        idempotencyKey: opts.idempotencyKey,
      });
      return { trade: data.trade, affected_metrics: data.affected_metrics ?? [], etag: headers.get("ETag") };
    },
    remove(tradeId: string) {
      return send<void>({ path: `/trades/${tradeId}`, method: "DELETE" }).then(() => undefined);
    },
    restore(tradeId: string, reason?: string) {
      return send<RestoreResult>({
        path: `/trades/${tradeId}/restore`,
        method: "POST",
        body: reason ? { reason } : undefined,
      }).then((r) => r.data);
    },
    history(tradeId: string, query: CursorQuery = {}) {
      return send<TradeHistoryPage>({ path: `/trades/${tradeId}/history`, query }).then((r) => r.data);
    },
    /** API-090：读取单笔理由（随 TradeOut.reason 内嵌；此处单独读便于表单初始化）。 */
    reason(tradeId: string) {
      return send<TradeReason | null>({ path: `/trades/${tradeId}/reason` }).then((r) => r.data);
    },
    /** API-090：upsert 理由（更新时必须带 If-Match/version）。 */
    putReason(tradeId: string, body: TradeReasonIn, version?: number) {
      return send<TradeReason>({
        path: `/trades/${tradeId}/reason`,
        method: "PUT",
        body,
        ifMatch: version === undefined ? undefined : `"${version}"`,
      }).then((r) => ({ reason: r.data, etag: r.headers.get("ETag") }));
    },
    /** API-091：软删理由（幂等 204；带 version 做并发保护）。 */
    deleteReason(tradeId: string, version?: number) {
      return send<void>({
        path: `/trades/${tradeId}/reason`,
        method: "DELETE",
        ifMatch: version === undefined ? undefined : `"${version}"`,
      }).then(() => undefined);
    },
    /** API-107：该卖出的超卖与人工修订状态（只读）。 */
    oversellRevision(tradeId: string) {
      return send<OversellRevisionOut>({
        path: `/trades/${tradeId}/oversell-revision`,
      }).then((r) => r.data);
    },
    /** API-108：补录/覆盖修订成本（幂等；返回注入行与重算任务 id）。 */
    putOversellRevision(tradeId: string, body: OversellRevisionIn, idempotencyKey?: string) {
      return send<OversellRevisionMutationOut>({
        path: `/trades/${tradeId}/oversell-revision`,
        method: "PUT",
        body,
        idempotencyKey,
      }).then((r) => r.data);
    },
    /** API-109：撤回人工修订（软删注入行，幂等）。 */
    deleteOversellRevision(tradeId: string, idempotencyKey?: string) {
      return send<OversellRevisionMutationOut>({
        path: `/trades/${tradeId}/oversell-revision`,
        method: "DELETE",
        idempotencyKey,
      }).then((r) => r.data);
    },
  };

  const rounds = {
    /** API-029：回合列表（游标分页 / 代码 / 状态 / 日期过滤）。 */
    list(query: ListRoundsQuery = {}) {
      return send<RoundPage>({
        path: "/rounds",
        query: {
          limit: query.limit,
          cursor: query.cursor,
          security_code: query.security_code,
          status: query.status,
          from: query.from,
          to: query.to,
        },
      }).then((r) => r.data);
    },
    /** API-030：回合详情。 */
    get(roundId: string) {
      return send<Round>({ path: `/rounds/${roundId}` }).then((r) => r.data);
    },
    /** API-031：FIFO 配对明细。 */
    fills(roundId: string) {
      return send<RoundFillPage>({ path: `/rounds/${roundId}/fills` }).then((r) => r.data);
    },
    /** API-028：手动重建回合（异步 202；与导入后的自动重建同单飞 key，撞上则复用/409）。 */
    rebuild(body: RebuildRoundsBody, idempotencyKey: string) {
      return send<JobAccepted>({
        path: "/jobs/rebuild-rounds",
        method: "POST",
        body,
        idempotencyKey,
      }).then((r) => r.data);
    },
    /** API-092：回合洞察列表（后端产出全部数值/百分比，前端零口径渲染）。 */
    insights(query: ListRoundInsightsQuery = {}) {
      return send<RoundInsightsPage>({
        path: "/rounds/insights",
        query: {
          period: query.period,
          bucket: query.bucket,
          flag: query.flag?.join(","),
          has_reason: query.has_reason,
          reason_code: query.reason_code,
          security_code: query.security_code,
          security_type: query.security_type?.join(","),
          sort: query.sort,
          sort_dir: query.sort_dir,
          include_summary: query.include_summary,
          limit: query.limit,
          cursor: query.cursor,
        },
      }).then((r) => r.data);
    },
    /** API-093：单回合洞察详情（含逐笔理由/前瞻/旗标/排序）。 */
    insight(roundId: string) {
      return send<RoundInsightDetail>({ path: `/rounds/${roundId}/insights` }).then((r) => r.data);
    },
    /** API-094：刷新前瞻（≤5000 笔同步 200；超过转 202 作业）。 */
    refreshInsights(body: RoundInsightsRefreshIn, idempotencyKey: string) {
      return send<RoundInsightsRefreshOut | JobAccepted>({
        path: "/rounds/insights/refresh",
        method: "POST",
        body,
        idempotencyKey,
      }).then((r) => r.data);
    },
  };

  const nav = {
    /** API-032：构建/读取区间净值与收益（后端计算并 UPSERT `review.nav_daily`）。 */
    get(query: GetNavQuery = {}) {
      return send<Nav>({
        path: "/nav",
        query: {
          period: query.period,
          from: query.from,
          to: query.to,
          benchmark: query.benchmark,
          granularity: query.granularity,
        },
      }).then((r) => r.data);
    },
  };

  const assets = {
    /** API-081：每日资产快照列表（游标分页 + 构建摘要 `build`；纯读，不触发构建）。 */
    list(query: ListAssetsQuery = {}) {
      return send<AssetPage>({
        path: "/assets",
        query: {
          limit: query.limit,
          cursor: query.cursor,
          from: query.from,
          to: query.to,
          status: query.status,
          sort: query.sort,
        },
      }).then((r) => r.data);
    },
    /** API-085：资产日线 chart-ready 视图（只读；归一化序列由后端生成）。 */
    chart(limit = 200) {
      return send<AssetChart>({
        path: "/assets/chart",
        query: { limit },
      }).then((r) => r.data);
    },
    /** API-082：触发资产表构建（异步 202；body 缺省等价 `{"mode":"auto"}`）。
     *  缺行情时返回 200 + `status:"failed"`（无 job，见 AssetBuildFailed）。 */
    build(body: AssetBuildIn, idempotencyKey: string) {
      return send<AssetBuildAccepted | AssetBuildFailed>({
        path: "/assets/build",
        method: "POST",
        body,
        idempotencyKey,
      }).then((r) => r.data);
    },
  };

  const dashboard = {
    /** API-084：Dashboard 两板块聚合（纯读；金额/比率全部后端格式化）。 */
    get() {
      return send<DashboardOut>({ path: "/dashboard" }).then((r) => r.data);
    },
    /** API-095：账单旗标月度聚合（最近 6/12/24 个完整月，纯读）。 */
    tradeFlags(months: 6 | 12 | 24 = 6) {
      return send<DashboardTradeFlagsOut>({
        path: "/dashboard/trade-flags",
        query: { months },
      }).then((r) => r.data);
    },
  };

  const sectors = {
    /** API-087：当前快照的板块配置/偏好/集中度（纯读；ETag 命中 → 304）。 */
    overview(query: SectorsOverviewQuery) {
      return send<SectorsOverview>({
        path: "/sectors/overview",
        query: {
          taxonomy: query.taxonomy,
          as_of: query.as_of,
          level: query.level,
          parent: query.parent,
          benchmark: query.benchmark,
          limit: query.limit,
        },
      }).then((r) => r.data);
    },
    /** API-088：板块目录树（公共数据、无用户维度；未同步 → items=[]）。 */
    list(query: ListSectorsQuery = {}) {
      return send<SectorCatalogPage>({
        path: "/sectors",
        query: {
          taxonomy: query.taxonomy,
          level: query.level,
          parent: query.parent,
          q: query.q,
          active_only: query.active_only,
          limit: query.limit,
          cursor: query.cursor,
        },
      }).then((r) => r.data);
    },
  };

  const chat = {
    /** API-120：能力发现目录（domains/intents/tools/limits/suggestions）。 */
    capabilities() {
      return send<ChatCapabilitiesOut>({ path: "/chat/capabilities" }).then((r) => r.data);
    },
    /** API-077：确保单会话存在（首次 201；已存在 200）。 */
    ensureSession() {
      return send<ChatSessionOut>({ path: "/chat/sessions", method: "POST" }).then((r) => r.data);
    },
    /** API-078：发送消息；默认 JSON（回放/测试/旧客户端）。 */
    sendMessage(sessionId: string, body: ChatMessageIn) {
      return send<ChatMessageOut>({
        path: `/chat/sessions/${encodeURIComponent(sessionId)}/messages`,
        method: "POST",
        body,
      }).then((r) => r.data);
    },
    /** API-078 的 SSE 变体：返回原始 event-stream Response，由调用方逐事件读取。 */
    streamMessage(sessionId: string, body: ChatMessageIn, opts: { signal?: AbortSignal } = {}) {
      return stream({
        path: `/chat/sessions/${encodeURIComponent(sessionId)}/messages`,
        method: "POST",
        body,
        signal: opts.signal,
        accept: "text/event-stream",
      });
    },
    /** API-112：单会话消息（分页）。 */
    getConversation(query: { limit?: number; before_id?: string } = {}) {
      return send<ChatConversationOut>({
        path: "/chat/conversation",
        query: { limit: query.limit, before_id: query.before_id },
      }).then((r) => r.data);
    },
    /** API-116：单轮执行过程事件（after_seq 增量）。 */
    getTurnEvents(turnId: string, query: { after_seq?: number; limit?: number } = {}) {
      return send<ChatEventsOut>({
        path: `/chat/turns/${encodeURIComponent(turnId)}/events`,
        query: { after_seq: query.after_seq, limit: query.limit },
      }).then((r) => r.data);
    },
    /** API-113：单轮回放轨迹。 */
    getTrace(turnId: string) {
      return send<ChatTraceOut>({
        path: `/chat/turns/${encodeURIComponent(turnId)}/trace`,
      }).then((r) => r.data);
    },
    /** API-114：回放（deterministic/llm/full）。 */
    replay(turnId: string, mode: "deterministic" | "llm" | "full" = "deterministic") {
      return send<ChatReplayOut>({
        path: `/chat/turns/${encodeURIComponent(turnId)}/replay`,
        method: "POST",
        body: { mode },
      }).then((r) => r.data);
    },
    /** API-122：停止在途对话（语义=暂停，可恢复；幂等）。 */
    stopTurn(turnId: string) {
      return send<ChatStopOut>({
        path: `/chat/turns/${encodeURIComponent(turnId)}/stop`,
        method: "POST",
      }).then((r) => r.data);
    },
    /** API-123：从 checkpoint 继续暂停的回合（SSE）。 */
    resumeTurn(turnId: string, opts: { fromSeq?: number; signal?: AbortSignal } = {}) {
      return stream({
        path: `/chat/turns/${encodeURIComponent(turnId)}/resume`,
        method: "POST",
        query: { from_seq: opts.fromSeq ?? 0 },
        signal: opts.signal,
        accept: "text/event-stream",
      });
    },
    /** API-124：提交澄清补充并续跑挂起的回合（SSE）。 */
    clarifyTurn(
      turnId: string,
      body: { answer_text: string },
      opts: { fromSeq?: number; signal?: AbortSignal } = {},
    ) {
      return stream({
        path: `/chat/turns/${encodeURIComponent(turnId)}/clarify`,
        method: "POST",
        body,
        query: { from_seq: opts.fromSeq ?? 0 },
        signal: opts.signal,
        accept: "text/event-stream",
      });
    },
    /** API-115：清空当前单会话。 */
    deleteConversation() {
      return send<void>({ path: "/chat/conversation", method: "DELETE" }).then((r) => r.data);
    },
  };

  const attribution = {
    /** API-036：五因子归因（纯读；blocked/degraded 仍 200，文案随 Accept-Language）。 */
    get(query: GetAttributionQuery) {
      return send<Attribution>({
        path: "/attribution",
        query: {
          period: query.period,
          model: query.model,
          benchmark: query.benchmark,
          classification_lookahead: query.classification_lookahead,
        },
        // 只换文案不换数字（§5.5）；SSR/测试环境无 navigator 时用后端默认 zh。
        headers:
          typeof navigator === "undefined" ? undefined : { "Accept-Language": navigator.language },
      }).then((r) => r.data);
    },
  };

  const metricsApi = {
    /** API-086：18 个指标的口径说明书（无 period；只读）。 */
    catalog() {
      return send<MetricCatalog>({ path: "/metrics/catalog" }).then((r) => r.data);
    },
    /** API-033：指标批量查询（read-through；默认核心 10，`include_exploratory` 按需）。 */
    batch(query: GetMetricsQuery = {}) {
      return send<MetricBatch>({
        path: "/metrics",
        query: {
          ids: query.ids,
          domain: query.domain,
          period: query.period,
          benchmark: query.benchmark,
          include_exploratory: query.include_exploratory,
        },
      }).then((r) => r.data);
    },
    /** API-034：三段式解释（meaning 恒非空；conclusion 仅样本可用时）。 */
    explain(metricId: string, query: GetMetricExplainQuery) {
      return send<MetricExplain>({
        path: `/metrics/${metricId}/explain`,
        query: { period: query.period, benchmark: query.benchmark },
      }).then((r) => r.data);
    },
    /** API-035：指标下钻明细（详情页的「样本」表）。 */
    drilldown(metricId: string, query: GetMetricDrilldownQuery) {
      return send<MetricDrilldown>({
        path: `/metrics/${metricId}/drilldown`,
        query: {
          period: query.period,
          benchmark: query.benchmark,
          round_id: query.round_id,
          security_code: query.security_code,
          limit: query.limit,
          cursor: query.cursor,
        },
      }).then((r) => r.data);
    },
  };

  const ops = {
    healthz() {
      return send<HealthOut>({ path: "/healthz", root: true, omitAuth: true }).then((r) => r.data);
    },
    readyz() {
      return send<ReadyOut>({ path: "/readyz", root: true, omitAuth: true }).then((r) => r.data);
    },
    version() {
      return send<VersionOut>({ path: "/version", root: true, omitAuth: true }).then((r) => r.data);
    },
    errors() {
      return send<ErrorCatalogOut>({ path: "/errors", omitAuth: true }).then((r) => r.data);
    },
    openapi() {
      return send<Record<string, unknown>>({ path: "/openapi.json", omitAuth: true }).then((r) => r.data);
    },
    metrics() {
      return send<string>({ path: "/metrics", root: true, omitAuth: true, accept: "text/plain" }).then((r) => r.data);
    },
  };

  const promptTemplates = {
    /** API-125：通用提示词模板（report/monthly|annual、persona/comment）；未编辑时 `is_default=true`。 */
    get(purpose: "report" | "persona", templateKey: "monthly" | "annual" | "comment") {
      return send<PromptTemplateOut>({
        path: `/prompt-templates/${purpose}/${templateKey}`,
      }).then((r) => r.data);
    },
    /** API-126：保存模板；`If-Match: <content_hash>` 乐观锁（冲突 412 PROMPT_TEMPLATE_CONFLICT）。 */
    put(
      purpose: "report" | "persona",
      templateKey: "monthly" | "annual" | "comment",
      body: PromptTemplatePutIn,
      ifMatch?: string,
    ) {
      return send<PromptTemplateOut>({
        path: `/prompt-templates/${purpose}/${templateKey}`,
        method: "PUT",
        body,
        ifMatch,
      }).then((r) => r.data);
    },
    /** API-127：恢复系统默认模板（幂等）。 */
    revert(purpose: "report" | "persona", templateKey: "monthly" | "annual" | "comment") {
      return send<PromptTemplateOut>({
        path: `/prompt-templates/${purpose}/${templateKey}/revert`,
        method: "POST",
      }).then((r) => r.data);
    },
  };

  const reports = {
    /** API-039：异步生成（必须带幂等键）；202 返回 report_id/job_id。 */
    create(body: ReportCreateIn, idempotencyKey: string) {
      return send<ReportAcceptedOut>({
        path: "/reports",
        method: "POST",
        body,
        idempotencyKey,
      }).then((r) => r.data);
    },
    /** API-040：报告列表（默认每 period 最新 2 份）。 */
    list(query: {
      type: "monthly" | "annual";
      period?: string;
      include_all?: boolean;
      limit?: number;
    }) {
      return send<ReportListOut>({
        path: "/reports",
        query: {
          type: query.type,
          period: query.period,
          include_all: query.include_all,
          limit: query.limit,
        },
      }).then((r) => r.data);
    },
    /** API-041：报告详情（Markdown 正文 + turn_id 供 trace）。 */
    get(reportId: string) {
      return send<ReportDetailOut>({
        path: `/reports/${encodeURIComponent(reportId)}`,
      }).then((r) => r.data);
    },
    /** API-128：自动报告状态（开关 / 下次触发 / 最近 missed）。 */
    autoStatus() {
      return send<ReportAutoStatusOut>({ path: "/reports/auto/status" }).then((r) => r.data);
    },
    /**
     * API-129：报告生成进度 SSE（`meta/step/progress/done/error`）。
     * 与 jobs SSE 同样是 `fetch` + `ReadableStream`（EventSource 无法携带 Bearer），
     * 支持 `Last-Event-ID` 断线续传；15s 心跳由后端 `:keep-alive` 提供。
     */
    async *events(
      reportId: string,
      streamOptions: { lastEventId?: string; signal?: AbortSignal } = {},
    ): AsyncGenerator<ReportEvent, void, void> {
      const headers = new Headers({ Accept: "text/event-stream" });
      const token = getToken();
      if (token.access) headers.set("Authorization", `Bearer ${token.access}`);
      if (streamOptions.lastEventId) headers.set("Last-Event-ID", streamOptions.lastEventId);

      let res: Response;
      try {
        res = await fetchImpl(
          buildUrl(baseUrl, `/reports/${encodeURIComponent(reportId)}/events`),
          { headers, signal: streamOptions.signal },
        );
      } catch (err) {
        throw new ApiProblemError(networkProblem(err instanceof Error ? err.message : String(err)));
      }
      if (res.status === 401) options.onUnauthorized?.();
      if (!res.ok) throw new ApiProblemError(await readProblem(res));

      for await (const frame of readSseFrames(res)) {
        yield { id: frame.id || undefined, event: frame.event as ReportEventName, data: frame.data };
      }
    },
  };

  /** API-043/044/045/130：报告分享（owner 管理 + 匿名只读）。 */
  const shares = {
    /** API-130：当前活跃分享链接（刷新回显；无活跃链接 `share=null`）。 */
    getForReport(reportId: string) {
      return send<ReportShareMetaOut>({
        path: `/reports/${encodeURIComponent(reportId)}/share`,
      }).then((r) => r.data);
    },
    /** API-043：创建分享链接；响应统一为 `{share}`，已有活跃链接时返回现有链接。 */
    create(reportId: string, idempotencyKey: string) {
      return send<ReportShareMetaOut>({
        path: `/reports/${encodeURIComponent(reportId)}/shares`,
        method: "POST",
        idempotencyKey,
      }).then((r) => r.data);
    },
    /** API-045：撤销分享（幂等 204，立即生效）。 */
    revoke(shareId: string) {
      return send<void>({
        path: `/shares/${encodeURIComponent(shareId)}`,
        method: "DELETE",
      }).then(() => undefined);
    },
    /** API-044：匿名只读分享快照（不带 Bearer；404 不存在 / 410 SHARE_EXPIRED）。 */
    getAnonymous(token: string) {
      return send<SharedReportOut>({
        path: `/shares/${encodeURIComponent(token)}`,
        omitAuth: true,
      }).then((r) => r.data);
    },
    /** API-172：登录用户将本站分享页截成 PNG（401 不全局登出，由分享页引导登录）。 */
    screenshot(body: ShareScreenshotIn) {
      return blob({
        path: "/shares/screenshot",
        method: "POST",
        body,
        accept: "image/png",
        skipUnauthorizedHandler: true,
      });
    },
  };

  /** API-065：本人审计事件（只读；`source`/`request_id`/`ip_hash` 可为 null）。 */
  const audit = {
    list(query: AuditLogQuery = {}) {
      return send<AuditLogPage>({
        path: "/audit-logs",
        query: {
          action: query.action,
          target_type: query.target_type,
          from: query.from,
          to: query.to,
          limit: query.limit,
          cursor: query.cursor,
        },
      }).then((r) => r.data);
    },
  };

  /** API-137：特征目录 + 12 类规则元数据（只读，无用户数据）。 */
  const features = {
    catalog(query: { scope?: string; source?: string; include_lookahead?: boolean } = {}) {
      return send<FeatureCatalog>({
        path: "/features",
        query: {
          scope: query.scope,
          source: query.source,
          include_lookahead: query.include_lookahead,
        },
      }).then((r) => r.data);
    },
  };

  /** API-138~145 / 146~150 / 162：认知策略文档、版本、抽取与规则。 */
  const strategies = {
    list(query: { status?: string; limit?: number; cursor?: string } = {}) {
      return send<StrategyPage>({
        path: "/strategies",
        query: { status: query.status, limit: query.limit, cursor: query.cursor },
      }).then((r) => r.data);
    },
    /** API-139：新建（可复制模板）；幂等键必填。 */
    create(body: StrategyCreateIn, idempotencyKey: string) {
      return send<StrategyDetail>({
        path: "/strategies",
        method: "POST",
        body,
        idempotencyKey,
      }).then((r) => r.data);
    },
    get(strategyId: string) {
      return send<StrategyDetail>({
        path: `/strategies/${encodeURIComponent(strategyId)}`,
      }).then((r) => r.data);
    },
    /** API-141：保存正文生成新版本；`ifMatch` = 文档 `version`。 */
    update(strategyId: string, body: StrategyUpdateIn, ifMatch: string) {
      return send<StrategyDetail>({
        path: `/strategies/${encodeURIComponent(strategyId)}`,
        method: "PUT",
        body,
        ifMatch,
      }).then((r) => r.data);
    },
    /** API-142：激活（需要 ≥1 confirmed）；`ifMatch` = 文档 `version`。 */
    activate(strategyId: string, ifMatch: string, idempotencyKey: string) {
      return send<StrategyDetail>({
        path: `/strategies/${encodeURIComponent(strategyId)}/activate`,
        method: "POST",
        ifMatch,
        idempotencyKey,
      }).then((r) => r.data);
    },
    /** API-143：归档（只读）；`ifMatch` = 文档 `version`。 */
    archive(strategyId: string, ifMatch: string, idempotencyKey: string) {
      return send<StrategyDetail>({
        path: `/strategies/${encodeURIComponent(strategyId)}/archive`,
        method: "POST",
        ifMatch,
        idempotencyKey,
      }).then((r) => r.data);
    },
    versions(strategyId: string, query: { limit?: number; cursor?: string } = {}) {
      return send<StrategyVersionPage>({
        path: `/strategies/${encodeURIComponent(strategyId)}/versions`,
        query: { limit: query.limit, cursor: query.cursor },
      }).then((r) => r.data);
    },
    version(strategyId: string, versionNo: number) {
      return send<StrategyVersionDetail>({
        path: `/strategies/${encodeURIComponent(strategyId)}/versions/${versionNo}`,
      }).then((r) => r.data);
    },
    /** API-146：入队抽取（202 + job_id）；归档/在途由后端 409。 */
    extract(strategyId: string, versionId: string, idempotencyKey: string) {
      return send<StrategyExtractAccepted>({
        path: `/strategies/${encodeURIComponent(strategyId)}/extract`,
        method: "POST",
        body: { version_id: versionId },
        idempotencyKey,
      }).then((r) => r.data);
    },
    rules(
      strategyId: string,
      query: { status?: string; version_id?: string; limit?: number; cursor?: string } = {},
    ) {
      return send<StrategyRulePage>({
        path: `/strategies/${encodeURIComponent(strategyId)}/rules`,
        query: {
          status: query.status,
          version_id: query.version_id,
          limit: query.limit,
          cursor: query.cursor,
        },
      }).then((r) => r.data);
    },
    /** API-148：编辑规则；`ifMatch` = 规则 `rule_version`。 */
    updateRule(strategyId: string, ruleId: string, body: StrategyRulePatchIn, ifMatch: string) {
      return send<StrategyRule>({
        path: `/strategies/${encodeURIComponent(strategyId)}/rules/${encodeURIComponent(ruleId)}`,
        method: "PATCH",
        body,
        ifMatch,
      }).then((r) => r.data);
    },
    /** API-149：确认规则；`ifMatch` = 规则 `rule_version`。 */
    confirmRule(strategyId: string, ruleId: string, ifMatch: string, idempotencyKey: string) {
      return send<StrategyRule>({
        path: `/strategies/${encodeURIComponent(strategyId)}/rules/${encodeURIComponent(ruleId)}/confirm`,
        method: "POST",
        ifMatch,
        idempotencyKey,
      }).then((r) => r.data);
    },
    /** API-150：拒绝规则（保留 span 审计）；`ifMatch` = 规则 `rule_version`。 */
    rejectRule(strategyId: string, ruleId: string, ifMatch: string, idempotencyKey: string) {
      return send<StrategyRule>({
        path: `/strategies/${encodeURIComponent(strategyId)}/rules/${encodeURIComponent(ruleId)}/reject`,
        method: "POST",
        ifMatch,
        idempotencyKey,
      }).then((r) => r.data);
    },
    /** API-162：手工创建规则（`rule_type` 决定 feature/operator/scope）。 */
    createRule(strategyId: string, body: StrategyRuleCreateIn, idempotencyKey: string) {
      return send<StrategyRule>({
        path: `/strategies/${encodeURIComponent(strategyId)}/rules`,
        method: "POST",
        body,
        idempotencyKey,
      }).then((r) => r.data);
    },
  };

  /** API-151：3 个内置模板（代码常量，只有元数据）。 */
  const strategyTemplates = {
    list() {
      return send<StrategyTemplatePage>({ path: "/strategy-templates" }).then((r) => r.data);
    },
  };

  /** API-152~157：策略评估运行、结果与证据。 */
  const strategyEvaluations = {
    /** API-152：202 新 run / 200 复用（`reused=true`）；幂等键必填。 */
    create(body: StrategyEvalCreateIn, idempotencyKey: string) {
      return send<StrategyEvalAccepted>({
        path: "/strategy-evaluations",
        method: "POST",
        body,
        idempotencyKey,
      }).then((r) => r.data);
    },
    list(
      query: { strategy_id?: string; status?: string; limit?: number; cursor?: string } = {},
    ) {
      return send<StrategyEvalPage>({
        path: "/strategy-evaluations",
        query: {
          strategy_id: query.strategy_id,
          status: query.status,
          limit: query.limit,
          cursor: query.cursor,
        },
      }).then((r) => r.data);
    },
    get(runId: string) {
      return send<StrategyEvalRun>({
        path: `/strategy-evaluations/${encodeURIComponent(runId)}`,
      }).then((r) => r.data);
    },
    /** API-155：取消（202 已取消 / 200 已终态，幂等）。 */
    cancel(runId: string, idempotencyKey: string) {
      return send<StrategyEvalRun>({
        path: `/strategy-evaluations/${encodeURIComponent(runId)}/cancel`,
        method: "POST",
        idempotencyKey,
      }).then((r) => r.data);
    },
    results(runId: string, query: { verdict?: string; limit?: number; cursor?: string } = {}) {
      return send<StrategyEvalResultPage>({
        path: `/strategy-evaluations/${encodeURIComponent(runId)}/results`,
        query: { verdict: query.verdict, limit: query.limit, cursor: query.cursor },
      }).then((r) => r.data);
    },
    evidence(runId: string, query: { result_id?: string; limit?: number; cursor?: string } = {}) {
      return send<StrategyEvalEvidencePage>({
        path: `/strategy-evaluations/${encodeURIComponent(runId)}/evidence`,
        query: { result_id: query.result_id, limit: query.limit, cursor: query.cursor },
      }).then((r) => r.data);
    },
  };

  /** API-158~160：人物画像（P1 不输出百分位/排名）。 */
  const persona = {
    get(query: { period_start?: string; period_end?: string } = {}) {
      return send<PersonaOut>({
        path: "/persona",
        query: { period_start: query.period_start, period_end: query.period_end },
      }).then((r) => r.data);
    },
    history(query: { limit?: number; cursor?: string; year?: number; dedupe?: boolean } = {}) {
      return send<PersonaPage>({
        path: "/persona/history",
        query: {
          limit: query.limit,
          cursor: query.cursor,
          year: query.year,
          dedupe: query.dedupe,
        },
      }).then((r) => r.data);
    },
    /** API-160：重建画像（202 + job_id）；同期间同输入幂等。 */
    rebuild(body: PersonaRebuildIn, idempotencyKey: string) {
      return send<PersonaRebuildAccepted>({
        path: "/persona/rebuild",
        method: "POST",
        body,
        idempotencyKey,
      }).then((r) => r.data);
    },
  };

  /** API-168~171：人物画像按区间分享（owner 管理 + 匿名只读）。 */
  const personaShares = {
    /** API-168：按区间开启分享（首次 201，已有活跃链接返回原链接 200）。 */
    create(body: PersonaShareCreateIn) {
      return send<PersonaShareCreatedOut>({
        path: "/persona/shares",
        method: "POST",
        body,
      }).then((r) => r.data);
    },
    /** API-169：回显区间当前活跃链接；未开启/已撤销时 `share=null`。 */
    getForPeriod(periodStart: string, periodEnd: string) {
      return send<PersonaShareMetaOut>({
        path: "/persona/share",
        query: { period_start: periodStart, period_end: periodEnd },
      }).then((r) => r.data);
    },
    /** API-170：撤销分享（幂等 204，立即生效）。 */
    revoke(shareId: string) {
      return send<void>({
        path: `/persona/shares/${encodeURIComponent(shareId)}`,
        method: "DELETE",
      }).then(() => undefined);
    },
    /** API-171：匿名读取指定区间最新画像（404 不存在 / 410 SHARE_EXPIRED）。 */
    getAnonymous(token: string) {
      return send<SharedPersonaOut>({
        path: `/persona-shares/${encodeURIComponent(token)}`,
        omitAuth: true,
      }).then((r) => r.data);
    },
  };

  /** API-161：声明 vs 实际 / 期间 A/B / 版本 A/B。 */
  const strategyComparisons = {
    get(query: {
      strategy_id: string;
      mode: "declared" | "period" | "version";
      run_id?: string;
      period_a_start?: string;
      period_a_end?: string;
      period_b_start?: string;
      period_b_end?: string;
      period_start?: string;
      period_end?: string;
      version_a?: number;
      version_b?: number;
    }) {
      return send<StrategyComparison>({ path: "/strategy-comparisons", query }).then((r) => r.data);
    },
  };

  /** API-164：重建逐笔上下文（202 + job_id）；无流水 422，同参单飞复用。 */
  const tradeContexts = {
    rebuild(idempotencyKey: string) {
      return send<TradeContextBuildAccepted>({
        path: "/trade-contexts/rebuild",
        method: "POST",
        idempotencyKey,
      }).then((r) => r.data);
    },
  };

  return {
    auth,
    session,
    tokens,
    settings,
    benchmarks,
    imports,
    jobs,
    trades,
    rounds,
    nav,
    assets,
    dashboard,
    sectors,
    audit,
    attribution,
    chat,
    reports,
    promptTemplates,
    shares,
    features,
    strategies,
    strategyTemplates,
    strategyEvaluations,
    persona,
    personaShares,
    tradeContexts,
    strategyComparisons,
    metrics: metricsApi,
    ops,
    request: send,
  };
}

export type ApiClient = ReturnType<typeof createClient>;

interface SseFrame {
  event: string;
  data: unknown;
  id: string;
}

/**
 * 通用 SSE 帧解析（jobs / reports 两条流共用）：
 * `event`/`data`/`id` 字段、`:` 开头的注释（含 15s 心跳）直接跳过。
 */
async function* readSseFrames(res: Response): AsyncGenerator<SseFrame, void, void> {
  if (!res.body) return;
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let current = { event: "", data: "", id: "" };

  try {
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      let nl = buffer.indexOf("\n");
      while (nl >= 0) {
        let line = buffer.slice(0, nl);
        buffer = buffer.slice(nl + 1);
        if (line.endsWith("\r")) line = line.slice(0, -1);
        if (line === "") {
          if (current.data) {
            try {
              yield {
                event: current.event || "progress",
                data: JSON.parse(current.data) as unknown,
                id: current.id,
              };
            } catch {
              // 单帧 JSON 损坏不终止整条流：跳过该帧，继续读后续事件。
            }
          }
          current = { event: "", data: "", id: "" };
        } else if (!line.startsWith(":")) {
          const colon = line.indexOf(":");
          const field = colon === -1 ? line : line.slice(0, colon);
          let v = colon === -1 ? "" : line.slice(colon + 1);
          if (v.startsWith(" ")) v = v.slice(1);
          if (field === "event") current.event = v;
          else if (field === "data") current.data = current.data ? `${current.data}\n${v}` : v;
          else if (field === "id") current.id = v;
        }
        nl = buffer.indexOf("\n");
      }
    }
  } finally {
    reader.releaseLock();
  }
}
