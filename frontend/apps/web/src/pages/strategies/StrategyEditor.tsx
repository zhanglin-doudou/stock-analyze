import { useEffect, useRef, useState, type ReactElement } from "react";
import { useOutletContext } from "react-router-dom";
import { isApiProblemError, newIdempotencyKey } from "@sa/api-client";
import { api } from "../../client";
import { ProblemView } from "../../ui/Problem";
import { JobProgress } from "../../ui/JobProgress";
import { toast } from "../../ui/Toast";
import { Button } from "@/components/ui/button";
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
import { Input, Textarea } from "@/components/ui/input";
import { extractionStatusLabel } from "./format";
import { ExtractionResultPanel, StrategyDisclaimer, StrategyMarkdown, ToneTag } from "./shared";
import type { StrategyOutletContext } from "./StrategyLayout";
import "./strategies.css";

/** 文档编辑（/strategies/:id/edit）：Markdown + 安全预览 + If-Match 乐观锁。 */
export function StrategyEditor(): ReactElement {
  const { strategyId, detail, refresh, archived } = useOutletContext<StrategyOutletContext>();
  const current = detail.current_version;
  const [content, setContent] = useState(current?.content_md ?? "");
  const [changeNote, setChangeNote] = useState("");
  const [mode, setMode] = useState<"edit" | "preview">("edit");
  const [saving, setSaving] = useState(false);
  const [ruleDialogOpen, setRuleDialogOpen] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [conflict, setConflict] = useState(false);
  const [jobId, setJobId] = useState<string | null>(null);
  const [jobRunning, setJobRunning] = useState(false);
  const [extracting, setExtracting] = useState(false);
  // 手动触发抽取后自动展开「抽取结果」面板（默认折叠）。
  const [revealSignal, setRevealSignal] = useState(0);

  // 版本变化（保存成功/切换版本）后同步编辑器；同版本的后台刷新不覆盖未保存编辑。
  const syncedVersion = useRef(current?.version_id);
  useEffect(() => {
    if (syncedVersion.current === current?.version_id) return;
    syncedVersion.current = current?.version_id;
    setContent(current?.content_md ?? "");
  }, [current?.version_id, current?.content_md]);

  const dirty = content !== (current?.content_md ?? "");
  const existingRuleCount = detail.rules.filter(
    (rule) => rule.source_version_id === detail.current_version_id && rule.status !== "superseded",
  ).length;

  async function save(ruleAction: "keep" | "clear"): Promise<void> {
    setRuleDialogOpen(false);
    setSaving(true);
    setError(null);
    setConflict(false);
    try {
      await api.strategies.update(
        strategyId,
        {
          content_md: content,
          change_note: changeNote.trim() || null,
          rule_action: ruleAction,
        },
        JSON.stringify(detail.version),
      );
      setChangeNote("");
      toast.success("已保存；如内容有变化会生成新版本");
      await refresh();
    } catch (err) {
      setError(err);
      if (isApiProblemError(err) && err.code === "VERSION_CONFLICT") setConflict(true);
    } finally {
      setSaving(false);
    }
  }

  function handleSaveClick(): void {
    if (existingRuleCount > 0) {
      setRuleDialogOpen(true);
      return;
    }
    void save("keep");
  }

  async function extract(): Promise<void> {
    if (!detail.current_version_id) return;
    setExtracting(true);
    setError(null);
    try {
      const accepted = await api.strategies.extract(
        strategyId,
        detail.current_version_id,
        newIdempotencyKey(),
      );
      setJobId(accepted.job_id);
      setJobRunning(true);
      setRevealSignal((value) => value + 1);
      toast.success("已提交抽取任务");
      // 回读详情拿到 extraction_status=pending，按钮在任务期保持禁用，避免重复点击触发 409。
      await refresh();
    } catch (err) {
      setError(err);
    } finally {
      setExtracting(false);
    }
  }

  return (
    <div className="strategy-stack">
      <StrategyDisclaimer />

      <section className="strategy-card" aria-label="文档编辑">
        <div className="strategy-card-head">
          <div>
            <h2>策略正文</h2>
            <p className="muted">
              当前 v{current?.version_no ?? 0}
              {current ? ` · ${extractionStatusLabel(current.extraction_status)}` : ""}
              {archived ? " · 已归档（只读）" : ""}
            </p>
          </div>
          <div className="strategy-actions">
            {current ? <ToneTag tone={dirty ? "warn" : "muted"}>{dirty ? "有未保存修改" : "已同步"}</ToneTag> : null}
            <div className="strategy-toggle" role="group" aria-label="编辑或预览">
              <button
                type="button"
                className={mode === "edit" ? "is-active" : ""}
                aria-pressed={mode === "edit"}
                onClick={() => setMode("edit")}
              >
                编辑
              </button>
              <button
                type="button"
                className={mode === "preview" ? "is-active" : ""}
                aria-pressed={mode === "preview"}
                onClick={() => setMode("preview")}
              >
                预览
              </button>
            </div>
          </div>
        </div>

        <ProblemView error={error} onRetry={conflict ? () => void refresh() : undefined} />
        {conflict ? (
          <p className="strategy-note">
            版本冲突：文档已被其他操作更新。请先
            <button type="button" className="btn-text" onClick={() => void refresh()}>
              重新加载最新版本
            </button>
            再保存（当前编辑内容不会丢失）。
          </p>
        ) : null}

        {mode === "edit" ? (
          <Textarea
            aria-label="策略正文 Markdown"
            className="strategy-editor"
            value={content}
            disabled={archived}
            spellCheck={false}
            onChange={(event) => setContent(event.target.value)}
          />
        ) : (
          <div className="strategy-preview">
            <StrategyMarkdown content={content} />
          </div>
        )}

        {!archived ? (
          <div className="strategy-form-row">
            <label className="strategy-field strategy-field-grow">
              <span>变更说明（可选）</span>
              <Input
                aria-label="变更说明"
                value={changeNote}
                maxLength={500}
                placeholder="如：把单票权重上限从 0.2 调到 0.15"
                onChange={(event) => setChangeNote(event.target.value)}
              />
            </label>
            <Button type="button" loading={saving} disabled={!dirty} onClick={handleSaveClick}>
              保存新版本
            </Button>
          </div>
        ) : null}

        <p className="muted">
          保存使用 <code>If-Match</code> 文档版本 {detail.version}；正文未变化时后端不会生成新版本。Markdown 预览默认禁用原始
          HTML。
        </p>
      </section>

      <AlertDialog open={ruleDialogOpen} onOpenChange={setRuleDialogOpen}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>保存新版本，如何处理已有规则？</AlertDialogTitle>
            <AlertDialogDescription>
              当前版本已有 {existingRuleCount} 条规则。保留规则会将它们复制到新版本；清空规则则新版本不包含规则
              （历史版本中的规则仍保留）。
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel disabled={saving}>取消</AlertDialogCancel>
            <AlertDialogAction
              className="tw-bg-destructive tw-text-destructive-foreground hover:tw-opacity-90"
              disabled={saving}
              onClick={() => void save("clear")}
            >
              清空规则
            </AlertDialogAction>
            <AlertDialogAction disabled={saving} onClick={() => void save("keep")}>
              保留规则
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>

      {!archived ? (
        <section className="strategy-card" aria-label="抽取规则">
          <div className="strategy-card-head">
            <h2>从正文抽取规则</h2>
            <Button
              type="button"
              loading={extracting}
              disabled={
                !detail.current_version_id ||
                dirty ||
                jobRunning ||
                current?.extraction_status === "pending"
              }
              onClick={() => void extract()}
            >
              {jobRunning || current?.extraction_status === "pending" ? "抽取中…" : "抽取规则"}
            </Button>
          </div>
          <p className="muted">
            抽取结果全部是「待确认」；未确认的规则不会进入评估。请先保存正文（有未保存修改时按钮禁用）。
          </p>
          <ExtractionResultPanel version={current} revealSignal={revealSignal} />
          {jobId ? (
            <JobProgress
              jobId={jobId}
              scope="extraction"
              onDone={(status) => {
                setJobRunning(false);
                if (status === "succeeded") {
                  toast.success("抽取完成，请逐条确认");
                  void refresh();
                } else if (status === "failed") {
                  toast.error("抽取失败；可修正正文后重试");
                  void refresh();
                }
              }}
            />
          ) : null}
        </section>
      ) : null}
    </div>
  );
}
