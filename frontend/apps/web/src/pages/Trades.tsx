import { useCallback, useEffect, useMemo, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { newIdempotencyKey, type Trade, type TradePage } from "@sa/api-client";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { api } from "../client";
import { isValidPeriod, periodToDateRange } from "../lib/date";
import { formatDateTime } from "../lib/datetime";
import { Cursor } from "../ui/Cursor";
import { FilterBar, FilterField } from "../ui/FilterBar";
import { PeriodInput } from "../ui/PeriodInput";
import { ProblemView, toProblem } from "../ui/Problem";
import { toast } from "../ui/Toast";
import { DataTable, type DataTableColumn } from "../ui/DataTable";

// 分类筛选选项：`buy` 在后端口径里已含打新中签 `new_stock`，故不单列 new_stock。
const CATEGORY_OPTIONS: readonly { code: string; label: string }[] = [
  { code: "buy", label: "买入" },
  { code: "sell", label: "卖出" },
  { code: "bonus", label: "送转" },
  { code: "dividend", label: "分红" },
  { code: "rights", label: "配股" },
  { code: "interest", label: "利息" },
  { code: "fee", label: "费用" },
  { code: "transfer", label: "资金划转" },
  { code: "broker_action", label: "券商行为" },
  { code: "other", label: "其他" },
];
const ALL_CATEGORY_CODES = CATEGORY_OPTIONS.map((item) => item.code);
const ALL_CATEGORY_SET = new Set(ALL_CATEGORY_CODES);
// 多选控件与浮层共用同一宽度，视觉上左右对齐。
const CATEGORY_WIDTH = "tw-w-56";
const CATEGORY_DEBOUNCE_MS = 1000;

function useDebouncedValue<T>(value: T, delayMs: number): T {
  const [debounced, setDebounced] = useState(value);
  useEffect(() => {
    const timer = window.setTimeout(() => setDebounced(value), delayMs);
    return () => window.clearTimeout(timer);
  }, [value, delayMs]);
  return debounced;
}

interface EditState {
  tradeId: string;
  quantity: string;
  price: string;
  amount: string;
}

export function Trades() {
  const [search, setSearch] = useSearchParams();
  // period 以 URL 为唯一真源；非法 token 按「无期间筛选」降级，不向接口发脏参数。
  const periodParam = search.get("period") ?? "";
  const period = isValidPeriod(periodParam) ? periodParam : "";

  // 分类多选：URL 里缺省/非法时视为「全选」；选中项按固定顺序写入 URL。
  const selectedCategories = useMemo(() => {
    const tokens = (search.get("category") ?? "")
      .split(",")
      .filter((code) => ALL_CATEGORY_SET.has(code));
    return new Set(tokens.length > 0 ? tokens : ALL_CATEGORY_CODES);
  }, [search]);
  const allCategoriesSelected = selectedCategories.size === ALL_CATEGORY_CODES.length;
  const categoryQuery = allCategoriesSelected
    ? undefined
    : ALL_CATEGORY_CODES.filter((code) => selectedCategories.has(code)).join(",");
  // 连续勾选时只在停止操作 1s 后发起请求，复选框与 URL 仍即时更新。
  const debouncedCategoryQuery = useDebouncedValue(categoryQuery, CATEGORY_DEBOUNCE_MS);

  const [page, setPage] = useState<TradePage | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [loading, setLoading] = useState(false);
  const [includeDeleted, setIncludeDeleted] = useState(false);
  const [edit, setEdit] = useState<EditState | null>(null);
  const [notice, setNotice] = useState("");

  const setPeriod = useCallback(
    (value: string) => {
      const next = new URLSearchParams(search);
      if (isValidPeriod(value)) next.set("period", value);
      else next.delete("period");
      setSearch(next);
    },
    [search, setSearch],
  );

  const setCategories = useCallback(
    (next: Set<string>) => {
      const params = new URLSearchParams(search);
      if (next.size === 0 || next.size === ALL_CATEGORY_CODES.length) {
        params.delete("category");
      } else {
        params.set(
          "category",
          ALL_CATEGORY_CODES.filter((code) => next.has(code)).join(","),
        );
      }
      setSearch(params);
    },
    [search, setSearch],
  );

  const toggleCategory = useCallback(
    (code: string) => {
      const next = new Set(selectedCategories);
      if (next.has(code)) {
        // 至少保留一个分类，避免出现「什么都不选」的空筛选。
        if (next.size === 1) return;
        next.delete(code);
      } else {
        next.add(code);
      }
      setCategories(next);
    },
    [selectedCategories, setCategories],
  );

  // 重置一次改完所有 URL 参数，避免多次 setSearch 基于同一份旧 search 互相覆盖。
  const resetFilters = useCallback(() => {
    const params = new URLSearchParams(search);
    params.delete("period");
    params.delete("category");
    setSearch(params);
    setIncludeDeleted(false);
  }, [search, setSearch]);

  const load = useCallback(
    async (cursor?: string) => {
      setLoading(true);
      setError(null);
      try {
        // /trades 只接受日期范围（trade_date_from/to），期间 token 在客户端做日历换算；
        // 过滤仍发生在服务端，游标分页与总数语义不受影响。
        const range = periodToDateRange(period);
        setPage(
          await api.trades.list({
            limit: 50,
            cursor,
            from: range.from || undefined,
            to: range.to || undefined,
            ...(debouncedCategoryQuery ? { category: debouncedCategoryQuery } : {}),
            include_deleted: includeDeleted ? true : undefined,
          }),
        );
      } catch (err) {
        setError(err);
      } finally {
        setLoading(false);
      }
    },
    [debouncedCategoryQuery, includeDeleted, period],
  );

  useEffect(() => {
    void load();
  }, [load]);

  async function saveEdit(trade: Trade): Promise<void> {
    if (!edit) return;
    setError(null);
    setNotice("");
    try {
      await api.trades.patch(
        trade.trade_id,
        { quantity: edit.quantity, price: edit.price, amount: edit.amount },
        { version: trade.version, idempotencyKey: newIdempotencyKey() },
      );
      setEdit(null);
      toast.success("已保存修改。");
      await load();
    } catch (err) {
      // 409 VERSION_CONFLICT / 幂等冲突等都会落到这里，由 ProblemView 渲染人话
      setError(err);
      toast.error(toProblem(err).user_message);
    }
  }

  async function remove(trade: Trade): Promise<void> {
    if (!window.confirm(`确认软删 ${trade.trade_id}？`)) return;
    setError(null);
    try {
      await api.trades.remove(trade.trade_id);
      setNotice("已软删，可在包含已删除时恢复。");
      await load();
    } catch (err) {
      setError(err);
    }
  }

  async function restore(trade: Trade): Promise<void> {
    setError(null);
    try {
      await api.trades.restore(trade.trade_id);
      setNotice("已恢复。");
      await load();
    } catch (err) {
      setError(err);
    }
  }

  const columns: Array<DataTableColumn<Trade>> = [
    { key: "date", header: "业务日", priority: 1, render: (row) => row.trade_date },
    {
      key: "code",
      header: "代码",
      priority: 1,
      render: (row) => `${row.security_code} ${row.security_name ?? ""}`.trim(),
    },
    {
      key: "category",
      header: "明细类型",
      priority: 1,
      render: (row) => row.category_label,
    },
    { key: "quantity", header: "数量", priority: 2, align: "right", render: (row) => row.quantity },
    { key: "price", header: "价格", priority: 2, align: "right", render: (row) => row.price },
    { key: "amount", header: "金额", priority: 2, align: "right", render: (row) => row.amount },
    {
      key: "cash_balance",
      header: "现金余额",
      priority: 3,
      align: "right",
      render: (row) => row.cash_balance,
    },
    { key: "version", header: "版本", priority: 3, align: "right", render: (row) => row.version },
    {
      key: "deleted",
      header: "状态",
      priority: 2,
      render: (row) => (row.deleted_at ? `已删除 ${formatDateTime(row.deleted_at)}` : "正常"),
    },
    {
      key: "actions",
      header: "操作",
      priority: 1,
      align: "right",
      render: (row) => (
        <div className="row-actions">
          {row.deleted_at ? (
            <button className="btn btn-ghost" type="button" onClick={() => void restore(row)}>
              恢复
            </button>
          ) : (
            <>
              <button
                className="btn btn-ghost"
                type="button"
                onClick={() =>
                  setEdit({
                    tradeId: row.trade_id,
                    quantity: row.quantity,
                    price: row.price,
                    amount: row.amount,
                  })
                }
              >
                编辑
              </button>
              <button className="btn btn-ghost" type="button" onClick={() => void remove(row)}>
                软删
              </button>
            </>
          )}
        </div>
      ),
    },
  ];

  return (
    <div>
      <h1>交易流水</h1>
      <p className="muted">数据截止（data_as_of）：{page?.meta.data_as_of || "—"}</p>

      <FilterBar
        ariaLabel="交易流水筛选"
        onReset={resetFilters}
      >
        <FilterField label="期间">
          <PeriodInput value={period} onChange={setPeriod} />
        </FilterField>
        <FilterField label="分类">
          <Popover>
            <PopoverTrigger asChild>
              <Button
                variant="outline"
                size="sm"
                aria-label="分类筛选"
                className={`${CATEGORY_WIDTH} tw-justify-between tw-font-normal`}
              >
                <span>{allCategoriesSelected ? "全部分类" : `已选 ${selectedCategories.size} 类`}</span>
                <span aria-hidden className="tw-text-muted-foreground">▾</span>
              </Button>
            </PopoverTrigger>
            <PopoverContent className={CATEGORY_WIDTH} align="start">
              <div className="tw-mb-2 tw-flex tw-items-center tw-justify-between">
                <span className="tw-text-small tw-text-muted-foreground">账单分类（多选）</span>
                <Button
                  variant="ghost"
                  size="sm"
                  type="button"
                  className="tw-cursor-pointer"
                  onClick={() => setCategories(new Set(ALL_CATEGORY_CODES))}
                >
                  全选
                </Button>
              </div>
              <div role="group" aria-label="账单分类">
                {CATEGORY_OPTIONS.map((option) => (
                  <label
                    key={option.code}
                    className="tw-flex tw-cursor-pointer tw-items-center tw-gap-2 tw-rounded-sm tw-py-1.5 tw-text-body hover:tw-bg-accent"
                  >
                    <Checkbox
                      checked={selectedCategories.has(option.code)}
                      onCheckedChange={() => toggleCategory(option.code)}
                      aria-label={option.label}
                    />
                    <span>{option.label}</span>
                  </label>
                ))}
              </div>
            </PopoverContent>
          </Popover>
        </FilterField>
        <FilterField label="删除项">
          <label className="check">
            <input
              type="checkbox"
              aria-label="包含已删除"
              checked={includeDeleted}
              onChange={(e) => setIncludeDeleted(e.target.checked)}
            />
            包含已删除
          </label>
        </FilterField>
      </FilterBar>

      {notice ? <p className="notice">{notice}</p> : null}
      <ProblemView error={error} onRetry={() => void load()} />

      {edit ? (
        <div className="card edit-card">
          <h3>编辑 {edit.tradeId}（提交带 If-Match 版本号）</h3>
          <label>
            数量
            <input value={edit.quantity} onChange={(e) => setEdit({ ...edit, quantity: e.target.value })} />
          </label>
          <label>
            价格
            <input value={edit.price} onChange={(e) => setEdit({ ...edit, price: e.target.value })} />
          </label>
          <label>
            金额
            <input value={edit.amount} onChange={(e) => setEdit({ ...edit, amount: e.target.value })} />
          </label>
          <p className="muted">金额/数量/价格为定点字符串，原样提交，不做数值计算。</p>
          <div className="row-actions">
            <button
              className="btn"
              type="button"
              onClick={() => {
                const target = page?.items.find((item) => item.trade_id === edit.tradeId);
                if (target) void saveEdit(target);
              }}
            >
              保存
            </button>
            <button className="btn btn-ghost" type="button" onClick={() => setEdit(null)}>
              取消
            </button>
          </div>
        </div>
      ) : null}

      <DataTable
        caption="交易流水列表"
        columns={columns}
        rows={page?.items ?? []}
        rowKey={(row) => row.trade_id}
        loading={loading && page == null}
        emptyText="没有流水；先去「导入」上传账单"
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
