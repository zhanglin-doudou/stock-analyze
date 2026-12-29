import { useState, type ReactElement } from "react";
import { Link, NavLink, Outlet, useParams } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { newIdempotencyKey } from "@sa/api-client";
import type { StrategyDetail } from "@sa/api-client";
import { api } from "../../client";
import { queryKeys } from "../../data/queryClient";
import { isApiProblemError } from "@sa/api-client";
import { ProblemView } from "../../ui/Problem";
import { toast } from "../../ui/Toast";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
  AlertDialogTrigger,
} from "@/components/ui/alert-dialog";
import { Button } from "@/components/ui/button";
import { docStatusLabel } from "./format";
import { StrategyGuide } from "./StrategyGuide";
import { StrategyProblemView, ToneTag } from "./shared";
import "./strategies.css";

export interface StrategyOutletContext {
  strategyId: string;
  detail: StrategyDetail;
  /** 重新拉取详情（保存/确认/评估后由子页调用）。 */
  refresh: () => Promise<void>;
  archived: boolean;
}

/** 策略详情外壳（/strategies/:strategyId）：标题、状态、操作与 Tab。 */
export function StrategyLayout(): ReactElement {
  const { strategyId = "" } = useParams();
  const queryClient = useQueryClient();
  const [busy, setBusy] = useState(false);
  const [actionError, setActionError] = useState<unknown>(null);

  const detailQuery = useQuery({
    queryKey: queryKeys.strategy(strategyId),
    queryFn: () => api.strategies.get(strategyId),
    enabled: Boolean(strategyId),
  });

  const detail = detailQuery.data;
  const archived = detail?.status === "archived";

  async function refresh(): Promise<void> {
    await queryClient.invalidateQueries({ queryKey: ["strategies"] });
  }

  async function activate(): Promise<void> {
    if (!detail) return;
    setBusy(true);
    setActionError(null);
    try {
      await api.strategies.activate(detail.strategy_id, JSON.stringify(detail.version), newIdempotencyKey());
      toast.success("策略已激活");
      await refresh();
    } catch (err) {
      setActionError(err);
      if (isApiProblemError(err) && err.code === "VERSION_CONFLICT") {
        // 冲突后必须回读最新文档版本；否则重试仍带旧的 If-Match，必然再次冲突。
        await queryClient.invalidateQueries({ queryKey: queryKeys.strategy(strategyId) });
        toast.error("版本已变化，已刷新最新版本，请重试");
      } else if (isApiProblemError(err) && err.code === "STRATEGY_ACTIVE_CONFLICT") {
        toast.error("已有激活中的策略，请先归档后再激活");
      } else if (isApiProblemError(err) && err.status === 422) {
        toast.error("还没有已确认的规则，无法激活");
      }
    } finally {
      setBusy(false);
    }
  }

  async function archive(): Promise<void> {
    if (!detail) return;
    setBusy(true);
    setActionError(null);
    try {
      await api.strategies.archive(detail.strategy_id, JSON.stringify(detail.version), newIdempotencyKey());
      toast.success("策略已归档（只读）");
      await refresh();
    } catch (err) {
      setActionError(err);
      if (isApiProblemError(err) && err.code === "VERSION_CONFLICT") {
        await queryClient.invalidateQueries({ queryKey: queryKeys.strategy(strategyId) });
        toast.error("版本已变化，已刷新最新版本，请重试");
      }
    } finally {
      setBusy(false);
    }
  }

  if (detailQuery.isLoading) {
    return <p className="muted">加载策略…</p>;
  }

  if (!detail) {
    return (
      <div className="strategy-page">
        <StrategyProblemView error={detailQuery.error} onRetry={() => void detailQuery.refetch()} />
        <p>
          <Link to="/strategies">返回策略中心</Link>
        </p>
      </div>
    );
  }

  const context: StrategyOutletContext = {
    strategyId,
    detail,
    refresh,
    archived,
  };

  return (
    <div className="strategy-page">
      <header className="strategy-head">
        <div>
          <h1>{detail.title}</h1>
          <p className="muted">
            当前版本 v{detail.current_version_no} · 文档版本 {detail.version}
            {detail.template_code ? ` · 模板 ${detail.template_code}` : ""}
          </p>
        </div>
        <div className="strategy-actions">
          <ToneTag tone={detail.status === "active" ? "ok" : archived ? "muted" : "warn"}>
            {docStatusLabel(detail.status)}
          </ToneTag>
          {!archived ? (
            <>
              <Link className="btn btn-ghost" to={`/strategies/${strategyId}/edit`}>
                编辑文档
              </Link>
              {detail.status === "active" ? null : (
                <Button
                  type="button"
                  variant="secondary"
                  loading={busy}
                  onClick={() => void activate()}
                  title="需要至少 1 条已确认规则"
                >
                  激活
                </Button>
              )}
              <AlertDialog>
                <AlertDialogTrigger asChild>
                  <Button type="button" variant="secondary" disabled={busy}>
                    归档
                  </Button>
                </AlertDialogTrigger>
                <AlertDialogContent>
                  <AlertDialogHeader>
                    <AlertDialogTitle>归档这条策略？</AlertDialogTitle>
                    <AlertDialogDescription>
                      归档后文档只读：不能再编辑、抽取或创建评估，历史版本与评估结果仍可查看。
                    </AlertDialogDescription>
                  </AlertDialogHeader>
                  <AlertDialogFooter>
                    <AlertDialogCancel>取消</AlertDialogCancel>
                    <AlertDialogAction onClick={() => void archive()}>确认归档</AlertDialogAction>
                  </AlertDialogFooter>
                </AlertDialogContent>
              </AlertDialog>
            </>
          ) : (
            <span className="muted">已归档：只读，编辑/抽取/评估已隐藏</span>
          )}
        </div>
      </header>

      <ProblemView error={actionError} />

      <nav className="strategy-tabs" aria-label="策略详情导航">
        <NavLink to={`/strategies/${strategyId}`} end>
          概览
        </NavLink>
        <NavLink to={`/strategies/${strategyId}/edit`}>文档</NavLink>
        <NavLink to={`/strategies/${strategyId}/rules`}>规则</NavLink>
        <NavLink to={`/strategies/${strategyId}/evaluations`}>评估</NavLink>
        <NavLink to={`/strategies/${strategyId}/versions`}>版本</NavLink>
      </nav>

      {/* key 跟随策略：切换策略时卸载子路由，清掉上一策略的版本号/编辑草稿/冲突状态。 */}
      <Outlet key={strategyId} context={context} />

      <StrategyGuide />
    </div>
  );
}
