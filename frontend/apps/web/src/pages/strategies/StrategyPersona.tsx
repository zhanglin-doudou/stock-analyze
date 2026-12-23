import { useState, type ReactElement } from "react";
import { Link } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { newIdempotencyKey, type AssetBuildState } from "@sa/api-client";
import { api } from "../../client";
import { queryKeys } from "../../data/queryClient";
import { JobProgress } from "../../ui/JobProgress";
import { toast } from "../../ui/Toast";
import { Button } from "@/components/ui/button";
import { QuestionText } from "@/components/ui/question-text";
import { CardHelp } from "./CardHelp";
import { Input } from "@/components/ui/input";
import {
  assetBuildNeedsDetail,
  assetBuildSummary,
  missingCodeLabel,
  personaFactRows,
  personaSampleRows,
} from "./format";
import { personaDimensionHelp } from "./personaHelp";
import { PersonaTagChip, StrategyDisclaimer, StrategyProblemView, ToneTag } from "./shared";
import "./strategies.css";
import { FromNow } from '../../ui/FromNow';
import { PageGuide } from "../../components/PageGuide";
import personaGuideMarkdown from "../../../../../../docs/user-guide/cognitive-strategy-persona.md?raw";

function formatLocalDate(date: Date): string {
  const month = String(date.getMonth() + 1).padStart(2, "0");
  const day = String(date.getDate()).padStart(2, "0");
  return `${date.getFullYear()}-${month}-${day}`;
}

/** 默认期间：年初 ~ 当日（日历换算，不是业务指标计算）。 */
function currentYearToDate(): { start: string; end: string } {
  const now = new Date();
  return {
    start: formatLocalDate(new Date(now.getFullYear(), 0, 1)),
    end: formatLocalDate(now),
  };
}

/** 期间（`YYYY-MM-DD`）→ 覆盖的自然月列表（`YYYY-MM`，左闭右闭，≤120 个月）。 */
function periodMonths(start: string, end: string): string[] {
  const cursor = new Date(`${start}T00:00:00`);
  const last = new Date(`${end}T00:00:00`);
  const months: string[] = [];
  while (cursor <= last && months.length < 120) {
    months.push(`${cursor.getFullYear()}-${String(cursor.getMonth() + 1).padStart(2, "0")}`);
    cursor.setMonth(cursor.getMonth() + 1);
  }
  return months;
}

/** 人物画像（/strategies/profile）：维度卡、中性标签、样本、证据；默认年初至当日。 */
export function StrategyPersona(): ReactElement {
  const initial = currentYearToDate();
  const queryClient = useQueryClient();
  const [start, setStart] = useState(initial.start);
  const [end, setEnd] = useState(initial.end);
  const [jobId, setJobId] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<unknown>(null);
  // 数据源缺口卡：资产构建 / 逐笔上下文构建各自的任务与状态回显。
  const [assetJobId, setAssetJobId] = useState<string | null>(null);
  const [assetSubmitting, setAssetSubmitting] = useState(false);
  const [assetError, setAssetError] = useState<unknown>(null);
  const [assetNotice, setAssetNotice] = useState("");
  const [contextJobId, setContextJobId] = useState<string | null>(null);
  const [contextSubmitting, setContextSubmitting] = useState(false);
  const [contextError, setContextError] = useState<unknown>(null);
  const [flagJobId, setFlagJobId] = useState<string | null>(null);
  const [flagSubmitting, setFlagSubmitting] = useState(false);
  const [flagError, setFlagError] = useState<unknown>(null);

  const personaQuery = useQuery({
    queryKey: queryKeys.persona(start, end),
    queryFn: () => api.persona.get({ period_start: start, period_end: end }),
  });
  const historyQuery = useQuery({
    queryKey: queryKeys.personaHistory(),
    queryFn: () => api.persona.history({ limit: 10 }),
  });

  const snapshot = personaQuery.data?.snapshot ?? null;

  // 缺口优先级：账单（最上游）→ 资产表 → 账单旗标 → 逐笔上下文；缺账单时不给下游构建入口。
  // 旗标计算依赖行情，排在资产表之后（资产构建会拉取并缓存行情）。
  const gapCodes = new Set((personaQuery.data?.missing ?? []).map((item) => item.code));
  const needsLedger = gapCodes.has("PERSONA_NO_LEDGER_DATA");
  const needsTradeFlags = !needsLedger && gapCodes.has("PERSONA_NO_TRADE_FLAGS");
  const needsExposure = !needsLedger && gapCodes.has("PERSONA_NO_EXPOSURE_DATA");
  const needsTradeContext = !needsLedger && gapCodes.has("PERSONA_NO_TRADE_CONTEXT");

  const assetsQuery = useQuery({
    queryKey: ["assets", "build-state"],
    queryFn: () => api.assets.list({ limit: 1 }),
    enabled: needsExposure,
  });
  const assetBuild: AssetBuildState | undefined = assetsQuery.data?.build;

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

  /** API-082：构建资产表；缺行情时后端返回 200 + `status:"failed"`（无 job）。 */
  async function buildAssets(): Promise<void> {
    setAssetSubmitting(true);
    setAssetError(null);
    setAssetNotice("");
    try {
      const accepted = await api.assets.build({ mode: "full" }, newIdempotencyKey());
      if (accepted.status === "failed") {
        setAssetNotice(accepted.message);
        return;
      }
      setAssetJobId(accepted.job_id);
      toast.success("已提交资产表构建任务");
    } catch (err) {
      setAssetError(err);
    } finally {
      setAssetSubmitting(false);
    }
  }

  /** API-097：按当前期间覆盖的自然月同步账单旗标（决策倾向/风险特征维度的数据源）。 */
  async function syncTradeFlags(): Promise<void> {
    const months = periodMonths(start, end);
    if (months.length === 0) return;
    setFlagSubmitting(true);
    setFlagError(null);
    try {
      const accepted = await api.settings.rebuildTradeFlags(
        { scope: "months", months, mode: "full" },
        newIdempotencyKey(),
      );
      setFlagJobId(accepted.job_id);
      toast.success("已提交账单旗标同步任务");
    } catch (err) {
      setFlagError(err);
    } finally {
      setFlagSubmitting(false);
    }
  }

  /** API-164：构建逐笔上下文（入场/退出维度的数据源）；无流水时 422 由 ProblemView 展示。 */
  async function rebuildTradeContexts(): Promise<void> {
    setContextSubmitting(true);
    setContextError(null);
    try {
      const accepted = await api.tradeContexts.rebuild(newIdempotencyKey());
      setContextJobId(accepted.job_id);
      toast.success("已提交逐笔上下文构建任务");
    } catch (err) {
      setContextError(err);
    } finally {
      setContextSubmitting(false);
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

      {needsLedger || needsTradeFlags || needsExposure || needsTradeContext ? (
        <section className="strategy-card" aria-label="数据源缺口" data-testid="persona-gaps">
          <div className="strategy-card-head">
            <div>
              <h2>先补齐数据源</h2>
              <p className="muted">
                画像按「账单 → 资产表 → 账单旗标 → 逐笔上下文」消费数据；补齐后点上方「重建画像」重新生成。
              </p>
            </div>
          </div>

          {needsLedger ? (
            <div className="strategy-gap" data-testid="persona-gap-ledger">
              <p>还没有账单流水，画像没有任何交易样本。</p>
              <p className="muted">{missingCodeLabel("PERSONA_NO_LEDGER_DATA")}</p>
              <div className="strategy-actions">
                <Button asChild>
                  <Link to="/import">去导入账单</Link>
                </Button>
              </div>
            </div>
          ) : null}

          {needsExposure ? (
            <div className="strategy-gap" data-testid="persona-gap-exposure">
              <p>该期间还没有资产表数据，持仓/仓位/行业维度缺数据源。</p>
              <p className="muted" data-testid="persona-gap-exposure-status">
                {assetsQuery.isLoading
                  ? "读取资产表构建状态…"
                  : assetBuild
                    ? assetBuildSummary(assetBuild)
                    : "资产表构建状态读取失败"}
              </p>
              {assetNotice ? <p className="notice-warn">{assetNotice}</p> : null}
              <div className="strategy-actions">
                <Button type="button" loading={assetSubmitting} onClick={() => void buildAssets()}>
                  构建资产表
                </Button>
                {assetBuild && assetBuildNeedsDetail(assetBuild) ? (
                  <Button asChild variant="secondary">
                    <Link to="/assets">查看资产详情</Link>
                  </Button>
                ) : null}
              </div>
              <StrategyProblemView error={assetError} />
              {assetJobId ? (
                <JobProgress
                  jobId={assetJobId}
                  onDone={(status) => {
                    if (status === "succeeded") {
                      setAssetJobId(null);
                      toast.success("资产表已构建；请点「重建画像」重新生成");
                      void assetsQuery.refetch();
                      void personaQuery.refetch();
                    } else if (status === "failed") {
                      setAssetJobId(null);
                      toast.error("资产表构建失败；请到资产页查看状态与详情");
                    }
                  }}
                />
              ) : null}
            </div>
          ) : null}

          {needsTradeFlags ? (
            <div className="strategy-gap" data-testid="persona-gap-flags">
              <p>
                决策倾向维度依赖账单旗标（追高、补仓、止损等命中情况）；旗标计算依赖行情，放在资产表之后同步可复用已有行情。
              </p>
              <p className="muted" data-testid="persona-gap-flags-status">
                {flagJobId ? "账单旗标同步中…" : missingCodeLabel("PERSONA_NO_TRADE_FLAGS")}
              </p>
              <div className="strategy-actions">
                <Button type="button" loading={flagSubmitting} onClick={() => void syncTradeFlags()}>
                  同步账单旗标
                </Button>
              </div>
              <StrategyProblemView error={flagError} />
              {flagJobId ? (
                <JobProgress
                  jobId={flagJobId}
                  onDone={(status) => {
                    setFlagJobId(null);
                    if (status === "succeeded") {
                      toast.success("账单旗标已同步；请点「重建画像」重新生成");
                      void personaQuery.refetch();
                    } else if (status === "failed") {
                      toast.error("账单旗标同步失败；请稍后重试");
                    }
                  }}
                />
              ) : null}
            </div>
          ) : null}

          {needsTradeContext ? (
            <div className="strategy-gap" data-testid="persona-gap-context">
              <p>入场/退出/风险特征维度依赖逐笔上下文（买卖当日的仓位、行业与前期走势）。</p>
              <p className="muted" data-testid="persona-gap-context-status">
                {contextJobId ? "逐笔上下文构建中…" : missingCodeLabel("PERSONA_NO_TRADE_CONTEXT")}
              </p>
              <div className="strategy-actions">
                <Button type="button" loading={contextSubmitting} onClick={() => void rebuildTradeContexts()}>
                  构建逐笔上下文
                </Button>
              </div>
              <StrategyProblemView error={contextError} />
              {contextJobId ? (
                <JobProgress
                  jobId={contextJobId}
                  onDone={(status) => {
                    setContextJobId(null);
                    if (status === "succeeded") {
                      toast.success("逐笔上下文已构建；请点「重建画像」重新生成");
                      void personaQuery.refetch();
                    } else if (status === "failed") {
                      toast.error("逐笔上下文构建失败；请稍后重试");
                    }
                  }}
                />
              ) : null}
            </div>
          ) : null}
        </section>
      ) : null}

      {personaQuery.isLoading ? <p className="muted">加载画像…</p> : null}

      {!personaQuery.isLoading && !personaQuery.isError && !snapshot ? (
        <section className="strategy-empty" aria-label="画像空态">
          <h2>还没有可展示的画像</h2>
          <p>
            画像消费所选期间的账单、资产表与逐笔上下文；缺口与补建入口见上方「先补齐数据源」。当前期间 {start} ~ {end}。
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
                  <FromNow value={snapshot.computed_at} />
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
                  <CardHelp
                    page="人物画像"
                    card={dimension.label}
                    text={personaDimensionHelp(dimension.dimension)?.description ?? null}
                    corner
                  />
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
                  {personaFactRows(dimension.sample, dimension.evidence).map((row) => (
                    <div key={row.label}>
                      <dt className={row.help ? "strategy-dt-help" : undefined}>
                        {row.label}
                        {row.help ? <QuestionText text={row.help} label={`${row.label}说明`} /> : null}
                      </dt>
                      <dd>{row.value}</dd>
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
                  {item.status} · <FromNow value={item.computed_at} />
                </span>
              </li>
            ))}
          </ul>
        )}
      </section>

      <PageGuide
        id="persona-guide"
        title="人物画像使用指南"
        content={personaGuideMarkdown}
        className="strategy-guide"
      />
    </div>
  );
}
