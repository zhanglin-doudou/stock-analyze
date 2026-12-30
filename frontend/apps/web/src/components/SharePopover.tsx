import { useEffect, useRef, useState, type ReactElement } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import { api } from "../client";
import { detectShareScreenshotDevice, downloadShareImage, shareImageFilename } from "../lib/shareImage";
import { useCopy } from "../lib/useCopy";
import { toProblem } from "../ui/Problem";
import { toast } from "../ui/Toast";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Button } from "@/components/ui/button";
import {
  CheckIcon,
  CopyIcon,
  DownloadIcon,
  Share1Icon,
} from "@/components/ui/radix-icons";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import "./share-popover.css";

/** 统一分享链接的最小字段（报告分享与人物画像分享共用）。 */
export interface ShareLink {
  share_id: string;
  url: string;
}

export interface SharePopoverProps {
  /** 是否允许生成链接；false 时按钮禁用并展示 hint。 */
  shareable: boolean;
  /** 不可生成时的原因说明（可空）。 */
  hint?: string | null;
  /** 依赖标识（报告 ID / 画像区间）：变化时重置并重新回显活跃链接。 */
  reloadKey: string;
  loadShare: () => Promise<{ share?: ShareLink | null }>;
  createShare: () => Promise<{ share?: ShareLink | null }>;
  revokeShare: (shareId: string) => Promise<void>;
  className?: string;
  ariaLabel?: string;
  popoverLabel?: string;
}

/**
 * 统一分享 Popover（2026-12-28）：
 * - 报告分享与人物画像分享共用同一入口，无活跃链接显示「生成分享链接」，已有链接显示「查看分享链接」；
 * - 打开/切换对象时回显活跃链接，生成/复制/图片分享/撤销（二次确认）行为一致；
 * - 弹层只保留分享内容安全提示 + 链接与操作，不再堆叠业务说明。
 */
export function SharePopover({
  shareable,
  hint = null,
  reloadKey,
  loadShare,
  createShare,
  revokeShare,
  className,
  ariaLabel = "分享链接",
  popoverLabel = "分享链接",
}: SharePopoverProps): ReactElement {
  const [open, setOpen] = useState(false);
  const [share, setShare] = useState<ShareLink | null>(null);
  const [loadingShare, setLoadingShare] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [reloadToken, setReloadToken] = useState(0);
  const [creating, setCreating] = useState(false);
  const [revoking, setRevoking] = useState(false);
  const [savingImage, setSavingImage] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const [confirmOpen, setConfirmOpen] = useState(false);
  const [revokedNote, setRevokedNote] = useState(false);
  const { status: copyStatus, copy } = useCopy();
  const location = useLocation();
  const navigate = useNavigate();
  const loadRef = useRef(loadShare);
  loadRef.current = loadShare;

  useEffect(() => {
    let cancelled = false;
    setShare(null);
    setLoadError(null);
    setActionError(null);
    setRevokedNote(false);
    setConfirmOpen(false);
    if (!shareable || !reloadKey) {
      setLoadingShare(false);
      return;
    }
    setLoadingShare(true);
    void loadRef
      .current()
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
  }, [reloadKey, shareable, reloadToken]);

  async function handleCreate(): Promise<void> {
    if (!shareable || creating) return;
    setCreating(true);
    setActionError(null);
    try {
      const next = await createShare();
      if (!next.share) {
        setActionError("链接生成失败，请重试。");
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
  }

  async function handleRevoke(): Promise<void> {
    if (!share || revoking) return;
    setRevoking(true);
    setActionError(null);
    try {
      await revokeShare(share.share_id);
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

  async function handleSaveImage(): Promise<void> {
    if (!share || savingImage) return;
    setSavingImage(true);
    setActionError(null);
    try {
      const blob = await api.shares.screenshot({
        url: share.url,
        device: detectShareScreenshotDevice(),
      });
      downloadShareImage(blob, shareImageFilename(document.title));
      toast.success("图片已生成，已开始下载。");
    } catch (err) {
      const problem = toProblem(err);
      if (problem.status === 401) {
        const next = `${location.pathname}${location.search}`;
        navigate(`/login?next=${encodeURIComponent(next)}`);
        return;
      }
      setActionError(problem.user_message);
      toast.error(problem.user_message);
    } finally {
      setSavingImage(false);
    }
  }

  return (
    <section
      className={`share-popover${className ? ` ${className}` : ""}`}
      aria-label={ariaLabel}
    >
      <Popover
        open={open && shareable}
        onOpenChange={(next) => {
          if (!shareable) return;
          setOpen(next);
          if (!next) setActionError(null);
        }}
      >
        <PopoverTrigger asChild>
          <Button
            type="button"
            variant="secondary"
            className="share-popover-trigger"
            disabled={!shareable}
            aria-busy={loadingShare || undefined}
          >
            <Share1Icon width={16} height={16} aria-hidden="true" />
            {share ? "查看分享链接" : "生成分享链接"}
          </Button>
        </PopoverTrigger>
        <PopoverContent
          className="share-popover-content"
          style={{ width: 320, maxWidth: "calc(100vw - 24px)" }}
          align="end"
          sideOffset={6}
          aria-label={popoverLabel}
          onInteractOutside={(event) => {
            if (confirmOpen) event.preventDefault();
          }}
        >
          <div className="share-popover-panel">
            <p className="share-popover-safety" role="note">
              分享内容安全，不包含账号信息；请妥善保管链接，避免转发给不可信的人。
            </p>

            {loadingShare ? (
              <p className="share-popover-status" role="status">
                正在读取链接状态…
              </p>
            ) : null}

            {loadError ? (
              <div>
                <p className="share-popover-error" role="alert">
                  {loadError}
                </p>
                <Button
                  size="sm"
                  variant="outline"
                  onClick={() => setReloadToken((value) => value + 1)}
                >
                  重试
                </Button>
              </div>
            ) : null}

            {revokedNote ? (
              <p className="share-popover-note" role="status">
                上一版链接已失效，可重新生成。
              </p>
            ) : null}

            {actionError && !confirmOpen ? (
              <p className="share-popover-error" role="alert">
                {actionError}
              </p>
            ) : null}

            {!loadingShare && !loadError && share ? (
              <>
                <input
                  className="share-popover-url"
                  value={share.url}
                  readOnly
                  aria-label="分享链接地址"
                  onFocus={(event) => event.currentTarget.select()}
                />
                <div className="share-popover-actions">
                  <Button size="sm" variant="outline" onClick={copyLink}>
                    {copyStatus === "copied" ? (
                      <CheckIcon aria-hidden="true" />
                    ) : (
                      <CopyIcon aria-hidden="true" />
                    )}
                    {copyStatus === "copied" ? "已复制" : "复制"}
                  </Button>
                  <Button
                    size="sm"
                    variant="outline"
                    loading={savingImage}
                    disabled={savingImage}
                    onClick={() => void handleSaveImage()}
                  >
                    <span className="share-popover-open">
                      <DownloadIcon aria-hidden="true" />
                      图片分享
                    </span>
                  </Button>
                  <Button
                    size="sm"
                    variant="ghost"
                    className="share-popover-revoke"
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
                        撤销后链接立即失效，之后可以重新生成。
                      </AlertDialogDescription>
                    </AlertDialogHeader>
                    {actionError ? (
                      <p className="share-popover-error" role="alert">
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
                          void handleRevoke();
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
              <Button
                size="sm"
                loading={creating}
                disabled={creating || !shareable}
                onClick={() => void handleCreate()}
              >
                {creating ? "生成中…" : "生成分享链接"}
              </Button>
            ) : null}
          </div>
        </PopoverContent>
      </Popover>
      {!shareable && hint ? <p className="share-popover-hint">{hint}</p> : null}
    </section>
  );
}
