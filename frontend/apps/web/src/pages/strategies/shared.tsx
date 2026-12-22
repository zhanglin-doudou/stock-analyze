import { useEffect, useState, type ReactElement, type ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import type {
  FeatureCatalog,
  PersonaTag,
  StrategyEvalEvidence,
  StrategyRuleStatus,
  StrategyVersion,
  StrategyVerdict,
} from "@sa/api-client";
import { isApiProblemError } from "@sa/api-client";
import { api } from "../../client";
import { queryKeys } from "../../data/queryClient";
import { Tag } from "@/components/ui/tag";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { ProblemView } from "../../ui/Problem";
import {
  ADMIN_STRATEGY_FORBIDDEN_ACTION,
  ADMIN_STRATEGY_FORBIDDEN_COPY,
  extractionErrorLabel,
  extractionSummaryView,
  formatScaled,
  rejectReasonLabel,
  unitLabel,
  verdictLabel,
  verdictTone,
} from "./format";

/**
 * 策略域错误展示：admin 读用户策略的 403 统一换成 PRD v2.4 §11.6 文案，
 * 其余错误（含跨用户 404）原样交给 RFC 7807 渲染。
 */
export function StrategyProblemView({
  error,
  onRetry,
}: {
  error: unknown;
  onRetry?: () => void;
}): ReactElement | null {
  if (isApiProblemError(error) && error.status === 403) {
    return (
      <ProblemView
        error={{
          type: error.problem.type || "about:blank",
          title: error.problem.title,
          status: 403,
          detail: error.problem.detail,
          code: error.problem.code,
          user_message: ADMIN_STRATEGY_FORBIDDEN_COPY,
          what_to_do: ADMIN_STRATEGY_FORBIDDEN_ACTION,
          retryable: false,
          request_id: error.problem.request_id,
        }}
      />
    );
  }
  return <ProblemView error={error} onRetry={onRetry} />;
}

/** 中性标签：颜色只表达语义，文案由调用方给（状态不只靠颜色）。 */
export function ToneTag({
  tone,
  children,
  count,
}: {
  tone: "ok" | "danger" | "warn" | "muted" | "info";
  children: ReactNode;
  count?: number | string | null;
}): ReactElement {
  const color = tone === "ok" ? "green" : tone === "danger" ? "danger" : tone === "warn" ? "warning" : "normal";
  return (
    <Tag color={color} count={count}>
      {children}
    </Tag>
  );
}

export function VerdictTag({ verdict }: { verdict: StrategyVerdict | string }): ReactElement {
  const tone = verdictTone(verdict);
  return <ToneTag tone={tone}>{verdictLabel(verdict)}</ToneTag>;
}

export function RuleStatusTag({ status }: { status: StrategyRuleStatus | string }): ReactElement {
  const tone = status === "confirmed" ? "ok" : status === "rejected" ? "danger" : status === "superseded" ? "muted" : "warn";
  const label = status === "confirmed" ? "已确认" : status === "rejected" ? "已拒绝" : status === "superseded" ? "已替代" : "待确认";
  return <ToneTag tone={tone}>{label}</ToneTag>;
}

/** 安全 Markdown：不启用 raw HTML；仅渲染后端正文。 */
export function StrategyMarkdown({ content }: { content: string | null | undefined }): ReactElement {
  if (!content) return <p className="muted">暂无正文。</p>;
  return (
    <article className="strategy-markdown">
      <ReactMarkdown remarkPlugins={[remarkGfm]}>{content}</ReactMarkdown>
    </article>
  );
}

/** 全页面统一声明：复盘规则不是投资建议。 */
export function StrategyDisclaimer(): ReactElement {
  return (
    <p className="strategy-disclaimer">
      认知策略用于复盘「声明 vs 实际」，规则与结果只描述事实与证据，不构成投资建议；平台不提供买入/卖出指令、目标价或收益预测。
    </p>
  );
}

/**
 * 抽取结果回显（后端 `extraction_summary` / `extraction_error_code`）：
 * 默认折叠，点「查看上次抽取结果」展开；手动触发抽取后由 `revealSignal` 自动展开。
 */
export function ExtractionResultPanel({
  version,
  revealSignal = 0,
}: {
  version: StrategyVersion | null | undefined;
  /** 手动触发抽取时递增；大于 0 即展开一次（默认折叠）。 */
  revealSignal?: number;
}): ReactElement | null {
  const [open, setOpen] = useState(false);
  useEffect(() => {
    if (revealSignal > 0) setOpen(true);
  }, [revealSignal]);

  if (!version || version.extraction_status === "none" || version.extraction_status === "pending") {
    return null;
  }
  const failed = version.extraction_status === "failed";
  const summary = failed ? null : extractionSummaryView(version.extraction_summary);

  return (
    <section className="strategy-extraction-result" aria-label="抽取结果">
      <button
        type="button"
        className="btn-text strategy-extraction-toggle"
        aria-expanded={open}
        onClick={() => setOpen((value) => !value)}
      >
        {open
          ? "收起抽取结果"
          : revealSignal === 0
            ? "查看上次抽取结果"
            : "查看抽取结果"}
      </button>
      {!open ? null : failed ? (
        <p className="strategy-note">
          抽取失败：
          {version.extraction_error_code
            ? `${extractionErrorLabel(version.extraction_error_code)}（${version.extraction_error_code}）`
            : "后端未返回错误码"}
          ；可修正正文后重试。
        </p>
      ) : !summary ? (
        <p className="strategy-note">
          本次抽取已完成，但后端没有返回汇总；请到「规则」页确认是否有待确认规则。
        </p>
      ) : (
        <>
          <div className="strategy-actions">
            <ToneTag tone={summary.accepted > 0 ? "ok" : "warn"}>采纳 {summary.accepted} 条</ToneTag>
            <ToneTag tone={summary.rejected > 0 ? "danger" : "muted"}>拒绝 {summary.rejected} 条</ToneTag>
            <span className="muted">模型返回 {summary.clausesTotal} 条 clause</span>
            {summary.needsReview !== undefined ? (
              <span className="muted">其中需人工复核 {summary.needsReview} 条</span>
            ) : null}
          </div>
          {summary.rejected > 0 ? (
            summary.reasons.length > 0 ? (
              <ul className="strategy-reject-reasons" aria-label="拒绝原因">
                {summary.reasons.map((item) => (
                  <li key={item.code}>
                    <code>{item.code}</code> · {rejectReasonLabel(item.code)} × {item.count}
                  </li>
                ))}
              </ul>
            ) : (
              <p className="muted">拒绝 {summary.rejected} 条，但后端未返回拒绝原因。</p>
            )
          ) : null}
          {summary.clausesTotal === 0 ? (
            <p className="muted">模型没有返回任何 clause；请检查正文是否包含可执行的量化条款。</p>
          ) : null}
          {summary.accepted === 0 && summary.clausesTotal > 0 ? (
            <p className="muted">没有 clause 通过校验；请按上方拒绝原因修正正文后重新抽取。</p>
          ) : null}
        </>
      )}
    </section>
  );
}

/** API-137：特征目录 + 12 类规则元数据（全局只读，页面共用一份缓存）。 */
export function useFeatures() {
  return useQuery<FeatureCatalog>({
    queryKey: queryKeys.strategyFeatures(),
    queryFn: () => api.features.catalog(),
    staleTime: 10 * 60_000,
  });
}

/** `rule_type → 中文标签/单位/是否需要 rule_params`（元数据全部来自后端目录）。 */
export function ruleTypeMeta(
  catalog: FeatureCatalog | undefined,
  ruleType: string,
): FeatureCatalog["rule_types"][number] | undefined {
  return catalog?.rule_types.find((item) => item.rule_type === ruleType);
}

export function RuleTypeLabel({
  catalog,
  ruleType,
}: {
  catalog: FeatureCatalog | undefined;
  ruleType: string;
}): ReactElement {
  const meta = ruleTypeMeta(catalog, ruleType);
  return (
    <span>
      {meta ? `${meta.rule_id} · ${meta.label}` : ruleType}
    </span>
  );
}

/** 画像标签：字典文案原样展示，未知 code 不翻译、不评价。 */
export function PersonaTagChip({ tag }: { tag: PersonaTag }): ReactElement {
  return (
    <span className="strategy-tag" title={tag.definition}>
      {tag.label}
      <code>{tag.code}</code>
    </span>
  );
}

export function ScaledText({
  value,
  unit,
}: {
  value: { value: string; scale: number } | null | undefined;
  unit?: string;
}): ReactElement {
  return (
    <span className="strategy-num">
      {formatScaled(value)}
      {unit ? <span className="muted"> {unitLabel(unit)}</span> : null}
    </span>
  );
}

/** 证据面板：按结果拉 API-157；跳转只到现有页面，api_path 原文保留。 */
export function EvidenceDialog({
  open,
  onOpenChange,
  runId,
  resultId,
  title,
  evidenceLink,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  runId: string;
  resultId: string;
  title: string;
  evidenceLink: (type: string, sourceId: string) => string | null;
}): ReactElement {
  const query = useQuery({
    queryKey: queryKeys.strategyEvalEvidence(runId, resultId),
    queryFn: () => api.strategyEvaluations.evidence(runId, { result_id: resultId, limit: 200 }),
    enabled: open,
  });

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="tw-max-w-3xl">
        <DialogHeader>
          <DialogTitle>证据 · {title}</DialogTitle>
          <DialogDescription>
            证据按后端 rank 顺序展示；日期、数值与口径版本均来自后端，前端不重算。
          </DialogDescription>
        </DialogHeader>
        <ProblemView error={query.error} onRetry={() => void query.refetch()} />
        {query.isLoading ? <p className="muted">加载证据…</p> : null}
        {query.data && (query.data.items ?? []).length === 0 ? (
          <p className="muted">该结果没有证据记录。</p>
        ) : null}
        <ul className="strategy-evidence">
          {(query.data?.items ?? []).map((item: StrategyEvalEvidence) => {
            const href = evidenceLink(item.evidence_type, item.source_id);
            return (
              <li key={item.evidence_id} className="strategy-evidence-item">
                <div className="strategy-evidence-head">
                  <strong>{item.label}</strong>
                  <ToneTag tone={item.status === "ok" ? "ok" : item.status === "blocked" ? "danger" : "warn"}>
                    {item.status}
                  </ToneTag>
                </div>
                <p className="muted">
                  {item.evidence_type} · {item.source_id}
                  {item.evidence_date ? ` · ${item.evidence_date}` : ""}
                  {item.value_display
                    ? ` · 值 ${item.value_display}`
                    : item.value
                      ? ` · 值 ${formatScaled(item.value)}${item.unit ? ` ${unitLabel(item.unit)}` : ""}`
                      : ""}
                </p>
                <p className="strategy-evidence-links">
                  {href ? <a href={href}>打开对应页面</a> : <span className="muted">无页面深链</span>}
                  <code>{item.api_path}</code>
                  <span className="muted">口径版本 {item.definition_version}</span>
                </p>
              </li>
            );
          })}
        </ul>
      </DialogContent>
    </Dialog>
  );
}

/** 证据按钮的本地开关（列表里每条结果一个）。 */
export function useEvidenceToggle(): {
  openFor: string | null;
  open: (resultId: string) => void;
  close: () => void;
} {
  const [openFor, setOpenFor] = useState<string | null>(null);
  return {
    openFor,
    open: (resultId: string) => setOpenFor(resultId),
    close: () => setOpenFor(null),
  };
}
