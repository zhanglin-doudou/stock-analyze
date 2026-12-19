import { useMemo, useState, type ReactElement } from "react";
import { useSearchParams } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import type { ComparisonSide } from "@sa/api-client";
import { api } from "../../client";
import { queryKeys } from "../../data/queryClient";
import { currentDate, currentYearToken } from "../../lib/date";
import { Button } from "@/components/ui/button";
import { CardHelp } from "./CardHelp";
import { Input } from "@/components/ui/input";
import { sideStatusLabel } from "./format";
import { ScaledText, StrategyDisclaimer, StrategyProblemView, ToneTag, VerdictTag } from "./shared";
import "./strategies.css";

type ComparisonParams = {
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
};

function SideCell({ side }: { side: ComparisonSide }): ReactElement {
  return (
    <div className="strategy-side">
      <div className="strategy-actions">
        {side.verdict ? <VerdictTag verdict={side.verdict} /> : <ToneTag tone="muted">无判定</ToneTag>}
        <span className="muted">{sideStatusLabel(side)}</span>
      </div>
      <p>
        实测 <ScaledText value={side.measured} />
        {side.threshold ? (
          <>
            {" "}
            / 阈值 <ScaledText value={side.threshold} />
            {side.threshold_max ? (
              <>
                {" ~ "}
                <ScaledText value={side.threshold_max} />
              </>
            ) : null}
          </>
        ) : null}
      </p>
      <p className="muted">
        样本 {side.sample_n ?? "—"} / {side.applicable_n ?? "—"} · 数据覆盖{" "}
        {side.data_coverage === null || side.data_coverage === undefined
          ? "—"
          : `${side.data_coverage}%`}
      </p>
      {side.rule_params ? (
        <p className="muted">
          参数 {Object.entries(side.rule_params).map(([key, value]) => `${key}=${String(value)}`).join("，")}
        </p>
      ) : null}
    </div>
  );
}

/** 版本号必须是正整数；空白/0/小数/非数字视为未选择，避免 `+""` 退化成 0。 */
function parseVersionNo(text: string): number | null {
  const trimmed = text.trim();
  if (!/^\d+$/.test(trimmed)) return null;
  const value = +trimmed;
  return value >= 1 ? value : null;
}

/** 对比（/strategies/compare）：声明 vs 实际、期间 A/B、版本 A/B。 */
export function StrategyCompare(): ReactElement {
  const [searchParams] = useSearchParams();
  const initialStrategy = searchParams.get("strategy_id") ?? "";
  const [strategyId, setStrategyId] = useState(initialStrategy);
  const [mode, setMode] = useState<"declared" | "period" | "version">("declared");
  const [runId, setRunId] = useState("");
  const [periodAStart, setPeriodAStart] = useState(`${currentYearToken()}-01-01`);
  const [periodAEnd, setPeriodAEnd] = useState(currentDate());
  const [periodBStart, setPeriodBStart] = useState("");
  const [periodBEnd, setPeriodBEnd] = useState("");
  const [periodStart, setPeriodStart] = useState(`${currentYearToken()}-01-01`);
  const [periodEnd, setPeriodEnd] = useState(currentDate());
  const [versionA, setVersionA] = useState("");
  const [versionB, setVersionB] = useState("");
  const [params, setParams] = useState<ComparisonParams | null>(null);
  const [formError, setFormError] = useState<string | null>(null);

  /** 任一条件变化都清掉旧结果与旧校验错误，避免新表单下残留上一次对比。 */
  function resetResult(): void {
    setParams(null);
    setFormError(null);
  }

  const strategiesQuery = useQuery({
    queryKey: queryKeys.strategies("", "", 100),
    queryFn: () => api.strategies.list({ limit: 100 }),
  });
  const runsQuery = useQuery({
    queryKey: queryKeys.strategyEvaluations(strategyId, 50),
    queryFn: () => api.strategyEvaluations.list({ strategy_id: strategyId, limit: 50 }),
    enabled: Boolean(strategyId),
  });
  const versionsQuery = useQuery({
    queryKey: queryKeys.strategyVersions(strategyId, ""),
    queryFn: () => api.strategies.versions(strategyId, { limit: 200 }),
    enabled: Boolean(strategyId),
  });

  const comparisonQuery = useQuery({
    queryKey: queryKeys.strategyComparison(params ?? {}),
    queryFn: () => api.strategyComparisons.get(params as ComparisonParams),
    enabled: params != null,
  });

  const succeededRuns = useMemo(
    () => (runsQuery.data?.items ?? []).filter((run) => run.status === "succeeded"),
    [runsQuery.data],
  );

  function submit(): void {
    // 校验前先清旧结果：校验失败时不能继续展示上一次的对比。
    setParams(null);
    setFormError(null);
    if (!strategyId) {
      setFormError("请选择策略");
      return;
    }
    if (mode === "declared") {
      if (!runId) {
        setFormError("声明 vs 实际需要选择一次已完成的评估");
        return;
      }
      setParams({ strategy_id: strategyId, mode, run_id: runId });
      return;
    }
    if (mode === "period") {
      if (!periodAStart || !periodAEnd || !periodBStart || !periodBEnd) {
        setFormError("期间 A/B 都需要开始与结束日期");
        return;
      }
      setParams({
        strategy_id: strategyId,
        mode,
        period_a_start: periodAStart,
        period_a_end: periodAEnd,
        period_b_start: periodBStart,
        period_b_end: periodBEnd,
      });
      return;
    }
    const versionNoA = parseVersionNo(versionA);
    const versionNoB = parseVersionNo(versionB);
    if (versionNoA === null || versionNoB === null) {
      setFormError("版本 A/B 需要选择正整数版本号");
      return;
    }
    if (!periodStart || !periodEnd) {
      setFormError("版本对比需要公共期间");
      return;
    }
    setParams({
      strategy_id: strategyId,
      mode,
      version_a: versionNoA,
      version_b: versionNoB,
      period_start: periodStart,
      period_end: periodEnd,
    });
  }

  const result = comparisonQuery.data;
  const caliberDiff = result?.caliber_diff ?? [];
  const comparisonItems = result?.items ?? [];

  return (
    <div className="strategy-page">
      <header className="strategy-head">
        <div>
          <h1>策略对比</h1>
          <p className="muted">先看口径差异，再看差异；样本不足只标 insufficient，不出「变好/变差」结论。</p>
        </div>
      </header>
      <StrategyDisclaimer />

      <section className="strategy-card" aria-label="对比条件">
        <div className="strategy-card-head">
          <h2>对比条件</h2>
          <CardHelp page="对比" card="对比条件" corner />
        </div>
        <div className="strategy-form-row">
          <label className="strategy-field strategy-field-grow">
            <span>策略</span>
            <select
              className="strategy-select"
              aria-label="策略"
              value={strategyId}
              onChange={(event) => {
                setStrategyId(event.target.value);
                setRunId("");
                setVersionA("");
                setVersionB("");
                resetResult();
              }}
            >
              <option value="">请选择</option>
              {(strategiesQuery.data?.items ?? []).map((item) => (
                <option key={item.strategy_id} value={item.strategy_id}>
                  {item.title}
                </option>
              ))}
            </select>
          </label>
          <div className="strategy-field">
            <span>
              对比模式
              <CardHelp
                page="对比"
                card={mode === "declared" ? "声明 vs 实际" : mode === "period" ? "期间 A/B" : "版本 A/B"}
              />
            </span>
            <select
              className="strategy-select"
              aria-label="对比模式"
              value={mode}
              onChange={(event) => {
                setMode(event.target.value as "declared" | "period" | "version");
                resetResult();
              }}
            >
              <option value="declared">声明 vs 实际</option>
              <option value="period">期间 A/B</option>
              <option value="version">版本 A/B</option>
            </select>
          </div>
        </div>

        {mode === "declared" ? (
          <label className="strategy-field">
            <span>评估（已完成）</span>
            <select
              className="strategy-select"
              aria-label="评估"
              value={runId}
              onChange={(event) => {
                setRunId(event.target.value);
                resetResult();
              }}
            >
              <option value="">请选择</option>
              {succeededRuns.map((run) => (
                <option key={run.run_id} value={run.run_id}>
                  {run.period_start} ~ {run.period_end}
                </option>
              ))}
            </select>
          </label>
        ) : null}

        {mode === "period" ? (
          <div className="strategy-form-row">
            <label className="strategy-field">
              <span>期间 A 开始</span>
              <Input
                aria-label="期间 A 开始"
                type="date"
                value={periodAStart}
                onChange={(e) => {
                  setPeriodAStart(e.target.value);
                  resetResult();
                }}
              />
            </label>
            <label className="strategy-field">
              <span>期间 A 结束</span>
              <Input
                aria-label="期间 A 结束"
                type="date"
                value={periodAEnd}
                onChange={(e) => {
                  setPeriodAEnd(e.target.value);
                  resetResult();
                }}
              />
            </label>
            <label className="strategy-field">
              <span>期间 B 开始</span>
              <Input
                aria-label="期间 B 开始"
                type="date"
                value={periodBStart}
                onChange={(e) => {
                  setPeriodBStart(e.target.value);
                  resetResult();
                }}
              />
            </label>
            <label className="strategy-field">
              <span>期间 B 结束</span>
              <Input
                aria-label="期间 B 结束"
                type="date"
                value={periodBEnd}
                onChange={(e) => {
                  setPeriodBEnd(e.target.value);
                  resetResult();
                }}
              />
            </label>
          </div>
        ) : null}

        {mode === "version" ? (
          <div className="strategy-form-row">
            <label className="strategy-field">
              <span>版本 A</span>
              <select
                className="strategy-select"
                aria-label="版本 A"
                value={versionA}
                onChange={(e) => {
                  setVersionA(e.target.value);
                  resetResult();
                }}
              >
                <option value="">请选择</option>
                {(versionsQuery.data?.items ?? []).map((version) => (
                  <option key={version.version_id} value={version.version_no}>
                    v{version.version_no}
                  </option>
                ))}
              </select>
            </label>
            <label className="strategy-field">
              <span>版本 B</span>
              <select
                className="strategy-select"
                aria-label="版本 B"
                value={versionB}
                onChange={(e) => {
                  setVersionB(e.target.value);
                  resetResult();
                }}
              >
                <option value="">请选择</option>
                {(versionsQuery.data?.items ?? []).map((version) => (
                  <option key={version.version_id} value={version.version_no}>
                    v{version.version_no}
                  </option>
                ))}
              </select>
            </label>
            <label className="strategy-field">
              <span>期间开始</span>
              <Input
                aria-label="期间开始"
                type="date"
                value={periodStart}
                onChange={(e) => {
                  setPeriodStart(e.target.value);
                  resetResult();
                }}
              />
            </label>
            <label className="strategy-field">
              <span>期间结束</span>
              <Input
                aria-label="期间结束"
                type="date"
                value={periodEnd}
                onChange={(e) => {
                  setPeriodEnd(e.target.value);
                  resetResult();
                }}
              />
            </label>
          </div>
        ) : null}

        {formError ? <p className="strategy-note">{formError}</p> : null}
        <Button type="button" loading={comparisonQuery.isFetching} onClick={submit}>
          开始对比
        </Button>
      </section>

      <StrategyProblemView
        error={strategiesQuery.error}
        onRetry={() => void strategiesQuery.refetch()}
      />
      <StrategyProblemView error={runsQuery.error} onRetry={() => void runsQuery.refetch()} />
      <StrategyProblemView
        error={versionsQuery.error}
        onRetry={() => void versionsQuery.refetch()}
      />
      <StrategyProblemView error={comparisonQuery.error} onRetry={() => void comparisonQuery.refetch()} />

      {result ? (
        <>
          <section className="strategy-card" aria-label="口径差异">
            <div className="strategy-card-head">
              <h2>口径差异</h2>
              <CardHelp page="对比" card="口径差异" corner />
            </div>
            {caliberDiff.length === 0 ? (
              <p className="muted">两侧口径一致。</p>
            ) : (
              <ul className="strategy-caliber">
                {caliberDiff.map((item) => (
                  <li key={item}>{item}</li>
                ))}
              </ul>
            )}
          </section>

          <section className="strategy-card" aria-label="对比结论">
            <div className="strategy-card-head">
              <h2>结论</h2>
              <CardHelp page="对比" card="结论" corner />
            </div>
            {result.conclusion ? (
              <p className="strategy-conclusion">{result.conclusion}</p>
            ) : (
              <p className="strategy-conclusion">样本不足或不可比，暂不出结论。</p>
            )}
          </section>

          <table className="strategy-table">
            <caption className="strategy-table-caption">对比明细</caption>
            <thead>
              <tr>
                <th scope="col">规则</th>
                <th scope="col">A</th>
                <th scope="col">B</th>
                <th scope="col">差异</th>
                <th scope="col">说明</th>
              </tr>
            </thead>
            <tbody>
              {comparisonItems.map((item) => (
                <tr key={item.key}>
                  <th scope="row">
                    {item.label}
                    <span className="muted">（{item.unit}）</span>
                    <ToneTag tone={item.status === "ok" ? "ok" : "muted"}>
                      {item.status === "ok" ? "可比" : "样本不足"}
                    </ToneTag>
                  </th>
                  <td>
                    <SideCell side={item.a} />
                  </td>
                  <td>
                    <SideCell side={item.b} />
                  </td>
                  <td>
                    <ScaledText value={item.delta} />
                  </td>
                  <td>{item.note ?? "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {comparisonItems.length === 0 ? <p className="muted">没有可对比的规则。</p> : null}
          <p className="muted">
            说明：A/B 判定与数值均来自后端；`delta` 直接渲染后端标度整数，样本不足时后端不给比较结论。
          </p>
        </>
      ) : null}
    </div>
  );
}
