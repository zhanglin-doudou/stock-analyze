import { QueryClient } from "@tanstack/react-query";

/**
 * Phase 1 · 全局数据层。
 *
 * 约定（调研 README §11/§13）：
 * - 业务页面只通过 useQuery 调用 api-client，不在组件里拼 fetch；
 * - 金额/比率的聚合、排序、格式化仍由后端完成，前端只展示；
 * - 本地个人工具：staleTime 30s、关闭窗口聚焦重取、失败重试 1 次，避免打断复盘。
 */
export function createQueryClient(): QueryClient {
  return new QueryClient({
    defaultOptions: {
      queries: {
        staleTime: 30_000,
        gcTime: 5 * 60_000,
        retry: 1,
        refetchOnWindowFocus: false,
      },
      mutations: {
        retry: 0,
      },
    },
  });
}

/** 应用级单例；测试可自行 createQueryClient() 隔离。 */
export const queryClient = createQueryClient();

/**
 * Query key 约定：`[资源, 参数...]` 前缀式，便于 invalidateQueries 批量失效。
 * 迁移期未迁移页面仍用 useState/useEffect，不在本文件注册。
 */
export const queryKeys = {
  dashboard: (range: string) => ["dashboard", range] as const,
  nav: (period: string) => ["nav", period] as const,
  metrics: (period: string, exploratory: boolean) =>
    ["metrics", period, exploratory] as const,
  rounds: (filters: Record<string, string>) => ["rounds", filters] as const,
  trades: (filters: Record<string, string>) => ["trades", filters] as const,
  /** 板块概览（API-087）：as_of + taxonomy + level + parent + benchmark。 */
  sectorOverview: (
    asOf: string,
    taxonomy: string,
    level: number,
    parent: string,
    benchmark: string,
  ) => ["sectors", "overview", asOf, taxonomy, level, parent, benchmark] as const,
  /** 板块目录（API-088）：taxonomy + level + parent + q + cursor。 */
  sectorCatalog: (
    taxonomy: string,
    level: number,
    parent: string,
    q: string,
    cursor: string,
  ) => ["sectors", "catalog", taxonomy, level, parent, q, cursor] as const,
  /** 认知策略（API-137~162）：文档/规则/评估/画像/对比。 */
  strategies: (status: string, cursor: string, limit: number) =>
    ["strategies", "list", status, cursor, limit] as const,
  strategy: (strategyId: string) => ["strategies", "detail", strategyId] as const,
  strategyVersions: (strategyId: string, cursor: string) =>
    ["strategies", "versions", strategyId, cursor] as const,
  strategyVersion: (strategyId: string, versionNo: number) =>
    ["strategies", "version", strategyId, versionNo] as const,
  strategyRules: (strategyId: string, status: string, versionId = "") =>
    ["strategies", "rules", strategyId, status, versionId] as const,
  strategyEvaluations: (strategyId: string, limit: number) =>
    ["strategies", "evaluations", strategyId, limit] as const,
  strategyEvaluation: (runId: string) => ["strategies", "evaluation", runId] as const,
  strategyEvalResults: (runId: string, verdict: string) =>
    ["strategies", "evaluation-results", runId, verdict] as const,
  strategyEvalEvidence: (runId: string, resultId: string) =>
    ["strategies", "evaluation-evidence", runId, resultId] as const,
  strategyTemplates: () => ["strategies", "templates"] as const,
  strategyFeatures: () => ["strategies", "features"] as const,
  persona: (periodStart: string, periodEnd: string) =>
    ["strategies", "persona", periodStart, periodEnd] as const,
  personaHistory: () => ["strategies", "persona-history"] as const,
  strategyComparison: (query: Record<string, string | number>) =>
    ["strategies", "comparison", query] as const,
} as const;
