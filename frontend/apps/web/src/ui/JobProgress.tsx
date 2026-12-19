import { isApiProblemError, isProblem, type Problem } from "@sa/api-client";
import { useJobCompletion, type JobDoneHandler } from "../lib/useJobCompletion";
import { ProblemView } from "./Problem";

/** 任务失败码 → 人话（只映射已知码；未知名原样透出 code，不吞后端信息）。 */
const JOB_ERROR_COPY: Record<string, { message: string; action: string; retryable: boolean }> = {
  LLM_UNAVAILABLE: {
    message: "LLM 未启用或暂不可用，本次抽取没有执行。",
    action: "在设置里启用模型供应商，或稍后重试。",
    retryable: true,
  },
  LLM_TIMEOUT: {
    message: "模型响应超时，本次抽取未完成。",
    action: "重试；持续超时请精简正文或更换模型。",
    retryable: true,
  },
  EXTRACTION_BAD_RESPONSE: {
    message: "模型输出不是可解析的规则结构。",
    action: "重试；仍失败请精简正文后重试。",
    retryable: true,
  },
  EXTRACTION_INVALID_SCHEMA: {
    message: "抽取结果未通过规则校验（缺少阈值/条款或标度不合法）。",
    action: "修正正文中的规则描述后重试。",
    retryable: true,
  },
  EXTRACTION_VERSION_MISSING: {
    message: "抽取目标版本不存在或已删除。",
    action: "刷新版本列表后重新发起抽取。",
    retryable: false,
  },
  NOT_FOUND: {
    message: "任务关联的资源不存在。",
    action: "刷新页面后重试。",
    retryable: false,
  },
};

/**
 * job.error 是后端 `{code, detail}`（不是 RFC 7807 实体）；按 code 映射成 Problem，
 * 避免 ProblemView 把普通对象当 `UNEXPECTED_ERROR`。
 */
export function jobErrorToProblem(error: unknown): unknown {
  if (error === null || error === undefined) return error;
  if (error instanceof Error || isProblem(error) || isApiProblemError(error)) return error;
  if (typeof error !== "object") return error;
  const code = typeof (error as { code?: unknown }).code === "string" ? (error as { code: string }).code : "";
  const detail = typeof (error as { detail?: unknown }).detail === "string" ? (error as { detail: string }).detail : "";
  if (!code && !detail) return error;
  const copy = JOB_ERROR_COPY[code];
  const problem: Problem = {
    type: "about:blank",
    title: code || "JOB_FAILED",
    status: 0,
    detail,
    code: code || "JOB_FAILED",
    user_message: copy ? copy.message : detail || "任务执行失败。",
    what_to_do: copy ? copy.action : "查看任务详情后重试。",
    retryable: copy ? copy.retryable : true,
    request_id: "",
  };
  return problem;
}

export interface JobProgressProps {
  jobId: string;
  /** 终态回调：`error` 为 SSE error 事件或任务详情里的真实错误体（可能缺失）。 */
  onDone?: JobDoneHandler;
}

/** 任务进度条：订阅逻辑见 `useJobCompletion`，本组件只负责展示。 */
export function JobProgress({ jobId, onDone }: JobProgressProps) {
  const { progress, stage, message, status, error } = useJobCompletion(jobId, onDone);

  return (
    <div className="job-progress">
      <div
        className="job-progress-bar"
        role="progressbar"
        aria-label="任务进度"
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={progress}
      >
        <div className="job-progress-fill" style={{ width: `${progress}%` }} />
      </div>
      <p className="muted" aria-live="polite">
        任务 {jobId}：{progress}%{stage ? ` · ${stage}` : ""}{status ? ` · ${status}` : ""}
      </p>
      {message ? <p className="muted">{message}</p> : null}
      {error ? <ProblemView error={jobErrorToProblem(error)} /> : null}
    </div>
  );
}
