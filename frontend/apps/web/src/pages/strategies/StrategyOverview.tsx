import { useState, type ReactElement } from "react";
import { Link, useOutletContext } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { newIdempotencyKey } from "@sa/api-client";
import type { StrategyRuleStatus } from "@sa/api-client";
import { api } from "../../client";
import { queryKeys } from "../../data/queryClient";
import { FromNow } from "../../ui/FromNow";
import { JobProgress } from "../../ui/JobProgress";
import { toast } from "../../ui/Toast";
import { Button } from "@/components/ui/button";
import { CardHelp } from "./CardHelp";
import {
  evalStatusLabel,
  extractionStatusLabel,
  summaryNumber,
} from "./format";
import { ExtractionResultPanel, RuleStatusTag, StrategyDisclaimer, StrategyProblemView, ToneTag } from "./shared";
import type { StrategyOutletContext } from "./StrategyLayout";
import "./strategies.css";

/** 概览：当前版本、抽取状态、规则计数、最近评估。 */
export function StrategyOverview(): ReactElement {
  const { strategyId, detail, refresh, archived } = useOutletContext<StrategyOutletContext>();
  const [jobId, setJobId] = useState<string | null>(null);
  const [jobRunning, setJobRunning] = useState(false);
  const [revealSignal, setRevealSignal] = useState(0);
  const [extractError, setExtractError] = useState<unknown>(null);
  const [submitting, setSubmitting] = useState(false);

  const evaluationsQuery = useQuery({
    queryKey: queryKeys.strategyEvaluations(strategyId, 3),
    queryFn: () => api.strategyEvaluations.list({ strategy_id: strategyId, limit: 3 }),
  });

  const current = detail.current_version;
  const latestRun = evaluationsQuery.data?.items?.[0];

  // 当前版本口径：`detail.rule_counts` 是跨版本聚合，新建版本后会把旧版本的确认数带进来。
  const currentRulesQuery = useQuery({
    queryKey: queryKeys.strategyRules(strategyId, "", detail.current_version_id ?? ""),
    queryFn: () =>
      api.strategies.rules(strategyId, {
        version_id: detail.current_version_id ?? undefined,
        limit: 200,
      }),
    enabled: Boolean(detail.current_version_id),
  });
  const versionRules = currentRulesQuery.data?.items ?? [];
  const counts: Record<StrategyRuleStatus, number> = {
    draft: 0,
    confirmed: 0,
    rejected: 0,
    superseded: 0,
  };
  for (const rule of versionRules) counts[rule.status] += 1;

  async function extract(): Promise<void> {
    if (!detail.current_version_id) {
      setExtractError(new Error("当前版本不存在，无法抽取"));
      return;
    }
    setSubmitting(true);
    setExtractError(null);
    try {
      const accepted = await api.strategies.extract(
        strategyId,
        detail.current_version_id,
        newIdempotencyKey(),
      );
      setJobId(accepted.job_id);
      setJobRunning(true);
      setRevealSignal((value) => value + 1);
      toast.success("已提交规则抽取任务");
      // 立刻回读详情：让 extraction_status 变成 pending，按钮在任务期禁用，避免重复入队 409。
      await refresh();
    } catch (err) {
      setExtractError(err);
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <div className="strategy-stack">
      <StrategyDisclaimer />
      <StrategyProblemView error={extractError} />

      <section className="strategy-card" aria-label="当前版本">
        <div className="strategy-card-head">
          <h2>当前版本</h2>
          {current ? (
            <ToneTag tone={current.extraction_status === "failed" ? "danger" : current.extraction_status === "succeeded" ? "ok" : "muted"}>
              {extractionStatusLabel(current.extraction_status)}
            </ToneTag>
          ) : null}
          <CardHelp page="概览" card="当前版本" corner />
        </div>
        {current ? (
          <>
            <dl className="strategy-dl">
              <div>
                <dt>版本号</dt>
                <dd>v{current.version_no}</dd>
              </div>
              <div>
                <dt>正文大小</dt>
                <dd>{current.content_bytes} 字节</dd>
              </div>
              <div>
                <dt>正文哈希</dt>
                <dd>
                  <code>{current.content_sha256.slice(0, 16)}…</code>
                </dd>
              </div>
              <div>
                <dt>更新时间</dt>
                <dd>
                  <FromNow value={current.created_at} />
                </dd>
              </div>
              {current.change_note ? (
                <div>
                  <dt>变更说明</dt>
                  <dd>{current.change_note}</dd>
                </div>
              ) : null}
            </dl>
            <div className="strategy-actions">
              <Link className="btn btn-ghost" to={`/strategies/${strategyId}/edit`}>
                查看/编辑正文
              </Link>
              {!archived ? (
                <Button
                  type="button"
                  loading={submitting}
                  disabled={current.extraction_status === "pending" || jobRunning}
                  onClick={() => void extract()}
                >
                  {current.extraction_status === "pending" || jobRunning ? "抽取中…" : "抽取规则"}
                </Button>
              ) : null}
            </div>
            {jobId ? (
              <JobProgress
                jobId={jobId}
                scope="extraction"
                onDone={(status) => {
                  setJobRunning(false);
                  if (status === "succeeded") {
                    toast.success("规则抽取完成，请逐条确认");
                    void refresh();
                  } else if (status === "failed") {
                    toast.error("规则抽取失败；版本状态会标记 failed，可重试");
                    void refresh();
                  }
                }}
              />
            ) : null}
            <ExtractionResultPanel version={current} revealSignal={revealSignal} />
          </>
        ) : (
          <p className="muted">还没有正文版本。</p>
        )}
      </section>

      <section className="strategy-card" aria-label="规则状态">
        <div className="strategy-card-head">
          <h2>规则状态 · 当前版本 v{detail.current_version_no}</h2>
          <Link to={`/strategies/${strategyId}/rules`}>规则审核</Link>
          <CardHelp page="概览" card="规则状态" corner />
        </div>
        <StrategyProblemView error={currentRulesQuery.error} onRetry={() => void currentRulesQuery.refetch()} />
        {currentRulesQuery.isLoading ? <p className="muted">加载当前版本规则…</p> : null}
        {!currentRulesQuery.isLoading && !currentRulesQuery.isError && versionRules.length === 0 ? (
          <div className="strategy-note">
            当前版本还没有规则：先保存正文并「抽取规则」，或直接手工创建；确认至少 1 条规则后才能激活与评估。
            <div className="strategy-actions">
              <Link className="btn btn-ghost" to={`/strategies/${strategyId}/edit`}>
                去写正文/抽取
              </Link>
              <Link className="btn btn-ghost" to={`/strategies/${strategyId}/rules`}>
                去手工创建
              </Link>
            </div>
          </div>
        ) : null}
        {!currentRulesQuery.isLoading && !currentRulesQuery.isError ? (
          <div className="strategy-kpis">
            <div className="strategy-kpi">
              <span className="strategy-kpi-label">已确认</span>
              <strong>{counts.confirmed}</strong>
              <RuleStatusTag status="confirmed" />
            </div>
            <div className="strategy-kpi">
              <span className="strategy-kpi-label">待确认</span>
              <strong>{counts.draft}</strong>
              <RuleStatusTag status="draft" />
            </div>
            <div className="strategy-kpi">
              <span className="strategy-kpi-label">已拒绝</span>
              <strong>{counts.rejected}</strong>
              <RuleStatusTag status="rejected" />
            </div>
            <div className="strategy-kpi">
              <span className="strategy-kpi-label">已替代</span>
              <strong>{counts.superseded}</strong>
              <RuleStatusTag status="superseded" />
            </div>
          </div>
        ) : null}
        <p className="muted">
          仅统计当前版本 v{detail.current_version_no}；历史版本的规则不计入。未确认的规则不会进入评估；
          重抽取后内容变化的已确认规则需要重新确认。
        </p>
      </section>

      <section className="strategy-card" aria-label="最近评估">
        <div className="strategy-card-head">
          <h2>最近评估</h2>
          <Link to={`/strategies/${strategyId}/evaluations`}>全部评估</Link>
          <CardHelp page="概览" card="最近评估" corner />
        </div>
        <StrategyProblemView error={evaluationsQuery.error} onRetry={() => void evaluationsQuery.refetch()} />
        {!currentRulesQuery.isLoading && !currentRulesQuery.isError && counts.confirmed === 0 ? (
          <p className="strategy-note">
            当前版本没有已确认规则，发起评估会被后端拒绝（409 `STRATEGY_EVAL_NOT_READY`）。
            <Link to={`/strategies/${strategyId}/rules`}>先去确认规则</Link>
          </p>
        ) : null}
        {evaluationsQuery.isLoading ? <p className="muted">加载评估…</p> : null}
        {evaluationsQuery.data && (evaluationsQuery.data.items ?? []).length === 0 ? (
          <p className="muted">还没有评估；确认至少 1 条规则并激活策略后可以发起评估。</p>
        ) : null}
        {latestRun ? (
          <div className="strategy-eval-summary">
            <p>
              {latestRun.period_start} ~ {latestRun.period_end} · {evalStatusLabel(latestRun.status)} · 引擎{" "}
              <code>{latestRun.engine_version}</code>
            </p>
            <div className="strategy-kpis">
              <div className="strategy-kpi">
                <span className="strategy-kpi-label">
                  规则符合（N/M）
                  <CardHelp page="概览" card="N / M" />
                </span>
                <strong>
                  {summaryNumber(latestRun, "N") ?? "—"} / {summaryNumber(latestRun, "M") ?? "—"}
                </strong>
                <span className="muted">N 符合 / M 可判定</span>
              </div>
              <div className="strategy-kpi">
                <span className="strategy-kpi-label">
                  规则覆盖
                  <CardHelp page="概览" card="规则覆盖" />
                </span>
                <strong>{summaryNumber(latestRun, "rule_coverage") ?? "—"}%</strong>
                <span className="muted">M / 已确认规则</span>
              </div>
              <div className="strategy-kpi">
                <span className="strategy-kpi-label">
                  数据覆盖
                  <CardHelp page="概览" card="数据覆盖" />
                </span>
                <strong>{summaryNumber(latestRun, "data_coverage") ?? "—"}%</strong>
                <span className="muted">sample_n / applicable_n</span>
              </div>
            </div>
            <Link className="btn" to={`/strategies/${strategyId}/evaluations/${latestRun.run_id}`}>
              打开报告
            </Link>
          </div>
        ) : null}
      </section>
    </div>
  );
}
