import { useState, type ReactElement } from "react";
import { Link, useOutletContext, useSearchParams } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { isApiProblemError, newIdempotencyKey } from "@sa/api-client";
import type { StrategyEvalRun } from "@sa/api-client";
import { api } from "../../client";
import { queryKeys } from "../../data/queryClient";
import { currentDate, currentYearToken } from "../../lib/date";
import { formatDateTime } from "../../lib/datetime";
import { ProblemView } from "../../ui/Problem";
import { toast } from "../../ui/Toast";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { CANCEL_REQUESTED_COPY, evalStatusLabel, summaryNumber } from "./format";
import { ToneTag } from "./shared";
import type { StrategyOutletContext } from "./StrategyLayout";
import "./strategies.css";

const TERMINAL = new Set(["succeeded", "failed", "cancelled"]);

/** 评估列表（/strategies/:id/evaluations）：新建、状态、N/M、覆盖、取消。 */
export function StrategyEvaluations(): ReactElement {
  const { strategyId, detail, archived } = useOutletContext<StrategyOutletContext>();
  const queryClient = useQueryClient();
  const [searchParams] = useSearchParams();
  const [start, setStart] = useState(
    searchParams.get("period_start") || `${currentYearToken()}-01-01`,
  );
  const [end, setEnd] = useState(searchParams.get("period_end") || currentDate());
  const [force, setForce] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [actionError, setActionError] = useState<unknown>(null);
  const [cancelling, setCancelling] = useState<string | null>(null);

  const runsQuery = useQuery({
    queryKey: queryKeys.strategyEvaluations(strategyId, 50),
    queryFn: () => api.strategyEvaluations.list({ strategy_id: strategyId, limit: 50 }),
    refetchInterval: (query) => {
      const items = query.state.data?.items ?? [];
      return items.some((item) => !TERMINAL.has(item.status)) ? 5000 : false;
    },
  });

  async function createEvaluation(): Promise<void> {
    setSubmitting(true);
    setActionError(null);
    try {
      const accepted = await api.strategyEvaluations.create(
        { strategy_id: strategyId, period_start: start, period_end: end, force },
        newIdempotencyKey(),
      );
      await queryClient.invalidateQueries({ queryKey: ["strategies"] });
      toast.success(accepted.reused ? "命中同输入评估，已复用历史结果" : "评估已入队");
    } catch (err) {
      setActionError(err);
      if (isApiProblemError(err) && err.code === "STRATEGY_EVAL_NOT_READY") {
        toast.error("评估未就绪：需要激活策略、至少 1 条已确认规则且资产已构建");
      } else if (isApiProblemError(err) && (err.code === "STRATEGY_EVAL_IN_PROGRESS" || err.code === "JOB_ALREADY_RUNNING")) {
        toast.error("已有评估在途，请等待完成或取消");
      }
    } finally {
      setSubmitting(false);
    }
  }

  async function cancel(run: StrategyEvalRun): Promise<void> {
    setCancelling(run.run_id);
    setActionError(null);
    try {
      await api.strategyEvaluations.cancel(run.run_id, newIdempotencyKey());
      toast.success("已请求取消评估");
      await queryClient.invalidateQueries({ queryKey: ["strategies"] });
    } catch (err) {
      setActionError(err);
    } finally {
      setCancelling(null);
    }
  }

  const runs = runsQuery.data?.items ?? [];

  return (
    <div className="strategy-stack">
      <div className="strategy-section-head">
        <h2>评估</h2>
        <p className="muted">
          规则集版本 {detail.current_version_no}；同输入已成功的评估会直接复用（`reused=true`），强制重跑才会新建 run。
        </p>
      </div>

      <section className="strategy-card" aria-label="新建评估">
        <h3>新建评估</h3>
        <div className="strategy-form-row">
          <label className="strategy-field">
            <span>开始日期</span>
            <Input aria-label="开始日期" type="date" value={start} onChange={(event) => setStart(event.target.value)} />
          </label>
          <label className="strategy-field">
            <span>结束日期</span>
            <Input aria-label="结束日期" type="date" value={end} onChange={(event) => setEnd(event.target.value)} />
          </label>
          <label className="strategy-inline strategy-check">
            <input type="checkbox" checked={force} onChange={(event) => setForce(event.target.checked)} />
            强制重跑（忽略同输入复用）
          </label>
          <Button
            type="button"
            loading={submitting}
            disabled={archived || !start || !end}
            onClick={() => void createEvaluation()}
          >
            创建评估
          </Button>
        </div>
        {archived ? <p className="muted">已归档策略不能创建评估。</p> : null}
        <p className="muted">
          前置校验：文档已激活、至少 1 条已确认规则、资产（P0）已构建；不满足时后端返回 409 `STRATEGY_EVAL_NOT_READY`。
        </p>
      </section>

      <ProblemView error={actionError} />
      <ProblemView error={runsQuery.error} onRetry={() => void runsQuery.refetch()} />

      <table className="strategy-table">
        <caption className="strategy-table-caption">评估列表</caption>
        <thead>
          <tr>
            <th scope="col">期间</th>
            <th scope="col">状态</th>
            <th scope="col">N / M</th>
            <th scope="col">规则覆盖</th>
            <th scope="col">数据覆盖</th>
            <th scope="col">创建时间</th>
            <th scope="col">操作</th>
          </tr>
        </thead>
        <tbody>
          {runs.map((run) => (
            <tr key={run.run_id}>
              <th scope="row">
                <Link to={`/strategies/${strategyId}/evaluations/${run.run_id}`}>
                  {run.period_start} ~ {run.period_end}
                </Link>
              </th>
              <td>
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
                {run.cancel_requested && !TERMINAL.has(run.status) ? (
                  <span className="muted">取消中：{CANCEL_REQUESTED_COPY}</span>
                ) : null}
              </td>
              <td>
                {summaryNumber(run, "N") ?? "—"} / {summaryNumber(run, "M") ?? "—"}
              </td>
              <td>{summaryNumber(run, "rule_coverage") ?? "—"}%</td>
              <td>{summaryNumber(run, "data_coverage") ?? "—"}%</td>
              <td>{formatDateTime(run.created_at)}</td>
              <td>
                <Link className="btn-text" to={`/strategies/${strategyId}/evaluations/${run.run_id}`}>
                  报告
                </Link>
                {!TERMINAL.has(run.status) ? (
                  <Button
                    type="button"
                    variant="secondary"
                    loading={cancelling === run.run_id}
                    disabled={run.cancel_requested}
                    onClick={() => void cancel(run)}
                  >
                    {run.cancel_requested ? "已提交取消请求" : "取消"}
                  </Button>
                ) : null}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {!runsQuery.isLoading && runs.length === 0 ? (
        <p className="muted">还没有评估记录。</p>
      ) : null}
    </div>
  );
}
