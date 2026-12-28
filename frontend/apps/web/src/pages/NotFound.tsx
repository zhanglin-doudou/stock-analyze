import { useEffect, type ReactElement } from "react";
import { Link } from "react-router-dom";
import "./shared-report.css";

/** SPA `/404`：公开、不要求登录；未开启/已撤销的分享链接会 replace 到这里。 */
export function NotFound(): ReactElement {
  useEffect(() => {
    const previousTitle = document.title;
    document.title = "页面不存在 · 交易复盘";
    const robots = document.createElement("meta");
    robots.name = "robots";
    robots.content = "noindex, nofollow, noarchive";
    document.head.appendChild(robots);
    return () => {
      document.title = previousTitle;
      robots.remove();
    };
  }, []);

  return (
    <div className="shared-page">
      <header className="shared-topbar">
        <div className="shared-container shared-topbar-inner">
          <Link to="/" className="shared-brand" aria-label="交易复盘首页">
            <span className="shared-brand-mark" aria-hidden="true">
              静
            </span>
            <span className="shared-brand-text">
              <strong>交易复盘</strong>
              <small>页面不存在</small>
            </span>
          </Link>
          <a className="shared-guide" href="/guide" aria-label="使用引导" title="使用引导">
            引导
          </a>
        </div>
      </header>
      <main className="shared-main" id="main-content">
        <div className="shared-container">
          <section className="shared-unavailable" role="alert">
            <h1>页面不存在</h1>
            <p className="muted">你访问的链接不存在或已失效，请确认链接完整或向分享者索取新链接。</p>
            <div className="shared-unavailable-actions">
              <Link className="btn" to="/">
                返回首页
              </Link>
              <a className="btn btn-ghost" href="/guide">
                了解交易复盘
              </a>
            </div>
          </section>
        </div>
      </main>
    </div>
  );
}
