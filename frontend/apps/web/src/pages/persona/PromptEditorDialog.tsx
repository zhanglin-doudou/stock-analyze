import { useEffect, useState, type ReactElement } from "react";
import type { PromptTemplateOut } from "@sa/api-client";
import { api } from "../../client";
import { toProblem } from "../../ui/Problem";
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

const PURPOSE = "persona" as const;
const TEMPLATE_KEY = "comment" as const;

/** 人物画像短评提示词弹窗（T-PR-10）：复用通用提示词模板 API-125~127（若匹配 CAS）。 */
export function PromptEditorDialog({
  open,
  onOpenChange,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
}): ReactElement {
  const [template, setTemplate] = useState<PromptTemplateOut | null>(null);
  const [draft, setDraft] = useState("");
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!open) return;
    let cancelled = false;
    setLoading(true);
    setError(null);
    setTemplate(null);
    void api.promptTemplates
      .get(PURPOSE, TEMPLATE_KEY)
      .then((data) => {
        if (cancelled) return;
        setTemplate(data);
        setDraft(data.content);
      })
      .catch((err: unknown) => {
        if (cancelled) return;
        setError(toProblem(err).user_message);
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [open]);

  async function save(): Promise<void> {
    if (!template) return;
    setSaving(true);
    setError(null);
    try {
      const next = await api.promptTemplates.put(
        PURPOSE,
        TEMPLATE_KEY,
        { content: draft },
        template.content_hash,
      );
      setTemplate(next);
      setDraft(next.content);
      toast.success("提示词已保存，仅影响之后生成的短评。");
    } catch (err) {
      const problem = toProblem(err);
      setError(
        problem.code === "PROMPT_TEMPLATE_CONFLICT"
          ? "提示词已被其他标签页修改，请关闭弹窗后重新打开刷新。"
          : problem.user_message,
      );
    } finally {
      setSaving(false);
    }
  }

  async function revert(): Promise<void> {
    setSaving(true);
    setError(null);
    try {
      const next = await api.promptTemplates.revert(PURPOSE, TEMPLATE_KEY);
      setTemplate(next);
      setDraft(next.content);
      toast.success("已恢复系统默认提示词。");
    } catch (err) {
      setError(toProblem(err).user_message);
    } finally {
      setSaving(false);
    }
  }

  const dirty = template !== null && draft !== template.content;
  const variables = template?.variables ?? [];

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="persona-dialog tw-max-w-2xl">
        <DialogHeader>
          <DialogTitle>编辑画像短评提示词</DialogTitle>
          <DialogDescription>
            系统提示词固定只读；用户提示词可使用占位符：
            {variables.length > 0 ? variables.map((name) => `{{${name}}}`).join("、") : "—"}
          </DialogDescription>
        </DialogHeader>

        {loading ? <p className="muted">加载提示词…</p> : null}
        {error ? (
          <p className="persona-inline-error" role="alert">
            {error}
          </p>
        ) : null}

        {template ? (
          <>
            <div className="persona-prompt-block">
              <span className="persona-field-label">系统提示词（固定只读）</span>
              <pre className="persona-system-prompt">{template.system_prompt ?? "（无）"}</pre>
            </div>
            <label className="persona-prompt-block">
              <span className="persona-field-label">用户提示词模板（最多 {template.max_length} 字符）</span>
              <textarea
                aria-label="用户提示词模板"
                className="persona-prompt-textarea"
                value={draft}
                disabled={saving}
                rows={12}
                onChange={(event) => setDraft(event.target.value)}
              />
            </label>
            <p className="muted persona-prompt-meta">
              {template.is_default ? "当前为系统默认" : "当前为自定义副本"} · 版本 hash{" "}
              <code>{template.content_hash.slice(0, 19)}…</code>
              {dirty ? <span className="persona-dirty"> · 有未保存的修改</span> : null}
            </p>
          </>
        ) : null}

        <DialogFooter>
          <Button
            type="button"
            variant="secondary"
            disabled={!template || saving}
            onClick={() => void revert()}
          >
            恢复默认
          </Button>
          <Button type="button" variant="secondary" onClick={() => onOpenChange(false)}>
            关闭
          </Button>
          <Button
            type="button"
            loading={saving}
            disabled={!template || !dirty}
            onClick={() => void save()}
          >
            保存提示词
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
