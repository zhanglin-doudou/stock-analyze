/**
 * 生成式 SDK 类型接入层（contract = 契约单源）。
 *
 * 背景：`api/generated/schema.d.ts` 由 `make sdk`（openapi-typescript）从
 * `contracts/openapi.json` 生成，**禁止手改**。本文件是前端唯一允许引用 generated
 * 类型的地方：
 *   1) 集中 re-export `components` / `paths` / `operations`；
 *   2) 把 generated schema 名收敛成前端可读的 DTO 别名；
 *   3) 用 conditional type 做**编译期契约断言**：后端字段一旦被删/改名，
 *      `pnpm -r typecheck` 立即失败，而不是等到运行时才炸。
 *
 * 约定：
 * - 生成类型是唯一事实来源；客户端只允许「别名」或「基于生成的收窄/增强」。
 * - 客户端需要额外字段（如 TradePage 的 meta/etag）时，用 `extends` 叠加，
 *   并保留下面 `Assert*` 断言把叠加层的契约部分钉死。
 * - `http.ts` 只从这里取 DTO，不再维护第二份独立 DTO 定义。
 */
import type { components, operations, paths } from "./api/generated/schema";

export type { components, operations, paths };

/** 契约 schema 全集：`ApiSchemas["TradeOut"]` 等。 */
export type ApiSchemas = components["schemas"];
/** 契约路径表：`/api/v1/trades` 等。 */
export type ApiPaths = paths;
/** 契约 operationId 表：`listTrades` 等。 */
export type ApiOperations = operations;
/** 按 operationId 取单个操作类型。 */
export type ApiOperation<Id extends keyof operations> = operations[Id];

// ── 编译期断言工具（只存在于类型空间，运行时零开销） ─────────────────────

/** 断言：T 必须为 true 字面量；条件不成立即 tsc 报错。 */
type Assert<T extends true> = T;
/** 断言：A 是 B 的子集（用于客户端收窄联合类型不越出契约）。 */
type IsSubset<A, B> = [A] extends [B] ? true : false;
/** 断言：T 拥有 K 中列出的全部字段（用于「http.ts 读取的字段」防漂移）。 */
type FieldsPresent<T, K extends PropertyKey> = Exclude<K, keyof T> extends never ? true : false;

// ── generated 原始别名（名字 = OpenAPI schema 名，便于对照契约） ──────────

/** RFC 7807 错误体（OpenAPI schema 名 `Error`）。 */
export type ChatSessionOut = ApiSchemas["ChatSessionOut"];
export type ChatMessageIn = ApiSchemas["ChatMessageIn"];export type ChatMessageOut = ApiSchemas["ChatMessageOut"];
export type ChatConversationOut = ApiSchemas["ChatConversationOut"];
/** 待处理轮次（paused 可继续 / awaiting_input 待澄清）。 */
export type ChatPendingTurnOut = ApiSchemas["ChatPendingTurnOut"];
export type ChatHistoryMessageOut = ApiSchemas["ChatHistoryMessageOut"];

/**
 * Trace 工具调用明细（API-113）。
 *
 * `contracts/openapi.json` 已补全 `tool_calls[]` schema（含 `call_id`/`event_seq`/
 * `event_kind` 关联字段），SDK 重新生成后直接取生成类型，不再维护第二份契约。
 */
export type ChatToolCallTraceOut = NonNullable<ApiSchemas["ChatTraceOut"]["tool_calls"]>[number];

/** Trace LLM 调用明细（API-113，含 `event_seq`/`event_kind` 关联字段）。 */
export type ChatLlmCallTraceOut = NonNullable<ApiSchemas["ChatTraceOut"]["llm_calls"]>[number];

/** Trace 响应（API-113）；调用与事件的关联字段全部来自生成类型。 */
export type ChatTraceOut = ApiSchemas["ChatTraceOut"];
export type ChatEventsOut = ApiSchemas["ChatEventsOut"];
export type ChatTimelineEventOut = ApiSchemas["ChatTimelineEventOut"];
export type ChatReplayOut = ApiSchemas["ChatReplayOut"];
/** 能力发现目录（API-120）：domains/intents/tools/limits/suggestions。 */
export type ChatCapabilitiesOut = ApiSchemas["ChatCapabilitiesOut"];
export type ChatCapabilityToolOut = ApiSchemas["ChatCapabilityToolOut"];
/** API-122 停止在途对话响应。 */
export type ChatStopOut = ApiSchemas["ChatStopOut"];

// ── 报告（2026-12-13 报告设计，API-039~041 / 125~128）──────────
export type ReportCreateIn = ApiSchemas["ReportCreateIn"];
export type ReportAcceptedOut = ApiSchemas["ReportAcceptedOut"];
export type ReportListItemOut = ApiSchemas["ReportListItemOut"];
export type ReportListOut = ApiSchemas["ReportListOut"];
export type ReportDetailOut = ApiSchemas["ReportDetailOut"];
export type PromptTemplateOut = ApiSchemas["PromptTemplateOut"];
export type PromptTemplatePutIn = ApiSchemas["PromptTemplatePutIn"];
export type PersonaCommentOut = ApiSchemas["PersonaCommentOut"];
export type ReportAutoStatusOut = ApiSchemas["ReportAutoStatusOut"];
export type ReportAutoPrefsOut = ApiSchemas["ReportAutoPrefsOut"];
// 2026-12-18：报告分享（API-043/044/045/130）
export type ReportShareOut = ApiSchemas["ReportShareOut"];
export type ReportShareMetaOut = ApiSchemas["ReportShareMetaOut"];
export type SharedReportOut = ApiSchemas["SharedReportOut"];
export type SharedReportMetaOut = ApiSchemas["SharedReportMetaOut"];

/** API-129 报告生成进度 SSE：端点/操作必须仍存在于契约（后端移除 → tsc 失败）。
 * SSE 帧体是 `text/event-stream`，payload 形状由 http.ts 的事件类型手工维护。
 */
export type AssertReportEventsOperation = Assert<
  "streamReportEvents" extends keyof ApiOperations ? true : false
>;
export type AssertReportEventsPath = Assert<
  "/api/v1/reports/{report_id}/events" extends keyof ApiPaths ? true : false
>;

/** API-043/130/044：分享卡与公开页读取的字段必须仍存在于契约。 */
export type AssertReportShareFields = Assert<
  FieldsPresent<ReportShareOut, "share_id" | "url" | "token_prefix" | "created_at" | "expires_at">
>;
/** API-043/130：创建与查询统一返回 `{share}` 包装（`null` 表示无活跃链接）。 */
export type AssertReportShareMetaFields = Assert<FieldsPresent<ReportShareMetaOut, "share">>;
export type AssertSharedReportFields = Assert<
  FieldsPresent<SharedReportOut, "report" | "content" | "expires_at">
>;
export type AssertShareOperations = Assert<
  "getReportShare" extends keyof ApiOperations
    ? "createReportShare" extends keyof ApiOperations
      ? "revokeReportShare" extends keyof ApiOperations
        ? "getSharedReport" extends keyof ApiOperations
          ? true
          : false
        : false
      : false
    : false
>;

export type ErrorDocument = ApiSchemas["Error"];
export type ProblemFieldError = NonNullable<ErrorDocument["errors"]>[number];
export type ErrorCatalogOut = ApiSchemas["ErrorCatalogOut"];

export type UserBrief = ApiSchemas["UserBrief"];
export type AuthOut = ApiSchemas["AuthOut"];
export type MeOut = ApiSchemas["MeOut"];
/** 个人信息局部更新（API-121 PATCH /auth/me）。 */
export type ProfilePatchIn = ApiSchemas["ProfilePatchIn"];
/** 用户偏好（API-055 GET / API-096 PATCH，2026-11-13）：四组生效值 + 版本。 */
export type SettingsOut = ApiSchemas["SettingsOut"];
export type SettingsPatchIn = ApiSchemas["SettingsPatchIn"];
/** 助手模型偏好与目录（2026-11-22 供应商/模型动态切换）。 */
export type LlmPrefs = ApiSchemas["LlmPrefsOut"];
export type LlmProviderCatalog = ApiSchemas["LlmProviderCatalogOut"];
export type LoginIn = ApiSchemas["LoginIn"];
export type RegisterIn = ApiSchemas["RegisterIn"];
export type SendEmailCodeIn = ApiSchemas["SendEmailCodeIn"];
export type SendEmailCodeOut = ApiSchemas["SendEmailCodeOut"];
export type VerificationPolicy = ApiSchemas["VerificationPolicyOut"];
export type PasswordResetIn = ApiSchemas["PasswordResetIn"];
/** API-003 无请求体（refresh 走 HttpOnly cookie），故不再有 RefreshIn/LogoutIn。 */
export type RefreshOut = ApiSchemas["RefreshOut"];

export type PatIn = ApiSchemas["PatIn"];
export type PatMeta = ApiSchemas["PatMeta"];
export type PatMetaWithSecret = ApiSchemas["PatMetaWithSecret"];
export type PatCreateResponse = ApiSchemas["PatCreateResponse"];
export type PatListOut = ApiSchemas["PatListOut"];

export type TradeOut = ApiSchemas["TradeOut"];
export type TradePageDocument = ApiSchemas["TradePage"];
export type TradeMutationOut = ApiSchemas["TradeMutationOut"];
export type TradeRestoreOut = ApiSchemas["TradeRestoreOut"];
export type TradeHistoryItem = ApiSchemas["TradeHistoryItem"];
export type TradeHistoryOut = ApiSchemas["TradeHistoryOut"];
export type TradePatchIn = ApiSchemas["TradePatchIn"];
export type AffectedMetric = ApiSchemas["AffectedMetric"];
// 2026-11-15：超卖卖出人工修订（API-107~109）
export type OversellRevisionOut = ApiSchemas["OversellRevisionOut"];
export type OversellRevisionIn = ApiSchemas["OversellRevisionIn"];
export type OversellRevisionMutationOut = ApiSchemas["OversellRevisionMutationOut"];
export type OversellRevisionSellOut = ApiSchemas["OversellRevisionSellOut"];

export type PreviewOut = ApiSchemas["PreviewOut"];
export type PreviewColumnOut = ApiSchemas["PreviewColumn"];
export type PreviewWarningOut = ApiSchemas["PreviewWarning"];
export type PreviewEstimatedOut = ApiSchemas["PreviewEstimated"];
export type PreviewFileOut = ApiSchemas["PreviewFile"];

export type ImportCommitIn = ApiSchemas["ImportCommitIn"];
export type ImportRange = ApiSchemas["ImportRange"];
// 2026-11-13：导入映射重构 v2（API-098~101/106）
export type ImportMappingIn = ApiSchemas["ImportMappingIn"];
export type ImportMappingItemIn = ApiSchemas["ImportMappingItemIn"];
export type ImportTypesIn = ApiSchemas["ImportTypesIn"];
export type ImportTypeResolutionIn = ApiSchemas["ImportTypeResolutionIn"];
export type ImportTemplateOut = ApiSchemas["PreviewTemplateOut"];
export type ImportTemplatePage = ApiSchemas["ImportTemplatePage"];
export type BatchOut = ApiSchemas["BatchOut"];
export type BatchDetailOut = ApiSchemas["BatchDetailOut"];
export type BatchFillOut = ApiSchemas["BatchFill"];
export type BatchPageOut = ApiSchemas["BatchPage"];
export type BatchCountsOut = ApiSchemas["BatchCounts"];
export type RevokeOut = ApiSchemas["RevokeOut"];
export type QuarantineRawOut = ApiSchemas["QuarantineRaw"];
export type QuarantineItemOut = ApiSchemas["QuarantineItem"];
export type QuarantinePageOut = ApiSchemas["QuarantinePage"];

export type JobOut = ApiSchemas["JobOut"];
export type JobAcceptedOut = ApiSchemas["JobAcceptedOut"];
export type JobLinks = ApiSchemas["JobLinks"];
export type JobPage = ApiSchemas["JobPage"];

// Period2-02：FIFO 回合（API-028~031）
export type RoundOut = ApiSchemas["RoundOut"];
export type RoundPageDocument = ApiSchemas["RoundPage"];
export type RoundFillOut = ApiSchemas["RoundFillOut"];
export type RoundFillPageDocument = ApiSchemas["RoundFillPage"];
export type RebuildRoundsIn = ApiSchemas["RebuildRoundsIn"];
export type RebuildRoundsBody = RebuildRoundsIn;

// 2026-11-05：FIFO 回合分析增强（API-090~094，设计 2026-11-04-fifo-round-insights.md）
export type TradeReasonOut = ApiSchemas["TradeReasonOut"];
export type TradeReasonIn = ApiSchemas["TradeReasonIn"];
export type ForwardReturnOut = ApiSchemas["ForwardReturnOut"];
export type TradeSideInsightOut = ApiSchemas["TradeSideInsightOut"];
export type RoundInsightItemOut = ApiSchemas["RoundInsightItemOut"];
export type RoundInsightsPageOut = ApiSchemas["RoundInsightsPageOut"];
export type RoundInsightDetailOut = ApiSchemas["RoundInsightDetailOut"];
export type RoundInsightsRefreshIn = ApiSchemas["RoundInsightsRefreshIn"];
export type RoundInsightsRefreshOut = ApiSchemas["RoundInsightsRefreshOut"];
export type FlagGlossaryOut = ApiSchemas["FlagGlossaryOut"];

// 2026-11-09：账单级独立旗标（与回合旗标隔离）
export type TradeFlagOut = ApiSchemas["TradeFlagOut"];
export type TradeFlagGlossaryOut = ApiSchemas["TradeFlagGlossaryOut"];
// 2026-11-13：按生效阈值重建账单旗标（API-097）
export type TradeFlagRebuildIn = ApiSchemas["TradeFlagRebuildIn"];
export type TradeFlagRebuildAccepted = ApiSchemas["TradeFlagRebuildAccepted"];
// 2026-11-19：重置本人账单数据（API-110）
export type BillDataResetOut = ApiSchemas["BillDataResetOut"];
// 2026-11-19：账单旗标重建状态（API-111）
export type TradeFlagRebuildStatusOut = ApiSchemas["TradeFlagRebuildStatusOut"];
export type TradeFlagRebuildReasonOut = ApiSchemas["TradeFlagRebuildReasonOut"];
export type TradeFlagCountOut = ApiSchemas["TradeFlagCountOut"];

// Period2-03：净值与收益（API-032）
export type NavOut = ApiSchemas["NavOut"];
export type NavPointOut = ApiSchemas["NavPointOut"];
export type NavSummaryOut = ApiSchemas["NavSummaryOut"];

// Period2-16：每日资产表（API-081/082）
export type AssetPointOut = ApiSchemas["AssetPointOut"];
export type AssetPageOut = ApiSchemas["AssetPageOut"];
export type AssetBuildStateOut = ApiSchemas["AssetBuildStateOut"];
export type AssetBuildIn = ApiSchemas["AssetBuildIn"];
export type AssetBuildAccepted = ApiSchemas["AssetBuildAccepted"];
// 200-失败（缺行情，未入队）：沿用 job 失败状态 + missing[] 提示
export type AssetBuildMissingOut = ApiSchemas["AssetBuildMissingOut"];
export type AssetBuildFailed = ApiSchemas["AssetBuildFailed"];
// 2026-10-28：资产日线 chart-ready 视图（API-085）；2026-12-20 三线扩展
export type AssetChartPointOut = ApiSchemas["AssetChartPointOut"];
export type AssetChartOut = ApiSchemas["AssetChartOut"];
export type AssetChartBenchmarkOut = ApiSchemas["ChartBenchmarkOut"];
export type AssetChartDegradedReasonOut = ApiSchemas["ChartDegradedReasonOut"];
export type AssetChartBlockedRowOut = ApiSchemas["ChartBlockedRowOut"];
export type AssetChartMissingOut = ApiSchemas["ChartMissingOut"];
export type AssetChartWarningOut = ApiSchemas["ChartWarningOut"];
export type AssetChartPointMissingOut = ApiSchemas["ChartPointMissingOut"];

// 2026-12-20：用户收益基准（API-055 扩展 / API-056 / API-163）
export type BenchmarkOut = ApiSchemas["BenchmarkOut"];
export type BenchmarkSettingsIn = ApiSchemas["BenchmarkSettingsIn"];
export type BenchmarkOptionOut = ApiSchemas["BenchmarkOptionOut"];
export type BenchmarkSearchOut = ApiSchemas["BenchmarkSearchOut"];

// Period2-12：Dashboard 两板块聚合（API-084）
export type DashboardOut = ApiSchemas["DashboardOut"];
export type DashboardAssetOverviewOut = ApiSchemas["DashboardAssetOverviewOut"];
export type DashboardHistoryOverviewOut = ApiSchemas["DashboardHistoryOverviewOut"];
export type DashboardHoldingOut = ApiSchemas["DashboardHoldingOut"];
export type DashboardRoundOut = ApiSchemas["DashboardRoundOut"];
export type DashboardTradeCountOut = ApiSchemas["DashboardTradeCountOut"];
export type DashboardMaxDrawdownOut = ApiSchemas["DashboardMaxDrawdownOut"];
export type DashboardMissingOut = ApiSchemas["DashboardMissingOut"];

// Period2-12：账单旗标月度聚合（API-095）
export type DashboardTradeFlagsOut = ApiSchemas["DashboardTradeFlagsOut"];
export type DashboardTradeFlagSeriesOut = ApiSchemas["DashboardTradeFlagSeriesOut"];
export type DashboardTradeFlagMonthOut = ApiSchemas["DashboardTradeFlagMonthOut"];
export type DashboardTradeFlagCountOut = ApiSchemas["DashboardTradeFlagCountOut"];

// Period2-05/07：三域指标（API-033/079）+ 按月一键编排（API-083）
export type MetricItemOut = ApiSchemas["MetricItemOut"];
export type MetricBatchOut = ApiSchemas["MetricBatchOut"];
export type MetricScopeOut = ApiSchemas["MetricScopeOut"];
export type RebuildPeriodIn = ApiSchemas["RebuildPeriodIn"];
export type MetricExplainOut = ApiSchemas["MetricExplainOut"];
export type MetricDrilldownOut = ApiSchemas["MetricDrilldownOut"];

export type HealthOut = ApiSchemas["HealthOut"];
export type ReadyOut = ApiSchemas["ReadyOut"];
export type VersionOut = ApiSchemas["VersionOut"];

// ── 前端对外 DTO（全部建立在 generated 之上；能别名就别名） ────────────────

/** RFC 7807 错误体（UI/ApiProblemError 的公开类型；字段来自契约 `Error`）。 */
export type Problem = ErrorDocument;

/** 当前用户（API-005 的 `MeOut.user`）。 */
export type User = UserBrief;
export type UserRole = User["role"];

export type AuthTokens = RefreshOut;
export type LoginResponse = AuthOut;
export type RegisterResponse = AuthOut;

export type PatToken = PatMeta;
export type CreatedPatToken = PatMetaWithSecret;
export type TokenList = PatListOut;

export type Trade = TradeOut;
export type TradeSide = Trade["side"];

/** API-011 提交导入请求体（`ImportCommitIn`）。 */
export type CommitImportBody = ImportCommitIn;
/** API-007 创建 PAT 请求体（`PatIn`）。 */
export type CreateTokenBody = PatIn;
/** API-010 预览时除文件外的 multipart 字段（`Body_previewImport` 去掉 `file`）。
 * 契约里 `broker` 带默认值但被生成器标为必填，客户端按"可选"使用。
 */
export type PreviewOptions = Partial<Omit<ApiSchemas["Body_previewImport"], "file">>;

/** 流水列表（客户端增强）：契约 `TradePage` + HTTP 头里的 ETag + 响应 meta。
 * 契约部分由 `AssertTradePageBase` 钉死，附加字段只在客户端使用。
 */
export interface TradePage extends TradePageDocument {
  meta: { data_as_of: string };
  etag: string | null;
}

/** PATCH 流水的客户端结果：契约 `TradeMutationOut` + ETag 头。 */
export interface TradeMutationResult {
  trade: TradeMutationOut["trade"];
  affected_metrics: NonNullable<TradeMutationOut["affected_metrics"]>;
  etag: string | null;
}
/** 兼容旧名（http.ts 内部使用）。 */
export type TradeResult = TradeMutationResult;
export type RestoreResult = TradeRestoreOut;
export type TradeHistoryRecord = TradeHistoryItem;
export type TradeHistoryPage = TradeHistoryOut;

export type Preview = PreviewOut;
export type PreviewColumn = PreviewColumnOut;
export type PreviewWarning = PreviewWarningOut;
export type PreviewEstimate = PreviewEstimatedOut;

export type ImportBatch = BatchDetailOut;
/** 批次列表项（API-012 只返回 BatchOut，不含 fills[]）。 */
export type ImportBatchListItem = BatchOut;
export type ImportBatchFill = BatchFillOut;
export type ImportBatchStatus = ImportBatch["status"];
export type BatchList = BatchPageOut;
export type BatchCounts = BatchCountsOut;
export type RevokeResult = RevokeOut;
export type QuarantineRaw = QuarantineRawOut;
export type QuarantineItem = QuarantineItemOut;
export type QuarantinePage = QuarantinePageOut;

/** API-062/064 返回的任务详情（`JobOut`）。 */
export type Job = JobOut;
/** API-011 提交导入返回的 202 体（`JobAcceptedOut`，不是 JobOut）。 */
export type JobAccepted = JobAcceptedOut;
export type JobStatus = Job["status"];
export type JobType = Job["type"];
/** API-061 任务列表（`JobPage`）。 */
export type JobList = JobPage;

/** Period2-02：回合（一次卖出 + 其消耗的买入 lot 配对）与 FIFO 明细。 */
export type Round = RoundOut;
export type RoundStatus = Round["status"];
export type RoundPage = RoundPageDocument;
export type RoundFill = RoundFillOut;
export type RoundFillPage = RoundFillPageDocument;
export type RoundInsightsPage = RoundInsightsPageOut;
export type RoundInsightItem = RoundInsightItemOut;
export type RoundInsightDetail = RoundInsightDetailOut;
export type TradeReason = TradeReasonOut;

/** Period2-03：净值与收益（份额法 TWR + XIRR/MWR）。 */
export type Nav = NavOut;
export type NavStatus = Nav["status"];
export type NavPoint = NavPointOut;
export type NavSummary = NavSummaryOut;

/** Period2-16：每日资产表（现金 + 持仓市值快照；API-081/082）。
 * 金额/比率均为后端定点字符串，前端只展示、排序与着色，不做任何数值计算（零口径）。
 */
export type AssetPoint = AssetPointOut;
/** 行级状态：`ok | blocked | degraded`。 */
export type AssetRowStatus = AssetPoint["status"];
/** 资产表分页响应（`items` + `build` 构建摘要）。 */
export type AssetPage = AssetPageOut;
/** API-085 图表点：`v` 为后端归一化 [0,1] 定点串，前端只做几何投影。 */
export type AssetChartPoint = AssetChartPointOut;
/** API-085 资产日线 chart-ready 视图。 */
export type AssetChart = AssetChartOut;
/** 构建摘要块（`build`）：无 state 时 `last_*`/`assumption` 等全部为 null。 */
export type AssetBuildState = AssetBuildStateOut;
/** 构建状态机：`missing | current | stale | blocked`。 */
export type AssetBuildStateName = AssetBuildState["state"];
/** 最近一次构建模式：`full | incremental | noop`（未构建为 null）。 */
export type AssetBuildMode = NonNullable<AssetBuildState["last_mode"]>;
/** 最近一次构建结果：`ok | degraded | blocked`（未构建为 null）。 */
export type AssetBuildLastStatus = NonNullable<AssetBuildState["last_status"]>;
/** API-082 请求体：`{"mode": "auto" | "full"}`，默认 auto。 */
export type AssetBuildBody = AssetBuildIn;

/** 指标呈现层（P0-3，additive；后端已渲染，前端只展示）。 */
export type MetricPresentation = ApiSchemas["MetricPresentationOut"];
export type MetricConfidence = MetricPresentation["confidence"];
export type MetricProgress = NonNullable<MetricPresentation["progress"]>;
export type MetricVerdict = MetricPresentation["verdict"];
export type MetricInterpretation = MetricPresentation["interpretation"];

/** Period2-05/07：指标批量查询响应（API-033）与单个指标结果。
 * `value`/`ci_*` 为后端定点字符串，前端只展示不计算。
 *
 * 注意（C-31 的代价）：后端 `MetricItemOut` 用 wrap 序列化器在**运行时**按状态省略
 * `value` 键（ok 且非 pending_window 才有 value），pydantic 因此把该模型的序列化
 * schema 退化成 generic object——generated 里的 `MetricItemOut` 是
 * `{ [key: string]: unknown }`，不能直接用。下面的 `MetricItem` 是按 API-Catalog §2
 * API-033 字段表手工收窄的接口（后端 test_metrics.py + 契约 kit 钉住了这份形状）。
 */
export interface MetricItem {
  metric_id: string;
  definition_version: string;
  domain: string;
  period: string;
  status: "ok" | "blocked" | "stale" | "unreliable";
  sample_status: "ok" | "insufficient" | "pending_window" | "blocked";
  reason?: string | null;
  /** 非 ok / pending_window 时整键省略（C-31）。 */
  value?: string | null;
  unit: "CNY" | "ratio" | "days" | "count" | "z";
  precision: number;
  n: number;
  n_pending: number;
  ci_low?: string | null;
  ci_high?: string | null;
  data_as_of: string;
  /** P0-3 呈现层；旧后端可为 null。 */
  presentation?: MetricPresentation | null;
}

/** `MetricBatchOut.items` 的元素类型同上（generated 的 items 随 MetricItemOut 一起退化）。 */
export interface MetricBatch extends Omit<MetricBatchOut, "items"> {
  items: MetricItem[];
}

export type MetricStatus = MetricItem["status"];
/** API-083 请求体：`{"period": "YYYY-MM", "include_exploratory"?: boolean}`。 */
export type RebuildPeriodBody = RebuildPeriodIn;

/** Period2-07：指标详情页（API-034 解释 + API-035 样本明细）。
 * 两个模型都没有 wrap 序列化器，generated 的类型可直接使用。
 */
export type MetricExplain = MetricExplainOut;
export type MetricExplainSampleInfo = MetricExplainOut["sample"];
export type MetricDrilldown = MetricDrilldownOut;
export type MetricDrilldownItem = NonNullable<MetricDrilldownOut["items"]>[number];
/** API-086：18 个指标口径说明书。 */
export type MetricCatalog = ApiSchemas["MetricCatalogOut"];
export type MetricCatalogItem = NonNullable<MetricCatalog["items"]>[number];

// 2026-10-31：板块数据接入（API-087/088）
/** API-087：当前快照的板块配置/偏好/集中度（只读；金额/比率后端格式化）。 */
export type SectorsOverview = ApiSchemas["SectorOverviewOut"];
/** 板块行：industry 用 weight/active_weight；concept 用 exposure（其余为 null）。 */
export type SectorRow = ApiSchemas["SectorRowOut"];
/** API-088：板块目录树（公共数据；未同步 → items=[] + missing）。 */
export type SectorCatalogPage = ApiSchemas["SectorCatalogOut"];
export type SectorCatalogItem = ApiSchemas["SectorCatalogItemOut"];
export type SectorConcentration = ApiSchemas["SectorConcentrationOut"];
export type SectorPreference = ApiSchemas["SectorPreferenceOut"];
export type SectorPreferenceItem = ApiSchemas["SectorPreferenceItemOut"];
export type SectorConceptBlock = ApiSchemas["SectorConceptBlockOut"];
/** 概念过滤披露（仅 mode != off 输出；`resolved=false` 为悬空 code）。 */
export type SectorConceptFilters = NonNullable<SectorConceptBlock["filters"]>;
export type SectorConceptTop = ApiSchemas["SectorConceptTopOut"];
export type SectorMissing = ApiSchemas["SectorMissingOut"];
export type SectorOthers = ApiSchemas["SectorOthersOut"];
export type SectorUnclassified = ApiSchemas["SectorUnclassifiedOut"];
export type SectorPortfolio = ApiSchemas["SectorPortfolioOut"];
export type SectorOverviewLinks = ApiSchemas["SectorOverviewLinksOut"];
/** 板块分类轴：行业（互斥）/ 概念（多归属）。 */
export type SectorTaxonomy = SectorsOverview["taxonomy"];
/** 板块统计轴状态：ok | degraded | stale | insufficient | missing | blocked。 */
export type SectorStatus = SectorsOverview["status"];

// 2026-11-02：五因子归因（API-036；设计 §6.2/§8.1）
/** API-036 响应：金额/比率/百分比全部为后端定点字符串（前端只渲染）。 */
export type Attribution = ApiSchemas["AttributionOut"];
export type AttributionStatus = Attribution["status"];
export type AttributionFactor = NonNullable<Attribution["factors"]>[number];
/** 呈现三元组：`bar_pct` 直接作 CSS 宽度，`tone` 只决定颜色语义。 */
export type AttributionPresentation = AttributionFactor["presentation"];
export type AttributionSample = Attribution["sample"];
export type AttributionCoverage = NonNullable<Attribution["coverage"]>;
export type AttributionMissing = NonNullable<Attribution["missing"]>[number];
export type AttributionUnattributed = NonNullable<NonNullable<AttributionCoverage["unattributed"]>[number]>;
export type AttributionLinks = Attribution["links"];

// 2026-12-17：本人审计（API-065；UTC 时间、`source` 可为 null）
/** 单条审计事件：`target` 与 `source`/`request_id`/`ip_hash` 均可能为 null。 */
export type AuditEvent = ApiSchemas["AuditEventOut"];
export type AuditActor = ApiSchemas["AuditActorOut"];
export type AuditTarget = ApiSchemas["AuditTargetOut"];
/** API-065 响应：服务端游标分页，`has_more=false` 即末页。 */
export type AuditLogPage = ApiSchemas["AuditLogPage"];

// ── 认知策略 P1（2026-12-19，API-137~162）────────────────────────────
/** API-137：特征目录 + 12 类规则元数据（`rules@1.0`）。 */
export type FeatureCatalog = ApiSchemas["FeatureCatalogOut"];
export type Feature = ApiSchemas["FeatureOut"];
export type RuleTypeMeta = ApiSchemas["RuleTypeOut"];

/** API-138~145：策略文档 / 版本。 */
export type StrategySummary = ApiSchemas["StrategySummaryOut"];
export type StrategyDetail = ApiSchemas["StrategyDetailOut"];
export type StrategyPage = ApiSchemas["StrategyPageOut"];
export type StrategyCreateIn = ApiSchemas["StrategyCreateIn"];
export type StrategyUpdateIn = ApiSchemas["StrategyUpdateIn"];
export type StrategyVersion = ApiSchemas["StrategyVersionOut"];
export type StrategyVersionDetail = ApiSchemas["StrategyVersionDetailOut"];
export type StrategyVersionPage = ApiSchemas["StrategyVersionPageOut"];
export type StrategyDocStatus = StrategySummary["status"];
export type StrategyExtractionStatus = StrategyVersion["extraction_status"];

/** API-146~150 / 162：规则与手工规则（`rule_params` 仅 R08）。 */
export type StrategyRule = ApiSchemas["StrategyRuleOut"];
export type StrategyRulePage = ApiSchemas["StrategyRulePageOut"];
export type StrategyRuleCreateIn = ApiSchemas["StrategyRuleCreateIn"];
export type StrategyRulePatchIn = ApiSchemas["StrategyRulePatchIn"];
export type StrategyRuleStatus = StrategyRule["status"];
export type StrategyExtractAccepted = ApiSchemas["StrategyExtractAccepted"];

/** API-151：内置模板元数据（正文只在复制后的文档里返回）。 */
export type StrategyTemplate = ApiSchemas["StrategyTemplateOut"];
export type StrategyTemplatePage = ApiSchemas["StrategyTemplatePageOut"];

/** API-152~157：评估运行 / 结果 / 证据。 */
export type StrategyEvalRun = ApiSchemas["StrategyEvalRunOut"];
export type StrategyEvalPage = ApiSchemas["StrategyEvalPageOut"];
export type StrategyEvalCreateIn = ApiSchemas["StrategyEvalCreateIn"];
export type StrategyEvalAccepted = ApiSchemas["StrategyEvalAcceptedOut"];
export type StrategyEvalStatus = StrategyEvalRun["status"];
export type StrategyEvalResult = ApiSchemas["StrategyEvalResultOut"];
export type StrategyEvalResultPage = ApiSchemas["StrategyEvalResultPageOut"];
export type StrategyVerdict = StrategyEvalResult["verdict"];
export type StrategyEvalEvidence = ApiSchemas["StrategyEvalEvidenceOut"];
export type StrategyEvalEvidencePage = ApiSchemas["StrategyEvalEvidencePageOut"];

/** API-158~160：人物画像。 */
export type PersonaOut = ApiSchemas["PersonaOut"];
export type PersonaSummary = ApiSchemas["PersonaSummaryOut"];
export type PersonaDimension = ApiSchemas["PersonaDimensionOut"];
export type PersonaTag = ApiSchemas["PersonaTagOut"];
export type PersonaSample = ApiSchemas["PersonaSampleOut"];
export type PersonaMissing = ApiSchemas["PersonaMissingOut"];
export type PersonaPage = ApiSchemas["PersonaPageOut"];
export type PersonaRebuildIn = ApiSchemas["PersonaRebuildIn"];
export type PersonaRebuildAccepted = ApiSchemas["PersonaRebuildAccepted"];

/** API-168~171：人物画像按区间分享（owner 管理 + 匿名只读）。 */
export type PersonaShareCreateIn = ApiSchemas["PersonaShareCreateIn"];
export type PersonaShareOut = ApiSchemas["PersonaShareOut"];
export type PersonaShareMetaOut = ApiSchemas["PersonaShareMetaOut"];
export type PersonaShareCreatedOut = ApiSchemas["PersonaShareCreatedOut"];
export type SharedPersonaOut = ApiSchemas["SharedPersonaOut"];
/** API-172：分享页截图请求（url 仅允许本站分享页；device 区分桌面/移动端）。 */
export type ShareScreenshotIn = ApiSchemas["ShareScreenshotIn"];
export type AssertShareScreenshotOperations = Assert<
  "createShareScreenshot" extends keyof ApiOperations ? true : false
>;
export type AssertShareScreenshotFields = Assert<
  FieldsPresent<ShareScreenshotIn, "url" | "device">
>;
export type AssertPersonaShareOperations = Assert<
  "createPersonaShare" extends keyof ApiOperations
    ? "getPersonaShare" extends keyof ApiOperations
      ? "revokePersonaShare" extends keyof ApiOperations
        ? "getSharedPersona" extends keyof ApiOperations
          ? true
          : false
        : false
      : false
    : false
>;
export type AssertPersonaShareFields = Assert<
  FieldsPresent<
    PersonaShareOut,
    "share_id" | "url" | "token_prefix" | "period_start" | "period_end" | "created_at" | "expires_at"
  >
>;
export type AssertSharedPersonaFields = Assert<
  FieldsPresent<SharedPersonaOut, "snapshot" | "comment">
>;

/** API-164：重建逐笔上下文（202 + job_id）。 */
export type TradeContextBuildAccepted = ApiSchemas["TradeContextBuildAccepted"];

/** API-161：三种对比（声明 / 期间 / 版本）。 */
export type StrategyComparison = ApiSchemas["StrategyComparisonOut"];
export type ComparisonItem = ApiSchemas["ComparisonItemOut"];
export type ComparisonSide = ApiSchemas["ComparisonSideOut"];
export type ComparisonMode = StrategyComparison["mode"];

/** 标度整数（策略阈值/度量）：`value` 是十进制单位串，`scale` 小数位。 */
export type ScaledValue = ApiSchemas["ScaledOut"];

// ── 编译期断言：后端契约变化必须在这里/typecheck 里炸出来 ─────────────────

/** http.ts / UI 读取的核心字段必须仍存在于 generated schema。 */
export type AssertTradeFields = Assert<
  FieldsPresent<
    Trade,
    | "trade_id"
    | "trade_date"
    | "security_code"
    | "side"
    | "quantity"
    | "price"
    | "amount"
    | "commission"
    | "stamp_tax"
    | "other_fee"
    | "cash_balance"
    | "cash_balance_available"
    | "dedupe_key"
    | "version"
    | "deleted_at"
  >
>;
export type AssertPreviewFields = Assert<
  FieldsPresent<Preview, "preview_id" | "file" | "columns" | "warnings" | "estimated" | "cash_balance_available" | "can_commit">
>;
export type AssertPreviewEstimatedFields = Assert<FieldsPresent<PreviewEstimate, "parsed" | "inserted" | "skipped" | "quarantined">>;
export type AssertBatchFields = Assert<
  FieldsPresent<ImportBatch, "batch_id" | "status" | "mode" | "broker" | "file_name" | "counts" | "filled_count" | "fills" | "warnings" | "can_revoke">
>;
export type AssertBatchCountsFields = Assert<FieldsPresent<BatchCounts, "parsed" | "inserted" | "skipped" | "quarantined">>;
export type AssertJobFields = Assert<FieldsPresent<Job, "job_id" | "type" | "status" | "progress" | "stage" | "result_ref">>;
export type AssertJobAcceptedFields = Assert<FieldsPresent<JobAccepted, "job_id" | "type" | "batch_id" | "links">>;
export type AssertPatFields = Assert<FieldsPresent<PatToken, "token_id" | "name" | "prefix" | "scopes" | "expires_at">>;
export type AssertProblemFields = Assert<
  FieldsPresent<Problem, "code" | "user_message" | "what_to_do" | "retryable" | "request_id" | "errors" | "status" | "title" | "type">
>;
export type AssertQuarantineFields = Assert<FieldsPresent<QuarantineItem, "line_no" | "raw" | "reason_code" | "resolved">>;
export type AssertRevokeFields = Assert<FieldsPresent<RevokeResult, "batch_id" | "status" | "reverted" | "revoked_at">>;
/** 回合页/详情页读取的字段必须仍存在于契约（后端改名 → tsc 立即失败）。 */
export type AssertRoundFields = Assert<
  FieldsPresent<
    Round,
    | "round_id"
    | "security_code"
    | "security_name"
    | "status"
    | "open_date"
    | "close_date"
    | "quantity"
    | "cost"
    | "proceeds"
    | "dividend"
    | "pnl"
    | "return_rate"
    | "holding_days"
    | "open_trade_id"
    | "close_trade_id"
    | "data_error"
    | "oversell_quantity"
    | "fills_count"
    | "rebuilt_at"
  >
>;
export type AssertRoundFillFields = Assert<
  FieldsPresent<
    RoundFill,
    | "fill_id"
    | "sequence"
    | "buy_trade_id"
    | "sell_trade_id"
    | "quantity"
    | "open_date"
    | "close_date"
    | "holding_days"
  >
>;
export type AssertRoundPageFields = Assert<FieldsPresent<RoundPage, "items" | "next_cursor" | "has_more">>;
/** 净值页读取的字段必须仍存在于契约（后端改名 → tsc 立即失败）。 */
export type AssertNavFields = Assert<
  FieldsPresent<
    Nav,
    "period" | "points" | "summary" | "status" | "blocked_ranges" | "benchmark_id" | "data_as_of" | "definition_version"
  >
>;
export type AssertNavPointFields = Assert<FieldsPresent<NavPoint, "date" | "unit_nav" | "twr_daily" | "cashflow" | "blocked">>;
export type AssertNavSummaryFields = Assert<
  FieldsPresent<NavSummary, "mwr" | "twr" | "annualized_twr" | "mwr_minus_twr" | "n_days">
>;
/** 资产页读取的字段必须仍存在于契约（后端改名 → tsc 立即失败）。 */
export type AssertAssetPointFields = Assert<
  FieldsPresent<
    AssetPoint,
    | "date"
    | "cash"
    | "market_value"
    | "total_assets"
    | "holding_cost"
    | "unrealized_pnl"
    | "holding_count"
    | "cashflow"
    | "daily_pnl"
    | "daily_return"
    | "daily_return_pct"
    | "status"
    | "status_reason"
  >
>;
export type AssertAssetPageFields = Assert<
  FieldsPresent<AssetPage, "items" | "next_cursor" | "has_more" | "build" | "definition_version" | "data_as_of">
>;
export type AssertAssetBuildStateFields = Assert<
  FieldsPresent<
    AssetBuildState,
    | "state"
    | "last_status"
    | "last_built_at"
    | "last_built_through"
    | "last_mode"
    | "last_rebuild_from"
    | "last_rows_written"
    | "rows_count"
    | "assumption"
    | "status_reason"
    | "has_new_market_data"
    | "definition_version"
  >
>;
export type AssertAssetBuildAcceptedFields = Assert<FieldsPresent<AssetBuildAccepted, "job_id" | "type" | "status" | "links">>;
/** API-097：`scope=all|months` + 可选 `months[]`；202 体与资产构建同形。 */
export type AssertTradeFlagRebuildFields = Assert<
  FieldsPresent<TradeFlagRebuildAccepted, "job_id" | "type" | "status" | "links">
>;
export type AssertAssetBuildFailedFields = Assert<
  FieldsPresent<AssetBuildFailed, "job_id" | "type" | "status" | "message" | "missing">
>;
/** API-164：逐笔上下文重建的 202 体与资产构建同形。 */
export type AssertTradeContextBuildFields = Assert<
  FieldsPresent<TradeContextBuildAccepted, "job_id" | "type" | "status" | "links">
>;
/** 指标批量的 envelope 字段必须仍存在于契约（items 元素因 C-31 wrap 序列化器退化，
 * 由手工接口 MetricItem 承载，见上方注释；后端 test_metrics.py 钉住元素形状）。 */
export type AssertMetricBatchFields = Assert<
  FieldsPresent<MetricBatchOut, "period" | "data_as_of" | "definition_version" | "assumptions" | "items">
>;
/** 板块概览读取的字段必须仍存在于契约（后端改名 → tsc 立即失败）。 */
export type AssertSectorsOverviewFields = Assert<
  FieldsPresent<
    SectorsOverview,
    | "as_of"
    | "taxonomy"
    | "level"
    | "status"
    | "weight_mode"
    | "portfolio"
    | "sectors"
    | "concentration"
    | "preference"
    | "concept"
    | "others"
    | "unclassified"
    | "missing"
    | "links"
    | "asset_build_state"
    | "sector_data_state"
    | "sector_data_as_of"
    | "benchmark_id"
    | "benchmark_as_of"
    | "data_as_of"
    | "definition_version"
    | "inputs_hash"
    | "assumptions"
  >
>;
export type AssertSectorRowFields = Assert<
  FieldsPresent<
    SectorRow,
    | "sector_code"
    | "sector_name"
    | "level"
    | "holding_count"
    | "market_value"
    | "market_value_display"
    | "weight"
    | "weight_pct"
    | "benchmark_weight"
    | "benchmark_weight_pct"
    | "active_weight"
    | "active_weight_pct"
    | "direction"
    | "exposure"
    | "exposure_pct"
    | "overlap"
    | "holdings"
    | "parent_code"
  >
>;
export type AssertSectorCatalogPageFields = Assert<
  FieldsPresent<
    SectorCatalogPage,
    "as_of" | "taxonomy" | "items" | "next_cursor" | "has_more" | "missing" | "sector_data_state" | "catalog_version"
  >
>;
/** API-065：审计页渲染的字段与游标 envelope 必须仍存在于契约。 */
export type AssertAuditEventFields = Assert<
  FieldsPresent<
    AuditEvent,
    "event_id" | "actor" | "action" | "target" | "at" | "request_id" | "ip_hash" | "source" | "metadata"
  >
>;
export type AssertAuditLogPageFields = Assert<FieldsPresent<AuditLogPage, "items" | "next_cursor" | "has_more">>;
/** 审计端点必须仍以 `listAuditLogs` 出现在契约里（后端移除 → tsc 失败）。 */
export type AssertAuditListOperation = Assert<
  "listAuditLogs" extends keyof ApiOperations ? true : false
>;

/** API-140/141/142/143：详情页与乐观锁读取的字段必须仍存在。 */
export type AssertStrategyDetailFields = Assert<
  FieldsPresent<
    StrategyDetail,
    | "strategy_id"
    | "title"
    | "status"
    | "version"
    | "current_version_no"
    | "current_version_id"
    | "current_version"
    | "rule_counts"
    | "rules"
    | "archived_at"
  >
>;
/** API-151：模板正文（v2.4 起返回 `content_md`，前端不硬编码）。 */
export type AssertStrategyTemplateFields = Assert<
  FieldsPresent<StrategyTemplate, "code" | "name" | "content_md" | "content_sha256" | "is_default">
>;
/** API-147/148/149：规则审核页渲染/回传的字段。 */
export type AssertStrategyRuleFields = Assert<
  FieldsPresent<
    StrategyRule,
    | "rule_id"
    | "rule_key"
    | "rule_version"
    | "rule_type"
    | "clause_key"
    | "status"
    | "threshold"
    | "threshold_max"
    | "unit"
    | "sample_min"
    | "rule_params"
    | "manual_edited"
    | "reconfirm_required"
    | "confirmed_at"
    | "source_version_id"
    | "source_quote"
    | "source_span"
    | "confidence_ppm"
  >
>;
/** API-152/154/156：报告页读取的 run 与结果字段。 */
export type AssertStrategyEvalRunFields = Assert<
  FieldsPresent<
    StrategyEvalRun,
    | "run_id"
    | "strategy_id"
    | "period_start"
    | "period_end"
    | "status"
    | "summary"
    | "error_code"
    | "error_detail"
    | "engine_version"
    | "features_version"
    | "cancel_requested"
  >
>;
export type AssertStrategyEvalResultFields = Assert<
  FieldsPresent<
    StrategyEvalResult,
    | "result_id"
    | "rule_id"
    | "verdict"
    | "measured"
    | "threshold"
    | "threshold_max"
    | "sample_n"
    | "applicable_n"
    | "sample_min"
    | "missing"
    | "explanation_md"
  >
>;
/** API-157：证据卡片/深链读取的字段。 */export type AssertStrategyEvidenceFields = Assert<
  FieldsPresent<
    StrategyEvalEvidence,
    "evidence_id" | "evidence_type" | "source_id" | "label" | "value_display" | "unit" | "status" | "api_path"
  >
>;
/** API-158：画像维度卡字段。 */
export type AssertPersonaDimensionFields = Assert<
  FieldsPresent<
    PersonaDimension,
    "dimension" | "label" | "status" | "sample" | "main_tag" | "aux_tags" | "evidence"
  >
>;
/** API-161：对比项字段（前端只渲染，不比较大小）。 */
export type AssertComparisonItemFields = Assert<
  FieldsPresent<ComparisonItem, "key" | "label" | "unit" | "a" | "b" | "delta" | "status" | "note">
>;
/** 策略端点必须仍以这些 operationId 出现在契约里。 */
export type AssertStrategyOperations = Assert<
  "listStrategies" extends keyof ApiOperations
    ? "createStrategy" extends keyof ApiOperations
      ? "listStrategyRules" extends keyof ApiOperations
        ? "createStrategyEvaluation" extends keyof ApiOperations
          ? "getPersona" extends keyof ApiOperations
            ? "getStrategyComparison" extends keyof ApiOperations
              ? true
              : false
            : false
          : false
        : false
      : false
    : false
>;


/** 客户端增强类型必须仍然覆盖契约响应（契约删字段 → 这里报错）。 */
export type AssertTradePageBase = Assert<IsSubset<TradePageDocument, Pick<TradePage, keyof TradePageDocument>>>;
export type AssertTradeMutationSource = Assert<IsSubset<TradeMutationResult["trade"], TradeOut>>;
