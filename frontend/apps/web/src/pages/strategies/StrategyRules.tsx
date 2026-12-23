import { useState, type ReactElement } from "react";
import { useOutletContext } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { isApiProblemError, newIdempotencyKey } from "@sa/api-client";
import type {
  FeatureCatalog,
  StrategyRule,
  StrategyRuleCreateIn,
  StrategyRulePatchIn,
  StrategyRuleStatus,
} from "@sa/api-client";
import { api } from "../../client";
import { queryKeys } from "../../data/queryClient";
import { ProblemView } from "../../ui/Problem";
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
  AlertDialogTrigger,
} from "@/components/ui/alert-dialog";
import { QuestionText } from "@/components/ui/question-text";
import { CardHelp } from "./CardHelp";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input, Textarea } from "@/components/ui/input";
import {
  confidenceTier,
  formatScaled,
  formatThreshold,
  ruleParamsRows,
  scopeLabel,
  spanExcerpt,
  unitLabel,
} from "./format";
import { ExtractionResultPanel, RuleStatusTag, RuleTypeLabel, ruleTypeMeta, ToneTag } from "./shared";
import type { StrategyOutletContext } from "./StrategyLayout";
import "./strategies.css";
import { FromNow } from '../../ui/FromNow';

const STATUS_TABS: Array<{ value: string; label: string }> = [
  { value: "", label: "全部" },
  { value: "draft", label: "待确认" },
  { value: "confirmed", label: "已确认" },
  { value: "rejected", label: "已拒绝" },
  { value: "superseded", label: "已替代" },
];

/** R08 参数输入（其它规则类型后端不允许携带 rule_params）。 */
interface RuleParamsForm {
  stop_pct: string;
  target_pct: string;
  horizon_bars: string;
}

const EMPTY_PARAMS: RuleParamsForm = { stop_pct: "", target_pct: "", horizon_bars: "" };

function paramsBody(form: RuleParamsForm): Record<string, string> {
  return {
    stop_pct: form.stop_pct.trim(),
    target_pct: form.target_pct.trim(),
    horizon_bars: form.horizon_bars.trim(),
  };
}

/** 规则审核（/strategies/:id/rules）：逐条确认/拒绝、编辑阈值、手工创建。 */
export function StrategyRules(): ReactElement {
  const { strategyId, detail, refresh, archived } = useOutletContext<StrategyOutletContext>();
  const queryClient = useQueryClient();
  const [status, setStatus] = useState("");
  const [editing, setEditing] = useState<StrategyRule | null>(null);
  const [creating, setCreating] = useState(false);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [error, setError] = useState<unknown>(null);

  const featuresQuery = useQuery({
    queryKey: queryKeys.strategyFeatures(),
    queryFn: () => api.features.catalog(),
    staleTime: 10 * 60_000,
  });
  const rulesQuery = useQuery({
    queryKey: queryKeys.strategyRules(strategyId, status, detail.current_version_id ?? ""),
    queryFn: () =>
      api.strategies.rules(strategyId, {
        status: status || undefined,
        // 只取当前版本：跨版本同名规则会重复，历史版本可在「版本」页查看。
        version_id: detail.current_version_id ?? undefined,
        limit: 200,
      }),
  });

  const catalog: FeatureCatalog | undefined = featuresQuery.data;
  const rules = rulesQuery.data?.items ?? [];

  // tab 计数：列表按状态筛选只含当前 tab，计数另取当前版本全量（status="" 与列表同 key，只发一次）。
  const allRulesQuery = useQuery({
    queryKey: queryKeys.strategyRules(strategyId, "", detail.current_version_id ?? ""),
    queryFn: () =>
      api.strategies.rules(strategyId, {
        version_id: detail.current_version_id ?? undefined,
        limit: 200,
      }),
    enabled: Boolean(detail.current_version_id),
  });
  const statusCounts: Record<StrategyRuleStatus, number> = {
    draft: 0,
    confirmed: 0,
    rejected: 0,
    superseded: 0,
  };
  for (const item of allRulesQuery.data?.items ?? []) statusCounts[item.status] += 1;
  const totalCount = allRulesQuery.data?.items?.length;

  // span 需要原文：用版本列表把 source_version_id 映射到 version_no，再按需拉正文（同一版本只请求一次）。
  const versionsQuery = useQuery({
    queryKey: queryKeys.strategyVersions(strategyId, ""),
    queryFn: () => api.strategies.versions(strategyId, { limit: 200 }),
  });
  const versionNoById = new Map(
    (versionsQuery.data?.items ?? []).map((version) => [version.version_id, version.version_no]),
  );

  async function afterMutation(message: string): Promise<void> {
    toast.success(message);
    await queryClient.invalidateQueries({ queryKey: ["strategies"] });
    await refresh();
  }

  async function confirmRule(rule: StrategyRule): Promise<void> {
    setBusyId(rule.rule_id);
    setError(null);
    try {
      await api.strategies.confirmRule(
        strategyId,
        rule.rule_id,
        JSON.stringify(rule.rule_version),
        newIdempotencyKey(),
      );
      await afterMutation("规则已确认");
    } catch (err) {
      setError(err);
      if (
        isApiProblemError(err) &&
        (err.code === "VERSION_CONFLICT" || err.code === "STRATEGY_RULE_CONFLICT")
      ) {
        toast.error("规则状态已变化，请按提示处理后重试");
        await queryClient.invalidateQueries({ queryKey: ["strategies"] });
      }
    } finally {
      setBusyId(null);
    }
  }

  async function rejectRule(rule: StrategyRule): Promise<void> {
    setBusyId(rule.rule_id);
    setError(null);
    try {
      await api.strategies.rejectRule(
        strategyId,
        rule.rule_id,
        JSON.stringify(rule.rule_version),
        newIdempotencyKey(),
      );
      await afterMutation("规则已拒绝（保留原文审计）");
    } catch (err) {
      setError(err);
    } finally {
      setBusyId(null);
    }
  }

  return (
    <div className="strategy-stack">
      <div className="strategy-section-head">
        <h2>
          规则审核
          <CardHelp page="规则审核" card="规则审核" />
        </h2>
        <div className="strategy-actions">
          <span className="muted">仅当前版本 v{detail.current_version_no}</span>
          {!archived ? (
            <Button type="button" onClick={() => setCreating(true)}>
              手工创建规则
            </Button>
          ) : (
            <span className="muted">已归档：只读</span>
          )}
        </div>
      </div>

      <div className="strategy-toggle" role="group" aria-label="规则状态筛选">
        {STATUS_TABS.map((tab) => {
          const count =
            tab.value === "" ? totalCount : statusCounts[tab.value as StrategyRuleStatus];
          return (
            <button
              key={tab.value || "all"}
              type="button"
              className={status === tab.value ? "is-active" : ""}
              aria-pressed={status === tab.value}
              onClick={() => setStatus(tab.value)}
            >
              {tab.label}
              {count == null ? null : <span className="strategy-tab-count">{count}</span>}
            </button>
          );
        })}
      </div>

      <ProblemView error={error} />
      <ProblemView error={rulesQuery.error} onRetry={() => void rulesQuery.refetch()} />
      <ProblemView error={featuresQuery.error} onRetry={() => void featuresQuery.refetch()} />

      <ExtractionResultPanel version={detail.current_version} />

      {rulesQuery.isLoading ? <p className="muted">加载规则…</p> : null}

      {!rulesQuery.isLoading && rules.length === 0 ? (
        <section className="strategy-empty" aria-label="空规则">
          <h3>没有规则</h3>
          <p>
            可以先保存正文并自动抽取，也可以手工创建；抽取/手工创建的规则都是待确认，确认后才会用于评估。
          </p>
          {!archived ? (
            <Button type="button" onClick={() => setCreating(true)}>
              手工创建第一条规则
            </Button>
          ) : null}
        </section>
      ) : null}

      <ul className="strategy-rule-list">
        {rules.map((rule) => {
          const meta = ruleTypeMeta(catalog, rule.rule_type);
          const params = ruleParamsRows(rule);
          const busy = busyId === rule.rule_id;
          const tier = rule.confidence_ppm == null ? null : confidenceTier(rule.confidence_ppm);
          return (
            <li key={rule.rule_id} className="strategy-rule-card">
              <div className="strategy-card-head">
                <div>
                  <h3>
                    <RuleTypeLabel catalog={catalog} ruleType={rule.rule_type} />
                  </h3>
                  <p className="muted">
                    规则键 <code>{rule.rule_key}</code> · 条款 <code>{rule.clause_key}</code> · 版本 v
                    {rule.rule_version}
                    {rule.manual_edited ? " · 已人工编辑" : ""}
                  </p>
                </div>
                <div className="strategy-actions">
                  <RuleStatusTag status={rule.status} />
                  {tier ? (
                    <ToneTag tone={tier.tone}>
                      置信度 {tier.label} · {rule.confidence_ppm} ppm
                    </ToneTag>
                  ) : (
                    <span className="muted">无置信度（手工/旧数据）</span>
                  )}
                  <CardHelp page="规则审核" card="置信度" />
                  {rule.reconfirm_required ? <span className="strategy-flag">需重新确认</span> : null}
                </div>
              </div>

              <dl className="strategy-dl">
                <div>
                  <dt>
                    阈值
                    <CardHelp page="规则审核" card="阈值" />
                  </dt>
                  <dd>{formatThreshold(rule.threshold, rule.unit, rule.threshold_max)}</dd>
                </div>
                <div>
                  <dt>
                    样本下限
                    <CardHelp page="规则审核" card="样本下限" />
                  </dt>
                  <dd>{rule.sample_min}</dd>
                </div>
                <div>
                  <dt>
                    作用域
                    <CardHelp page="规则审核" card="作用域" />
                  </dt>
                  <dd>{meta ? scopeLabel(meta.scope) : "—"}</dd>
                </div>
                <div>
                  <dt>
                    证据特征
                    <CardHelp page="规则审核" card="证据特征" />
                  </dt>
                  <dd>{meta ? <code>{meta.feature_key}</code> : "—"}</dd>
                </div>
                {params.map((row) => (
                  <div key={row.label}>
                    <dt>{row.label}</dt>
                    <dd>{row.value}</dd>
                  </div>
                ))}
                <div>
                  <dt>确认时间</dt>
                  <dd><FromNow value={rule.confirmed_at ?? "—"} /></dd>
                </div>
              </dl>

              <RuleSource
                strategyId={strategyId}
                rule={rule}
                versionNo={versionNoById.get(rule.source_version_id) ?? null}
              />

              {rule.status === "superseded" ? (
                <p className="muted">该规则已被同版本重抽取替代，只读；请审核当前有效规则。</p>
              ) : null}

              {!archived && rule.status !== "superseded" ? (
                <div className="strategy-actions">
                  {rule.status === "confirmed" ? null : rule.status === "rejected" ? (
                    // 已拒绝：按钮置灰且点击无效。不用原生 disabled——它会吞掉鼠标事件，
                    // 按钮内问号的 tooltip 就永远打不开（保留 aria-disabled 语义给读屏）。
                    <Button
                      type="button"
                      aria-disabled="true"
                      className="tw-opacity-50 hover:tw-opacity-50"
                      onClick={(event) => event.preventDefault()}
                    >
                      确认
                      <QuestionText
                        text="已拒绝的规则需要编辑后才能再次确认"
                        className="tw-text-current"
                      />
                    </Button>
                  ) : (
                    <Button type="button" loading={busy} onClick={() => void confirmRule(rule)}>
                      确认
                    </Button>
                  )}
                  {rule.status === "rejected" ? null : (
                    <AlertDialog>
                      <AlertDialogTrigger asChild>
                        <Button type="button" variant="secondary" disabled={busy}>
                          拒绝
                        </Button>
                      </AlertDialogTrigger>
                      <AlertDialogContent>
                        <AlertDialogHeader>
                          <AlertDialogTitle>拒绝这条规则？</AlertDialogTitle>
                          <AlertDialogDescription>
                            拒绝后保留原文供审计，该规则不能直接确认；需要重新启用请先编辑阈值。
                          </AlertDialogDescription>
                        </AlertDialogHeader>
                        <AlertDialogFooter>
                          <AlertDialogCancel>取消</AlertDialogCancel>
                          <AlertDialogAction
                            className="tw-bg-destructive tw-text-destructive-foreground hover:tw-opacity-90"
                            onClick={() => void rejectRule(rule)}
                          >
                            确认拒绝
                          </AlertDialogAction>
                        </AlertDialogFooter>
                      </AlertDialogContent>
                    </AlertDialog>
                  )}
                  <Button type="button" variant="secondary" disabled={busy} onClick={() => setEditing(rule)}>
                    编辑阈值
                  </Button>
                </div>
              ) : null}
            </li>
          );
        })}
      </ul>

      <p className="muted">
        说明：当前契约的规则响应只包含规则键/阈值/样本/参数与状态，不返回抽取原文 span 与置信度；原文定位与置信度在抽取任务落库，
        前端不伪造。编辑阈值会生成新的规则版本（需重新确认）。
      </p>

      {editing ? (
        <RuleEditDialog
          rule={editing}
          scale={editing.threshold.scale}
          requiresParams={Boolean(ruleTypeMeta(catalog, editing.rule_type)?.requires_rule_params)}
          maxRequired={Boolean(ruleTypeMeta(catalog, editing.rule_type)?.threshold_max_required)}
          onClose={() => setEditing(null)}
          onSubmit={async (body) => {
            await api.strategies.updateRule(
              strategyId,
              editing.rule_id,
              body,
              JSON.stringify(editing.rule_version),
            );
            setEditing(null);
            await afterMutation("规则已更新（新版本待确认）");
          }}
        />
      ) : null}

      {creating ? (
        <RuleCreateDialog
          catalog={catalog}
          strategyCurrentVersion={detail.current_version_no}
          onClose={() => setCreating(false)}
          onSubmit={async (body) => {
            await api.strategies.createRule(strategyId, body, newIdempotencyKey());
            setCreating(false);
            await afterMutation("已创建手工规则（待确认）");
          }}
        />
      ) : null}
    </div>
  );
}

/** 规则来源：quote 原样展示；有 span 时按后端 offset 高亮，缺失时降级为仅引用。 */
function RuleSource({
  strategyId,
  rule,
  versionNo,
}: {
  strategyId: string;
  rule: StrategyRule;
  versionNo: number | null;
}): ReactElement {
  const hasSpan = rule.source_span != null;
  const contentQuery = useQuery({
    queryKey: queryKeys.strategyVersion(strategyId, versionNo ?? 0),
    queryFn: () => api.strategies.version(strategyId, versionNo as number),
    enabled: hasSpan && versionNo != null,
  });
  const excerpt =
    contentQuery.data && rule.source_span
      ? spanExcerpt(contentQuery.data.content_md, rule.source_span.start, rule.source_span.end)
      : null;

  if (!rule.source_quote && !hasSpan) {
    return <p className="muted">手工创建或旧数据：没有抽取原文与定位。</p>;
  }

  return (
    <div className="strategy-source">
      <div className="strategy-actions">
        <strong>抽取原文</strong>
        <CardHelp page="规则审核" card="抽取原文" />
        <span className="muted">
          {versionNo != null ? `来源版本 v${versionNo}` : "来源版本未知"}
          {rule.source_span ? ` · span ${rule.source_span.start}-${rule.source_span.end}` : " · 无 span"}
        </span>
      </div>
      {rule.source_quote ? <blockquote className="strategy-quote">{rule.source_quote}</blockquote> : null}
      {excerpt ? (
        <p className="strategy-quote" aria-label="原文高亮">
          {excerpt.before}
          <mark>{excerpt.hit}</mark>
          {excerpt.after}
        </p>
      ) : hasSpan ? (
        <p className="muted">
          {contentQuery.isLoading
            ? "加载原文…"
            : "原文定位不可用（版本正文缺失或 offset 越界），已降级为仅展示引用。"}
        </p>
      ) : null}
    </div>
  );
}

function RuleEditDialog({
  rule,
  scale,
  requiresParams,
  maxRequired,
  onClose,
  onSubmit,
}: {
  rule: StrategyRule;
  scale: number;
  requiresParams: boolean;
  maxRequired: boolean;
  onClose: () => void;
  onSubmit: (body: StrategyRulePatchIn) => Promise<void>;
}): ReactElement {
  const [value, setValue] = useState(formatScaled(rule.threshold));
  const [maxValue, setMaxValue] = useState(rule.threshold_max ? formatScaled(rule.threshold_max) : "");
  const [sampleMin, setSampleMin] = useState(String(rule.sample_min));
  const [params, setParams] = useState<RuleParamsForm>(() => {
    const raw = rule.rule_params ?? {};
    return {
      stop_pct: raw["stop_pct"] == null ? "" : String(raw["stop_pct"]),
      target_pct: raw["target_pct"] == null ? "" : String(raw["target_pct"]),
      horizon_bars: raw["horizon_bars"] == null ? "" : String(raw["horizon_bars"]),
    };
  });
  const [explanation, setExplanation] = useState("");
  const [error, setError] = useState<unknown>(null);
  const [saving, setSaving] = useState(false);

  async function submit(): Promise<void> {
    setSaving(true);
    setError(null);
    const body: StrategyRulePatchIn = {
      threshold: { value: value.trim(), scale },
      sample_min: sampleMinAsNumber(sampleMin),
    };
    if (maxRequired) body.threshold_max = { value: maxValue.trim(), scale };
    if (requiresParams) body.rule_params = paramsBody(params);
    if (explanation.trim()) body.explanation = explanation.trim();
    try {
      await onSubmit(body);
    } catch (err) {
      setError(err);
    } finally {
      setSaving(false);
    }
  }

  return (
    <Dialog open onOpenChange={(open) => (open ? null : onClose())}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>编辑规则阈值</DialogTitle>
          <DialogDescription>
            比例用小数（0.15 表示 15%）；保存后生成新的规则版本，需要重新确认。当前规则版本 v{rule.rule_version}。
          </DialogDescription>
        </DialogHeader>
        <RuleFields
          value={value}
          onValue={setValue}
          maxValue={maxValue}
          onMaxValue={setMaxValue}
          maxRequired={maxRequired}
          sampleMin={sampleMin}
          onSampleMin={setSampleMin}
          scale={scale}
          params={params}
          onParams={setParams}
          requiresParams={requiresParams}
        />
        <label className="strategy-field">
          <span>补充说明（可选，≤1000 字）</span>
          <Textarea
            aria-label="补充说明"
            value={explanation}
            maxLength={1000}
            onChange={(event) => setExplanation(event.target.value)}
          />
        </label>
        <ProblemView error={error} />
        <DialogFooter>
          <Button type="button" variant="secondary" onClick={onClose}>
            取消
          </Button>
          <Button type="button" loading={saving} onClick={() => void submit()}>
            保存新版本
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function RuleCreateDialog({
  catalog,
  strategyCurrentVersion,
  onClose,
  onSubmit,
}: {
  catalog: FeatureCatalog | undefined;
  strategyCurrentVersion: number;
  onClose: () => void;
  onSubmit: (body: StrategyRuleCreateIn) => Promise<void>;
}): ReactElement {
  const [ruleType, setRuleType] = useState("");
  const [value, setValue] = useState("");
  const [maxValue, setMaxValue] = useState("");
  const [sampleMin, setSampleMin] = useState("3");
  const [params, setParams] = useState<RuleParamsForm>(EMPTY_PARAMS);
  const [explanation, setExplanation] = useState("");
  const [error, setError] = useState<unknown>(null);
  const [saving, setSaving] = useState(false);

  const meta = ruleTypeMeta(catalog, ruleType);
  const maxRequired = Boolean(meta?.threshold_max_required);
  const requiresParams = Boolean(meta?.requires_rule_params);

  async function submit(): Promise<void> {
    if (!meta) {
      setError(new Error("请选择规则类型"));
      return;
    }
    setSaving(true);
    setError(null);
    const body: StrategyRuleCreateIn = {
      rule_type: meta.rule_type,
      threshold: { value: value.trim(), scale: meta.scale },
      sample_min: sampleMinAsNumber(sampleMin),
    };
    if (maxRequired) body.threshold_max = { value: maxValue.trim(), scale: meta.scale };
    if (requiresParams) body.rule_params = paramsBody(params);
    if (explanation.trim()) body.explanation = explanation.trim();
    try {
      await onSubmit(body);
    } catch (err) {
      setError(err);
    } finally {
      setSaving(false);
    }
  }

  return (
    <Dialog open onOpenChange={(open) => (open ? null : onClose())}>
      <DialogContent className="tw-max-w-2xl">
        <DialogHeader>
          <DialogTitle>手工创建规则</DialogTitle>
          <DialogDescription>
            规则的特征/运算符/作用域由后端固定映射（不可选）；当前文档版本 v{strategyCurrentVersion}，同版本同类型只能有一条手工规则。
          </DialogDescription>
        </DialogHeader>
        <label className="strategy-field">
          <span>规则类型</span>
          <select
            className="strategy-select"
            aria-label="规则类型"
            value={ruleType}
            onChange={(event) => {
              setRuleType(event.target.value);
              setValue("");
              setMaxValue("");
            }}
          >
            <option value="">请选择</option>
            {(catalog?.rule_types ?? []).map((item) => (
              <option key={item.rule_type} value={item.rule_type}>
                {item.rule_id} · {item.label}（{item.operator} · {unitLabel(item.unit)}）
              </option>
            ))}
          </select>
        </label>
        {meta ? (
          <p className="muted">
            特征 <code>{meta.feature_key}</code> · 运算符 <code>{meta.operator}</code> · 作用域 {scopeLabel(meta.scope)} · 标度{" "}
            {meta.scale}
          </p>
        ) : null}
        <RuleFields
          value={value}
          onValue={setValue}
          maxValue={maxValue}
          onMaxValue={setMaxValue}
          maxRequired={maxRequired}
          sampleMin={sampleMin}
          onSampleMin={setSampleMin}
          scale={meta?.scale ?? 0}
          params={params}
          onParams={setParams}
          requiresParams={requiresParams}
        />
        <label className="strategy-field">
          <span>解释（可选，≤1000 字）</span>
          <Textarea
            aria-label="解释"
            value={explanation}
            maxLength={1000}
            onChange={(event) => setExplanation(event.target.value)}
          />
        </label>
        <ProblemView error={error} />
        <DialogFooter>
          <Button type="button" variant="secondary" onClick={onClose}>
            取消
          </Button>
          <Button type="button" loading={saving} onClick={() => void submit()}>
            创建规则
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

/** 表单共用的阈值/样本/R08 参数区。 */
function RuleFields({
  value,
  onValue,
  maxValue,
  onMaxValue,
  maxRequired,
  sampleMin,
  onSampleMin,
  scale,
  params,
  onParams,
  requiresParams,
}: {
  value: string;
  onValue: (value: string) => void;
  maxValue: string;
  onMaxValue: (value: string) => void;
  maxRequired: boolean;
  sampleMin: string;
  onSampleMin: (value: string) => void;
  scale: number;
  params: RuleParamsForm;
  onParams: (params: RuleParamsForm) => void;
  requiresParams: boolean;
}): ReactElement {
  return (
    <>
      <div className="strategy-form-row">
        <label className="strategy-field strategy-field-grow">
          <span>阈值{maxRequired ? "下限" : ""}（小数位 {scale}）</span>
          <Input
            aria-label="阈值"
            inputMode="decimal"
            value={value}
            placeholder={scale > 0 ? "如 0.15" : "如 3"}
            onChange={(event) => onValue(event.target.value)}
          />
        </label>
        {maxRequired ? (
          <label className="strategy-field strategy-field-grow">
            <span>阈值上限（小数位 {scale}）</span>
            <Input
              aria-label="阈值上限"
              inputMode="decimal"
              value={maxValue}
              onChange={(event) => onMaxValue(event.target.value)}
            />
          </label>
        ) : null}
        <label className="strategy-field">
          <span>样本下限</span>
          <Input
            aria-label="样本下限"
            type="number"
            min={1}
            max={1000}
            value={sampleMin}
            onChange={(event) => onSampleMin(event.target.value)}
          />
        </label>
      </div>
      {requiresParams ? (
        <fieldset className="strategy-fieldset">
          <legend>止损/目标参数（R08 必填）</legend>
          <div className="strategy-form-row">
            <label className="strategy-field">
              <span>止损线（负数）</span>
              <Input
                aria-label="止损线"
                inputMode="decimal"
                value={params.stop_pct}
                placeholder="如 -8"
                onChange={(event) => onParams({ ...params, stop_pct: event.target.value })}
              />
            </label>
            <label className="strategy-field">
              <span>目标线（正数）</span>
              <Input
                aria-label="目标线"
                inputMode="decimal"
                value={params.target_pct}
                placeholder="如 20"
                onChange={(event) => onParams({ ...params, target_pct: event.target.value })}
              />
            </label>
            <label className="strategy-field">
              <span>观察窗口（交易日）</span>
              <Input
                aria-label="观察窗口"
                inputMode="numeric"
                value={params.horizon_bars}
                placeholder="如 60"
                onChange={(event) => onParams({ ...params, horizon_bars: event.target.value })}
              />
            </label>
          </div>
        </fieldset>
      ) : null}
    </>
  );
}

/** `sample_min` 是表单整数；只接受纯数字文本，非法值交 0 让后端 422 兜底。 */
function sampleMinAsNumber(text: string): number {
  const trimmed = text.trim();
  if (!/^\d+$/.test(trimmed)) return 0;
  return +trimmed;
}
