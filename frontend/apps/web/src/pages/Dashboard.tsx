import { useState, type CSSProperties, type ReactElement, type ReactNode } from "react";
import { Link } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import type {
  DashboardOut,
  DashboardRoundOut,
  DashboardTradeCountOut,
  MetricBatch,
  MetricCatalog,
  MetricItem,
} from "@sa/api-client";
import { api } from "../client";
import { useJobCompletion } from "../lib/useJobCompletion";
import { useStaleAssetBuild } from "../lib/useStaleAssetBuild";
import { TrendChart, type TrendMeta, type TrendRow } from "../charts/TrendChart";
import { HintTooltip } from "@/components/ui/tooltip";
import { SectorBlock } from "./dashboard/SectorBlock";
import { TradeFlagCharts } from "./dashboard/TradeFlagCharts";
import { ProblemView } from "../ui/Problem";
import { displayValue, signTone } from "../ui/format";
import "../ui/data-table.css";
import {
  buildStateLabel,
  dataStatusLabel,
  needsRebuild,
  SAMPLE_STATUS_LABELS,
  type DataStatus,
} from "../ui/status";
import "./dashboard.css";

const UNIT_LABELS: Record<string, string> = {
  CNY: "元",
  ratio: "",
  days: "天",
  count: "次",
  z: "z",
};

function shown(display: string | null | undefined, raw: string | null | undefined): string | null | undefined {
  return display ?? raw;
}

function tone(value: string | null | undefined): string {
  const sign = signTone(value);
  return sign === "none" || sign === "flat" ? "num" : `num is-${sign}`;
}

function Value({ value, testId }: { value: string | null | undefined; testId?: string }): ReactElement {
  return (
    <strong className={tone(value)} data-testid={testId}>
      {displayValue(value)}
    </strong>
  );
}

function StatusBadge({ status, kind }: { status: string; kind: "build" | "data" | "sample" }): ReactElement {
  const label =
    kind === "build"
      ? buildStateLabel(status)
      : kind === "sample"
        ? (SAMPLE_STATUS_LABELS[status as keyof typeof SAMPLE_STATUS_LABELS] ?? status)
        : dataStatusLabel(status);
  return (
    <span className={`dash-badge is-${status}`}>{label}</span>
  );
}

function Kpi({
  label,
  value,
  testId,
  hint,
  labelTooltip,
}: {
  label: string;
  value: string | null | undefined;
  testId: string;
  hint?: ReactNode;
  labelTooltip?: string;
}): ReactElement {
  return (
    <div className="dash-kpi" data-testid={testId}>
      <span className="dash-kpi-label">
        {labelTooltip ? (
          <HintTooltip content={labelTooltip} label={`${label}算法`}>
            {label}
          </HintTooltip>
        ) : (
          label
        )}
      </span>
      <Value value={value} />
      {hint ? <span className="dash-kpi-hint">{hint}</span> : null}
    </div>
  );
}

function RoundRow({ round, testPrefix }: { round: DashboardRoundOut; testPrefix: string }): ReactElement {
  return (
    <li data-testid={`${testPrefix}-${round.round_id}`} className="dash-round">
      <span className="dash-round-name">
        <Link to={`/rounds/${encodeURIComponent(round.round_id)}`}>
          {round.security_name}（{round.security_code}）
        </Link>
      </span>
      <span className={tone(round.pnl_display ?? round.pnl)}>{round.pnl_display ?? round.pnl}</span>
      <span className="dash-round-meta">
        {round.return_rate_pct} · {round.close_date} · 持有 {round.holding_days} 天
      </span>
    </li>
  );
}

function TradeCountRow({ item }: { item: DashboardTradeCountOut }): ReactElement {
  return (
    <li data-testid={`top-trade-${item.security_code}`} className="dash-round">
      <span className="dash-round-name">
        {item.security_name}（{item.security_code}）
      </span>
      <strong className="num">{item.trade_count} 笔</strong>
      <span className="dash-round-meta">
        买 {item.buy_count} · 卖 {item.sell_count} · 累计收益{" "}
        <span className={tone(item.pnl_display ?? item.pnl)}>
          {displayValue(shown(item.pnl_display, item.pnl))}
        </span>{" "}
        · 总费用 {displayValue(shown(item.total_fees_display, item.total_fees))}
      </span>
    </li>
  );
}

/** 年度指标（后端 metrics_period：今年年初 → 最新收盘日；低频操作者月度样本不足）。 */
function AnnualMetrics({
  period,
  start,
  end,
  batch,
  catalog,
  loading,
  error,
}: {
  period: string;
  start: string;
  end: string;
  batch: MetricBatch | null;
  /** API-086 口径说明书：`meaning` 是「解读」列的唯一文案来源。 */
  catalog: MetricCatalog | null;
  loading: boolean;
  error: unknown;
}): ReactElement {
  const catalogById = new Map(
    (catalog?.items ?? []).map((item) => [item.metric_id, item] as const),
  );
  const valueCell = (row: MetricItem): ReactNode => {
    if (row.value == null) return <span className="dash-muted">—</span>;
    const unit = UNIT_LABELS[row.unit] ?? row.unit;
    return (
      <strong className={tone(row.value)}>
        {row.value}
        {unit ? <span className="dash-muted"> {unit}</span> : null}
      </strong>
    );
  };
  return (
    <section className="dash-panel" data-testid="annual-metrics">
      <div className="dash-panel-head">
        <h2>年度指标（{period}）</h2>
        <span className="dash-panel-meta">
          {start} → {end} · 后端计算
        </span>
        <div className="dash-grow" />
        <Link
          className="dash-link"
          to={`/metrics?period=${period}`}
          data-testid="link-annual-metrics"
        >
          指标详情
        </Link>
      </div>
      {error != null ? <ProblemView error={error} /> : null}
      {loading && !batch ? <p className="dash-muted">加载中…</p> : null}
      {batch ? (
        <table className="dash-table dash-legacy-table dash-metrics-table">
          <thead>
            <tr>
              <th>指标</th>
              <th>值</th>
              <th className="dash-metric-note">解读</th>
              <th>样本</th>
              <th>状态</th>
            </tr>
          </thead>
          <tbody>
            {batch.items.map((row) => {
              const note = catalogById.get(row.metric_id);
              return (
                <tr key={row.metric_id}>
                  <td>
                    <Link to={`/metrics/${encodeURIComponent(row.metric_id)}?period=${period}`}>
                      {row.presentation?.display_name ?? row.metric_id}
                    </Link>
                  </td>
                  <td>{valueCell(row)}</td>
                  <td
                    className="dash-metric-note"
                    data-testid={`annual-metric-note-${row.metric_id}`}
                  >
                    {note ? note.meaning : <span className="dash-muted">—</span>}
                  </td>
                  <td>
                    {row.n}
                    {SAMPLE_STATUS_LABELS[row.sample_status as keyof typeof SAMPLE_STATUS_LABELS]
                      ? `（${SAMPLE_STATUS_LABELS[row.sample_status as keyof typeof SAMPLE_STATUS_LABELS]}）`
                      : null}
                  </td>
                  <td>
                    {row.presentation ? (
                      <span
                        className={`badge badge-${row.presentation.confidence.level}`}
                        title={row.presentation.verdict.rationale}
                      >
                        {row.presentation.verdict.label}
                      </span>
                    ) : (
                      <StatusBadge status={row.status} kind="data" />
                    )}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      ) : null}
    </section>
  );
}

/**
 * Dashboard（Phase 1c）：资产概览 + 历史概览 + 总资产日线。
 * 数据源：/dashboard（聚合口径）+ /assets（每日快照，仅用于趋势图几何）。
 * 所有金额/比率原样展示后端字符串；本页不做任何数值计算（图表几何在 charts/geometry）。
 */
export function Dashboard(): ReactElement {
  // 三线窗口：`limit` 单位 = 可绘制交易日点数（后端回溯补足，blocked/节假日不占名额）。
  const [chartLimit, setChartLimit] = useState<200 | 500>(200);
  const dashboardQuery = useQuery({
    queryKey: ["dashboard", "all"],
    queryFn: () => api.dashboard.get(),
  });
  const chartQuery = useQuery({
    queryKey: ["assets", "chart", chartLimit],
    queryFn: () => api.assets.chart(chartLimit),
    staleTime: 60_000,
  });

  const data: DashboardOut | undefined = dashboardQuery.data;
  const metricsQuery = useQuery({
    queryKey: ["metrics", "annual", data?.metrics_period],
    queryFn: () => api.metrics.batch({ period: data?.metrics_period ?? "" }),
    enabled: data != null,
    staleTime: 60_000,
  });
  // 口径说明书是静态元数据：一次拉取后复用，只用于「解读」列文案。
  const metricsCatalogQuery = useQuery({
    queryKey: ["metrics", "catalog"],
    queryFn: () => api.metrics.catalog(),
    staleTime: 10 * 60_000,
  });

  // 超卖降级：资产表降级时自动拉取超卖回合列表（与资产页同源 API，不重复口径）。
  // 非降级不发请求；自动构建完成后由 onRefresh 显式补拉，绕过 staleTime。
  const degraded = data?.build.last_status === "degraded";
  const oversellQuery = useQuery({
    queryKey: ["rounds", "oversell", "dashboard"],
    queryFn: () => api.rounds.list({ limit: 100, status: "oversell" }),
    enabled: degraded,
    staleTime: 30_000,
  });
  const oversellRounds = oversellQuery.data?.items ?? [];

  // 资产表 stale 自动构建：与资产页共用同一 hook / 同一跨页去重真源。
  // 判定只用后端 `build` 只读字段；构建完成后重拉看板与日线，文案全部来自后端。
  const auto = useStaleAssetBuild({
    build: data?.build,
    onRefresh: async (): Promise<void> => {
      const [fresh] = await Promise.all([dashboardQuery.refetch(), chartQuery.refetch()]);
      // 构建结果仍是降级（含新出现的超卖）→ 立即补拉超卖回合列表。
      if (fresh.data?.build.last_status === "degraded") await oversellQuery.refetch();
    },
  });

  // 看板不渲染进度条，但终态订阅必须挂在页面级：收尾（SSE 为主、失效后兜底轮询）
  // 与资产页共用同一实现，避免这里再写一套轮询。
  useJobCompletion(auto.jobId, auto.handleJobDone);

  if (dashboardQuery.error != null) {
    return (
      <div>
        <h1>看板</h1>
        <ProblemView error={dashboardQuery.error} />
      </div>
    );
  }

  if (dashboardQuery.isLoading || !data) {
    return (
      <div>
        <h1>看板</h1>
        <p className="dash-muted">加载中…</p>
      </div>
    );
  }

  const asset = data.asset_overview;
  const history = data.history_overview;
  const drawdown = history.max_drawdown;
  const drawdownValue = drawdown.mdd_pct ?? (drawdown.sample_status === "blocked" ? "阻断" : "—");

  // API-085：三线指数/原始值全部由后端给定；前端只做几何投影（零口径）。
  const chart = chartQuery.data;
  const trendRows: TrendRow[] = (chart?.points ?? []).map((point) => ({
    date: point.date,
    label: point.label,
    onAxis: point.on_axis,
    blocked: point.blocked,
    preBase: point.pre_base,
    amountLabel: point.amount_label ?? null,
    cumReturnLabel: point.cum_return_label ?? null,
    cumReturnIndex: point.cum_return_index ?? null,
    cumReturnAmountLabel: point.cum_return_amount_label ?? null,
    benchValueLabel: point.benchmark_value_label ?? null,
    benchIndex: point.benchmark_index ?? null,
    totalIndex: point.total_index ?? null,
    cashflow: point.cashflow ?? null,
    cashflowDirection: point.cashflow_direction,
    missing: point.missing ?? [],
  }));
  const trendMeta: TrendMeta | null = chart
    ? {
        status: chart.status,
        baseDate: chart.base_date ?? null,
        baseLabel: chart.base_label ?? null,
        benchmark: {
          instrumentId: chart.benchmark.instrument_id,
          name: chart.benchmark.name ?? null,
          code: chart.benchmark.code ?? null,
          kind: chart.benchmark.kind ?? null,
          returnBasis: chart.benchmark.return_basis ?? null,
          status: chart.benchmark.status,
        },
        degradedReasons: (chart.degraded_reasons ?? []).map((item) => ({
          code: item.code,
          message: item.message,
        })),
        missing: (chart.missing ?? []).map((item) => ({
          field: item.field,
          code: item.code,
          reason: item.reason,
          whatToDo: item.what_to_do,
        })),
        warnings: (chart.warnings ?? []).map((item) => ({ code: item.code, message: item.message })),
      }
    : null;
  const benchmarkLabel = chart?.benchmark.name ?? chart?.benchmark.instrument_id ?? "—";

  return (
    <div className="dash">
      <header className="dash-head">
        <div className="dash-eyebrow" data-testid="market-data-notice">
          全历史 · 数据截至 <i className="danger-text">{data.data_as_of ?? "—"}</i> · 行情来自系统缓存（仅收盘后同步，盘中不拉取实时行情）· 口径：{data.definition_version}
        </div>
        <h1 className="dash-title">看板</h1>
        <div className="dash-sub"><h3>先看清自己，再看清市场。</h3>所有数值均为后端口径，本页只做呈现与下钻。各类分析已剔除货币基金等固定收益相关交易。</div>
        <div className="dash-head-meta" data-testid="dashboard-meta">
          <span>
            构建状态 <StatusBadge status={data.build_state} kind="build" />
          </span>
          <span>
            页面状态 <StatusBadge status={data.status} kind="data" />
          </span>
          <button
            className="dash-btn dash-btn-ghost"
            type="button"
            disabled={dashboardQuery.isFetching}
            onClick={() => void dashboardQuery.refetch()}
          >
            {dashboardQuery.isFetching ? "刷新中…" : "刷新"}
          </button>
        </div>
      </header>

      {auto.status === "submitting" || auto.status === "running" ? (
        <p className="dash-notice" data-testid="dashboard-auto-build">
          检测到资产表待更新，正在自动更新…
        </p>
      ) : auto.status === "failed" ? (
        <div className="dash-notice" data-testid="dashboard-auto-build-failed">
          <ProblemView error={auto.error} />
          <button className="dash-btn dash-btn-ghost" type="button" onClick={auto.retry}>
            手动重试
          </button>
        </div>
      ) : needsRebuild(data.build_state) ? (
        <p className="dash-notice">
          当前资产快照不是最新：请到 <Link to={data.links.assets}>资产页</Link> 构建/更新资产表。
        </p>
      ) : null}

      {data.build.last_status === "degraded" ? (
        <div className="dash-notice" data-testid="dashboard-degraded">
          <p>
            资产表部分日期为降级状态，修复数据后请到{" "}
            <Link to={data.links.assets}>资产页</Link> 重新构建。
          </p>
          {data.build.status_reason ? (
            <p className="dash-muted" data-testid="dashboard-degraded-reason">
              {data.build.status_reason}
            </p>
          ) : null}
          {oversellRounds.length > 0 ? (
            <div data-testid="dashboard-oversell">
              <p>
                检测到 {oversellRounds.length} 个超卖回合（卖出数量超过当时持仓），请补录对应成本：
              </p>
              <ul className="dash-missing">
                {oversellRounds.map((round) => (
                  <li key={round.round_id} data-testid="dashboard-oversell-item">
                    <code>{round.security_code}</code> <span>{round.security_name}</span>{" "}
                    <span className="dash-muted">{round.close_date ?? round.open_date}</span>{" "}
                    <span className="dash-muted">
                      卖出 {round.oversell_quantity ?? round.quantity}
                    </span>
                  </li>
                ))}
              </ul>
            </div>
          ) : null}
        </div>
      ) : null}

      {data.missing.length > 0 ? (
        <section className="dash-panel" data-testid="missing-list">
          <div className="dash-panel-head">
            <h2>缺失与降级项</h2>
          </div>
          <ul className="dash-missing">
            {data.missing.map((item) => (
              <li key={`${item.field}:${item.code}`} data-testid="missing-item" data-code={item.code}>
                <code>{item.code}</code> <span className="dash-muted">{item.field}</span>
                <div>{item.reason}</div>
                <div className="dash-muted">建议：{item.what_to_do}</div>
              </li>
            ))}
          </ul>
        </section>
      ) : null}

      {/* 资产概览（板块级容器 asset-overview：Hero + SectorBlock + 总资产曲线） */}
      <div data-board="asset-overview">
      <section className="dash-hero" data-testid="asset-overview">
        <div className="dash-hero-main">
          <div className="dash-eyebrow">总资产 · 含资产余额与市值</div>
          <div className="dash-hero-value">
            <span className="dash-cny">¥</span>
            <span data-testid="kpi-total-assets">
              {displayValue(shown(asset.total_assets_display, asset.total_assets))}
            </span>
          </div>
          <div className="dash-hero-delta">
            <span className={tone(asset.total_profit)}>
              总收益 {displayValue(shown(asset.total_profit_display, asset.total_profit))}
            </span>
            <span className={tone(asset.max_cost_return_pct)}>
              峰值成本收益率 {displayValue(asset.max_cost_return_pct)}
            </span>
          </div>
          <div className="dash-hero-bill" data-testid="kpi-bill-range">
            <span>
              账单 {asset.bill_start_date ?? "—"} → {asset.bill_end_date ?? "—"}
            </span>
            <span data-testid="kpi-initial-capital">
              初始资金{" "}
              {displayValue(shown(asset.initial_capital_display, asset.initial_capital))}
            </span>
          </div>
        </div>
        <div className="dash-mini">
          <Kpi
            label="持仓市值"
            value={shown(asset.market_value_display, asset.market_value)}
            testId="kpi-market-value"
          />
          <Kpi label="现金余额" value={shown(asset.cash_display, asset.cash)} testId="kpi-cash" />
          <div className="dash-kpi" data-testid="kpi-position">
            <span className="dash-kpi-label">仓位</span>
            <strong className="num">{displayValue(asset.position_pct)}</strong>
            <span className="dash-weight-track" aria-hidden="true">
              <i style={{ width: asset.position_pct ?? "0%" }} />
            </span>
          </div>
          <Kpi
            label="资金划转峰值转入成本"
            value={shown(asset.max_invested_cost_display, asset.max_invested_cost)}
            testId="kpi-max-invested-cost"
          />
          <Kpi
            label="总收益（全历史）"
            value={shown(asset.total_profit_display, asset.total_profit)}
            testId="kpi-total-profit"
          />
          <Kpi
            label="峰值成本收益率"
            value={asset.max_cost_return_pct}
            testId="kpi-max-cost-return"
          />
          <Kpi
            label="总费用消耗"
            value={shown(asset.total_fees_display, asset.total_fees)}
            testId="kpi-total-fees"
          />
          <Kpi
            label="年化收益率（CAGR）"
            value={asset.annualized_return_pct}
            labelTooltip="CAGR = (1 + 总收益 ÷ 资金划转峰值转入成本)^(365 ÷ 首末自然日数) − 1，全历史复合年化"
            testId="kpi-annualized-return"
          />
        </div>
      </section>
      {/* 三线：总资产 / 累积收益 / 基准（基期=100） */}
      <section className="dash-panel dash-chart-panel">
        <div className="dash-panel-head">
          <h2>总资产 · 累积收益 · 基准</h2>
          <label className="dash-chart-window">
            <span>窗口</span>
            <select
              aria-label="三线窗口"
              value={chartLimit}
              onChange={(event) =>
                setChartLimit(event.target.value === "500" ? 500 : 200)
              }
            >
              <option value="200">200 点</option>
              <option value="500">500 点</option>
            </select>
          </label>
          <span className="dash-panel-meta">
            {chart ? chart.n_points !== chartLimit ? `实际 ${chart.n_points} 个可绘制点`: '' : "每日快照"}
          </span>
          <div className="dash-grow" />
          <Link className="dash-link" to="/settings">
            基准设置
          </Link>
          <Link className="dash-link" to={data.links.assets}>
            资产明细
          </Link>
        </div>
        {chartQuery.isLoading ? (
          <p className="dash-chart-empty">加载日线…</p>
        ) : chartQuery.error != null ? (
          <p className="dash-chart-empty">日线加载失败，资产概览不受影响。</p>
        ) : chart == null || trendMeta == null ? (
          <p className="dash-chart-empty">暂无日线数据（先到资产页构建资产表）。</p>
        ) : (
          <TrendChart
            rows={trendRows}
            meta={trendMeta}
            title="总资产曲线"
            settingsLink={
              chart.benchmark.status !== "ok" ? (
                <Link to="/settings">去设置更换基准</Link>
              ) : null
            }
          />
        )}
        <div className="dash-chart-foot">
          <span>最新 {displayValue(shown(asset.total_assets_display, asset.total_assets))}</span>
          <span>基准 {benchmarkLabel}</span>
          <span>回撤 {drawdownValue}</span>
          <span>有效观测 {drawdown.n_obs} 天</span>
        </div>
      </section>
      <div className="dash-grid">
        <section className="dash-panel">
          <div className="dash-panel-head">
            <h2>当前持仓</h2>
            <span className="dash-panel-meta">
              {asset.holdings.length} 只 · 市值 {displayValue(asset.market_value)}
            </span>
            <div className="dash-grow" />
            <Link className="dash-link" to="/rounds">
              历史持仓
            </Link>
          </div>
          {asset.holdings.length === 0 ? (
            <p className="dash-muted">当前没有持仓。</p>
          ) : (
            <div className="dt-wrap dt-wrap-embedded">
              <table className="dash-table dash-holdings">
                <thead>
                  <tr>
                    <th>标的</th>
                    <th>数量</th>
                    <th>持仓(天)</th>
                    <th>市值</th>
                    <th>权重</th>
                  </tr>
                </thead>
                <tbody>
                  {asset.holdings.map((row) => (
                    <tr key={row.security_code} data-testid={`holding-row-${row.security_code}`}>
                      <td>
                        <span className="dash-holding-name">
                          {row.security_name}
                          <span className="dash-holding-code">{row.security_code}</span>
                        </span>
                      </td>
                      <td className="num">{row.quantity}</td>
                      <td className="num" style={{textAlign: 'center'}}>{row.holding_trading_days ?? "—"}</td>
                      <td className="num">{displayValue(shown(row.market_value_display, row.market_value))}</td>
                      <td>
                        <span className="dash-weight-cell">
                          <span className="num">{displayValue(row.weight_display ?? row.weight_pct)}</span>
                          <span data-hideinmobile className="dash-weight-track" aria-hidden="true">
                            <i style={{ "--w": row.weight_pct ?? "0" } as CSSProperties} />
                          </span>
                        </span>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>
        <section className="dash-panel" data-testid="history-overview">
          <div className="dash-panel-head">
            <h2>历史概览</h2>
            <span className="dash-panel-meta">全历史 · 已平仓口径</span>
            <div className="dash-grow" />
            <Link className="dash-link" to={data.links.rounds}>
              回合
            </Link>
          </div>

          <div className="dash-win-stack" aria-hidden="true">
            <i className="is-win" style={{ width: history.win_pct ?? "0%" }} />
            <i className="is-loss" style={{ width: history.loss_pct ?? "0%" }} />
            <i className="is-flat" style={{ width: history.flat_pct ?? "0%" }} />
          </div>
          <div className="dash-win-legend">
            <span>盈利 <b>{history.win_count}</b> · {displayValue(history.win_pct)}</span>
            <span>亏损 <b>{history.loss_count}</b> · {displayValue(history.loss_pct)}</span>
            <span>持平 <b>{history.flat_count}</b></span>
          </div>

          <div className="dash-kpi-grid">
            <Kpi
              label="已平仓股票数"
              value={String(history.closed_security_count)}
              testId="kpi-closed-securities"
              hint={`平仓 ${history.closed_round_count} 笔`}
            />
            <Kpi label="盈利笔数" value={String(history.win_count)} testId="kpi-win-count" />
            <Kpi label="亏损笔数" value={String(history.loss_count)} testId="kpi-loss-count" />
            <Kpi label="盈利占比" value={history.win_pct} testId="kpi-win-pct" />
            <Kpi label="亏损占比" value={history.loss_pct} testId="kpi-loss-pct" />
            <Kpi
              label="历史最大单笔收益"
              value={shown(history.max_profit_display, history.max_profit)}
              testId="kpi-max-profit"
            />
          </div>

          <div className="dash-drawdown" data-testid="kpi-max-drawdown">
            <div>
              <span className="dash-kpi-label">最大回撤</span>
              <strong className={drawdownValue.startsWith("-") ? "num is-neg" : "num"}>
                {drawdownValue}
              </strong>
            </div>
            <div className="dash-drawdown-meta">
              <span>
                {drawdown.from_date ?? "—"} → {drawdown.to_date ?? "—"}
              </span>
              <span>持续 {drawdown.duration_days ?? "—"} 天</span>
              <span>
                恢复{" "}
                {drawdown.recovery_days == null
                  ? drawdown.recovery_censored
                    ? "尚未恢复"
                    : "—"
                  : `${drawdown.recovery_days} 天`}
              </span>
              <span>
                <StatusBadge status={drawdown.sample_status} kind="sample" /> 有效观测{" "}
                {drawdown.n_obs} 天
              </span>
            </div>
          </div>
        </section>
      </div>
      <SectorBlock asOf={data.as_of} linkHref={data.links.sectors} />

      <TradeFlagCharts />
      </div>

      {/* 历史概览 + 持仓（板块级容器 history-overview） */}
      <div data-board="history-overview">
      <AnnualMetrics
        period={data.metrics_period}
        start={data.metrics_period_start}
        end={data.metrics_period_end}
        batch={metricsQuery.data ?? null}
        catalog={metricsCatalogQuery.data ?? null}
        loading={metricsQuery.isLoading}
        error={metricsQuery.error}
      />
        

      {/* 最赚 / 最亏 */}
      <div className="dash-grid">
        <section className="dash-panel">
          <div className="dash-panel-head">
            <h2>最赚 3 笔</h2>
            <div className="dash-grow" />
            <span className="dash-panel-meta">已平仓</span>
          </div>
          <ul className="dash-rounds">
            {history.top_rounds.map((round) => (
              <RoundRow key={round.round_id} round={round} testPrefix="top-round" />
            ))}
          </ul>
        </section>
        <section className="dash-panel">
          <div className="dash-panel-head">
            <h2>最亏 3 笔</h2>
            <div className="dash-grow" />
            <span className="dash-panel-meta">已平仓</span>
          </div>
          <ul className="dash-rounds">
            {history.bottom_rounds.map((round) => (
              <RoundRow key={round.round_id} round={round} testPrefix="bottom-round" />
            ))}
          </ul>
        </section>
      </div>

      {/* 持仓时长 Top3 / 交易次数 Top3（两列布局） */}
      <div className="dash-grid">
        <section className="dash-panel" data-testid="top-holding-duration">
          <div className="dash-panel-head">
            <h2>持仓时长 Top3</h2>
            <div className="dash-grow" />
            <span className="dash-panel-meta">已平仓</span>
          </div>
          {history.top_holding_rounds.length === 0 ? (
            <p className="dash-muted">暂无已平仓回合。</p>
          ) : (
            <ul className="dash-rounds">
              {history.top_holding_rounds.map((round) => (
                <RoundRow key={round.round_id} round={round} testPrefix="top-holding" />
              ))}
            </ul>
          )}
        </section>
        <section className="dash-panel" data-testid="top-trade-count">
          <div className="dash-panel-head">
            <h2>交易次数 Top3</h2>
            <div className="dash-grow" />
            <span className="dash-panel-meta">按证券代码聚合</span>
          </div>
          {history.top_trade_counts.length === 0 ? (
            <p className="dash-muted">暂无交易流水。</p>
          ) : (
            <ul className="dash-rounds">
              {history.top_trade_counts.map((item) => (
                <TradeCountRow key={item.security_code} item={item} />
              ))}
            </ul>
          )}
        </section>
      </div>

      </div>

      <footer className="dash-foot">
        <span>数据截至 {data.data_as_of ?? "—"}</span>
        <span>构建状态 {buildStateLabel(data.build_state)}</span>
        <span>页面状态 {dataStatusLabel(data.status as DataStatus)}</span>
        <span className="dash-grow" />
        <span>金额与比率均由后端格式化</span>
      </footer>
    </div>
  );
}
