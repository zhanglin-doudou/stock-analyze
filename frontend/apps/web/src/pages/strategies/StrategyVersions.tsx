import { useState, type ReactElement } from "react";
import { useOutletContext } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { api } from "../../client";
import { queryKeys } from "../../data/queryClient";
import { ProblemView } from "../../ui/Problem";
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
              <td>{version.created_at}</td>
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

      <div className="strategy-versions-grid">
        <section className="strategy-card" aria-label="左侧版本正文">
          <h3>v{left}</h3>
          <ProblemView error={leftQuery.error} onRetry={() => void leftQuery.refetch()} />
          <StrategyMarkdown content={leftQuery.data?.content_md} />
        </section>
        <section className="strategy-card" aria-label="右侧版本正文">
          <h3>v{right}</h3>
          <ProblemView error={rightQuery.error} onRetry={() => void rightQuery.refetch()} />
          <StrategyMarkdown content={rightQuery.data?.content_md} />
        </section>
      </div>
      <p className="muted">说明：契约没有版本 diff 端点，这里只做两版本正文并排查看，不在前端计算行级差异。</p>
    </div>
  );
}
