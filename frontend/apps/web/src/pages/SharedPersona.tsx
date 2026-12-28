import { useEffect, useState, type ReactElement } from "react";
import { Link, Navigate, useSearchParams } from "react-router-dom";
import type { Problem, SharedPersonaOut } from "@sa/api-client";
import { api } from "../client";
import { formatDateTime } from "../lib/datetime";
import { LoadingState } from "../components/ui/spinner";
import { SharedFooter } from "../components/SharedFooter";
import { Icon } from "../ui/icons";
import { toProblem } from "../ui/Problem";
import {
  PersonaDataEvidenceSection,
  PersonaOverviewSection,
} from "./persona/PersonaSections";
import "./strategies/strategies.css";
import "./persona/persona.css";
import "./shared-report.css";

/**
 * 公开人物画像分享入口 `/s?token=xxx&type=persona`（API-171）。
 *
 * 仅 `type=persona` 且带 token 时渲染；缺失参数或 type 不符直接跳 `/404`。
 * 不在 `RequireAuth`/AppShell 内，不读取会话。
 */
export function SharedPersonaEntry(): ReactElement {
  const [params] = useSearchParams();
  const type = params.get("type");
  const token = (params.get("token") ?? "").trim();
  if (type !== "persona" || !token || token.length > 128) {
    return <Navigate to="/404" replace />;
  }
  return <SharedPersona token={token} />;
}

/** 匿名只读：仅展示「总体概览」「数据源与证据」两个复用模块。 */
export function SharedPersona({ token }: { token: string }): ReactElement {
  const [data, setData] = useState<SharedPersonaOut | null>(null);
  const [problem, setProblem] = useState<Problem | null>(null);
  const [loading, setLoading] = useState(true);
  const [reloadToken, setReloadToken] = useState(0);
  const [notFound, setNotFound] = useState(false);

  useEffect(() => {
    const previousTitle = document.title;
    document.title = "人物画像分享 · 交易复盘";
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
    setNotFound(false);
    void api.personaShares
      .getAnonymous(token)
      .then((result) => {
        if (!cancelled) setData(result);
      })
      .catch((err) => {
        if (cancelled) return;
        const next = toProblem(err);
        if (
          next.status === 404 ||
          next.status === 410 ||
          next.code === "NOT_FOUND" ||
          next.code === "SHARE_EXPIRED"
        ) {
          setNotFound(true);
          return;
        }
        setProblem(next);
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [token, reloadToken]);

  if (notFound) return <Navigate to="/404" replace />;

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
              <small>人物画像分享</small>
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
            <SharedPersonaUnavailable
              problem={problem}
              onRetry={() => setReloadToken((value) => value + 1)}
            />
          ) : null}
          {!loading && data ? (
            <article className="shared-persona">
              <header className="shared-report-head">
                <h1>
                  人物画像 · {data.snapshot.period_start} ~ {data.snapshot.period_end}
                </h1>
                <p className="muted">计算于 {formatDateTime(data.snapshot.computed_at)}</p>
              </header>
              <PersonaOverviewSection
                snapshot={data.snapshot}
                comment={data.comment ?? null}
                readOnly
              />
              <PersonaDataEvidenceSection snapshot={data.snapshot} readOnly />
              <p className="shared-footnote muted">
                本页为只读分享，仅展示「总体概览」与「数据源与证据」，不包含账号信息与生成过程；历史业绩不代表未来表现。
              </p>
            </article>
          ) : null}
        </div>
      </main>
      <SharedFooter />
    </div>
  );
}

function SharedPersonaUnavailable({
  problem,
  onRetry,
}: {
  problem: Problem;
  onRetry: () => void;
}): ReactElement {
  return (
    <section className="shared-unavailable" role="alert">
      <h1>分享内容加载失败</h1>
      <p className="muted">{problem.user_message}</p>
      <div className="shared-unavailable-actions">
        <button type="button" className="btn btn-ghost" onClick={onRetry}>
          重试
        </button>
        <a className="btn" href="/guide">
          了解交易复盘
        </a>
      </div>
    </section>
  );
}
