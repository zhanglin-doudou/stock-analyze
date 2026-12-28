import { useEffect, useMemo, useState, type CSSProperties, type ReactElement } from "react";
import { Link } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import {
  newIdempotencyKey,
  type AssetBuildState,
  type PersonaTag,
} from "@sa/api-client";
import { api } from "../../client";
import { queryKeys } from "../../data/queryClient";
import { JobProgress } from "../../ui/JobProgress";
import { toast } from "../../ui/Toast";
import { Button } from "@/components/ui/button";
import { QuestionText } from "@/components/ui/question-text";
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { PeriodInput } from "../../ui/PeriodInput";
import {
  currentYearToken,
  periodKind,
  periodToDateRange,
  toRangeToken,
  tokenFromDateRange,
} from "../../lib/date";
import { CardHelp } from "../strategies/CardHelp";
import { StrategyDisclaimer, StrategyProblemView, ToneTag } from "../strategies/shared";
import { missingCodeLabel } from "../strategies/format";
import { FromNow } from "../../ui/FromNow";
import { PageGuide } from "../../components/PageGuide";
import personaGuideMarkdown from "../../../../../../docs/user-guide/cognitive-strategy-persona.md?raw";
import {
  PERSONA_TAG_GROUPS,
  assetBuildNeedsDetail,
  assetBuildSummary,
  personaDimensionChanges,
  personaFactRows,
  personaSampleLabel,
  personaSampleRows,
  type PersonaTagGroup,
} from "./format";
import {
  findPreviousSnapshot,
  groupPersonaHistory,
  slotTitleOf,
  visibleSlots,
  type PersonaSlot,
} from "./history";
import { personaDimensionHelp } from "./personaHelp";
import { PromptEditorDialog } from "./PromptEditorDialog";
import "../strategies/strategies.css";
import "./persona.css";

const LLM_STORAGE_KEY = "sa.persona.use_llm";
/** 画像页期间仅半年度/年度/自定义；遗留月快照也以自定义区间展示与回填。 */
const PERSONA_KINDS = ["half", "year", "custom"] as const;

function personaPeriodToken(from: string, to: string): string {
  const token = tokenFromDateRange(from, to);
  return periodKind(token) === "month" ? toRangeToken(from, to) : token;
}

function periodsMonths(start: string, end: string): string[] {
  const cursor = new Date(`${start}T00:00:00`);
  const last = new Date(`${end}T00:00:00`);
  const months: string[] = [];
  while (cursor <= last && months.length < 120) {
    months.push(`${cursor.getFullYear()}-${String(cursor.getMonth() + 1).padStart(2, "0")}`);
    cursor.setMonth(cursor.getMonth() + 1);
  }
  return months;
}

function initialUseLlm(): boolean {
  try {
    const raw = window.localStorage.getItem(LLM_STORAGE_KEY);
    return raw === null ? true : raw !== "false";
  } catch {
    return true;
  }
}

function GroupIcon({ group }: { group: PersonaTagGroup["id"] }): ReactElement {
  const common = {
    width: 16,
    height: 16,
    viewBox: "0 0 24 24",
    fill: "none",
    stroke: "currentColor",
    strokeWidth: 1.8,
    strokeLinecap: "round" as const,
    strokeLinejoin: "round" as const,
    "aria-hidden": true as const,
  };
  if (group === "structure") {
    return (
      <svg {...common}>
        <path d="M4 20V10M10 20V4M16 20v-7M22 20H2" />
      </svg>
    );
  }
  if (group === "entry") {
    return (
      <svg {...common}>
        <path d="M4 17l6-6 4 4 7-8" />
        <path d="M14 7h7v7" />
      </svg>
    );
  }
  if (group === "exit") {
    return (
      <svg {...common}>
        <path d="M10 4H5v16h5" />
        <path d="M14 8l4 4-4 4M18 12H9" />
      </svg>
    );
  }
  return (
    <svg {...common}>
      <path d="M9 11l3 3 8-8" />
      <path d="M20 12v7a1 1 0 01-1 1H5a1 1 0 01-1-1V5a1 1 0 011-1h9" />
    </svg>
  );
}

function PersonaTagChip({ tag, muted = false }: { tag: PersonaTag; muted?: boolean }): ReactElement {
  // 负面度 0~1：0.5 中性不显示底色；>0.5 红底（透明度=值-0.5），<0.5 绿底（透明度=0.5-值）。
  const negativity = typeof tag.negativity === "number" ? tag.negativity : 0.5;
  const tone = negativity > 0.5 ? "is-negative" : negativity < 0.5 ? "is-positive" : "";
  const alpha = Math.round(Math.abs(negativity - 0.5) * 1_000_000) / 1_000_000;
  const style =
    tone === "" ? undefined : ({ "--tag-alpha": String(alpha) } as CSSProperties);
  return (
    <span
      className={`persona-tag${muted ? " is-muted" : ""}${tone ? ` ${tone}` : ""}`}
      style={style}
      title={tag.definition}
      data-negativity={negativity}
    >
      {tag.label}
    </span>
  );
}

function sampleRowsToText(rows: Array<[string, string]>): string {
  return rows.map(([label, value]) => `${label} ${value}`).join("；");
}

/** 缺少规则评估时的去向：带期间参数跳到认知策略页，由该页决定先建策略还是展开评估指引。 */
function PersonaEvalGuideLink({
  periodStart,
  periodEnd,
}: {
  periodStart: string;
  periodEnd: string;
}): ReactElement {
  const params = new URLSearchParams({
    from: "persona",
    guide: "evaluate",
    period_start: periodStart,
    period_end: periodEnd,
  });
  return (
    <Button asChild variant="secondary">
      <Link to={`/strategies?${params.toString()}`}>调整认知策略</Link>
    </Button>
  );
}

/** 人物画像（/persona）：总体概览 → 数据源与证据 → 与上期对比 → 历史年度卡片。 */
export function PersonaPage(): ReactElement {
  const [period, setPeriod] = useState<string | null>(null);
  const [useLlm, setUseLlm] = useState<boolean>(initialUseLlm);
  const [jobId, setJobId] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [promptOpen, setPromptOpen] = useState(false);
  const [historyYear, setHistoryYear] = useState<string | null>(null);

  // 数据源缺口卡：资产构建 / 逐笔上下文构建 / 账单旗标同步。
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

  useEffect(() => {
    try {
      window.localStorage.setItem(LLM_STORAGE_KEY, String(useLlm));
    } catch {
      // 本地存储不可用时仅本次会话生效。
    }
  }, [useLlm]);

  const latestQuery = useQuery({
    queryKey: ["strategies", "persona", "latest"],
    queryFn: () => api.persona.get({}),
  });

  useEffect(() => {
    if (period !== null || !latestQuery.data) return;
    const latest = latestQuery.data.snapshot;
    setPeriod(
      latest ? personaPeriodToken(latest.period_start, latest.period_end) : currentYearToken(),
    );
  }, [latestQuery.data, period]);

  const range = period ? periodToDateRange(period) : { from: "", to: "" };
  const personaQuery = useQuery({
    queryKey: queryKeys.persona(range.from, range.to),
    queryFn: () => api.persona.get({ period_start: range.from, period_end: range.to }),
    enabled: period !== null,
  });
  const historyQuery = useQuery({
    queryKey: queryKeys.personaHistory(),
    queryFn: () => api.persona.history({ limit: 200, dedupe: true }),
  });

  const snapshot = personaQuery.data?.snapshot ?? null;
  const comment = personaQuery.data?.comment ?? null;
  const historyItems = useMemo(() => historyQuery.data?.items ?? [], [historyQuery.data]);
  const historyGroups = useMemo(() => groupPersonaHistory(historyItems), [historyItems]);

  const gapCodes = useMemo(
    () => new Set((personaQuery.data?.missing ?? []).map((item) => item.code)),
    [personaQuery.data],
  );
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

  async function rebuild(useLlmForJob: boolean): Promise<void> {
    if (!period) return;
    const currentRange = periodToDateRange(period);
    setSubmitting(true);
    setError(null);
    try {
      const accepted = await api.persona.rebuild(
        {
          period_start: currentRange.from,
          period_end: currentRange.to,
          use_llm: useLlmForJob,
        },
        newIdempotencyKey(),
      );
      setJobId(accepted.job_id);
      toast.success(
        useLlmForJob ? "已提交画像重建（含 LLM 短评）任务" : "已提交画像重建任务",
      );
    } catch (err) {
      setError(err);
    } finally {
      setSubmitting(false);
    }
  }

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

  async function syncTradeFlags(): Promise<void> {
    const months = periodsMonths(range.from, range.to);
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

  function refreshAll(): void {
    void personaQuery.refetch();
    void historyQuery.refetch();
    void latestQuery.refetch();
  }

  const previous = snapshot ? findPreviousSnapshot(snapshot, historyItems) : null;
  const changes = snapshot && previous ? personaDimensionChanges(snapshot, previous) : [];
  const dialogGroup = historyYear
    ? (historyGroups.find((group) => group.year === historyYear) ?? null)
    : null;

  function selectPeriodFromSlot(slot: PersonaSlot): void {
    setPeriod(personaPeriodToken(slot.item.period_start, slot.item.period_end));
    setHistoryYear(null);
  }

  return (
    <div className="strategy-page persona-page">
      <header className="strategy-head persona-head">
        <div>
          <h1>
            人物画像
            <CardHelp page="人物画像" card="人物画像" />
          </h1>
          <p className="page-sub">
            用中性标签描述本人的交易结构：仓位与结构、入场与决策、退出与持有、知行一致度。这是行为描述，不是能力评价。
          </p>
        </div>
        <div className="persona-head-actions">
          <Button type="button" variant="secondary" onClick={() => setPromptOpen(true)}>
            编辑提示词
          </Button>
        </div>
      </header>
      <StrategyDisclaimer />

      <div className="strategy-form-row persona-controls">
        <label className="tw-flex tw-flex-1 tw-items-center tw-gap-2 tw-m-0">
          <span className="tw-min-w-8">画像范围</span>
          <PeriodInput
            value={period ?? currentYearToken()}
            onChange={setPeriod}
            kinds={PERSONA_KINDS}
          />
        </label>
        <label className="persona-llm-toggle">
          <input
            type="checkbox"
            aria-label="重建时生成 LLM 短评"
            checked={useLlm}
            onChange={(event) => setUseLlm(event.target.checked)}
          />
          <span>重建时生成 LLM 短评</span>
        </label>
        <Button type="button" variant="secondary" onClick={refreshAll}>
          刷新
        </Button>
        <Button type="button" loading={submitting} onClick={() => void rebuild(useLlm)}>
          重建画像
        </Button>
      </div>

      <StrategyProblemView error={error} />
      <StrategyProblemView error={latestQuery.error} onRetry={() => void latestQuery.refetch()} />
      <StrategyProblemView
        error={personaQuery.error}
        onRetry={() => void personaQuery.refetch()}
      />
      {jobId ? (
        <JobProgress
          jobId={jobId}
          scope="persona"
          onDone={(status) => {
            setJobId(null);
            if (status === "succeeded") {
              toast.success("画像已重建");
              void personaQuery.refetch();
              void historyQuery.refetch();
              void latestQuery.refetch();
            } else if (status === "failed") {
              toast.error("画像重建失败；请确认存在覆盖该期间的评估");
            }
          }}
        />
      ) : null}

      {personaQuery.isLoading || (period === null && latestQuery.isLoading) ? (
        <p className="muted">加载画像…</p>
      ) : null}

      {!personaQuery.isLoading && !personaQuery.isError && !snapshot && period !== null ? (
        <section className="strategy-empty persona-empty" aria-label="画像空态">
          <h2>所选时间窗口还没有可展示的画像</h2>
          <p>
            画像消费所选期间的账单、资产表与逐笔上下文；缺口与补建入口见「先补齐数据源」。当前期间{" "}
            {range.from} ~ {range.to}。
          </p>
          {personaQuery.data?.missing?.length ? (
            <p className="muted">
              原因：
              {personaQuery.data.missing.map((item) => missingCodeLabel(item.code)).join("；")}
            </p>
          ) : null}
          {personaQuery.data?.missing?.some((item) => item.code === "PERSONA_NO_EVAL_RUN") ? (
            <div className="strategy-actions">
              <PersonaEvalGuideLink periodStart={range.from} periodEnd={range.to} />
            </div>
          ) : null}
        </section>
      ) : null}

      {(needsLedger || needsTradeFlags || needsExposure || needsTradeContext) && period !== null ? (
        <section className="strategy-card persona-gaps" aria-label="数据源缺口" data-testid="persona-gaps">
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
                    setAssetJobId(null);
                    if (status === "succeeded") {
                      toast.success("资产表已构建；请点「重建画像」重新生成");
                      void assetsQuery.refetch();
                      void personaQuery.refetch();
                    } else if (status === "failed") {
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
                <Button
                  type="button"
                  loading={contextSubmitting}
                  onClick={() => void rebuildTradeContexts()}
                >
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

      {snapshot ? (
        <>
          {/* 模块 1：总体概览（四行中性标签 + LLM 短评） */}
          <section className="strategy-card persona-overview" aria-label="总体概览" data-testid="persona-overview">
            <div className="strategy-card-head">
              <div>
                <h2>总体概览</h2>
                <p className="muted">
                  {snapshot.period_start} ~ {snapshot.period_end} · 引擎{" "}
                  <code>{snapshot.engine_version}</code> · 计算于{" "}
                  <FromNow value={snapshot.computed_at} />
                </p>
              </div>
              <ToneTag
                tone={snapshot.status === "ok" ? "ok" : snapshot.status === "partial" ? "warn" : "muted"}
              >
                {snapshot.status === "ok"
                  ? "完整"
                  : snapshot.status === "partial"
                    ? "部分维度样本不足"
                    : "样本不足"}
              </ToneTag>
              <CardHelp page="人物画像" card="画像概览" corner />
            </div>

            <div className="persona-overview-tags" data-testid="persona-overview-tags">
              {PERSONA_TAG_GROUPS.map((group) => {
                const dims = group.dims
                  .map((key) => snapshot.dimensions.find((dim) => dim.dimension === key))
                  .filter((dim): dim is NonNullable<typeof dim> => Boolean(dim));
                return (
                  <div key={group.id} className="persona-tag-row" data-testid={`persona-tag-row-${group.id}`}>
                    <span className="persona-tag-row-title">
                      <GroupIcon group={group.id} />
                      {group.title}
                    </span>
                    <div className="persona-tag-list">
                      {dims.flatMap((dim) => {
                        const tags: PersonaTag[] = dim.main_tag
                          ? [dim.main_tag, ...(dim.aux_tags ?? [])]
                          : [];
                        if (tags.length === 0) {
                          return [
                            <span key={`${dim.dimension}-none`} className="persona-tag is-muted">
                              样本不足
                            </span>,
                          ];
                        }
                        return tags.map((tag) => (
                          <PersonaTagChip key={`${dim.dimension}-${tag.code}`} tag={tag} />
                        ));
                      })}
                    </div>
                  </div>
                );
              })}
            </div>

            {comment ? (
              <div className="persona-comment-box" data-testid="persona-comment">
                <div className="persona-comment-head">
                  <h3>LLM 短评</h3>
                  <span className="muted tw-text-[12px]">仅客观描述，不构成投资建议</span>
                </div>
                {comment.status === "ok" ? (
                  <>
                    <p className="persona-comment-text">{comment.text}</p>
                  </>
                ) : null}
                {comment.status === "not_generated" ? (
                  <div className="persona-comment-state">
                    <p>还没有生成短评</p>
                    <p className="muted">点击下方按钮，将仅在本次重建时调用 LLM 生成短评；关闭开关时不会调用。</p>
                    <Button
                      type="button"
                      variant="secondary"
                      loading={submitting}
                      onClick={() => void rebuild(true)}
                    >
                      生成短评
                    </Button>
                  </div>
                ) : null}
                {comment.status === "disabled" ? (
                  <div className="persona-comment-state">
                    <p>还没有生成短评</p>
                    <p className="muted">本次重建未开启 LLM 短评；可点击下方按钮重试。</p>
                    <Button
                      type="button"
                      variant="secondary"
                      loading={submitting}
                      onClick={() => void rebuild(true)}
                    >
                      生成短评
                    </Button>
                  </div>
                ) : null}
                {comment.status === "unavailable" ? (
                  <div className="persona-comment-state">
                    <p>LLM 服务不可用，暂未生成短评</p>
                    <p className="muted">标签、样本与证据不受影响，可稍后重试。</p>
                    <Button
                      type="button"
                      variant="secondary"
                      loading={submitting}
                      onClick={() => void rebuild(true)}
                    >
                      重试生成短评
                    </Button>
                  </div>
                ) : null}
              </div>
            ) : null}
          </section>

          {/* 模块 2：数据源统计 + 证据（全部维度平铺，卡片底部标签） */}
          <section className="strategy-card persona-data-evidence" aria-label="数据源与证据" data-testid="persona-data-evidence">
            <div className="strategy-card-head">
              <div>
                <h2>数据源与证据</h2>
                <p className="muted">{sampleRowsToText(personaSampleRows(snapshot.sample))}</p>
              </div>
              <CardHelp page="人物画像" card="维度证据" corner />
            </div>
            {snapshot.missing.length > 0 ? (
              <div className="strategy-note persona-missing-row" data-testid="persona-missing">
                <span>
                  缺失：{snapshot.missing.map((item) => missingCodeLabel(item.code)).join("；")}
                </span>
                {snapshot.missing.some((item) => item.code === "PERSONA_NO_EVAL_RUN") ? (
                  <PersonaEvalGuideLink
                    periodStart={snapshot.period_start}
                    periodEnd={snapshot.period_end}
                  />
                ) : null}
              </div>
            ) : null}

            <div className="persona-evidence-grid" data-testid="persona-evidence-grid">
              {snapshot.dimensions.map((dimension) => {
                const tags: PersonaTag[] = dimension.main_tag
                  ? [dimension.main_tag, ...(dimension.aux_tags ?? [])]
                  : [];
                return (
                  <article
                    key={dimension.dimension}
                    className="persona-evidence-card"
                    data-testid="persona-evidence-card"
                  >
                    <div className="persona-evidence-head">
                      <h3>{dimension.label}</h3>
                      <ToneTag tone={dimension.status === "ok" ? "ok" : "muted"}>
                        {personaSampleLabel(dimension.sample, dimension.status)}
                      </ToneTag>
                      <CardHelp
                        page="人物画像"
                        card={dimension.label}
                        text={personaDimensionHelp(dimension.dimension)?.description ?? null}
                        corner
                      />
                    </div>
                    <dl className="persona-fact-list">
                      {personaFactRows(dimension.evidence).map((row) => (
                        <div key={row.label} className="persona-fact-row">
                          <dt>
                            {row.label}
                            {row.help ? <QuestionText text={row.help} label={`${row.label}说明`} /> : null}
                          </dt>
                          <dd>{row.value}</dd>
                        </div>
                      ))}
                    </dl>
                    <footer className="persona-evidence-tags">
                      {tags.length === 0 ? (
                        <span className="persona-tag is-muted">样本不足</span>
                      ) : (
                        tags.map((tag) => (
                          <PersonaTagChip key={`${tag.dimension}-${tag.code}`} tag={tag} />
                        ))
                      )}
                    </footer>
                  </article>
                );
              })}
            </div>
          </section>

          {/* 模块 3：与上期对比（放在证据之后） */}
          <section className="strategy-card persona-compare" aria-label="与上期对比" data-testid="persona-compare">
            <div className="strategy-card-head">
              <div>
                <h2>与上期对比</h2>
                {previous ? (
                  <p className="muted">
                    上一期：{slotTitleOf(previous)}（{previous.period_start} ~ {previous.period_end}）
                  </p>
                ) : null}
              </div>
              <CardHelp page="人物画像" card="与上期对比" corner />
            </div>
            {!previous ? (
              <p className="muted">暂无可对比的上一期同类型画像（半年、年度或自定义期间）。</p>
            ) : changes.length === 0 ? (
              <p className="muted">与上一期相比，主要标签没有变化。</p>
            ) : (
              <ul className="persona-change-list">
                {changes.map((change) => (
                  <li key={change.dimension} data-testid="persona-change-item">
                    <strong>{change.label}</strong>：{change.from} → {change.to}
                  </li>
                ))}
              </ul>
            )}
          </section>
        </>
      ) : null}

      {/* 模块 4：历史年度卡片 */}
      <section className="strategy-card persona-history" aria-label="历史年度卡片" data-testid="persona-history">
        <div className="strategy-card-head">
          <div>
            <h2>历史年度卡片</h2>
            <p className="muted">按年度归属，每年前 4 期展示（上半年、下半年、年度、自定义期间依次补位）。</p>
          </div>
          <CardHelp page="人物画像" card="画像历史" corner />
        </div>
        <StrategyProblemView error={historyQuery.error} onRetry={() => void historyQuery.refetch()} />
        {historyQuery.isLoading ? <p className="muted">加载历史…</p> : null}
        {historyQuery.data && historyGroups.length === 0 ? (
          <p className="muted">还没有历史快照。</p>
        ) : null}
        {historyGroups.map((group) => (
          <div key={group.year} className="persona-year-group" data-testid={`persona-year-${group.year}`}>
            <div className="persona-year-head">
              <h3>{group.year} 年</h3>
              {group.slots.length > 4 ? (
                <Button type="button" variant="secondary" onClick={() => setHistoryYear(group.year)}>
                  查看全部 {group.slots.length} 期
                </Button>
              ) : null}
            </div>
            <div className="persona-year-cards">
              {visibleSlots(group).map((slot) => {
                const active =
                  snapshot !== null &&
                  snapshot.period_start === slot.item.period_start &&
                  snapshot.period_end === slot.item.period_end;
                const tagLabels = slot.item.tags.slice(0, 3).map((tag) => tag.label);
                return (
                  <button
                    key={slot.key}
                    type="button"
                    className={`persona-history-card${active ? " is-active" : ""}`}
                    onClick={() => selectPeriodFromSlot(slot)}
                    data-testid={`persona-history-card-${slot.key}`}
                  >
                    <span className="persona-history-card-title">
                      {slot.label}
                      {slot.kind === "custom" ? (
                        <small>
                          {slot.item.period_start} ~ {slot.item.period_end}
                        </small>
                      ) : null}
                    </span>
                    <span className="persona-history-card-tags">
                      {tagLabels.length > 0 ? tagLabels.join(" · ") : "样本不足"}
                    </span>
                    <span className="muted persona-history-card-meta">
                      计算于 <FromNow value={slot.item.computed_at} />
                    </span>
                  </button>
                );
              })}
            </div>
          </div>
        ))}
      </section>

      <Dialog open={historyYear !== null} onOpenChange={(open) => !open && setHistoryYear(null)}>
        <DialogContent className="persona-dialog">
          <DialogHeader>
            <DialogTitle>{dialogGroup ? `${dialogGroup.year} 年全部画像` : "全部画像"}</DialogTitle>
          </DialogHeader>
          {dialogGroup ? (
            <div className="persona-history-table-wrap">
              <table className="persona-history-table" data-testid="persona-history-all-table">
                <thead>
                  <tr>
                    <th scope="col">期次</th>
                    <th scope="col">期间</th>
                    <th scope="col">状态</th>
                  </tr>
                </thead>
                <tbody>
                  {dialogGroup.slots.map((slot) => (
                    <tr key={slot.key}>
                      <td>
                        <button
                          type="button"
                          className="btn-text"
                          onClick={() => selectPeriodFromSlot(slot)}
                        >
                          {slot.label}
                        </button>
                      </td>
                      <td>
                        {slot.item.period_start} ~ {slot.item.period_end}
                      </td>
                      <td>{slot.item.status}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : null}
        </DialogContent>
      </Dialog>

      <PromptEditorDialog open={promptOpen} onOpenChange={setPromptOpen} />

      <PageGuide
        id="persona-guide"
        title="人物画像使用指南"
        content={personaGuideMarkdown}
        className="strategy-guide"
      />
    </div>
  );
}

export default PersonaPage;
