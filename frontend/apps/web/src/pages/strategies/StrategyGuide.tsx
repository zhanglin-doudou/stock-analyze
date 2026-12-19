import { isValidElement, useState, type ReactElement, type ReactNode } from "react";
import { Link } from "react-router-dom";
import ReactMarkdown, { type Components } from "react-markdown";
import remarkGfm from "remark-gfm";
import guideMarkdown from "../../../../../../docs/user-guide/cognitive-strategy.md?raw";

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
    .replace(/[.。:：,，、!！?？'"“”‘’()（）[\]【】/%]/g, "")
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
    <div className="strategy-guide-table">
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

/**
 * 策略详情底部的模块使用指南：正文来自 `docs/user-guide/cognitive-strategy.md`
 * （产品维护，原样渲染；不解析、不改写口径），默认折叠。
 */
export function StrategyGuide(): ReactElement {
  const [open, setOpen] = useState(false);
  return (
    <section className="strategy-card strategy-guide" id="strategy-guide" aria-label="认知策略使用指南">
      <button
        type="button"
        className="strategy-guide-toggle"
        aria-expanded={open}
        aria-controls="strategy-guide-body"
        onClick={() => setOpen((value) => !value)}
      >
        <span className="strategy-guide-title">认知策略使用指南</span>
        <span className="strategy-guide-action">{open ? "收起" : "展开"}</span>
      </button>
      {open ? (
        <div id="strategy-guide-body" className="strategy-guide-body">
          <ReactMarkdown remarkPlugins={[remarkGfm]} components={COMPONENTS}>
            {guideMarkdown}
          </ReactMarkdown>
        </div>
      ) : null}
    </section>
  );
}
