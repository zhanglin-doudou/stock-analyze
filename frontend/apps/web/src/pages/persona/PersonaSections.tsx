import type { CSSProperties, ReactElement } from "react";
import { Link } from "react-router-dom";
import type { PersonaCommentOut, PersonaSummary, PersonaTag } from "@sa/api-client";
import { Button } from "@/components/ui/button";
import { QuestionText } from "@/components/ui/question-text";
import { FromNow } from "../../ui/FromNow";
import { CardHelp } from "../strategies/CardHelp";
import { ToneTag } from "../strategies/shared";
import { missingCodeLabel } from "../strategies/format";
import {
  PERSONA_TAG_GROUPS,
  personaFactRows,
  personaSampleLabel,
  personaSampleRows,
  type PersonaTagGroup,
} from "./format";
import { personaDimensionHelp } from "./personaHelp";

/** 人物画像模块 1/2（2026-12-28）：登录页与公开分享页共用；readOnly 隐藏全部写操作入口。 */

export function GroupIcon({ group }: { group: PersonaTagGroup["id"] }): ReactElement {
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

export function PersonaTagChip({
  tag,
  muted = false,
}: {
  tag: PersonaTag;
  muted?: boolean;
}): ReactElement {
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
export function PersonaEvalGuideLink({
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

interface PersonaOverviewSectionProps {
  snapshot: PersonaSummary;
  comment?: PersonaCommentOut | null;
  /** 公开分享页：隐藏生成/重试短评；只在短评 status=ok 时展示短评正文。 */
  readOnly?: boolean;
  generatingComment?: boolean;
  onGenerateComment?: () => void;
}

export function PersonaOverviewSection({
  snapshot,
  comment = null,
  readOnly = false,
  generatingComment = false,
  onGenerateComment,
}: PersonaOverviewSectionProps): ReactElement {
  const showComment = Boolean(comment && (!readOnly || comment.status === "ok"));
  return (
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

      {showComment && comment ? (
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
          {!readOnly && comment.status === "not_generated" ? (
            <div className="persona-comment-state">
              <p>还没有生成短评</p>
              <p className="muted">点击下方按钮，将仅在本次重建时调用 LLM 生成短评；关闭开关时不会调用。</p>
              <Button
                type="button"
                variant="secondary"
                loading={generatingComment}
                onClick={onGenerateComment}
              >
                生成短评
              </Button>
            </div>
          ) : null}
          {!readOnly && comment.status === "disabled" ? (
            <div className="persona-comment-state">
              <p>还没有生成短评</p>
              <p className="muted">本次重建未开启 LLM 短评；可点击下方按钮重试。</p>
              <Button
                type="button"
                variant="secondary"
                loading={generatingComment}
                onClick={onGenerateComment}
              >
                生成短评
              </Button>
            </div>
          ) : null}
          {!readOnly && comment.status === "unavailable" ? (
            <div className="persona-comment-state">
              <p>LLM 服务不可用，暂未生成短评</p>
              <p className="muted">标签、样本与证据不受影响，可稍后重试。</p>
              <Button
                type="button"
                variant="secondary"
                loading={generatingComment}
                onClick={onGenerateComment}
              >
                重试生成短评
              </Button>
            </div>
          ) : null}
        </div>
      ) : null}
    </section>
  );
}

interface PersonaDataEvidenceSectionProps {
  snapshot: PersonaSummary;
  /** 公开分享页：隐藏「调整认知策略」等站内跳转。 */
  readOnly?: boolean;
}

export function PersonaDataEvidenceSection({
  snapshot,
  readOnly = false,
}: PersonaDataEvidenceSectionProps): ReactElement {
  return (
    <section
      className="strategy-card persona-data-evidence"
      aria-label="数据源与证据"
      data-testid="persona-data-evidence"
    >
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
          {!readOnly && snapshot.missing.some((item) => item.code === "PERSONA_NO_EVAL_RUN") ? (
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
  );
}
