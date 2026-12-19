import { useState, type ReactElement } from "react";
import { Link, useOutletContext, useParams } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { newIdempotencyKey } from "@sa/api-client";
import { api } from "../../client";
import { queryKeys } from "../../data/queryClient";
import { ProblemView } from "../../ui/Problem";
import { toast } from "../../ui/Toast";
import { Button } from "@/components/ui/button";
import { CardHelp } from "./CardHelp";
import {
  CANCEL_REQUESTED_COPY,
  evalStatusLabel,
  evidenceLink,
  missingCodeLabel,
  summaryNumber,
  verdictLabel,
} from "./format";
import {
  EvidenceDialog,
  RuleTypeLabel,
  ScaledText,
  StrategyMarkdown,
  ToneTag,
  VerdictTag,
  useEvidenceToggle,
} from "./shared";
import type { StrategyOutletContext } from "./StrategyLayout";
import "./strategies.css";

const VERDICT_TABS = [
  { value: "", label: "全部" },
  { value: "violation", label: "违背" },
  { value: "pass", label: "符合" },
  { value: "insufficient", label: "样本不足" },
  { value: "not_applicable", label: "不适用" },
];

/** 评估报告（/strategies/:id/evaluations/:runId）：结论条 + 规则明细 + 证据。 */
export function StrategyEvaluationReport(): ReactElement {
  const { strategyId, detail, archived } = useOutletContext<StrategyOutletContext>();
  const { runId = "" } = useParams();
  const queryClient = useQueryClient();
  const [verdict, setVerdict] = useState("");
  const [cancelling, setCancelling] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const evidence = useEvidenceToggle();

  const runQuery = useQuery({
    queryKey: queryKeys.strategyEvaluation(runId),
    queryFn: () => api.strategyEvaluations.get(runId),
    enabled: Boolean(runId),
    refetchInterval: (query) => {
      const status = query.state.data?.status;
      return status === "queued" || status === "running" ? 5000 : false;
    },
  });
  const resultsQuery = useQuery({
    queryKey: queryKeys.strategyEvalResults(runId, verdict),
    queryFn: () => api.strategyEvaluations.results(runId, { verdict: verdict || undefined, limit: 200 }),
    enabled: Boolean(runId),
  });
  const rulesQuery = useQuery({
    queryKey: queryKeys.strategyRules(strategyId, ""),
    queryFn: () => api.strategies.rules(strategyId, { limit: 200 }),
    enabled: Boolean(strategyId),
  });
  const featuresQuery = useQuery({
    queryKey: queryKeys.strategyFeatures(),
    queryFn: () => api.features.catalog(),
    staleTime: 10 * 60_000,
  });

  const run = runQuery.data;
  const ruleById = new Map((rulesQuery.data?.items ?? []).map((rule) => [rule.rule_id, rule]));
  const results = resultsQuery.data?.items ?? [];
  const evidenceResult = evidence.openFor
    ? results.find((item) => item.result_id === evidence.openFor)
    : undefined;
  const evidenceRule = evidenceResult ? ruleById.get(evidenceResult.rule_id) : undefined;
  const M = run ? summaryNumber(run, "M") : undefined;
  const dataCoverage = run ? summaryNumber(run, "data_coverage") : undefined;
  // 是否可出总体结论由后端 `overall_available` 决定（阈值在后端常量里），前端不重复判定。
  const overallReady = run?.summary?.["overall_available"] === true;

  async function cancel(): Promise<void> {
    if (!run) return;
    setCancelling(true);
    setError(null);
    try {
      await api.strategyEvaluations.cancel(run.run_id, newIdempotencyKey());
      toast.success("已请求取消评估");
      await queryClient.invalidateQueries({ queryKey: ["strategies"] });
    } catch (err) {
      setError(err);
    } finally {
      setCancelling(false);
    }
  }

  if (!run) {
    return (
      <div className="strategy-stack">
        <ProblemView error={runQuery.error} onRetry={() => void runQuery.refetch()} />
        {runQuery.isLoading ? <p className="muted">加载评估…</p> : null}
        <Link to={`/strategies/${strategyId}/evaluations`}>返回评估列表</Link>
      </div>
    );
  }

  return (
    <div className="strategy-stack">
      <div className="strategy-section-head">
        <div>
          <h2>
            评估报告 · {run.period_start} ~ {run.period_end}
          </h2>
          <p className="muted">
            {detail.title} · 引擎 <code>{run.engine_version}</code> · 特征 <code>{run.features_version}</code> ·
            inputs_hash <code>{run.inputs_hash.slice(0, 12)}…</code>
          </p>
        </div>
        <div className="strategy-actions">
          <ToneTag
            tone={
              run.status === "succeeded"
                ? "ok"
                : run.status === "failed"
                  ? "danger"
                  : run.status === "cancelled"
                    ? "muted"
                    : "warn"
            }
          >
            {evalStatusLabel(run.status)}
          </ToneTag>
          {run.status === "queued" || run.status === "running" ? (
            <Button
              type="button"
              variant="secondary"
              loading={cancelling}
              disabled={run.cancel_requested}
              onClick={() => void cancel()}
            >
              {run.cancel_requested ? "已提交取消请求" : "取消评估"}
            </Button>
          ) : null}
          <Link className="btn btn-ghost" to={`/strategies/${strategyId}/evaluations`}>
            返回列表
          </Link>
        </div>
      </div>

      <ProblemView error={error} />
      <ProblemView error={runQuery.error} onRetry={() => void runQuery.refetch()} />

      {run.cancel_requested && run.status !== "succeeded" && run.status !== "failed" && run.status !== "cancelled" ? (
        <p className="strategy-note">{CANCEL_REQUESTED_COPY}</p>
      ) : null}

      {run.status === "failed" ? (
        <section className="strategy-card" aria-label="失败原因">
          <h3>评估失败</h3>
          <p>
            错误码：<code>{run.error_code ?? "—"}</code>
          </p>
          {run.error_detail ? <p className="muted">{run.error_detail}</p> : null}
          <p className="muted">失败不会写入结果；修正数据或规则后可在评估列表重新创建。</p>
        </section>
      ) : null}

      {run.status === "cancelled" ? (
        <p className="strategy-note">已取消：未提交的结果不会写入，可重新创建评估。</p>
      ) : null}

      <section className="strategy-card" aria-label="结论条">
        <div className="strategy-card-head">
          <h3>结论</h3>
          <span className="muted">只描述符合/违背与样本，不输出买卖建议</span>
          <CardHelp page="评估报告" card="结论" corner />
        </div>
        {overallReady ? (
          <p className="strategy-conclusion">
            <strong>
              {summaryNumber(run, "N") ?? "—"}/{M ?? "—"}
            </strong>{" "}
            条可判定规则符合；规则覆盖 {summaryNumber(run, "rule_coverage") ?? "—"}
            {summaryNumber(run, "rule_coverage") === undefined ? "" : "%"}，数据覆盖 {dataCoverage ?? "—"}
            {dataCoverage === undefined ? "" : "%"}。
          </p>
        ) : (
          <p className="strategy-conclusion">
            暂不出总体符合度：后端判定当前可判定规则与数据覆盖还不足以支撑总体结论（当前 M=
            {M ?? "—"}，数据覆盖 {dataCoverage ?? "—"}
            {dataCoverage === undefined ? "" : "%"}）。
          </p>
        )}
        <div className="strategy-kpis">
          <div className="strategy-kpi">
            <span className="strategy-kpi-label">
              规则总数
              <CardHelp page="评估报告" card="规则总数" />
            </span>
            <strong>{summaryNumber(run, "rules_total") ?? "—"}</strong>
            <span className="muted">评估写入的结果行（含不足/不适用）</span>
          </div>
          <div className="strategy-kpi">
            <span className="strategy-kpi-label">
              符合
              <CardHelp page="评估报告" card="符合" />
            </span>
            <strong>{summaryNumber(run, "pass") ?? "—"}</strong>
          </div>
          <div className="strategy-kpi">
            <span className="strategy-kpi-label">
              违背
              <CardHelp page="评估报告" card="违背" />
            </span>
            <strong>{summaryNumber(run, "violation") ?? "—"}</strong>
          </div>
          <div className="strategy-kpi">
            <span className="strategy-kpi-label">
              样本不足
              <CardHelp page="评估报告" card="样本不足" />
            </span>
            <strong>{summaryNumber(run, "insufficient") ?? "—"}</strong>
          </div>
          <div className="strategy-kpi">
            <span className="strategy-kpi-label">
              不适用
              <CardHelp page="评估报告" card="不适用" />
            </span>
            <strong>{summaryNumber(run, "not_applicable") ?? "—"}</strong>
          </div>
          <div className="strategy-kpi">
            <span className="strategy-kpi-label">
              样本 / 可判定
              <CardHelp page="评估报告" card="样本 / 可判定" />
            </span>
            <strong>
              {summaryNumber(run, "sample_n") ?? "—"} / {summaryNumber(run, "applicable_n") ?? "—"}
            </strong>
          </div>
        </div>
        <p className="muted">
          N = 符合规则数，M = 符合 + 违背的可判定规则数；覆盖率均为后端整数百分比，前端不做二次计算。
        </p>
      </section>

      <div className="strategy-section-head">
        <h3>
          规则明细
          <CardHelp page="评估报告" card="规则明细" />
        </h3>
        <div className="strategy-toggle" role="group" aria-label="判定筛选">
          {VERDICT_TABS.map((tab) => (
            <button
              key={tab.value || "all"}
              type="button"
              className={verdict === tab.value ? "is-active" : ""}
              aria-pressed={verdict === tab.value}
              onClick={() => setVerdict(tab.value)}
            >
              {tab.label}
            </button>
          ))}
        </div>
      </div>

      <ProblemView error={resultsQuery.error} onRetry={() => void resultsQuery.refetch()} />
      {resultsQuery.isLoading ? <p className="muted">加载结果…</p> : null}
      {!resultsQuery.isLoading && results.length === 0 ? (
        <p className="muted">没有符合当前筛选的结果；若评估仍在进行，结果会在完成后写入。</p>
      ) : null}

      <ul className="strategy-result-list">
        {results.map((result) => {
          const rule = ruleById.get(result.rule_id);
          return (
            <li key={result.result_id} className="strategy-result-card">
              <div className="strategy-card-head">
                <div>
                  <h4>
                    {rule ? (
                      <RuleTypeLabel catalog={featuresQuery.data} ruleType={rule.rule_type} />
                    ) : (
                      <code>{result.rule_id}</code>
                    )}
                  </h4>
                  <p className="muted">
                    规则键 <code>{rule?.rule_key ?? "—"}</code> · 判定 {verdictLabel(result.verdict)}
                  </p>
                </div>
                <div className="strategy-actions">
                  <VerdictTag verdict={result.verdict} />
                  <Button
                    type="button"
                    variant="secondary"
                    onClick={() => evidence.open(result.result_id)}
                  >
                    证据
                  </Button>
                  <CardHelp page="评估报告" card="证据" />
                </div>
              </div>
              <dl className="strategy-dl">
                <div>
                  <dt>实测</dt>
                  <dd>
                    <ScaledText value={result.measured} unit={rule?.unit} />
                  </dd>
                </div>
                <div>
                  <dt>阈值</dt>
                  <dd>
                    <ScaledText value={result.threshold} unit={rule?.unit} />
                    {result.threshold_max ? (
                      <>
                        {" ~ "}
                        <ScaledText value={result.threshold_max} unit={rule?.unit} />
                      </>
                    ) : null}
                  </dd>
                </div>
                <div>
                  <dt>样本</dt>
                  <dd>
                    {result.sample_n} / {result.applicable_n}（下限 {result.sample_min}）
                  </dd>
                </div>
                <div>
                  <dt>缺失</dt>
                  <dd>
                    {result.missing.length === 0
                      ? "—"
                      : result.missing
                          .map((item) => {
                            const code = typeof item["code"] === "string" ? item["code"] : "UNKNOWN";
                            const count = item["count"];
                            return `${missingCodeLabel(code)}${typeof count === "number" ? ` ×${count}` : ""}`;
                          })
                          .join("；")}
                  </dd>
                </div>
              </dl>
              {result.explanation_md ? <StrategyMarkdown content={result.explanation_md} /> : null}
            </li>
          );
        })}
      </ul>

      {evidence.openFor ? (
        <EvidenceDialog
          open
          onOpenChange={(open) => (open ? null : evidence.close())}
          runId={run.run_id}
          resultId={evidence.openFor}
          title={evidenceRule ? `规则 ${evidenceRule.rule_key}` : evidence.openFor}
          evidenceLink={evidenceLink}
        />
      ) : null}

      {archived ? <p className="muted">策略已归档；报告只读。</p> : null}
    </div>
  );
}
