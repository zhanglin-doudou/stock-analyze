import { useState, type ReactElement } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { newIdempotencyKey } from "@sa/api-client";
import { api } from "../../client";
import { queryKeys } from "../../data/queryClient";
import { formatDateTime } from "../../lib/datetime";
import { JobProgress } from "../../ui/JobProgress";
import { toast } from "../../ui/Toast";
import { Button } from "@/components/ui/button";
import { CardHelp } from "./CardHelp";
import { Input } from "@/components/ui/input";
import { missingCodeLabel, personaFactRows, personaSampleRows } from "./format";
import { PersonaTagChip, StrategyDisclaimer, StrategyProblemView, ToneTag } from "./shared";
import "./strategies.css";

function formatLocalDate(date: Date): string {
  const month = String(date.getMonth() + 1).padStart(2, "0");
  const day = String(date.getDate()).padStart(2, "0");
  return `${date.getFullYear()}-${month}-${day}`;
}

/** 默认季度（日历换算，不是业务指标计算）。 */
function currentQuarter(): { start: string; end: string } {
  const now = new Date();
  const quarterStartMonth = Math.floor(now.getMonth() / 3) * 3;
  return {
    start: formatLocalDate(new Date(now.getFullYear(), quarterStartMonth, 1)),
    end: formatLocalDate(new Date(now.getFullYear(), quarterStartMonth + 3, 0)),
  };
}

/** 人物画像（/strategies/profile）：维度卡、中性标签、样本、证据；默认季度。 */
export function StrategyPersona(): ReactElement {
  const initial = currentQuarter();
  const queryClient = useQueryClient();
  const [start, setStart] = useState(initial.start);
  const [end, setEnd] = useState(initial.end);
  const [jobId, setJobId] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<unknown>(null);

  const personaQuery = useQuery({
    queryKey: queryKeys.persona(start, end),
    queryFn: () => api.persona.get({ period_start: start, period_end: end }),
  });
  const historyQuery = useQuery({
    queryKey: queryKeys.personaHistory(),
    queryFn: () => api.persona.history({ limit: 10 }),
  });

  const snapshot = personaQuery.data?.snapshot ?? null;

  async function rebuild(): Promise<void> {
    setSubmitting(true);
    setError(null);
    try {
      const accepted = await api.persona.rebuild(
        { period_start: start, period_end: end },
        newIdempotencyKey(),
      );
      setJobId(accepted.job_id);
      toast.success("已提交画像重建任务");
    } catch (err) {
      setError(err);
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <div className="strategy-page">
      <header className="strategy-head">
        <div>
          <h1>
            人物画像
            <CardHelp page="人物画像" card="人物画像" />
          </h1>
          <p className="muted">
            用中性标签描述本人的交易结构（仓位/集中度/行业/现金等）；P1 不展示百分位、评分或排名。
          </p>
        </div>
      </header>
      <StrategyDisclaimer />

      <div className="strategy-form-row">
        <label className="strategy-field">
          <span>开始日期</span>
          <Input aria-label="开始日期" type="date" value={start} onChange={(event) => setStart(event.target.value)} />
        </label>
        <label className="strategy-field">
          <span>结束日期</span>
          <Input aria-label="结束日期" type="date" value={end} onChange={(event) => setEnd(event.target.value)} />
        </label>
        <Button type="button" variant="secondary" onClick={() => void queryClient.invalidateQueries({ queryKey: ["strategies", "persona"] })}>
          刷新
        </Button>
        <Button type="button" loading={submitting} onClick={() => void rebuild()}>
          重建画像
        </Button>
      </div>

      <StrategyProblemView error={error} />
      <StrategyProblemView error={personaQuery.error} onRetry={() => void personaQuery.refetch()} />
      {jobId ? (
        <JobProgress
          jobId={jobId}
          scope="persona"
          onDone={(status) => {
            if (status === "succeeded") {
              toast.success("画像已重建");
              void personaQuery.refetch();
              void historyQuery.refetch();
            } else if (status === "failed") {
              toast.error("画像重建失败；请确认存在覆盖该期间的评估");
            }
          }}
        />
      ) : null}

      {personaQuery.isLoading ? <p className="muted">加载画像…</p> : null}

      {!personaQuery.isLoading && !personaQuery.isError && !snapshot ? (
        <section className="strategy-empty" aria-label="画像空态">
          <h2>还没有可展示的画像</h2>
          <p>
            画像只消费覆盖所选期间的最新成功评估；需要先完成至少一次策略评估。当前期间 {start} ~ {end}。
          </p>
          {personaQuery.data?.missing?.length ? (
            <p className="muted">
              原因：
              {personaQuery.data.missing.map((item) => missingCodeLabel(item.code)).join("；")}
            </p>
          ) : null}
        </section>
      ) : null}

      {snapshot ? (
        <>
          <section className="strategy-card" aria-label="画像概览">
            <div className="strategy-card-head">
              <div>
                <h2>
                  {snapshot.period_start} ~ {snapshot.period_end}
                </h2>
                <p className="muted">
                  引擎 <code>{snapshot.engine_version}</code> · 特征 <code>{snapshot.features_version}</code> · 计算于{" "}
                  {formatDateTime(snapshot.computed_at)}
                </p>
              </div>
              <ToneTag tone={snapshot.status === "ok" ? "ok" : snapshot.status === "partial" ? "warn" : "muted"}>
                {snapshot.status === "ok" ? "完整" : snapshot.status === "partial" ? "部分维度样本不足" : "样本不足"}
              </ToneTag>
              <CardHelp page="人物画像" card="画像概览" corner />
            </div>
            <dl className="strategy-dl">
              {personaSampleRows(snapshot.sample).map(([label, value]) => (
                <div key={label}>
                  <dt>{label}</dt>
                  <dd>{value}</dd>
                </div>
              ))}
            </dl>
            {snapshot.missing.length > 0 ? (
              <p className="strategy-note">
                缺失：{snapshot.missing.map((item) => missingCodeLabel(item.code)).join("；")}
              </p>
            ) : null}
            {snapshot.tags.length > 0 ? (
              <div className="strategy-tags">
                {snapshot.tags.map((tag) => (
                  <PersonaTagChip key={`${tag.dimension}-${tag.code}`} tag={tag} />
                ))}
              </div>
            ) : null}
          </section>

          <div className="strategy-dimension-grid">
            {snapshot.dimensions.map((dimension) => (
              <article key={dimension.dimension} className="strategy-card">
                <div className="strategy-card-head">
                  <h3>{dimension.label}</h3>
                  <ToneTag tone={dimension.status === "ok" ? "ok" : "muted"}>
                    {dimension.status === "ok" ? "可展示" : "样本不足"}
                  </ToneTag>
                  <CardHelp page="人物画像" card="维度卡" corner />
                </div>
                {dimension.main_tag ? <PersonaTagChip tag={dimension.main_tag} /> : <p className="muted">无主标签</p>}
                {(dimension.aux_tags ?? []).length > 0 ? (
                  <div className="strategy-tags">
                    {(dimension.aux_tags ?? []).map((tag) => (
                      <PersonaTagChip key={`${tag.dimension}-${tag.code}`} tag={tag} />
                    ))}
                  </div>
                ) : null}
                <dl className="strategy-dl strategy-dl-compact">
                  <div>
                    <dt>维度代码</dt>
                    <dd>
                      <code>{dimension.dimension}</code>
                    </dd>
                  </div>
                  {personaFactRows(dimension.sample, dimension.evidence).map(([label, value]) => (
                    <div key={label}>
                      <dt>{label}</dt>
                      <dd>{value}</dd>
                    </div>
                  ))}
                </dl>
              </article>
            ))}
          </div>
        </>
      ) : null}

      <section className="strategy-card" aria-label="画像历史">
        <div className="strategy-card-head">
          <h3>画像历史</h3>
          <span className="muted">按计算时间倒序（最近 10 条）</span>
          <CardHelp page="人物画像" card="画像历史" corner />
        </div>
        <StrategyProblemView error={historyQuery.error} onRetry={() => void historyQuery.refetch()} />
        {historyQuery.data && (historyQuery.data.items ?? []).length === 0 ? (
          <p className="muted">还没有历史快照。</p>
        ) : (
          <ul className="strategy-history">
            {(historyQuery.data?.items ?? []).map((item) => (
              <li key={item.persona_id}>
                <button
                  type="button"
                  className="btn-text"
                  onClick={() => {
                    setStart(item.period_start);
                    setEnd(item.period_end);
                  }}
                >
                  {item.period_start} ~ {item.period_end}
                </button>
                <span className="muted">
                  {item.status} · {formatDateTime(item.computed_at)}
                </span>
              </li>
            ))}
          </ul>
        )}
      </section>
    </div>
  );
}
