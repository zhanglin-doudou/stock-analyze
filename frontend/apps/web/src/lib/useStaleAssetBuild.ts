import { useCallback, useEffect, useRef, useState } from "react";
import {
  newIdempotencyKey,
  type AssetBuildFailed,
  type AssetBuildState,
  type JobStatus,
  type Problem,
} from "@sa/api-client";
import { api } from "../client";

/** 自动构建状态：
 *  idle（无需更新/已收敛）/ submitting（POST 中）/ running（job 执行中）/
 *  failed（转手动重试）/ missing（200-失败：缺行情，本次未执行；自动路径静默）。 */
export type AutoBuildStatus = "idle" | "submitting" | "running" | "failed" | "missing";

export type AssetBuildMode = "auto" | "full";

export interface StaleAssetBuild {
  status: AutoBuildStatus;
  jobId: string | null;
  /** 失败原因（POST 的 RFC 7807 错误体或 job.error），直接交给 ProblemView 渲染。 */
  error: unknown;
  /** 页面主动构建（资产页「更新资产表」/「强制重新构建」）。 */
  submit(mode?: AssetBuildMode): Promise<void>;
  /** 失败后手动重试：丢弃该 stale 代次的失败记录再重新 POST。 */
  retry(): void;
  /** 透传给 `<JobProgress onDone>`：SSE 与兜底轮询收敛到同一完成路径。 */
  handleJobDone(status: JobStatus, resultRef: string | null, error?: unknown): void;
}

export interface UseStaleAssetBuildOptions {
  /** 后端只读构建摘要（`build` 块，`/assets` 与 `/dashboard` 同源）；缺失时不触发。 */
  build: AssetBuildState | null | undefined;
  /** 构建成功后重新拉取本页数据（资产页 = 列表，看板 = 看板数据）。 */
  onRefresh: () => void | Promise<void>;
}

/** 模块级唯一真源：stale 指纹 → POST 结果。
 *
 * 放在模块级而不是组件内：StrictMode 双挂载、`/assets` 与 `/dashboard` 同时挂载都共享
 * 同一份状态，同一 stale 代次全局只会发一次 `POST /assets/build`；任一侧卸载/切换都
 * 不会让另一侧重复触发。
 */
const autoBuildSubmissions = new Map<string, Promise<string | null>>();

/** `missing`（从未构建）的流水探测在途结果：只缓存进行中的请求，settle 即删。
 *
 * 不缓存否定结果：用户稍后导入流水再回到页面时应能重新触发自动构建。
 */
const missingProbes = new Map<string, Promise<boolean>>();

/** 有任意一条流水才认为「该建资产表了」；空账户不自动开工。 */
async function hasAnyTrade(): Promise<boolean> {
  const page = await api.trades.list({ limit: 1 });
  return page.items.length > 0;
}

/** 一次 stale 代次的指纹：只用后端只读字段，前端不做 staleness 计算。
 *
 *  刻意**不含** `last_built_at`：no-op 构建（流水/行情/水位线都没变）也会刷新该时间，
 *  若把它算进指纹，每次「stale → 自动 POST → noop → 仍 stale」都会生成新代次，
 *  自动触发便永不收敛（实测 1 次/秒无限构建）。改用「数据身份」字段：只有真正完成
 *  重建（`last_built_through` / `rows_count` / 口径版本变化）才是下一代。
 */
export function staleFingerprint(build: AssetBuildState): string {
  return [
    build.state,
    build.last_built_through ?? "",
    build.rows_count,
    build.definition_version,
  ].join("|");
}

/** 测试专用：清空模块级触发守卫（用例之间需要干净的 stale 代次）。 */
export function resetAutoBuildGuard(): void {
  autoBuildSubmissions.clear();
  missingProbes.clear();
}

/** 链式后续 job：入口 `sync_asset_quotes` 成功后 `result_ref=/api/v1/jobs/{id}`。 */
function followUpJobId(resultRef: string | null): string | null {
  if (!resultRef) return null;
  const match = /^\/api\/v1\/jobs\/([^/?#]+)$/.exec(resultRef);
  return match ? match[1] : null;
}

/** job failed 且后端未给出 7807 错误体时，用错误码兜底渲染。 */
function jobFailureProblem(status: JobStatus): Problem {
  return {
    type: "about:blank",
    title: "Build assets failed",
    status: 0,
    detail: `job status=${status}`,
    code: "BUILD_ASSETS_FAILED",
    user_message: `资产表构建未成功（${status}）。`,
    what_to_do: "请稍后重试；若持续失败，请到任务页查看错误码或联系支持。",
    retryable: true,
    request_id: "",
  };
}

/** 200-失败（缺行情，本次构建未执行）→ Problem：仅手动路径展示，自动路径静默。 */
function missingMarketProblem(res: AssetBuildFailed): Problem {
  const miss = res.missing[0];
  return {
    type: "about:blank",
    title: "Asset build skipped",
    status: 200,
    detail: res.message,
    code: miss?.code ?? "MARKET_DATA_MISSING",
    user_message: res.message,
    what_to_do: miss?.what_to_do ?? "",
    retryable: false,
    request_id: "",
  };
}

/**
 * 资产表 stale 自动构建（前端检测 + 显式触发）。
 *
 * 时序：`build.state == "stale"` → effect 内 `POST /assets/build{mode:auto}`（带
 * Idempotency-Key）；`build.state == "missing"`（从未构建）先 `GET /trades?limit=1`
 * 探一次流水：有流水才自动 POST，空账户保持显式入口。
 * 交给 `<JobProgress>` 收尾（SSE 为主、失效后低频兜底轮询）→
 * succeeded 调 `onRefresh()`；失败转手动重试。
 * 本 hook 只做编排与去重，不发起轮询：终态订阅与兜底都在 JobProgress 内。
 * 判定与文案全部来自后端。
 */
export function useStaleAssetBuild({
  build,
  onRefresh,
}: UseStaleAssetBuildOptions): StaleAssetBuild {
  const [activeJobId, setActiveJobId] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<unknown>(null);
  /** 失败时所在的 stale 代次指纹（null 表示无失败）；页面数据换到新代次后自动清除提示。 */
  const [failedKey, setFailedKey] = useState<string | null>(null);
  /** 同一个 job 可能被 SSE done 与页面轮询各通知一次：只处理一次。 */
  const handledJobRef = useRef<string | null>(null);
  /** 本次提交的入口 job id（sync_asset_quotes）；链式续订后终态是 build_assets，两者都要记已处理。 */
  const entryJobRef = useRef<string | null>(null);
  /** 已处理完的入口 job id：防止 stale 指纹不变时再次接管旧链、循环重放。 */
  const handledEntryRef = useRef<string | null>(null);
  /** 回调放 ref：避免页面每次渲染换新函数导致轮询 effect 抖动。 */
  const refreshRef = useRef(onRefresh);
  refreshRef.current = onRefresh;
  const buildRef = useRef(build);
  buildRef.current = build;

  const currentKey = useCallback(
    (): string | null => (buildRef.current ? staleFingerprint(buildRef.current) : null),
    [],
  );

  const finishJob = useCallback(
    async (jobId: string, status: JobStatus, jobError?: unknown): Promise<void> => {
      if (handledJobRef.current === jobId) return;
      handledJobRef.current = jobId;
      if (entryJobRef.current !== null) handledEntryRef.current = entryJobRef.current;
      setActiveJobId((current) => (current === jobId ? null : current));
      if (status === "succeeded") {
        await refreshRef.current();
        return;
      }
      setError(jobError ?? jobFailureProblem(status));
      setFailedKey(currentKey());
    },
    [currentKey],
  );

  /** 发一次 POST，返回 job_id；失败保留后端 7807 错误体并返回 null。 */
  const postBuild = useCallback(
    async (mode: AssetBuildMode): Promise<string | null> => {
      try {
        const accepted = await api.assets.build({ mode }, newIdempotencyKey());
        if (accepted.status === "failed") {
          // 200-失败（缺行情）：本次构建未执行，不是网络错误。
          // 自动路径静默（不弹 Problem、不重试），只记失败指纹；手动路径透出后端提示。
          if (mode !== "auto") setError(missingMarketProblem(accepted));
          setFailedKey(currentKey());
          return null;
        }
        handledJobRef.current = null;
        handledEntryRef.current = null;
        entryJobRef.current = accepted.job_id;
        return accepted.job_id;
      } catch (err) {
        setError(err);
        setFailedKey(currentKey());
        return null;
      }
    },
    [currentKey],
  );

  const submit = useCallback(
    async (mode: AssetBuildMode = "auto"): Promise<void> => {
      setSubmitting(true);
      setError(null);
      setFailedKey(null);
      const task = postBuild(mode);
      // 手动/自动共用同一去重表：同一 stale 代次后续不会再被 effect 重复 POST。
      if (build) autoBuildSubmissions.set(staleFingerprint(build), task);
      const jobId = await task;
      if (jobId) setActiveJobId(jobId);
      setSubmitting(false);
    },
    [build, postBuild],
  );

  const handleJobDone = useCallback(
    (status: JobStatus, resultRef: string | null, jobError?: unknown): void => {
      if (!activeJobId) return;
      if (status === "succeeded") {
        const nextJobId = followUpJobId(resultRef);
        if (nextJobId && nextJobId !== activeJobId) {
          // 入口补拉 job 完成 → 切到链式后续构建 job 继续订阅（JobProgress 按 jobId 重连）。
          handledJobRef.current = activeJobId;
          setActiveJobId(nextJobId);
          return;
        }
      }
      void finishJob(activeJobId, status, jobError);
    },
    [activeJobId, finishJob],
  );

  const retry = useCallback((): void => {
    if (build) autoBuildSubmissions.delete(staleFingerprint(build));
    void submit("auto");
  }, [build, submit]);

  // 进入页面接管在跑的 build_assets（刷新后不重复点击、不误报「未构建」）。
  useEffect(() => {
    let cancelled = false;
    async function takeover(): Promise<void> {
      try {
        const jobs = await api.jobs.list({ status: "pending,running", limit: 50 });
        const active =
          jobs.items.find((item) => item.type === "sync_asset_quotes") ??
          jobs.items.find((item) => item.type === "build_assets");
        if (active && !cancelled) {
          handledJobRef.current = null;
          setActiveJobId((current) => current ?? active.job_id);
        }
      } catch {
        // 任务列表只是辅助提示：失败不阻断页面本身。
      }
    }
    void takeover();
    return () => {
      cancelled = true;
    };
  }, []);

  // 页面数据换到新代次（构建完成 / 数据刷新）→ 清掉旧代次的失败提示；
  // 未构建/已最新状态下手动构建失败时指纹不变，提示保持到用户重试或数据变化。
  useEffect(() => {
    if (failedKey === null || !build) return;
    if (staleFingerprint(build) !== failedKey) setFailedKey(null);
  }, [build, failedKey]);

  // 前端检测 + 显式触发：只在读到后端 stale（或 missing 且有流水）时 POST。
  // `missing`（从未构建）先探一次流水：有流水说明该建了 → 自动构建；空账户不自动开工，
  // 保留空态与「请到资产页构建」提示。
  // 同一 stale 指纹共用模块级 Promise：StrictMode 双挂载、跨页并发挂载都只发一次 POST。
  useEffect(() => {
    if (!build) return;
    if (build.state !== "stale" && build.state !== "missing") return;
    if (activeJobId || submitting) return;

    const fingerprint = staleFingerprint(build);
    let cancelled = false;

    const startBuild = (): void => {
      let submission = autoBuildSubmissions.get(fingerprint);
      if (!submission) {
        // 先同步占位再 await：并发挂载的第二个实例只复用同一 Promise，不会二次 POST。
        setSubmitting(true);
        submission = postBuild("auto");
        autoBuildSubmissions.set(fingerprint, submission);
        void submission.finally(() => setSubmitting(false));
      }

      void submission.then((jobId) => {
        if (cancelled) return;
        if (!jobId) {
          setFailedKey(currentKey());
          return;
        }
        if (handledJobRef.current === jobId || handledEntryRef.current === jobId) return;
        setActiveJobId((current) => current ?? jobId);
      });
    };

    if (build.state === "stale") {
      startBuild();
    } else {
      let probe = missingProbes.get(fingerprint);
      if (!probe) {
        probe = hasAnyTrade();
        missingProbes.set(fingerprint, probe);
        const settle = (): void => {
          missingProbes.delete(fingerprint);
        };
        void probe.then(settle, settle);
      }
      void probe.then(
        (hasTrade) => {
          if (!cancelled && hasTrade) startBuild();
        },
        () => {
          // 探测失败按「无流水」处理：不自动构建，页面照常展示空态。
        },
      );
    }

    return () => {
      cancelled = true;
    };
  }, [build, activeJobId, submitting, postBuild, currentKey]);

  // failedKey 命中时再看 error：有 Problem = 真失败（转手动重试）；无 = 200-失败（缺行情，
  // 本次未执行，自动路径静默，等 stale 指纹变化后再试）。
  const status: AutoBuildStatus = failedKey !== null
    ? error !== null
      ? "failed"
      : "missing"
    : activeJobId
      ? "running"
      : submitting
        ? "submitting"
        : "idle";

  return { status, jobId: activeJobId, error, submit, retry, handleJobDone };
}
