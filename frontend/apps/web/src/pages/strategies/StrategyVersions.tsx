import { useMemo, useState, type ReactElement } from "react";
import { useOutletContext } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { api } from "../../client";
import { FromNow } from "../../components/FromNow";
import { queryKeys } from "../../data/queryClient";
import { ProblemView } from "../../ui/Problem";
import { DIFF_MAX_LINES, diffRows, lineNumbers } from "./diff";
import { extractionStatusLabel } from "./format";
import { StrategyMarkdown, ToneTag } from "./shared";
import type { StrategyOutletContext } from "./StrategyLayout";
import "./strategies.css";

/** 版本列表（/strategies/:id/versions）：只读历史 + 并排查看（无行级 diff 接口）。 */
export function StrategyVersions(): ReactElement {
  const { strategyId, detail } = useOutletContext<StrategyOutletContext>();
  const versionsQuery = useQuery({
    queryKey: queryKeys.strategyVersions(strategyId, ""),
    queryFn: () => api.strategies.versions(strategyId, { limit: 200 }),
  });
  const versions = versionsQuery.data?.items ?? [];

  const [left, setLeft] = useState(detail.current_version_no);
  const [right, setRight] = useState(detail.current_version_no);
  const [view, setView] = useState<"diff" | "preview">("diff");

  const leftQuery = useQuery({
    queryKey: queryKeys.strategyVersion(strategyId, left),
    queryFn: () => api.strategies.version(strategyId, left),
    enabled: left > 0,
  });
  const rightQuery = useQuery({
    queryKey: queryKeys.strategyVersion(strategyId, right),
    queryFn: () => api.strategies.version(strategyId, right),
    enabled: right > 0,
  });

  const rows = useMemo(() => {
    if (!leftQuery.data || !rightQuery.data) return null;
    return diffRows(leftQuery.data.content_md, rightQuery.data.content_md);
  }, [leftQuery.data, rightQuery.data]);
  const numbers = useMemo(() => (rows ? lineNumbers(rows) : []), [rows]);

  return (
    <div className="strategy-stack">
      <div className="strategy-section-head">
        <h2>版本</h2>
        <p className="muted">历史版本只读；新保存会生成新版本，正文未变化时不生成。</p>
      </div>

      <ProblemView error={versionsQuery.error} onRetry={() => void versionsQuery.refetch()} />
      {versionsQuery.isLoading ? <p className="muted">加载版本…</p> : null}

      <table className="strategy-table">
        <caption className="strategy-table-caption">版本列表</caption>
        <thead>
          <tr>
            <th scope="col">版本</th>
            <th scope="col">创建时间</th>
            <th scope="col">抽取状态</th>
            <th scope="col">大小</th>
            <th scope="col">变更说明</th>
            <th scope="col">查看</th>
          </tr>
        </thead>
        <tbody>
          {versions.map((version) => (
            <tr key={version.version_id} className={version.version_no === detail.current_version_no ? "is-current" : ""}>
              <th scope="row">v{version.version_no}</th>
              <td><FromNow value={version.created_at} /></td>
              <td>
                <ToneTag tone={version.extraction_status === "failed" ? "danger" : version.extraction_status === "succeeded" ? "ok" : "muted"}>
                  {extractionStatusLabel(version.extraction_status)}
                </ToneTag>
              </td>
              <td>{version.content_bytes} 字节</td>
              <td>{version.change_note ?? "—"}</td>
              <td>
                <button type="button" className="btn-text" onClick={() => setLeft(version.version_no)}>
                  左侧
                </button>
                <button type="button" className="btn-text" onClick={() => setRight(version.version_no)}>
                  右侧
                </button>
              </td>
            </tr>
          ))}
        </tbody>
      </table>

      <div className="strategy-form-row">
        <label className="strategy-field">
          <span>左侧版本</span>
          <select className="strategy-select" aria-label="左侧版本" value={left} onChange={(event) => setLeft(+event.target.value)}>
            {versions.map((version) => (
              <option key={version.version_id} value={version.version_no}>
                v{version.version_no}
              </option>
            ))}
          </select>
        </label>
        <label className="strategy-field">
          <span>右侧版本</span>
          <select className="strategy-select" aria-label="右侧版本" value={right} onChange={(event) => setRight(+event.target.value)}>
            {versions.map((version) => (
              <option key={version.version_id} value={version.version_no}>
                v{version.version_no}
              </option>
            ))}
          </select>
        </label>
      </div>

      <div className="strategy-section-head">
        <p className="muted">行级 diff 在前端按纯文本计算：左侧为 v{left}，右侧为 v{right}。</p>
        <div className="strategy-toggle" role="group" aria-label="版本查看方式">
          <button type="button" className={view === "diff" ? "is-active" : ""} aria-pressed={view === "diff"} onClick={() => setView("diff")}>
            并排 diff
          </button>
          <button
            type="button"
            className={view === "preview" ? "is-active" : ""}
            aria-pressed={view === "preview"}
            onClick={() => setView("preview")}
          >
            渲染预览
          </button>
        </div>
      </div>

      <ProblemView error={leftQuery.error} onRetry={() => void leftQuery.refetch()} />
      <ProblemView error={rightQuery.error} onRetry={() => void rightQuery.refetch()} />

      {view === "diff" ? (
        rows === null ? (
          <p className="strategy-note">
            正文超过 {DIFF_MAX_LINES} 行，未生成前端 diff；可切换到「渲染预览」逐版本查看。
          </p>
        ) : (
          <div className="strategy-diff" role="table" aria-label="版本并排 diff">
            {rows.map((row, index) => (
              <div
                key={`${index}-${row.kind}`}
                className={`strategy-diff-row is-${row.kind}`}
                role="row"
              >
                <span className="strategy-diff-no" aria-hidden="true">
                  {numbers[index]?.left ?? ""}
                </span>
                <span className="strategy-diff-cell strategy-diff-left">
                  {row.left === null ? "" : row.left}
                </span>
                <span className="strategy-diff-no" aria-hidden="true">
                  {numbers[index]?.right ?? ""}
                </span>
                <span className="strategy-diff-cell strategy-diff-right">
                  {row.right === null ? "" : row.right}
                </span>
              </div>
            ))}
            {rows.length === 0 ? <p className="muted">两侧正文完全一致。</p> : null}
          </div>
        )
      ) : (
        <div className="strategy-versions-grid">
          <section className="strategy-card" aria-label="左侧版本正文">
            <h3>v{left}</h3>
            <StrategyMarkdown content={leftQuery.data?.content_md} />
          </section>
          <section className="strategy-card" aria-label="右侧版本正文">
            <h3>v{right}</h3>
            <StrategyMarkdown content={rightQuery.data?.content_md} />
          </section>
        </div>
      )}
      <p className="muted">
        说明：契约没有版本 diff 端点；这里按行做前端 LCS 对比（删除仅在左、新增仅在右），不改动后端正文。
      </p>
    </div>
  );
}
