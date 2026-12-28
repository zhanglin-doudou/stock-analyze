import { useEffect, useState, type ReactElement } from "react";
import { Link, useParams } from "react-router-dom";
import type { Problem, SharedReportOut } from "@sa/api-client";
import { api } from "../client";
import { formatDateTime } from "../lib/datetime";
import { LoadingState } from "../components/ui/spinner";
import { SharedFooter } from "../components/SharedFooter";
import { Icon } from "../ui/icons";
import { toProblem } from "../ui/Problem";
import { ReportBody } from "../ui/ReportBody";
import { TYPE_LABELS } from "./reportPeriod";
import "./reports.css";
import "./shared-report.css";

/**
 * 公开只读分享页 `/s/:token`（API-044）。
 *
 * 不在 `RequireAuth` 内，不使用 AppShell/星星助手；只渲染后端快照里的
 * `period/type/generated_at/data_as_of/content`，不展示 trace、工具或账号信息。
 */
export function SharedReport(): ReactElement {
  const { token = "" } = useParams<{ token: string }>();
  const [data, setData] = useState<SharedReportOut | null>(null);
  const [problem, setProblem] = useState<Problem | null>(null);
  const [loading, setLoading] = useState(true);
  const [reloadToken, setReloadToken] = useState(0);

  useEffect(() => {
    const previousTitle = document.title;
    document.title = "报告分享 · 交易复盘";
    const robots = document.createElement("meta");
    robots.name = "robots";
    robots.content = "noindex, nofollow, noarchive";
    document.head.appendChild(robots);
    return () => {
      document.title = previousTitle;
      robots.remove();
    };
  }, []);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setProblem(null);
    setData(null);
    void api.shares
      .getAnonymous(token)
      .then((result) => {
        if (!cancelled) setData(result);
      })
      .catch((err) => {
        if (!cancelled) setProblem(toProblem(err));
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [token, reloadToken]);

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
              <small>报告分享</small>
            </span>
          </Link>
          <a className="shared-guide" href="/guide" aria-label="使用引导" title="使用引导">
            <Icon name="guide" size={18} />
          </a>
        </div>
      </header>

      <main className="shared-main" id="main-content">
        <div className="shared-container">
          {loading ? <LoadingState label="加载分享内容…" /> : null}
          {!loading && problem ? (
            <ShareUnavailable
              problem={problem}
              onRetry={problem.status === 410 || problem.status === 404 ? undefined : () => setReloadToken((value) => value + 1)}
            />
          ) : null}
          {!loading && data ? (
            <article className="shared-report">
              <header className="shared-report-head">
                <h1>
                  {data.report.period} {TYPE_LABELS[data.report.type]}
                </h1>
                <p className="muted">
                  生成于 {formatDateTime(data.report.generated_at)}
                  {data.report.data_as_of ? ` · 数据截至 ${data.report.data_as_of}` : ""}
                </p>
              </header>
              <ReportBody content={data.content} />
              <p className="shared-footnote muted">
                本页为只读分享快照，不包含账号信息与生成过程；历史业绩不代表未来表现。
              </p>
            </article>
          ) : null}
        </div>
      </main>
      <SharedFooter />
    </div>
  );
}

function ShareUnavailable({
  problem,
  onRetry,
}: {
  problem: Problem;
  onRetry?: () => void;
}): ReactElement {
  const expired = problem.status === 410 || problem.code === "SHARE_EXPIRED";
  const missing = problem.status === 404;
  return (
    <section className="shared-unavailable" role="alert">
      <h1>{expired ? "这个分享链接已失效" : missing ? "链接不存在或已失效" : "分享内容加载失败"}</h1>
      <p className="muted">
        {expired
          ? "可能已被分享者撤销，或链接已过期。"
          : missing
            ? "请确认链接完整，或向分享者索取新的链接。"
            : problem.user_message}
      </p>
      <div className="shared-unavailable-actions">
        {onRetry ? (
          <button type="button" className="btn btn-ghost" onClick={onRetry}>
            重试
          </button>
        ) : null}
        <a className="btn" href="/guide">
          了解交易复盘
        </a>
      </div>
    </section>
  );
}
