import { useCallback, useEffect, useState } from "react";
import type { AuditEvent, AuditLogPage } from "@sa/api-client";
import { api } from "../client";
import { Cursor } from "../ui/Cursor";
import { DataTable, type DataTableColumn } from "../ui/DataTable";
import { FilterBar, FilterField } from "../ui/FilterBar";
import { ProblemView } from "../ui/Problem";
import { formatChatDateTime } from "../lib/datetime";

interface AuditFilters {
  /** 注册表内的精确动作值（如 `auth.login`）；非法值由后端 422 兜底。 */
  action: string;
  target_type: string;
  /** `datetime-local` 的本地时区值；请求前转成 RFC3339 UTC。 */
  from: string;
  to: string;
}

const EMPTY_FILTERS: AuditFilters = { action: "", target_type: "", from: "", to: "" };
const PAGE_SIZE = 50;

/** 本地时区输入 → RFC3339 UTC；空或非法输入不传给后端。 */
function toUtcIso(value: string): string | undefined {
  if (!value) return undefined;
  const time = new Date(value);
  return Number.isNaN(time.getTime()) ? undefined : time.toISOString();
}

function targetLabel(row: AuditEvent): string {
  if (!row.target) return "—";
  const type = row.target.type ?? "—";
  const id = row.target.id ?? "—";
  return `${type} · ${id}`;
}

function metadataLabel(row: AuditEvent): string {
  const metadata = row.metadata ?? {};
  return Object.keys(metadata).length === 0 ? "—" : JSON.stringify(metadata);
}

/** 本人审计（/audit）：只读列表 + 动作/对象/时间过滤 + 服务端游标分页。 */
export function Audit() {
  const [draft, setDraft] = useState<AuditFilters>(EMPTY_FILTERS);
  const [filters, setFilters] = useState<AuditFilters>(EMPTY_FILTERS);
  const [page, setPage] = useState<AuditLogPage | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<unknown>(null);

  const load = useCallback(
    async (cursor?: string) => {
      setLoading(true);
      setError(null);
      try {
        setPage(
          await api.audit.list({
            limit: PAGE_SIZE,
            cursor,
            action: filters.action || undefined,
            target_type: filters.target_type || undefined,
            from: toUtcIso(filters.from),
            to: toUtcIso(filters.to),
          }),
        );
      } catch (err) {
        setError(err);
      } finally {
        setLoading(false);
      }
    },
    [filters],
  );

  useEffect(() => {
    void load();
  }, [load]);

  const columns: Array<DataTableColumn<AuditEvent>> = [
    {
      key: "at",
      header: "时间",
      priority: 1,
      render: (row) => formatChatDateTime(row.at),
    },
    {
      key: "action",
      header: "动作",
      priority: 1,
      render: (row) => <code>{row.action}</code>,
    },
    { key: "target", header: "对象", priority: 2, render: targetLabel },
    {
      key: "source",
      header: "来源",
      priority: 2,
      // 后端 `source=null` 表示未记录来源；不得伪装成 api。
      render: (row) => row.source ?? "未记录",
    },
    {
      key: "request",
      header: "请求 ID",
      priority: 3,
      render: (row) => (row.request_id ? <code>{row.request_id}</code> : "—"),
    },
    {
      key: "ip",
      header: "IP 哈希",
      priority: 3,
      render: (row) => (row.ip_hash ? <code>{row.ip_hash}</code> : "—"),
    },
    { key: "metadata", header: "元数据", priority: 3, render: metadataLabel },
  ];

  return (
    <div>
      <h1>本人审计</h1>
      <p className="muted">
        只展示当前账号自己的安全与数据操作事件（登录、令牌、导入、修改/删除等），按时间倒序；列表只读，不提供导出或聚合。
      </p>

      <FilterBar
        ariaLabel="审计筛选"
        count={page ? `本页 ${(page.items ?? []).length} 条` : undefined}
        actions={
          <button className="btn" type="button" onClick={() => setFilters(draft)}>
            查询
          </button>
        }
        onReset={() => {
          setDraft(EMPTY_FILTERS);
          setFilters(EMPTY_FILTERS);
        }}
        resetLabel="清空筛选"
        note={
          <span>
            动作按注册表精确匹配（如 <code>auth.login</code>）；时间为本地时区输入、以 UTC 发送，区间左闭右开。
          </span>
        }
      >
        <FilterField label="动作">
          <input
            type="text"
            aria-label="动作"
            value={draft.action}
            placeholder="如 auth.login"
            onChange={(event) => setDraft({ ...draft, action: event.target.value })}
          />
        </FilterField>
        <FilterField label="对象类型">
          <input
            type="text"
            aria-label="对象类型"
            value={draft.target_type}
            placeholder="如 user"
            onChange={(event) => setDraft({ ...draft, target_type: event.target.value })}
          />
        </FilterField>
        <FilterField label="起始时间">
          <input
            type="datetime-local"
            aria-label="起始时间"
            value={draft.from}
            onChange={(event) => setDraft({ ...draft, from: event.target.value })}
          />
        </FilterField>
        <FilterField label="截止时间">
          <input
            type="datetime-local"
            aria-label="截止时间"
            value={draft.to}
            onChange={(event) => setDraft({ ...draft, to: event.target.value })}
          />
        </FilterField>
      </FilterBar>

      <ProblemView error={error} onRetry={() => void load()} />

      <DataTable
        caption="本人审计事件列表"
        columns={columns}
        rows={page?.items ?? []}
        rowKey={(row) => String(row.event_id)}
        emptyText="没有符合条件的审计事件"
        loading={loading && page == null}
      />

      {page ? (
        <Cursor
          hasMore={page.has_more}
          nextCursor={page.next_cursor ?? null}
          disabled={loading}
          onNext={() => void load(page.next_cursor ?? undefined)}
          onReset={() => void load()}
        />
      ) : null}
    </div>
  );
}
