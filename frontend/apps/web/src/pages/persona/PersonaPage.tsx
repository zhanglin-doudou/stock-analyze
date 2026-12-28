import { useEffect, useMemo, useRef, useState, type ReactElement } from "react";
import { Link } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { newIdempotencyKey, type AssetBuildState } from "@sa/api-client";
import { api } from "../../client";
import { queryKeys } from "../../data/queryClient";
import { JobProgress } from "../../ui/JobProgress";
import { toast } from "../../ui/Toast";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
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
import { StrategyDisclaimer, StrategyProblemView } from "../strategies/shared";
import { missingCodeLabel } from "../strategies/format";
import { FromNow } from "../../ui/FromNow";
import { PageGuide } from "../../components/PageGuide";
import personaGuideMarkdown from "../../../../../../docs/user-guide/cognitive-strategy-persona.md?raw";
import {
  assetBuildNeedsDetail,
  assetBuildSummary,
  personaDimensionChanges,
} from "./format";
import {
  findPreviousSnapshot,
  groupPersonaHistory,
  slotTitleOf,
  visibleSlots,
  type PersonaSlot,
} from "./history";
import {
  PersonaDataEvidenceSection,
  PersonaEvalGuideLink,
  PersonaOverviewSection,
} from "./PersonaSections";
import { SharePopover } from "../../components/SharePopover";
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

/** 人物画像（/persona）：总体概览 → 数据源与证据 → 与上期对比 → 历史年度卡片。 */
export function PersonaPage(): ReactElement {
  const [period, setPeriod] = useState<string | null>(null);
  const [useLlm, setUseLlm] = useState<boolean>(initialUseLlm);
  const [jobId, setJobId] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [promptOpen, setPromptOpen] = useState(false);
  const [historyYear, setHistoryYear] = useState<string | null>(null);
  const [rebuildConfirm, setRebuildConfirm] = useState<"missing" | "overwrite" | null>(null);
  const [compareOpen, setCompareOpen] = useState(false);
  const [compareYear, setCompareYear] = useState("");
  const [compareKey, setCompareKey] = useState("");
  const initialPeriodSet = useRef(false);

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
    if (initialPeriodSet.current || !latestQuery.data) return;
    initialPeriodSet.current = true;
    const latest = latestQuery.data.snapshot;
    if (latest) {
      setPeriod(personaPeriodToken(latest.period_start, latest.period_end));
      toast.info(`已加载了「${slotTitleOf(latest)}」期间的人物画像`);
    } else {
      setPeriod(currentYearToken());
    }
  }, [latestQuery.data]);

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
  // 分享只允许精确区间快照（API-158 的 covering 回退不可分享）。
  const shareable = Boolean(
    snapshot && snapshot.period_start === range.from && snapshot.period_end === range.to,
  );
  const historyItems = useMemo(() => historyQuery.data?.items ?? [], [historyQuery.data]);
  const historyGroups = useMemo(() => groupPersonaHistory(historyItems), [historyItems]);

  const gapCodes = useMemo(
    () => new Set((personaQuery.data?.missing ?? []).map((item) => item.code)),
    [personaQuery.data],
  );
  const missingCodes = useMemo(() => {
    const codes = new Set(gapCodes);
    for (const item of snapshot?.missing ?? []) codes.add(item.code);
    return Array.from(codes);
  }, [gapCodes, snapshot]);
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
  const hasExistingSnapshot = historyItems.some(
    (item) => item.period_start === range.from && item.period_end === range.to,
  );
  const compareGroup = compareYear
    ? (historyGroups.find((group) => group.year === compareYear) ?? null)
    : null;
  const compareSlot =
    compareGroup && compareKey
      ? (compareGroup.slots.find((slot) => slot.key === compareKey) ?? null)
      : null;
  const compareChanges =
    snapshot && compareSlot ? personaDimensionChanges(snapshot, compareSlot.item) : [];

  function requestRebuild(useLlmForJob: boolean): void {
    if (!period) return;
    if (missingCodes.length > 0) {
      setRebuildConfirm("missing");
      return;
    }
    if (hasExistingSnapshot) {
      setRebuildConfirm("overwrite");
      return;
    }
    void rebuild(useLlmForJob);
  }

  function confirmRebuild(): void {
    const mode = rebuildConfirm;
    setRebuildConfirm(null);
    if (mode) void rebuild(useLlm);
  }

  function openCompareDialog(): void {
    setCompareYear("");
    setCompareKey("");
    setCompareOpen(true);
  }

  function selectPeriodFromSlot(slot: PersonaSlot): void {
    setPeriod(personaPeriodToken(slot.item.period_start, slot.item.period_end));
    setHistoryYear(null);
    window.scrollTo({ top: 0, behavior: "smooth" });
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
          <SharePopover
            ariaLabel="人物画像分享"
            shareable={shareable}
            hint={
              !range.from || !range.to
                ? "先选择画像区间。"
                : !shareable
                  ? "所选区间还没有人物画像，暂不能生成链接。"
                  : null
            }
            reloadKey={`${range.from}|${range.to}`}
            loadShare={() => api.personaShares.getForPeriod(range.from, range.to)}
            createShare={() =>
              api.personaShares.create({
                period_start: range.from,
                period_end: range.to,
              })
            }
            revokeShare={(shareId) => api.personaShares.revoke(shareId)}
          />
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
        <Button type="button" loading={submitting} onClick={() => requestRebuild(useLlm)}>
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
          {/* 模块 1/2 与公开分享页复用同一对只读/编辑双模式组件。 */}
          <PersonaOverviewSection
            snapshot={snapshot}
            comment={comment}
            generatingComment={submitting}
            onGenerateComment={() => void rebuild(true)}
          />
          <PersonaDataEvidenceSection snapshot={snapshot} />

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
              <div className="persona-compare-actions">
                <Button type="button" variant="secondary" size="sm" onClick={openCompareDialog}>
                  指定画像对比
                </Button>
                <CardHelp page="人物画像" card="与上期对比" corner />
              </div>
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

      <Dialog
        open={compareOpen}
        onOpenChange={(open) => {
          setCompareOpen(open);
        }}
      >
        <DialogContent className="persona-dialog" data-testid="persona-custom-compare-dialog">
          <DialogHeader>
            <DialogTitle>指定画像对比</DialogTitle>
            <DialogDescription>选择年度与该年度内的一个历史画像，与当前画像对比主要标签变化。</DialogDescription>
          </DialogHeader>
          <div className="persona-prompt-block">
            <label className="persona-field-label" htmlFor="persona-compare-year">
              年度
            </label>
            <select
              id="persona-compare-year"
              className="strategy-select"
              value={compareYear}
              onChange={(event) => {
                setCompareYear(event.target.value);
                setCompareKey("");
              }}
            >
              <option value="">请选择年度</option>
              {historyGroups.map((group) => (
                <option key={group.year} value={group.year}>
                  {group.year} 年
                </option>
              ))}
            </select>
            <p className="muted persona-compare-hint">以期间结束时间分类到指定年度</p>
          </div>
          <div className="persona-prompt-block">
            <label className="persona-field-label" htmlFor="persona-compare-slot">
              画像历史
            </label>
            <select
              id="persona-compare-slot"
              className="strategy-select"
              value={compareKey}
              disabled={!compareGroup}
              onChange={(event) => setCompareKey(event.target.value)}
            >
              <option value="">{compareGroup ? "请选择画像历史" : "请先选择年度"}</option>
              {(compareGroup?.slots ?? [])
                .filter(
                  (slot) =>
                    !snapshot ||
                    slot.item.period_start !== snapshot.period_start ||
                    slot.item.period_end !== snapshot.period_end,
                )
                .map((slot) => (
                  <option key={slot.key} value={slot.key}>
                    {slot.label}（{slot.item.period_start} ~ {slot.item.period_end}）
                  </option>
                ))}
            </select>
          </div>
          {compareSlot && snapshot ? (
            <div className="persona-custom-compare" data-testid="persona-custom-compare">
              <p className="muted">
                与「{compareSlot.label}」（{compareSlot.item.period_start} ~{" "}
                {compareSlot.item.period_end}）对比
              </p>
              {compareChanges.length === 0 ? (
                <p className="muted">与所选画像相比，主要标签没有变化。</p>
              ) : (
                <ul className="persona-change-list">
                  {compareChanges.map((change) => (
                    <li key={change.dimension} data-testid="persona-custom-change-item">
                      <strong>{change.label}</strong>：{change.from} → {change.to}
                    </li>
                  ))}
                </ul>
              )}
            </div>
          ) : null}
        </DialogContent>
      </Dialog>

      <Dialog
        open={rebuildConfirm === "missing"}
        onOpenChange={(open) => {
          if (!open) setRebuildConfirm(null);
        }}
      >
        <DialogContent className="persona-dialog" data-testid="persona-rebuild-missing-dialog">
          <DialogHeader>
            <DialogTitle>当前期间存在数据缺失</DialogTitle>
            <DialogDescription>
              补全数据后再构建可获得更完整的人物画像；也可以忽略缺失继续构建。
            </DialogDescription>
          </DialogHeader>
          <ul className="persona-change-list" data-testid="persona-rebuild-missing-list">
            {missingCodes.map((code) => (
              <li key={code}>{missingCodeLabel(code)}</li>
            ))}
          </ul>
          <DialogFooter>
            <Button type="button" onClick={() => setRebuildConfirm(null)}>
              返回处理
            </Button>
            <Button type="button" variant="secondary" onClick={confirmRebuild}>
              仍然构建
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <Dialog
        open={rebuildConfirm === "overwrite"}
        onOpenChange={(open) => {
          if (!open) setRebuildConfirm(null);
        }}
      >
        <DialogContent className="persona-dialog" data-testid="persona-rebuild-overwrite-dialog">
          <DialogHeader>
            <DialogTitle>覆盖已有人物画像</DialogTitle>
            <DialogDescription>
              当前期间（{range.from} ~ {range.to}）已存在人物画像，继续构建会覆盖已有人物画像。
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button type="button" onClick={() => setRebuildConfirm(null)}>
              取消
            </Button>
            <Button type="button" variant="secondary" onClick={confirmRebuild}>
              覆盖
            </Button>
          </DialogFooter>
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
