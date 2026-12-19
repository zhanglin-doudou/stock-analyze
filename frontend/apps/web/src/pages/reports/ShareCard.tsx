import { useCallback, useEffect, useState, type ReactElement } from "react";
import type { ReportDetailOut, ReportShareOut } from "@sa/api-client";
import { newIdempotencyKey } from "@sa/api-client";
import { api } from "../../client";
import { FromNow } from "../../components/FromNow";
import { formatChatDateTime } from "../../lib/datetime";
import { useCopy } from "../../lib/useCopy";
import { toProblem } from "../../ui/Problem";
import { toast } from "../../ui/Toast";
import { AlertDialog, AlertDialogAction, AlertDialogCancel, AlertDialogContent, AlertDialogDescription, AlertDialogFooter, AlertDialogHeader, AlertDialogTitle } from "@/components/ui/alert-dialog";
import { Button } from "@/components/ui/button";
import { CheckIcon, CopyIcon, ExternalLinkIcon, Share1Icon } from "@/components/ui/radix-icons";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";

interface ShareCardProps {
  report: ReportDetailOut | null;
}

/**
 * Tooltip 通过 Portal 挂到 body，Radix Popover 会把它当作「外部交互」而关闭分享卡。
 * 命中 tooltip 内容时取消关闭；tooltip 本身仍由 hover/focus 控制。
 */
function isTooltipPortalEvent(event: Event): boolean {
  const original = (event as CustomEvent<{ originalEvent?: Event }>).detail?.originalEvent;
  const target = original?.target;
  return target instanceof Element && target.closest('[role="tooltip"]') !== null;
}

/**
 * 报告分享卡（登录后 `/reports` 右侧栏）：
 * - 打开报告时查询 API-130，刷新后能回显当前活跃链接；
 * - 创建走 API-043（已有活跃链接时后端直接返回现有 share）；
 * - 撤销走 API-045，`AlertDialog` 二次确认，失败留在弹层内可重试。
 */
export function ShareCard({ report }: ShareCardProps): ReactElement {
  const reportId = report?.report_id ?? null;
  const shareable = Boolean(report && report.status === "succeeded" && report.content);
  const [open, setOpen] = useState(false);
  const [share, setShare] = useState<ReportShareOut | null>(null);
  const [loadingShare, setLoadingShare] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [reloadToken, setReloadToken] = useState(0);
  const [creating, setCreating] = useState(false);
  const [revoking, setRevoking] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const [confirmOpen, setConfirmOpen] = useState(false);
  const [revokedNote, setRevokedNote] = useState(false);
  const { status: copyStatus, copy } = useCopy();

  useEffect(() => {
    let cancelled = false;
    setShare(null);
    setLoadError(null);
    setActionError(null);
    setRevokedNote(false);
    setConfirmOpen(false);
    if (!reportId || !shareable) {
      setLoadingShare(false);
      return;
    }
    setLoadingShare(true);
    void api.shares
      .getForReport(reportId)
      .then((data) => {
        if (!cancelled) setShare(data.share ?? null);
      })
      .catch((err) => {
        if (!cancelled) setLoadError(toProblem(err).user_message);
      })
      .finally(() => {
        if (!cancelled) setLoadingShare(false);
      });
    return () => {
      cancelled = true;
    };
  }, [reportId, shareable, reloadToken]);

  const createShare = useCallback(async (): Promise<void> => {
    if (!reportId || creating) return;
    setCreating(true);
    setActionError(null);
    try {
      const next = await api.shares.create(reportId, newIdempotencyKey());
      if (!next.share) {
        setActionError("分享链接创建失败，请重试。");
        return;
      }
      setShare(next.share);
      setRevokedNote(false);
      const copied = await copy(next.share.url);
      toast.success(copied ? "分享链接已生成，已复制。" : "分享链接已生成，请手动复制。");
    } catch (err) {
      setActionError(toProblem(err).user_message);
    } finally {
      setCreating(false);
    }
  }, [copy, creating, reportId]);

  async function revokeShare(): Promise<void> {
    if (!share || revoking) return;
    setRevoking(true);
    setActionError(null);
    try {
      await api.shares.revoke(share.share_id);
      setShare(null);
      setConfirmOpen(false);
      setRevokedNote(true);
      toast.info("分享链接已撤销，可随时重新生成。");
    } catch (err) {
      const problem = toProblem(err);
      setActionError(problem.user_message);
      toast.error(problem.user_message);
    } finally {
      setRevoking(false);
    }
  }

  function copyLink(): void {
    if (!share) return;
    void copy(share.url).then((ok) => {
      if (ok) toast.success("链接已复制。");
      else toast.error("复制失败，请手动选择链接复制。");
    });
  }

  const hint = !report
    ? "打开一份已生成的报告后可分享。"
    : report.status !== "succeeded"
      ? "报告生成完成后可分享。"
      : !report.content
        ? "报告正文尚未生成，暂不能分享。"
        : null;

  return (
    <section className="reports-share" aria-label="报告分享">
      <Popover
        open={open}
        onOpenChange={(next) => {
          setOpen(next);
          if (!next) setActionError(null);
        }}
      >
        <PopoverTrigger asChild>
          <button
            type="button"
            className="reports-share-trigger"
            disabled={!shareable}
            aria-busy={loadingShare || undefined}
          >
            <span className="reports-share-title">
              <Share1Icon width={17} height={17} aria-hidden="true" />
              <span>分享</span>
            </span>
            <span className="reports-share-state">
              {loadingShare ? "读取中…" : share ? "已生成链接" : shareable ? "未生成链接" : "暂不可用"}
            </span>
          </button>
        </PopoverTrigger>
        <PopoverContent
          className="reports-share-popover"
          style={{ width: 320, maxWidth: "calc(100vw - 24px)" }}
          align="end"
          sideOffset={6}
          aria-label="分享链接"
          onPointerDownOutside={(event) => {
            if (isTooltipPortalEvent(event)) event.preventDefault();
          }}
          onInteractOutside={(event) => {
            if (confirmOpen || isTooltipPortalEvent(event)) event.preventDefault();
          }}
        >
          <div className="reports-share-panel">
            <h3>分享这份报告</h3>
            <p className="muted">拿到链接的人无需登录即可只读查看，不包含账号信息与生成过程。</p>

            {loadingShare ? (
              <p className="muted" role="status">
                正在读取分享状态…
              </p>
            ) : null}

            {loadError ? (
              <div>
                <p className="reports-error" role="alert">
                  {loadError}
                </p>
                <Button size="sm" variant="outline" onClick={() => setReloadToken((value) => value + 1)}>
                  重试
                </Button>
              </div>
            ) : null}

            {revokedNote ? (
              <p className="reports-share-note" role="status">
                上一版链接已失效，可重新生成。
              </p>
            ) : null}

            {actionError && !confirmOpen ? (
              <p className="reports-error" role="alert">
                {actionError}
              </p>
            ) : null}

            {!loadingShare && !loadError && share ? (
              <>
                <p className="muted">
                  创建于 <FromNow value={share.created_at} />
                </p>
                <p className="muted">
                  {share.expires_at
                    ? `有效期至 ${formatChatDateTime(share.expires_at)}`
                    : "永久有效，撤销后失效"}
                </p>
                <input
                  className="reports-share-url"
                  value={share.url}
                  readOnly
                  aria-label="分享链接地址"
                  onFocus={(event) => event.currentTarget.select()}
                />
                <div className="reports-share-actions">
                  <Button size="sm" variant="outline" onClick={copyLink}>
                    {copyStatus === "copied" ? (
                      <CheckIcon aria-hidden="true" />
                    ) : (
                      <CopyIcon aria-hidden="true" />
                    )}
                    {copyStatus === "copied" ? "已复制" : "复制"}
                  </Button>
                  <Button asChild size="sm" variant="outline">
                    <a href={share.url} target="_blank" rel="noreferrer noopener">
                      <span className="reports-share-open">
                        <ExternalLinkIcon aria-hidden="true" />
                        打开
                      </span>
                    </a>
                  </Button>
                  <Button
                    size="sm"
                    variant="ghost"
                    className="reports-share-revoke"
                    onClick={() => {
                      setActionError(null);
                      setConfirmOpen(true);
                    }}
                  >
                    撤销分享
                  </Button>
                </div>

                <AlertDialog
                  open={confirmOpen}
                  onOpenChange={(next) => {
                    if (!revoking) setConfirmOpen(next);
                  }}
                >
                  <AlertDialogContent>
                    <AlertDialogHeader>
                      <AlertDialogTitle>撤销这个分享链接？</AlertDialogTitle>
                      <AlertDialogDescription>
                        撤销后立即失效，已拿到链接的人将无法再打开；之后可以重新生成。
                      </AlertDialogDescription>
                    </AlertDialogHeader>
                    {actionError ? (
                      <p className="reports-error" role="alert">
                        {actionError}
                      </p>
                    ) : null}
                    <AlertDialogFooter>
                      <AlertDialogCancel disabled={revoking}>取消</AlertDialogCancel>
                      <AlertDialogAction
                        className="tw-bg-destructive tw-text-destructive-foreground hover:tw-opacity-90"
                        disabled={revoking}
                        aria-busy={revoking || undefined}
                        onClick={(event) => {
                          event.preventDefault();
                          void revokeShare();
                        }}
                      >
                        {revoking ? "撤销中…" : "确认撤销"}
                      </AlertDialogAction>
                    </AlertDialogFooter>
                  </AlertDialogContent>
                </AlertDialog>
              </>
            ) : null}

            {!loadingShare && !loadError && !share ? (
              <Button size="sm" loading={creating} disabled={creating || !shareable} onClick={() => void createShare()}>
                {creating ? "生成中…" : "生成链接"}
              </Button>
            ) : null}
          </div>
        </PopoverContent>
      </Popover>
      {hint ? <p className="reports-share-hint">{hint}</p> : null}
    </section>
  );
}
