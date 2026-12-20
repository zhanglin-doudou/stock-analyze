import { useId, useState } from "react";
import type { CSSProperties, ReactElement } from "react";
import { buildIndexChart, markerPolygon, type ChartPoint } from "./geometry";

export type TrendCashflowDirection = "in" | "out" | "none" | "blocked";

/** API-085 单行（字段原样透传，前端只渲染后端定点串）。 */
export interface TrendRow {
  date: string;
  label: string;
  /** 是否进图轴（节假日/非交易日 false，仅进原始表） */
  onAxis: boolean;
  blocked: boolean;
  preBase: boolean;
  amountLabel: string | null;
  cumReturnLabel: string | null;
  cumReturnIndex: string | null;
  /** 累积收益额（金额；已剔除资金划转，后端定点串） */
  cumReturnAmountLabel: string | null;
  benchValueLabel: string | null;
  benchIndex: string | null;
  totalIndex: string | null;
  cashflow: string | null;
  cashflowDirection: TrendCashflowDirection;
  /** 点级缺失原因（`ASSET_BLOCKED` / `BENCHMARK_BAR_MISSING` / ...） */
  missing: ReadonlyArray<{ field: string; code: string; reason: string }>;
}

export interface TrendBenchmarkMeta {
  instrumentId: string;
  name: string | null;
  code: string | null;
  kind: string | null;
  returnBasis: string | null;
  status: string;
}

/** 三线图元信息（顶层状态、基期、基准与降级原因；文案全部取后端）。 */
export interface TrendMeta {
  status: "ok" | "degraded" | "empty";
  baseDate: string | null;
  baseLabel: string | null;
  benchmark: TrendBenchmarkMeta;
  degradedReasons: ReadonlyArray<{ code: string; message: string }>;
  missing: ReadonlyArray<{ field: string; code: string; reason: string; whatToDo: string }>;
  warnings: ReadonlyArray<{ code: string; message: string }>;
}

export interface TrendChartProps {
  rows: readonly TrendRow[];
  meta: TrendMeta;
  title: string;
  emptyText?: string;
  /** 去设置页更换基准的入口（由页面传入 router Link，避免裸 a 跳转） */
  settingsLink?: ReactElement | null;
}

const VIEW_WIDTH = 1000;
const VIEW_HEIGHT = 280;
const MARKER_TOP_THRESHOLD = 70;

const KIND_LABELS: Record<string, string> = {
  index: "指数",
  etf: "ETF",
  stock: "个股",
};

const RETURN_BASIS_LABELS: Record<string, string> = {
  total_return: "全收益",
  price: "价格（不含分红）",
  price_proxy: "价格代理（不含分红）",
};

const STATUS_LABELS: Record<string, string> = {
  ok: "可用",
  unavailable: "数据不可用",
  stale: "行情滞后",
  delisted: "已退市",
  not_found: "目录中不存在",
  catalog_missing: "证券目录未同步",
  catalog_stale: "目录为上次快照",
};

interface MarkerDatum {
  point: ChartPoint;
  row: TrendRow;
  direction: Exclude<TrendCashflowDirection, "none" | "blocked">;
  index: number;
}

type SeriesKey = "total" | "cum" | "bench";
type ExtremeKind = "high" | "low" | "last";

interface ExtremeMarker {
  /** 稳定的 hover 键（`ext-<series>-<kind>`）。 */
  key: string;
  point: ChartPoint;
  row: TrendRow;
  series: SeriesKey;
  kind: ExtremeKind;
}

const SERIES_KEYS: readonly SeriesKey[] = ["total", "cum", "bench"];
const SERIES_LABELS: Record<SeriesKey, string> = {
  total: "总资产",
  cum: "累积收益",
  bench: "基准",
};
const EXTREME_LABELS: Record<ExtremeKind, string> = {
  high: "最高点",
  low: "最低点",
  last: "最新点",
};
const EXTREME_SHAPES: Record<ExtremeKind, "up" | "down" | "star"> = {
  high: "up",
  low: "down",
  last: "star",
};

function seriesRawValue(row: TrendRow, series: SeriesKey): string | null {
  if (series === "total") return row.amountLabel;
  if (series === "cum") return row.cumReturnLabel;
  return row.benchValueLabel;
}

function seriesIndexValue(row: TrendRow, series: SeriesKey): string | null {
  if (series === "total") return row.totalIndex;
  if (series === "cum") return row.cumReturnIndex;
  return row.benchIndex;
}

/** 极值/末点主值：累积收益线展示金额（累积收益额），其余展示原始值。 */
function extremeValue(row: TrendRow, series: SeriesKey): string | null {
  if (series === "cum") return row.cumReturnAmountLabel;
  return seriesRawValue(row, series);
}

function extremeText(marker: ExtremeMarker): string {
  const value = extremeValue(marker.row, marker.series) ?? "—";
  const valueLabel = marker.series === "cum" ? "累积收益额" : "原始值";
  const indexValue = seriesIndexValue(marker.row, marker.series) ?? "—";
  return `${marker.row.date} ${SERIES_LABELS[marker.series]} ${EXTREME_LABELS[marker.kind]}，${valueLabel} ${value}，指数 ${indexValue}`;
}

function extremePoints(marker: ExtremeMarker): string {
  return markerPolygon(marker.point, EXTREME_SHAPES[marker.kind])
    .map((vertex) => `${vertex.x},${vertex.y}`)
    .join(" ");
}

function returnBasisLabel(value: string | null): string {
  if (value == null) return "口径未知";
  return RETURN_BASIS_LABELS[value] ?? value;
}

function kindLabel(value: string | null): string {
  if (value == null) return "类型未知";
  return KIND_LABELS[value] ?? value;
}

function benchmarkStatusLabel(value: string): string {
  return STATUS_LABELS[value] ?? value;
}

function transferText(row: TrendRow): string {
  if (row.cashflowDirection === "blocked") return "—（阻断日）";
  if (row.cashflowDirection === "in") return `净转入 +${row.cashflow ?? ""}`;
  if (row.cashflowDirection === "out") return `净转出 ${row.cashflow ?? ""}`;
  return "无资金划转";
}

function markerText(row: TrendRow): string {
  const parts = [`${row.date} 当日资产 ${row.amountLabel ?? "—"}`];
  if (row.cumReturnLabel != null) parts.push(`累积收益 ${row.cumReturnLabel}`);
  if (row.benchValueLabel != null) parts.push(`基准 ${row.benchValueLabel}`);
  parts.push(`资金划转${transferText(row)}`);
  return parts.join("，");
}

function missingReason(row: TrendRow, field: string): string | undefined {
  return row.missing.find((item) => item.field === field)?.reason;
}

function cell(
  value: string | null,
  row: TrendRow,
  field: string,
  fallback = "—",
): ReactElement {
  if (value != null) return <>{value}</>;
  const reason = missingReason(row, field);
  return (
    <span title={reason ?? "后端未返回该值"} className="dash-trend-missing">
      {fallback}
    </span>
  );
}

/**
 * 看板三线图（总资产 / 累积收益 / 基准，基期=100；自研 SVG）。
 * - 只画 `onAxis=true` 且 `date>=base_date` 的点；blocked/缺失处断线，不插值。
 * - 资金划转圆环只标在总资产线上；blocked 行不画 0 元圆环。
 * - 原始值表保留全部行（含 blocked/节假日/pre-base），原始值与指数值并列。
 * - 所有数值都是后端定点串，几何投影只在 charts/geometry.ts。
 */
export function TrendChart({
  rows,
  meta,
  title,
  emptyText = "暂无日线数据（先到资产页构建资产表）。",
  settingsLink,
}: TrendChartProps): ReactElement {
  const gradientId = `trend-${useId().replace(/:/g, "")}`;
  const [activeKey, setActiveKey] = useState<string | null>(null);

  const reasons = meta.degradedReasons.filter(
    (item, index, list) => list.findIndex((other) => other.message === item.message) === index,
  );
  const baseDate = meta.baseDate;
  const displayRows = rows.filter(
    (row) => row.onAxis && (baseDate == null || row.date >= baseDate),
  );
  const chart = buildIndexChart(
    displayRows.map((row) => ({
      label: row.label,
      values: [row.totalIndex, row.cumReturnIndex, row.benchIndex],
    })),
    {
      width: VIEW_WIDTH,
      height: VIEW_HEIGHT,
      padding: { top: 24, right: 14, bottom: 30, left: 14 },
    },
  );
  const totalLine = chart.series[0];
  const markers: MarkerDatum[] = [];
  displayRows.forEach((row, index) => {
    if (row.cashflowDirection !== "in" && row.cashflowDirection !== "out") return;
    const point = totalLine?.pointsByRow[index] ?? null;
    if (!point) return;
    markers.push({ point, row, direction: row.cashflowDirection, index });
  });
  // 每条线的最高点（上三角）、最低点（下三角）与最新点（五角星）；
  // 末点若同时是极值，只保留三角形（需求 2026-12-20）。
  const extrema: ExtremeMarker[] = [];
  chart.series.forEach((line, seriesIndex) => {
    const series = SERIES_KEYS[seriesIndex];
    if (!series) return;
    let high = -1;
    let low = -1;
    let lastIndex = -1;
    let highY = 0;
    let lowY = 0;
    line.pointsByRow.forEach((point, index) => {
      if (!point) return;
      lastIndex = index;
      if (high < 0 || point.y < highY) {
        high = index;
        highY = point.y;
      }
      if (low < 0 || point.y > lowY) {
        low = index;
        lowY = point.y;
      }
    });
    const add = (kind: ExtremeKind, index: number) => {
      const point = line.pointsByRow[index];
      const row = displayRows[index];
      if (!point || !row) return;
      extrema.push({ key: `ext-${series}-${kind}`, point, row, series, kind });
    };
    if (high >= 0) add("high", high);
    if (low >= 0 && low !== high) add("low", low);
    if (lastIndex >= 0 && lastIndex !== high && lastIndex !== low) add("last", lastIndex);
  });
  const activeFlow =
    activeKey == null ? null : markers.find((marker) => `flow-${marker.index}` === activeKey) ?? null;
  const activeExtreme =
    activeKey == null ? null : extrema.find((marker) => marker.key === activeKey) ?? null;
  const activePoint = activeFlow?.point ?? activeExtreme?.point ?? null;
  const tooltipAlign =
    activePoint == null
      ? "center"
      : activePoint.x < VIEW_WIDTH * 0.16
        ? "start"
        : activePoint.x > VIEW_WIDTH * 0.84
          ? "end"
          : "center";
  const tooltipPlacement =
    activePoint != null && activePoint.y < MARKER_TOP_THRESHOLD ? "below" : "above";
  const tooltipTransform =
    tooltipPlacement === "below"
      ? tooltipAlign === "start"
        ? "translate(0, 12px)"
        : tooltipAlign === "end"
          ? "translate(-100%, 12px)"
          : "translate(-50%, 12px)"
      : tooltipAlign === "start"
        ? "translate(0, calc(-100% - 12px))"
        : tooltipAlign === "end"
          ? "translate(-100%, calc(-100% - 12px))"
          : "translate(-50%, calc(-100% - 12px))";
  const positionStyle = (point: ChartPoint | null): CSSProperties =>
    point == null
      ? {}
      : {
          left: `${(point.x / VIEW_WIDTH) * 100}%`,
          top: `${(point.y / VIEW_HEIGHT) * 100}%`,
        };
  const blockedRows = displayRows
    .map((row, index) => ({ row, x: chart.xs[index] }))
    .filter((item) => item.row.blocked);
  const missingBenchCount = displayRows.filter(
    (row) => !row.blocked && row.benchIndex == null,
  ).length;
  const last = displayRows[displayRows.length - 1];
  const benchmarkName = meta.benchmark.name ?? meta.benchmark.instrumentId;
  const benchmarkCode = meta.benchmark.code ?? meta.benchmark.instrumentId;

  const emptyState =
    meta.status === "empty" ||
    baseDate == null ||
    displayRows.length === 0 ||
    chart.series.every((line) => line.segments.length === 0);
  if (emptyState) {
    const detail =
      meta.missing[0]?.reason ??
      reasons[0]?.message ??
      (baseDate == null ? "区间无有效对比起点" : emptyText);
    return (
      <div className="dash-trend">
        <p className="dash-chart-empty">{detail}</p>
        {baseDate == null && meta.status !== "empty" ? (
          <p className="dash-chart-empty">区间数据不足，无法对比。</p>
        ) : null}
      </div>
    );
  }
  if (displayRows.length < 2) {
    return (
      <div className="dash-trend">
        <p className="dash-chart-empty">区间数据不足，无法对比。</p>
      </div>
    );
  }

  return (
    <div className="dash-trend">
      <div className="dash-trend-banners">
        {meta.status === "degraded" ? (
          <div className="dash-trend-banner is-warn" role="status" data-testid="chart-degraded">
            <strong>数据降级：</strong>
            {reasons.length > 0 ? reasons.map((item) => item.message).join("；") : "存在缺失数据"}
            {meta.benchmark.status !== "ok" ? (
              <>
                {" "}
                · 基准「{benchmarkName}」{benchmarkStatusLabel(meta.benchmark.status)}
                {settingsLink}
              </>
            ) : null}
          </div>
        ) : null}
        {meta.missing.length > 0 ? (
          <ul className="dash-trend-missing-list" data-testid="chart-missing">
            {meta.missing.map((item) => (
              <li key={`${item.code}-${item.field}`}>
                {item.reason}
                {item.whatToDo ? `（${item.whatToDo}）` : ""}
              </li>
            ))}
          </ul>
        ) : null}
        {meta.warnings.length > 0 ? (
          <p className="dash-trend-warning" data-testid="chart-warnings">
            {meta.warnings.map((item) => item.message).join("；")}
          </p>
        ) : null}
      </div>

      <div className="dash-trend-top">
        <div className="dash-trend-legend" data-testid="chart-legend">
          <span className="is-total">
            <i className="dash-legend-line is-total" />
            总资产
          </span>
          <span className="is-cum">
            <i className="dash-legend-line is-cum" />
            累积收益
          </span>
          <span className="is-bench">
            <i className="dash-legend-line is-bench" />
            基准：{benchmarkName}
            {benchmarkCode ? `（${benchmarkCode}）` : ""}
          </span>
          <span className="dash-trend-legend-badge">{kindLabel(meta.benchmark.kind)}</span>
          <span className="dash-trend-legend-badge">
            {returnBasisLabel(meta.benchmark.returnBasis)}
          </span>
          {markers.length > 0 ? (
            <>
              <span className="is-in">
                <i className="dash-trend-legend-dot" />
                资金划转净转入
              </span>
              <span className="is-out">
                <i className="dash-trend-legend-dot" />
                资金划转净转出
              </span>
              <span className="dash-trend-legend-count">{markers.length} 天有划转</span>
            </>
          ) : null}
          {missingBenchCount > 0 ? (
            <span className="dash-trend-legend-count">{missingBenchCount} 天基准无行情</span>
          ) : null}
        </div>
        <span className="dash-trend-hint">
          悬停或键盘聚焦标记查看数值：▲最高点 ▼最低点 ★最新点；圆环为资金划转日
        </span>
      </div>

      <div className="dash-trend-plot">
        <svg
          className="dash-trend-svg"
          viewBox={`0 0 ${VIEW_WIDTH} ${VIEW_HEIGHT}`}
          preserveAspectRatio="none"
          role="img"
          aria-label={`${title}：总资产、累积收益、基准 ${benchmarkName} 三线，基期 ${meta.baseLabel ?? "—"} 为 100，共 ${
            displayRows.length
          } 个交易日${markers.length > 0 ? `，${markers.length} 个资金划转日` : ""}${
            blockedRows.length > 0 ? `，${blockedRows.length} 个阻断日` : ""
          }`}
        >
          <defs>
            <linearGradient id={gradientId} x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stopColor="var(--chart-1)" stopOpacity="0.12" />
              <stop offset="100%" stopColor="var(--chart-1)" stopOpacity="0" />
            </linearGradient>
          </defs>
          <g stroke="var(--chart-grid)" strokeWidth="1">
            <line x1="14" y1="24" x2="986" y2="24" />
            <line x1="14" y1="145" x2="986" y2="145" strokeDasharray="1 6" />
            <line x1="14" y1="250" x2="986" y2="250" />
          </g>
          {blockedRows.map((item) => (
            <line
              key={`blocked-${item.row.date}`}
              x1={item.x}
              y1="24"
              x2={item.x}
              y2="250"
              stroke="var(--danger, #b4453a)"
              strokeWidth="1"
              strokeDasharray="3 5"
              aria-hidden="true"
            />
          ))}
          {totalLine?.segments.map((segment, index) => (
            <path
              key={`total-${index}`}
              data-series="total"
              d={buildSegmentPath(segment)}
              fill="none"
              stroke="var(--chart-1)"
              strokeWidth="1.9"
              strokeLinecap="round"
              strokeLinejoin="round"
            />
          ))}
          {chart.series[1]?.segments.map((segment, index) => (
            <path
              key={`cum-${index}`}
              data-series="cum"
              d={buildSegmentPath(segment)}
              fill="none"
              stroke="var(--chart-3)"
              strokeWidth="2.2"
              strokeLinecap="round"
              strokeLinejoin="round"
            />
          ))}
          {chart.series[2]?.segments.map((segment, index) => (
            <path
              key={`bench-${index}`}
              data-series="benchmark"
              d={buildSegmentPath(segment)}
              fill="none"
              stroke="var(--chart-4)"
              strokeWidth="1.6"
              strokeDasharray="6 4"
              strokeLinecap="round"
              strokeLinejoin="round"
            />
          ))}
          {extrema.map((marker) => (
            <polygon
              key={`extreme-${marker.key}`}
              className={`dash-trend-extreme is-${marker.series}${
                activeKey === marker.key ? " is-active" : ""
              }`}
              points={extremePoints(marker)}
              data-extreme={marker.kind}
              data-line={marker.series}
              aria-hidden="true"
            />
          ))}
          <g aria-hidden="true">
            {markers.map((marker) => (
              <circle
                key={`ring-${marker.row.date}`}
                className={`dash-trend-marker-ring is-${marker.direction}${
                  activeKey === `flow-${marker.index}` ? " is-active" : ""
                }`}
                cx={marker.point.x}
                cy={marker.point.y}
                r="3.4"
              />
            ))}
          </g>
        </svg>

        <div className="dash-trend-marker-layer">
          {markers.map((marker) => (
            <button
              key={`hit-${marker.row.date}`}
              type="button"
              className={`dash-trend-marker-hit is-${marker.direction}`}
              style={positionStyle(marker.point)}
              aria-label={markerText(marker.row)}
              onMouseEnter={() => setActiveKey(`flow-${marker.index}`)}
              onMouseLeave={() =>
                setActiveKey((current) =>
                  current === `flow-${marker.index}` ? null : current,
                )
              }
              onFocus={() => setActiveKey(`flow-${marker.index}`)}
              onBlur={() =>
                setActiveKey((current) =>
                  current === `flow-${marker.index}` ? null : current,
                )
              }
              onClick={() => setActiveKey(`flow-${marker.index}`)}
            />
          ))}
          {extrema.map((marker) => (
            <button
              key={`hit-${marker.key}`}
              type="button"
              className={`dash-trend-marker-hit is-extreme is-${marker.series}`}
              style={positionStyle(marker.point)}
              aria-label={extremeText(marker)}
              data-extreme={marker.kind}
              data-line={marker.series}
              onMouseEnter={() => setActiveKey(marker.key)}
              onMouseLeave={() =>
                setActiveKey((current) => (current === marker.key ? null : current))
              }
              onFocus={() => setActiveKey(marker.key)}
              onBlur={() =>
                setActiveKey((current) => (current === marker.key ? null : current))
              }
              onClick={() => setActiveKey(marker.key)}
            />
          ))}
        </div>

        {activeFlow ? (
          <div
            className={`dash-trend-tooltip is-${activeFlow.direction}`}
            role="tooltip"
            style={
              { ...positionStyle(activePoint), transform: tooltipTransform } as CSSProperties
            }
          >
            <span className="dash-trend-tooltip-date">{activeFlow.row.date}</span>
            <span className="dash-trend-tooltip-row">
              总资产 <strong>{activeFlow.row.amountLabel ?? "—"}</strong>
            </span>
            <span className="dash-trend-tooltip-row">
              累积收益 <strong>{activeFlow.row.cumReturnLabel ?? "—"}</strong>
            </span>
            <span className="dash-trend-tooltip-row">
              基准 <strong>{activeFlow.row.benchValueLabel ?? "—"}</strong>
            </span>
            <span className="dash-trend-tooltip-row">
              指数 <strong>{activeFlow.row.totalIndex ?? "—"}</strong> /{" "}
              <strong>{activeFlow.row.cumReturnIndex ?? "—"}</strong> /{" "}
              <strong>{activeFlow.row.benchIndex ?? "—"}</strong>
            </span>
            <span className={`dash-trend-tooltip-row is-${activeFlow.direction}`}>
              资金划转{activeFlow.direction === "in" ? "净转入" : "净转出"}{" "}
              <strong>
                {activeFlow.direction === "in"
                  ? `+${activeFlow.row.cashflow ?? ""}`
                  : activeFlow.row.cashflow ?? "—"}
              </strong>
            </span>
          </div>
        ) : activeExtreme ? (
          <div
            className={`dash-trend-tooltip is-${activeExtreme.series}`}
            role="tooltip"
            style={
              { ...positionStyle(activePoint), transform: tooltipTransform } as CSSProperties
            }
          >
            <span className="dash-trend-tooltip-date">{activeExtreme.row.date}</span>
            <span className={`dash-trend-tooltip-row is-${activeExtreme.series}`}>
              {SERIES_LABELS[activeExtreme.series]} · {EXTREME_LABELS[activeExtreme.kind]}
              <strong>{extremeValue(activeExtreme.row, activeExtreme.series) ?? "—"}</strong>
            </span>
            {activeExtreme.series === "cum" ? (
              <span className="dash-trend-tooltip-row">
                收益率 <strong>{activeExtreme.row.cumReturnLabel ?? "—"}</strong>
              </span>
            ) : null}
            <span className="dash-trend-tooltip-row">
              指数{" "}
              <strong>{seriesIndexValue(activeExtreme.row, activeExtreme.series) ?? "—"}</strong>
            </span>
          </div>
        ) : null}
      </div>

      <div className="dash-trend-axis" aria-hidden="true">
        <span>{displayRows[0]?.label}</span>
        <span>{displayRows[Math.floor(displayRows.length / 2)]?.label}</span>
        <span>{last?.label}</span>
      </div>

      <p className="dash-trend-caption">
        基期 = {meta.baseLabel ?? "—"} = 100；窗口内累积收益（基期起算）已剔除资金划转与超卖，含分红；
        基准为{returnBasisLabel(meta.benchmark.returnBasis)}；切换窗口会重新锚定基期。
      </p>

      <details className="dash-chart-data">
        <summary>查看数据表（{rows.length} 行）</summary>
        <div className="dash-chart-table-wrap">
          <table>
            <caption>
              累积收益为基期起算的收益率；「—」表示后端无值。
            </caption>
            <thead>
              <tr>
                <th scope="col">日期</th>
                <th scope="col" className="is-center">总资产（原始）</th>
                <th scope="col" className="is-center">累积收益（原始）</th>
                <th scope="col" className="is-center">基准（原始）</th>
                <th scope="col">资金划转</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((row) => {
                const blockedText = "—（阻断日）";
                const preBaseText = "—（基期前）";
                return (
                  <tr
                    key={`${row.date}-${row.label}`}
                    className={row.blocked ? "is-blocked" : row.preBase ? "is-pre-base" : undefined}
                  >
                    <td>{row.date}</td>
                    <td className="num is-center">
                      {row.blocked ? (
                        <span title={missingReason(row, "asset") ?? "资产数据被阻断"}>
                          {blockedText}
                        </span>
                      ) : (
                        cell(row.amountLabel, row, "asset")
                      )}
                    </td>
                    <td className="num is-center">
                      {row.blocked ? (
                        blockedText
                      ) : row.preBase ? (
                        <span title="基期前">{preBaseText}</span>
                      ) : (
                        cell(row.cumReturnLabel, row, "cum_return")
                      )}
                    </td>
                    <td className="num is-center">
                      {cell(
                        row.benchValueLabel,
                        row,
                        "benchmark",
                        row.blocked ? blockedText : "—",
                      )}
                    </td>
                    <td
                      className={
                        row.cashflowDirection === "in"
                          ? "is-pos"
                          : row.cashflowDirection === "out"
                            ? "is-neg"
                            : ""
                      }
                    >
                      {row.blocked ? (
                        <span title="资产数据被阻断，无法计算划转">{blockedText}</span>
                      ) : (
                        transferText(row)
                      )}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </details>
    </div>
  );
}

/** 单段折线 path（几何已投影，本函数只拼字符串）。 */
function buildSegmentPath(segment: ChartPoint[]): string {
  if (segment.length === 0) return "";
  return segment
    .map((point, index) => `${index === 0 ? "M" : "L"} ${point.x} ${point.y}`)
    .join(" ");
}
