import { useEffect, useState, type ReactElement } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { newIdempotencyKey } from "@sa/api-client";
import type { StrategySummary } from "@sa/api-client";
import { api } from "../../client";
import { queryKeys } from "../../data/queryClient";
import { formatDateTime } from "../../lib/datetime";
import { ProblemView } from "../../ui/Problem";
import { toast } from "../../ui/Toast";
import { Button } from "@/components/ui/button";
import { CardHelp } from "./CardHelp";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Popover, PopoverAnchor, PopoverContent } from "@/components/ui/popover";
import {
  docStatusLabel,
  evalStatusLabel,
  summaryNumber,
} from "./format";
import { StrategyDisclaimer, StrategyProblemView, ToneTag } from "./shared";
import "./strategies.css";
import { StrategyGuide } from './StrategyGuide';

/** 空白新建的最小正文：后端要求 content_md 非空，这里只给标题骨架，规则需用户自己写/抽取。 */
const BLANK_CONTENT_MD = "# 我的策略\n\n- ";

/** 策略中心（/strategies）：当前策略、最新评估、待确认规则、画像/对比入口、新建/模板。 */
export function StrategyCenter(): ReactElement {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const [searchParams, setSearchParams] = useSearchParams();
  const [statusFilter, setStatusFilter] = useState("");
  const [creating, setCreating] = useState(false);
  const [title, setTitle] = useState("");
  const [templateCode, setTemplateCode] = useState("");
  const [createError, setCreateError] = useState<unknown>(null);
  const [submitting, setSubmitting] = useState(false);
  const [guideHandled, setGuideHandled] = useState(false);

  const guideEvaluate = searchParams.get("guide") === "evaluate";
  const evalPeriodStart = searchParams.get("period_start") ?? "";
  const evalPeriodEnd = searchParams.get("period_end") ?? "";
  const fromParam = searchParams.get("from");

  const listQuery = useQuery({
    queryKey: queryKeys.strategies(statusFilter, "", 50),
    queryFn: () => api.strategies.list({ status: statusFilter || undefined, limit: 50 }),
  });
  const templatesQuery = useQuery({
    queryKey: queryKeys.strategyTemplates(),
    queryFn: () => api.strategyTemplates.list(),
  });

  const items = listQuery.data?.items ?? [];
  const current: StrategySummary | undefined =
    items.find((item) => item.status === "active") ?? items[0];
  const currentId = current?.strategy_id ?? "";

  const detailQuery = useQuery({
    queryKey: queryKeys.strategy(currentId),
    queryFn: () => api.strategies.get(currentId),
    enabled: Boolean(currentId),
  });
  const evaluationsQuery = useQuery({
    queryKey: queryKeys.strategyEvaluations(currentId, 5),
    queryFn: () => api.strategyEvaluations.list({ strategy_id: currentId, limit: 5 }),
    enabled: Boolean(currentId),
  });

  const latestRun = evaluationsQuery.data?.items?.[0];
  const ruleCounts = detailQuery.data?.rule_counts ?? {};
  const draftCount = ruleCounts["draft"];

  // 从人物画像缺少评估跳转而来：没有认知策略时先自动弹出新建对话框。
  useEffect(() => {
    if (!guideEvaluate || guideHandled || listQuery.isLoading || listQuery.error) return;
    if (items.length === 0) {
      setCreating(true);
      setGuideHandled(true);
    }
  }, [guideEvaluate, guideHandled, listQuery.isLoading, listQuery.error, items.length]);

  function setEvalGuideOpen(open: boolean): void {
    if (open) return;
    const next = new URLSearchParams(searchParams);
    next.delete("guide");
    setSearchParams(next, { replace: true });
  }

  function evaluationsLink(strategyId: string): string {
    const params = new URLSearchParams();
    if (evalPeriodStart) params.set("period_start", evalPeriodStart);
    if (evalPeriodEnd) params.set("period_end", evalPeriodEnd);
    if (fromParam) params.set("from", fromParam);
    const query = params.toString();
    return `/strategies/${strategyId}/evaluations${query ? `?${query}` : ""}`;
  }

  async function submitCreate(): Promise<void> {
    if (!title.trim()) {
      setCreateError(new Error("请填写策略名称"));
      return;
    }
    setSubmitting(true);
    setCreateError(null);
    try {
      const created = await api.strategies.create(
        {
          title: title.trim(),
          // 后端要求 content_md 与 template_code 至少一个非空：空白新建给最小骨架。
          content_md: templateCode ? null : BLANK_CONTENT_MD,
          template_code: templateCode || null,
        },
        newIdempotencyKey(),
      );
      await queryClient.invalidateQueries({ queryKey: ["strategies"] });
      toast.success(templateCode ? "已从模板复制策略" : "已创建空白策略");
      setCreating(false);
      setTitle("");
      setTemplateCode("");
      navigate(`/strategies/${created.strategy_id}/edit`);
    } catch (err) {
      setCreateError(err);
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <div className="strategy-page">
      <header className="strategy-head">
        <div>
          <h1>认知策略</h1>
          <p className="muted">
            把自己的交易原则写成 Markdown，抽取为可确认的规则，再按期间评估「声明 vs 实际」。
          </p>
        </div>
        <div className="strategy-actions">
          <Button type="button" onClick={() => setCreating(true)}>
            新建策略
          </Button>
          <Link className="btn btn-ghost" to="/strategies/templates">
            模板库
          </Link>
          <Link className="btn btn-ghost" to="/persona">
            人物画像
          </Link>
          <Link className="btn btn-ghost" to="/strategies/compare">
            对比
          </Link>
        </div>
      </header>

      <StrategyDisclaimer />

      <StrategyProblemView error={listQuery.error} onRetry={() => void listQuery.refetch()} />

      {!listQuery.isLoading && !listQuery.error && items.length === 0 ? (
        <section className="strategy-empty" aria-label="空策略">
          <h2>还没有策略</h2>
          <p>
            {guideEvaluate ? "人物画像需要一次覆盖该期间的认知策略评估，请先创建认知策略。" : ""}
            可以先从模板开始，也可以新建空白文档；<strong>先写一条规则也可以开始</strong>，至少确认 1 条规则后才能激活并评估。
          </p>
          <div className="strategy-actions">
            <Button type="button" onClick={() => setCreating(true)}>
              新建策略
            </Button>
            <Link className="btn btn-ghost" to="/strategies/templates">
              浏览 3 个模板
            </Link>
          </div>
        </section>
      ) : null}

      {current ? (
        <section className="strategy-card" aria-label="当前策略">
          <div className="strategy-card-head">
            <div>
              <p className="strategy-eyebrow">当前策略</p>
              <h2>
                <Link to={`/strategies/${current.strategy_id}`}>{current.title}</Link>
              </h2>
              <p className="muted">
                版本 v{current.current_version_no} · {docStatusLabel(current.status)}
                {current.template_code ? ` · 模板 ${current.template_code}` : ""}
              </p>
            </div>
            <ToneTag tone={current.status === "active" ? "ok" : current.status === "archived" ? "muted" : "warn"}>
              {docStatusLabel(current.status)}
            </ToneTag>
            <CardHelp page="策略中心" card="当前策略" corner />
          </div>

          <StrategyProblemView
            error={detailQuery.error}
            onRetry={() => void detailQuery.refetch()}
          />
          <StrategyProblemView
            error={evaluationsQuery.error}
            onRetry={() => void evaluationsQuery.refetch()}
          />

          <div className="strategy-kpis">
            <div className="strategy-kpi">
              <span className="strategy-kpi-label">
                已确认规则（全部版本）
                <CardHelp page="策略中心" card="已确认规则（全部版本）" />
              </span>
              <strong>{detailQuery.isError ? "—" : (ruleCounts["confirmed"] ?? 0)}</strong>
              <span className="muted">
                {detailQuery.isError
                  ? "规则计数加载失败，用重试重新拉取"
                  : `跨版本合计 · 待确认 ${draftCount ?? 0} · 已拒绝 ${ruleCounts["rejected"] ?? 0}`}
              </span>
            </div>
            <div className="strategy-kpi">
              <span className="strategy-kpi-label">
                最新评估：规则符合
                <CardHelp page="策略中心" card="最新评估" />
              </span>
              {latestRun ? (
                <>
                  <strong>
                    {summaryNumber(latestRun, "N") ?? "—"}/{summaryNumber(latestRun, "M") ?? "—"}
                  </strong>
                  <span className="muted">
                    N/M（符合规则数 / 可判定规则数） · {latestRun.period_start} ~ {latestRun.period_end} ·{" "}
                    {evalStatusLabel(latestRun.status)}
                  </span>
                </>
              ) : (
                <>
                  <strong>—</strong>
                  <span className="muted">
                    {evaluationsQuery.isError ? "评估加载失败" : "还没有评估"}
                  </span>
                </>
              )}
            </div>
            <div className="strategy-kpi">
              <span className="strategy-kpi-label">
                双覆盖
                <CardHelp page="策略中心" card="双覆盖" />
              </span>
              <strong>
                {latestRun ? `${summaryNumber(latestRun, "rule_coverage") ?? "—"}%` : "—"} /{" "}
                {latestRun ? `${summaryNumber(latestRun, "data_coverage") ?? "—"}%` : "—"}
              </strong>
              <span className="muted">规则覆盖 / 数据覆盖（后端整数百分比）</span>
            </div>
          </div>

          {draftCount ? (
            <p className="strategy-note">
              全部版本有 <strong>{draftCount}</strong> 条待确认规则；当前版本的规则口径请见概览，
              未确认的规则不会进入评估。
              <Link to={`/strategies/${current.strategy_id}/rules`}>去审核当前版本</Link>
            </p>
          ) : null}

          <div className="strategy-actions">
            <Link className="btn" to={`/strategies/${current.strategy_id}/edit`}>
              编辑文档
            </Link>
            <Link className="btn btn-ghost" to={`/strategies/${current.strategy_id}/rules`}>
              规则审核
            </Link>
            <Popover open={guideEvaluate && Boolean(current)} onOpenChange={setEvalGuideOpen}>
              <PopoverAnchor asChild>
                <Link
                  className="btn btn-ghost"
                  to={`/strategies/${current.strategy_id}/evaluations`}
                >
                  评估
                </Link>
              </PopoverAnchor>
              <PopoverContent
                align="start"
                className="strategy-eval-guide-popover"
                data-testid="strategy-eval-guide-popover"
              >
                <h3>完成评估，补齐知行一致度</h3>
                <p className="muted">
                  人物画像的「知行一致度」需要覆盖该期间的规则评估。可以先去完善认知策略，或直接完成一次评估。
                </p>
                {evalPeriodStart && evalPeriodEnd ? (
                  <p className="muted">
                    画像期间：{evalPeriodStart} ~ {evalPeriodEnd}
                  </p>
                ) : null}
                <ul className="strategy-eval-guide-list">
                  <li>策略状态：{docStatusLabel(current.status)}</li>
                  <li>
                    已确认规则：{ruleCounts["confirmed"] ?? 0} 条；待确认：{draftCount ?? 0} 条
                  </li>
                </ul>
                <div className="strategy-actions">
                  <Link className="btn btn-ghost" to={`/strategies/${current.strategy_id}`}>
                    完善认知策略
                  </Link>
                  <Link className="btn" to={evaluationsLink(current.strategy_id)}>
                    去完成评估
                  </Link>
                </div>
              </PopoverContent>
            </Popover>
            <Link className="btn btn-ghost" to={`/strategies/${current.strategy_id}/versions`}>
              版本
            </Link>
            {latestRun ? (
              <Link
                className="btn btn-ghost"
                to={`/strategies/${current.strategy_id}/evaluations/${latestRun.run_id}`}
              >
                打开最新报告
              </Link>
            ) : null}
          </div>
        </section>
      ) : null}

      <section aria-label="策略列表" className="strategy-section">
        <div className="strategy-section-head">
          <h2>
            全部策略
            <CardHelp page="策略中心" card="策略列表" />
          </h2>
          <label className="strategy-inline">
            状态
            <select
              className="strategy-select"
              aria-label="按状态筛选策略"
              value={statusFilter}
              onChange={(event) => setStatusFilter(event.target.value)}
            >
              <option value="">全部</option>
              <option value="draft">草稿</option>
              <option value="active">已激活</option>
              <option value="archived">已归档</option>
            </select>
          </label>
        </div>

        {listQuery.isLoading ? <p className="muted">加载策略列表…</p> : null}
        {items.length > 0 ? (
          <ul className="strategy-list">
            {items.map((item) => (
              <li key={item.strategy_id} className="strategy-list-item">
                <div>
                  <Link to={`/strategies/${item.strategy_id}`} className="strategy-list-title">
                    {item.title}
                  </Link>
                  <p className="muted">
                    v{item.current_version_no} · 更新于 {formatDateTime(item.updated_at)}
                  </p>
                </div>
                <div className="strategy-list-meta">
                  <ToneTag tone={item.status === "active" ? "ok" : item.status === "archived" ? "muted" : "warn"}>
                    {docStatusLabel(item.status)}
                  </ToneTag>
                  <Link className="btn btn-ghost" to={`/strategies/${item.strategy_id}`}>
                    打开
                  </Link>
                </div>
              </li>
            ))}
          </ul>
        ) : null}
        {!listQuery.isLoading && items.length > 0 && listQuery.data?.next_cursor ? (
          <p className="muted">还有更多策略；请用状态筛选缩小范围（P1 每次最多返回 50 条）。</p>
        ) : null}
      </section>

      <section className="strategy-entry-grid" aria-label="分析入口">
        <Link to="/persona" className="strategy-entry">
          <h3>人物画像</h3>
          <p>按中性标签看仓位、集中度、行业结构等维度；默认年初至今，样本不足只显示空态。</p>
        </Link>
        <Link to="/strategies/compare" className="strategy-entry">
          <h3>三种对比</h3>
          <p>声明 vs 实际、期间 A/B、版本 A/B；先展示口径差异，再展示差异，不输出买卖建议。</p>
        </Link>
        <Link to="/strategies/templates" className="strategy-entry">
          <h3>模板库</h3>
          <p>均衡配置 / 趋势跟随 / 低频持有；复制后规则全部为待确认，需要逐条确认。</p>
        </Link>
      </section>

      <Dialog
        open={creating}
        onOpenChange={(open) => {
          setCreating(open);
          if (!open) setCreateError(null);
        }}
      >
        <DialogContent>
          <DialogHeader>
            <DialogTitle>新建策略</DialogTitle>
            <DialogDescription>
              选择模板会复制模板正文（规则仍是待确认）；空白文档会带一行标题骨架，创建后直接在编辑器里写正文。
            </DialogDescription>
          </DialogHeader>
          <label className="strategy-field">
            <span>策略名称</span>
            <Input
              aria-label="策略名称"
              value={title}
              maxLength={120}
              placeholder="如：我的低频持有规则"
              onChange={(event) => setTitle(event.target.value)}
            />
          </label>
          <label className="strategy-field">
            <span>起始内容</span>
            <select
              className="strategy-select"
              aria-label="起始内容"
              value={templateCode}
              onChange={(event) => setTemplateCode(event.target.value)}
            >
              <option value="">空白文档（带一行标题骨架）</option>
              {(templatesQuery.data?.items ?? []).map((template) => (
                <option key={template.code} value={template.code}>
                  {template.name}（规则 {template.rule_count_min}~{template.rule_count_max} 条）
                </option>
              ))}
            </select>
          </label>
          <ProblemView error={createError} />
          <DialogFooter>
            <Button type="button" variant="secondary" onClick={() => setCreating(false)}>
              取消
            </Button>
            <Button type="button" loading={submitting} onClick={() => void submitCreate()}>
              创建并编辑
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
      <StrategyGuide />
    </div>
  );
}
