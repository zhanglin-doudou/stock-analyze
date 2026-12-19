import { isValidElement, useId, useState, type ReactElement, type ReactNode } from "react";
import { Link } from "react-router-dom";
import ReactMarkdown, { type Components } from "react-markdown";
import remarkGfm from "remark-gfm";
import "./page-guide.css";

function textOf(node: ReactNode): string {
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(textOf).join("");
  if (isValidElement(node)) {
    return textOf((node.props as { children?: ReactNode }).children);
  }
  return "";
}

/** GitHub 风格锚点：目录里的 `#8-nm-与覆盖率` 要能命中标题。 */
function slugify(text: string): string {
  return text
    .trim()
    .toLowerCase()
    .replace(/[.。:：,，、/\\!！?？'"“”‘’()（）[\]【】]/g, "")
    .replace(/\s+/g, "-");
}

function heading(Tag: "h1" | "h2" | "h3" | "h4") {
  return function Heading({ children }: { children?: ReactNode }): ReactElement {
    return <Tag id={slugify(textOf(children))}>{children}</Tag>;
  };
}

const COMPONENTS: Components = {
  h1: heading("h1"),
  h2: heading("h2"),
  h3: heading("h3"),
  h4: heading("h4"),
  table: ({ children }) => (
    <div className="page-guide-table">
      <table>{children}</table>
    </div>
  ),
  a: ({ href, children }) => {
    const url = href ?? "";
    // 站内路由用 Link 保持 SPA；锚点与外链同窗口打开，不使用 target="_blank"。
    if (url.startsWith("/")) return <Link to={url}>{children}</Link>;
    return <a href={url}>{children}</a>;
  },
};

export interface PageGuideProps {
  /** 折叠条标题，例如「认知策略使用指南」「账单导入指南」。 */
  title: string;
  /** Markdown 原文（产品在 docs/user-guide 维护，前端不改写口径）。 */
  content: string;
  defaultOpen?: boolean;
  /** 可选锚点 id，便于页面深链到指南。 */
  id?: string;
  className?: string;
}

/**
 * 页面底部的模块使用指南：默认折叠，展开后用 react-markdown 渲染标题/列表/表格/
 * 代码/引用；表格独立横向滚动，站内链接走 SPA，移动端不撑破页面。
 */
export function PageGuide({
  title,
  content,
  defaultOpen = false,
  id,
  className,
}: PageGuideProps): ReactElement {
  const [open, setOpen] = useState(defaultOpen);
  const bodyId = useId();
  return (
    <section
      id={id}
      className={`page-guide${className ? ` ${className}` : ""}`}
      aria-label={title}
    >
      <h2 className="page-guide-heading">
        <button
          type="button"
          className="page-guide-toggle"
          aria-expanded={open}
          aria-controls={bodyId}
          onClick={() => setOpen((value) => !value)}
        >
          <span className="page-guide-title">{title}</span>
          <span className="page-guide-action">{open ? "收起" : "展开"}</span>
        </button>
      </h2>
      {open ? (
        <div id={bodyId} className="page-guide-body">
          <ReactMarkdown remarkPlugins={[remarkGfm]} components={COMPONENTS}>
            {content}
          </ReactMarkdown>
        </div>
      ) : null}
    </section>
  );
}
