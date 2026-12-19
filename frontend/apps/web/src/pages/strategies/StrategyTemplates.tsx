import { useState, type ReactElement } from "react";
import { useNavigate } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { newIdempotencyKey } from "@sa/api-client";
import type { StrategyTemplate } from "@sa/api-client";
import { api } from "../../client";
import { queryKeys } from "../../data/queryClient";
import { ProblemView } from "../../ui/Problem";
import { toast } from "../../ui/Toast";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { StrategyDisclaimer, ToneTag } from "./shared";
import "./strategies.css";

/** 模板库（/strategies/templates）：3 个内置模板；复制后规则全部为待确认。 */
export function StrategyTemplates(): ReactElement {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const [selected, setSelected] = useState<StrategyTemplate | null>(null);
  const [title, setTitle] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<unknown>(null);

  const templatesQuery = useQuery({
    queryKey: queryKeys.strategyTemplates(),
    queryFn: () => api.strategyTemplates.list(),
  });

  function startCopy(template: StrategyTemplate): void {
    setSelected(template);
    setTitle(`${template.name}（副本）`);
    setError(null);
  }

  async function submitCopy(): Promise<void> {
    if (!selected) return;
    if (!title.trim()) {
      setError(new Error("请填写策略名称"));
      return;
    }
    setSubmitting(true);
    setError(null);
    try {
      const created = await api.strategies.create(
        { title: title.trim(), template_code: selected.code },
        newIdempotencyKey(),
      );
      await queryClient.invalidateQueries({ queryKey: ["strategies"] });
      toast.success("已复制模板；规则需要逐条确认");
      setSelected(null);
      navigate(`/strategies/${created.strategy_id}/rules`);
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
          <h1>策略模板库</h1>
          <p className="muted">
            3 个内置模板以代码常量维护；复制只改副本，模板本身不会被修改。
          </p>
        </div>
      </header>
      <StrategyDisclaimer />

      <ProblemView error={templatesQuery.error} onRetry={() => void templatesQuery.refetch()} />
      {templatesQuery.isLoading ? <p className="muted">加载模板…</p> : null}

      <div className="strategy-entry-grid">
        {(templatesQuery.data?.items ?? []).map((template) => (
          <article key={template.code} className="strategy-template-card">
            <div className="strategy-card-head">
              <h2>{template.name}</h2>
              {template.is_default ? <ToneTag tone="info">默认</ToneTag> : null}
            </div>
            <p>{template.description}</p>
            <dl className="strategy-dl">
              <div>
                <dt>适用</dt>
                <dd>{template.applicable}</dd>
              </div>
              <div>
                <dt>规则数量</dt>
                <dd>
                  {template.rule_count_min} ~ {template.rule_count_max} 条
                </dd>
              </div>
              <div>
                <dt>模板代码</dt>
                <dd>
                  <code>{template.code}</code>
                </dd>
              </div>
              <div>
                <dt>正文校验</dt>
                <dd>
                  <code>{template.content_sha256.slice(0, 12)}…</code>
                </dd>
              </div>
            </dl>
            <div className="strategy-actions">
              <Button type="button" onClick={() => startCopy(template)}>
                复制并新建
              </Button>
              <span className="muted">正文在复制后的文档中查看</span>
            </div>
          </article>
        ))}
      </div>

      <p className="strategy-note">
        说明：API-151 只返回模板元数据（名称/描述/适用范围/规则数量/正文哈希），不含正文；复制创建文档后才能读取正文。
      </p>

      <Dialog open={selected != null} onOpenChange={(open) => (open ? null : setSelected(null))}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>复制模板：{selected?.name}</DialogTitle>
            <DialogDescription>
              复制后会生成 v1 文档，规则全部为待确认；确认至少 1 条后才能激活。
            </DialogDescription>
          </DialogHeader>
          <label className="strategy-field">
            <span>策略名称</span>
            <Input
              aria-label="策略名称"
              value={title}
              maxLength={120}
              onChange={(event) => setTitle(event.target.value)}
            />
          </label>
          <ProblemView error={error} />
          <DialogFooter>
            <Button type="button" variant="secondary" onClick={() => setSelected(null)}>
              取消
            </Button>
            <Button type="button" loading={submitting} onClick={() => void submitCopy()}>
              复制并打开规则审核
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
