import { afterEach, describe, expect, it } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import {
  TrendChart,
  type TrendMeta,
  type TrendRow,
} from "./TrendChart";

afterEach(cleanup);

const META: TrendMeta = {
  status: "ok",
  baseDate: "2026-06-28",
  baseLabel: "2026-06-28",
  benchmark: {
    instrumentId: "idx:000300",
    name: "沪深300",
    code: "000300",
    kind: "index",
    returnBasis: "price",
    status: "ok",
  },
  degradedReasons: [],
  missing: [],
  warnings: [{ code: "PRICE_BASIS", message: "基准为价格序列，不含分红" }],
};

function row(overrides: Partial<TrendRow>): TrendRow {
  return {
    date: "2026-06-28",
    label: "06-28",
    onAxis: true,
    blocked: false,
    preBase: false,
    amountLabel: "100,000.00",
    cumReturnLabel: "0.00%",
    cumReturnIndex: "100.00",
    cumReturnAmountLabel: "0.00",
    benchValueLabel: "3850.25",
    benchIndex: "100.00",
    totalIndex: "100.00",
    cashflow: "0.00",
    cashflowDirection: "none",
    missing: [],
    ...overrides,
  };
}

const ROWS: TrendRow[] = [
  row({
    date: "2026-06-27",
    label: "06-27",
    preBase: true,
    amountLabel: "98,000.00",
    cumReturnLabel: null,
    cumReturnIndex: null,
    totalIndex: null,
    benchValueLabel: "3840.00",
    benchIndex: "99.73",
  }),
  row({}),
  row({
    date: "2026-06-29",
    label: "06-29",
    amountLabel: "110,000.00",
    cumReturnLabel: "+2.00%",
    cumReturnIndex: "102.00",
    totalIndex: "110.00",
    benchIndex: "101.20",
    benchValueLabel: "3896.45",
    cashflow: "10000.00",
    cashflowDirection: "in",
  }),
  row({
    date: "2026-06-30",
    label: "06-30",
    amountLabel: "120,000.00",
    cumReturnLabel: "+4.00%",
    cumReturnIndex: "104.00",
    totalIndex: "120.00",
    benchIndex: null,
    benchValueLabel: null,
    cashflow: "-5000.00",
    cashflowDirection: "out",
    missing: [
      { field: "benchmark", code: "BENCHMARK_BAR_MISSING", reason: "基准无行情" },
    ],
  }),
  row({
    date: "2026-07-01",
    label: "07-01",
    amountLabel: null,
    cumReturnLabel: null,
    cumReturnIndex: null,
    benchValueLabel: null,
    benchIndex: null,
    totalIndex: null,
    cashflow: null,
    cashflowDirection: "blocked",
    blocked: true,
    missing: [
      { field: "asset", code: "ASSET_BLOCKED", reason: "资产数据被阻断" },
    ],
  }),
];

describe("TrendChart 三线（总资产 / 累积收益 / 基准）", () => {
  it("渲染三条线、图例（名称/代码/口径）与资金划转圆环", () => {
    const { container } = render(<TrendChart rows={ROWS} meta={META} title="总资产曲线" />);

    expect(screen.getByRole("img", { name: /总资产曲线/ })).toBeTruthy();
    expect(container.querySelectorAll('[data-series="total"]').length).toBeGreaterThan(0);
    expect(container.querySelectorAll('[data-series="cum"]').length).toBeGreaterThan(0);
    expect(container.querySelectorAll('[data-series="benchmark"]').length).toBeGreaterThan(0);
    const legend = screen.getByTestId("chart-legend");
    expect(legend.textContent).toContain("总资产");
    expect(legend.textContent).toContain("累积收益");
    expect(legend.textContent).toContain("基准：沪深300（000300）");
    expect(legend.textContent).toContain("指数");
    expect(legend.textContent).toContain("价格（不含分红）");
    expect(container.querySelectorAll(".dash-trend-marker-ring")).toHaveLength(2);
    expect(screen.getByText("2 天有划转")).toBeTruthy();
    expect(screen.getByText("1 天基准无行情")).toBeTruthy();
  });

  it("hover 圆环显示三线原始值与指数值", () => {
    render(<TrendChart rows={ROWS} meta={META} title="总资产曲线" />);

    const inflow = screen.getByRole("button", { name: /2026-06-29 当日资产/ });
    expect(screen.queryByRole("tooltip")).toBeNull();
    fireEvent.mouseEnter(inflow);
    const tip = screen.getByRole("tooltip");
    expect(tip.textContent).toContain("总资产");
    expect(tip.textContent).toContain("110,000.00");
    expect(tip.textContent).toContain("累积收益");
    expect(tip.textContent).toContain("+2.00%");
    expect(tip.textContent).toContain("基准");
    expect(tip.textContent).toContain("3896.45");
    expect(tip.textContent).toContain("净转入");
    expect(tip.textContent).toContain("+10000.00");

    fireEvent.mouseLeave(inflow);
    expect(screen.queryByRole("tooltip")).toBeNull();

    const outflow = screen.getByRole("button", { name: /2026-06-30 当日资产/ });
    fireEvent.focus(outflow);
    expect(screen.getByRole("tooltip").textContent).toContain("净转出");
    fireEvent.blur(outflow);
    expect(screen.queryByRole("tooltip")).toBeNull();
  });

  it("blocked 行保留在原始表并断开折线，基期前行只进表", () => {
    const { container } = render(<TrendChart rows={ROWS} meta={META} title="总资产曲线" />);

    // 图轴只画 on_axis 且 date>=base_date 的行：pre-base 行不画。
    expect(screen.getByRole("img").getAttribute("aria-label")).toContain("4 个交易日");
    expect(container.querySelectorAll(".dash-trend-plot line[stroke-dasharray='3 5']")).toHaveLength(1);

    fireEvent.click(screen.getByText(/查看数据表/));
    const table = screen.getByRole("table");
    expect(table.textContent).toContain("2026-06-27");
    expect(table.textContent).toContain("—（基期前）");
    expect(table.textContent).toContain("—（阻断日）");
    expect(table.querySelector('[title="资产数据被阻断"]')).toBeTruthy();
    expect(table.querySelector('[title="基准无行情"]')).toBeTruthy();
    // 原始值与指数值并列（不是只显示归一值）。
    expect(table.textContent).toContain("110,000.00");
    expect(table.textContent).toContain("+2.00%");
    // 数据表不再展示指数列与「进图轴」列。
    expect(table.textContent).not.toContain("总资产指数");
    expect(table.textContent).not.toContain("累积收益指数");
    expect(table.textContent).not.toContain("基准指数");
    expect(table.textContent).not.toContain("进图轴");
    // 三项原始值表头与单元格居中。
    expect(table.querySelectorAll("thead th.is-center")).toHaveLength(3);
    expect(table.querySelectorAll("tbody td.num.is-center")).toHaveLength(
      table.querySelectorAll("tbody tr").length * 3,
    );
  });

  it("三条线标注最高/最低点，末点与极值重合时只画三角形不画星形", () => {
    const { container } = render(<TrendChart rows={ROWS} meta={META} title="总资产曲线" />);

    const shapes = (extreme: string, line?: string) =>
      container.querySelectorAll(
        `.dash-trend-extreme[data-extreme="${extreme}"]${line ? `[data-line="${line}"]` : ""}`,
      );
    expect(shapes("high")).toHaveLength(3);
    expect(shapes("low")).toHaveLength(3);
    // 三条线的末点都同时是最高点（总资产/累积收益）或最高点（基准），不应画星形。
    expect(shapes("last")).toHaveLength(0);
    expect(container.querySelectorAll("button[data-extreme]")).toHaveLength(6);

    const totalHigh = container.querySelector(
      'button[data-extreme="high"][data-line="total"]',
    );
    expect(totalHigh?.getAttribute("aria-label")).toContain("2026-06-30");
    expect(totalHigh?.getAttribute("aria-label")).toContain("总资产 最高点");
  });

  it("末点非极值时画五角星，hover 星形展示最新点数值", () => {
    const starRows: TrendRow[] = [
      row({ date: "2026-07-01", label: "07-01", totalIndex: "100.00", cumReturnIndex: "100.00", benchIndex: "100.00" }),
      row({ date: "2026-07-02", label: "07-02", totalIndex: "130.00", cumReturnIndex: "104.00", benchIndex: "103.00" }),
      row({
        date: "2026-07-03",
        label: "07-03",
        totalIndex: "110.00",
        cumReturnIndex: "102.00",
        cumReturnLabel: "+2.00%",
        cumReturnAmountLabel: "2,000.00",
        benchIndex: "99.00",
      }),
    ];
    const { container } = render(<TrendChart rows={starRows} meta={META} title="总资产曲线" />);

    // 总资产/累积收益末点非极值 → 星形；基准末点即最低点 → 只有下三角。
    expect(container.querySelectorAll('.dash-trend-extreme[data-extreme="last"]')).toHaveLength(2);
    expect(
      container.querySelector('.dash-trend-extreme[data-extreme="last"][data-line="total"]'),
    ).toBeTruthy();
    expect(
      container.querySelector('.dash-trend-extreme[data-extreme="low"][data-line="bench"]'),
    ).toBeTruthy();
    expect(
      container.querySelector('.dash-trend-extreme[data-extreme="last"][data-line="bench"]'),
    ).toBeNull();

    const star = screen.getByRole("button", { name: /总资产 最新点/ });
    fireEvent.mouseEnter(star);
    const tip = screen.getByRole("tooltip");
    expect(tip.textContent).toContain("总资产 · 最新点");
    expect(tip.textContent).toContain("110.00");
    fireEvent.mouseLeave(star);
    expect(screen.queryByRole("tooltip")).toBeNull();

    // 累积收益线 tooltip 展示累积收益额（金额）与收益率。
    const cumStar = screen.getByRole("button", { name: /累积收益 最新点/ });
    fireEvent.mouseEnter(cumStar);
    const cumTip = screen.getByRole("tooltip");
    expect(cumTip.textContent).toContain("累积收益 · 最新点");
    expect(cumTip.textContent).toContain("2,000.00");
    expect(cumTip.textContent).toContain("收益率");
    expect(cumTip.textContent).toContain("+2.00%");
    fireEvent.mouseLeave(cumStar);
    expect(screen.queryByRole("tooltip")).toBeNull();
  });

  it("degraded 提示条使用后端原因，并保留警告/缺失", () => {
    render(
      <TrendChart
        rows={ROWS}
        meta={{
          ...META,
          status: "degraded",
          degradedReasons: [
            { code: "ASSET_BLOCKED", message: "2026-07-01 资产数据被阻断" },
            { code: "BENCHMARK_BAR_MISSING", message: "2026-06-30 基准无行情" },
          ],
          missing: [
            {
              field: "benchmark",
              code: "BENCHMARK_BAR_MISSING",
              reason: "基准部分交易日无行情",
              whatToDo: "换基准或等待行情同步",
            },
          ],
        }}
        title="总资产曲线"
      />,
    );

    const banner = screen.getByTestId("chart-degraded");
    expect(banner.textContent).toContain("2026-07-01 资产数据被阻断");
    expect(banner.textContent).toContain("2026-06-30 基准无行情");
    expect(screen.getByTestId("chart-missing").textContent).toContain("换基准或等待行情同步");
    expect(screen.getByTestId("chart-warnings").textContent).toContain("不含分红");
  });

  it("基准不可用时显式提示并给出设置入口", () => {
    render(
      <TrendChart
        rows={ROWS}
        meta={{
          ...META,
          status: "degraded",
          benchmark: { ...META.benchmark, name: null, code: null, status: "not_found" },
          degradedReasons: [
            { code: "BENCHMARK_NOT_FOUND", message: "基准状态异常：not_found" },
          ],
        }}
        title="总资产曲线"
        settingsLink={<a href="/settings">去设置更换基准</a>}
      />,
    );
    const banner = screen.getByTestId("chart-degraded");
    expect(banner.textContent).toContain("目录中不存在");
    expect(screen.getByRole("link", { name: "去设置更换基准" })).toBeTruthy();
  });

  it("empty 状态给出空态，不渲染空图", () => {
    const { container } = render(
      <TrendChart
        rows={[]}
        meta={{ ...META, status: "empty", baseDate: null, baseLabel: null }}
        title="总资产曲线"
      />,
    );
    expect(container.querySelector("svg")).toBeNull();
    expect(screen.getByText(/区间无有效对比起点|暂无日线数据/)).toBeTruthy();
  });
});
