import type { ReactElement } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";

export interface ReportBodyProps {
  /** 后端生成的 Markdown 正文；空值按缺省文案展示。 */
  content?: string | null;
  emptyText?: string;
}

/**
 * 报告正文渲染：登录后的 `/reports` 与公开 `/s/:token` 共用。
 *
 * 只接收后端 `content` 字符串，不启用 raw HTML，也不在前端重算任何金额/比例
 * （零口径）；样式复用 `pages/reports.css` 的 `.reports-markdown`。
 */
export function ReportBody({
  content,
  emptyText = "正文尚未生成。",
}: ReportBodyProps): ReactElement {
  if (!content) return <p className="muted">{emptyText}</p>;
  return (
    <article className="reports-markdown">
      <ReactMarkdown remarkPlugins={[remarkGfm]}>{content}</ReactMarkdown>
    </article>
  );
}
