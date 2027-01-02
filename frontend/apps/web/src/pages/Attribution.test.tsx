import { StrictMode, type ReactElement } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter, useSearchParams } from "react-router-dom";
import type { Attribution } from "@sa/api-client";
import { AttributionPage } from "./Attribution";
import pageSource from "./Attribution.tsx?raw";
import { currentDate, currentYearToken, latestCompletedMonth } from "../lib/date";
import { api } from "../client";

vi.mock("../client", () => ({
  api: { attribution: { get: vi.fn() } },
}));

const getAttribution = vi.mocked(api.attribution.get);

const FACTORS: Attribution["factors"] = [
  {
    code: "selection",
    name: "选股",
    amount: "-1900.00",
    ratio: "-0.5937",
    share: "0.5940",
    rank: 1,
    conclusion: "拖累 1,900.00 元",
    presentation: {
      bar_pct: "59.40%",
      ratio_pct: "-59.37%",
      share_pct: "59.40%",
      tone: "negative",
      sector_bar_fallback: false,
    },
  },
  {
    code: "sector",
    name: "行业",
    amount: "820.00",
    ratio: "0.2562",
    share: "0.2560",
    rank: 2,
    conclusion: "贡献 820.00 元",
    presentation: {
      bar_pct: "25.60%",
      ratio_pct: "25.62%",
      share_pct: "25.60%",
      tone: "positive",
      sector_bar_fallback: false,
    },
  },
  {
    code: "buy_timing",
    name: "买点",
    amount: "-120.00",
    ratio: "-0.0375",
    share: "0.0375",
    rank: 3,
    conclusion: "拖累 120.00 元",
    presentation: {
      bar_pct: "3.75%",
      ratio_pct: "-3.75%",
      share_pct: "3.75%",
      tone: "negative",
      sector_bar_fallback: false,
    },
  },
  {
    code: "sell_timing",
    name: "卖点",
    amount: "0.00",
    ratio: "0.0000",
    share: "0.0000",
    rank: 4,
    conclusion: "影响较小",
    presentation: {
      bar_pct: "0.00%",
      ratio_pct: "0.00%",
      share_pct: "0.00%",
      tone: "flat",
      sector_bar_fallback: false,
    },
  },
  {
    code: "fee",
    name: "费用",
    amount: "-410.00",
    ratio: "-0.1281",
    share: "0.1281",
    rank: 5,
    conclusion: "拖累 410.00 元",
    presentation: {
      bar_pct: "12.81%",
      ratio_pct: "-12.81%",
      share_pct: "12.81%",
      tone: "negative",
      sector_bar_fallback: false,
    },
  },
];

function attribution(overrides: Partial<Attribution> = {}): Attribution {
  return {
    model: "five_factor",
    ratio_basis: "amount/total_pnl",
    period: "2026-06",
    period_start: "2026-06-01",
    period_end: "2026-06-30",
    status: "ok",
    definition_version: "five-factor@1.0",
    total_pnl_basis: "asset_daily_mtm",
    total_pnl: "-3200.00",
    ratio_na_reason: null,
    base_capital: "1054000.00",
    factors: FACTORS,
    summary:
      "本期亏损 3,200.00 元，主要来自「选股」（-1,900.00 元，占构成 59.4%）；其次为「行业」（820.00 元）。未归属 120.00 元，见残差明细。",
    residual: "120.00",
    residual_ratio: "0.0375",
    residual_ratio_pct: "3.75%",
    residual_breakdown_labels: {},
    residual_breakdown: {
      corporate_action: "0.00",
      unattributed: "120.00",
      dividend: "0.00",
      interest: "0.00",
      ipo_pnl: "0.00",
      other: "0.00",
      valuation_gap: "0.00",
    },
    residual_reconciliation: {
      unattributed_symbols_total: "120.00",
      listed_total: "120.00",
      others_count: 0,
      others_total: "0.00",
      display_limit: 5,
      account_level_total: "0.00",
      residual: "120.00",
    },
    sample: {
      n_segments: 14,
      n_attributed_segments: 12,
      n_rounds: 3,
      n_symbols: 5,
      min_n: 10,
      sample_status: "ok",
    },
    coverage: {
      capital_total: "1054000.00",
      capital_attributed: "1042000.00",
      capital_excluded: "12000.00",
      capital_ratio: "0.9886",
      capital_ratio_pct: "98.9%",
      base_basis: "mixed",
      segments_total: 14,
      segments_attributed: 12,
      symbols_total: 6,
      symbols_attributed: 5,
      symbols_participating: 5,
      unattributed: [
        {
          security_code: "110059",
          security_name: "建工转债",
          symbol_class: "convertible_bond",
          reason_code: "CB_EXCLUDED",
          amount: "120.00",
        },
        {
          // 名称缺失：只展示代码，不做占位错配。
          security_code: "600519",
          symbol_class: "stock",
          reason_code: null,
          amount: "0.00",
        },
      ],
    },
    missing: [],
    assumptions: {
      benchmark_id: "hs300_tr",
      data_sources: { asset_daily: "2026-06-30", market: "2026-06-30", sector: "2026-06-29" },
      data_starts: {
        period: "2026-06-01",
        asset_daily: "2025-01-02",
        market: "2026-05-06",
        sector: "2026-06-05",
      },
      residual_tolerance: { amount: "1000.00", pct: "0.00200000", base: "500000.00" },
    },
    data_as_of: "2026-06-30",
    inputs_hash: "sha256:abc",
    links: {
      dashboard: "/dashboard",
      sectors: "/sectors",
      rounds: "/rounds",
      reports: "/reports",
    },
    ...overrides,
  };
}

/** blocked 响应：不输出任何金额，只保留质量卡与 data_as_of。 */
function blockedAttribution(overrides: Partial<Attribution> = {}): Attribution {
  return attribution({
    status: "blocked",
    total_pnl: null,
    summary: null,
    base_capital: null,
    residual: null,
    residual_ratio: null,
    residual_breakdown: null,
    residual_reconciliation: null,
    coverage: null,
    factors: (FACTORS ?? []).map((factor) => ({
      ...factor,
      amount: null,
      ratio: null,
      share: null,
      conclusion: null,
      presentation: {
        bar_pct: null,
        ratio_pct: null,
        tone: "flat",
        sector_bar_fallback: false,
      },
    })),
    missing: [
      {
        code: "ASSET_ROW_BLOCKED",
        field: "period_start",
        severity: "blocker",
        reason: "期初资产行不可信（blocked）。",
        what_to_do: "请先在资产页处理阻断行后重试。",
      },
    ],
    ...overrides,
  });
}

/** 把当前 URL 的 period 暴露为可断言文本。 */
function PeriodProbe(): ReactElement {
  const [params] = useSearchParams();
  return <div data-testid="period-param">{params.get("period") ?? ""}</div>;
}

function renderPage(
  initialEntry = "/attribution?period=2026-06",
  { strict = false }: { strict?: boolean } = {},
) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const tree = (
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[initialEntry]}>
        <AttributionPage />
        <PeriodProbe />
      </MemoryRouter>
    </QueryClientProvider>
  );
  return render(strict ? <StrictMode>{tree}</StrictMode> : tree);
}

// 默认区间/兜底重试依赖「当前日期」，冻结基准日避免跨年/跨月导致断言漂移。
const FROZEN_NOW = new Date(2026, 11, 15, 12, 0, 0);

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(FROZEN_NOW);
  getAttribution.mockReset();
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

describe("AttributionPage", () => {
  it("渲染后端字段：summary、五因子、残差、条宽直接用 bar_pct", async () => {
    getAttribution.mockResolvedValue(attribution());
    renderPage();

    expect((await screen.findByTestId("attr-summary-text")).textContent).toContain(
      "本期亏损 3,200.00 元",
    );
    expect(screen.getByTestId("attr-status-badge").textContent).toBe("正常");
    expect(screen.getByTestId("attr-factor-selection").textContent).toContain("选股");
    expect(screen.getByTestId("attr-factor-selection").textContent).toContain("拖累 1,900.00 元");
    expect(screen.getByTestId("attr-factor-fee").textContent).toContain("费用");
    expect(screen.getByTestId("attr-capital-ratio").textContent).toContain("98.9%");
    expect(screen.getByTestId("attr-coverage-bases").textContent).toContain("按标的 5/5");
    expect(screen.getByTestId("attr-coverage-bases").textContent).toContain("市值与现金混合");
    expect(screen.getByTestId("attr-data-sources").textContent).toContain(
      "资产 2026-06-30 · 行情 2026-06-30 · 板块 2026-06-29",
    );
    expect(screen.getByTestId("attr-pnl-value").textContent).toContain(
      "本期亏损 -3,200.00 元",
    );
    expect(screen.getByTestId("attr-summary").textContent).toContain("占构成");
    expect(screen.getByTestId("attr-summary").textContent).toContain("说明");
    expect(screen.getByTestId("attr-factor-selection").textContent).toContain("ⓘ");
    expect(screen.getByTestId("attr-caliber").textContent).toContain("five-factor@1.0");
    expect(screen.getByTestId("attr-caliber").textContent).toContain(
      "沪深300（价格代理，不含分红）",
    );
    expect(
      screen.getByTestId("attr-factor-selection").querySelector("a")?.getAttribute("href"),
    ).toBe("/rounds");
    expect(
      screen.getByTestId("attr-factor-sector").querySelector("a")?.getAttribute("href"),
    ).toBe("/sectors");

    const bar = screen.getByTestId("attr-factor-selection").querySelector(".attr-bar > i");
    expect(bar).not.toBeNull();
    expect((bar as HTMLElement).style.getPropertyValue("--w")).toBe("59.40%");
    expect(bar?.getAttribute("data-tone")).toBe("negative");
    const rows = screen.getByTestId("attr-unattributed").querySelectorAll("li");
    expect(rows).toHaveLength(2);
    expect(rows[0].textContent).toContain("110059 建工转债");
    // 名称缺失只显示代码。
    expect(rows[1].textContent).toContain("600519");
    expect(rows[1].textContent).not.toContain("未知");
    // 展示上限来自后端 `display_limit`；不足上限时无「其余 N 只」行。
    expect(screen.getByText(/最多 5 只/)).toBeTruthy();
    expect(screen.queryByTestId("attr-unattributed-others")).toBeNull();
    expect(screen.getByTestId("attr-residual-tolerance").textContent).toContain(
      "容差 1,000.00 元（期末总资产 500,000.00 元）",
    );
  });

  it("容差内残差：残差卡标「容差内（不降级）」，整页仍为正常", async () => {
    getAttribution.mockResolvedValue(
      attribution({
        status: "ok",
        missing: [
          {
            code: "RESIDUAL_WITHIN_TOLERANCE",
            field: "residual",
            severity: "info",
            reason: "未归因 40.76 元，低于期末资产 1%（阈值 5,000.00 元）",
            what_to_do: "无需处理",
          },
        ],
      }),
    );
    renderPage();

    await waitFor(() =>
      expect(screen.getByTestId("attr-status-badge").textContent).toBe("正常"),
    );
    expect(screen.getByTestId("attr-residual-tolerance-status").textContent).toContain(
      "容差内（不降级）",
    );
  });

  it("degraded：渲染金额同时列出缺失项与 what_to_do", async () => {
    getAttribution.mockResolvedValue(
      attribution({
        status: "degraded",
        missing: [
          {
            code: "SECTOR_BENCHMARK_WEIGHTS_MISSING",
            field: "factors.sector.amount",
            severity: "warning",
            reason: "基准成分权重缺失，行业因子不输出金额。",
            what_to_do: "请先同步板块基准权重后重试。",
          },
        ],
      }),
    );
    renderPage();

    await screen.findByTestId("attr-summary-text");
    expect(screen.getByTestId("attr-status-badge").textContent).toBe("降级");
    expect(screen.getByTestId("attr-factor-selection").textContent).toContain("选股");
    expect(screen.getByTestId("attr-missing").textContent).toContain("基准成分权重缺失");
    expect(screen.getByTestId("attr-missing").textContent).toContain(
      "请先同步板块基准权重后重试。",
    );
  });

  it("blocked：不渲染任何金额，只渲染数据质量卡", async () => {
    getAttribution.mockResolvedValue(
      attribution({
        status: "blocked",
        total_pnl: null,
        summary: null,
        base_capital: null,
        residual: null,
        residual_ratio: null,
        residual_breakdown: null,
        residual_reconciliation: null,
        coverage: null,
        factors: FACTORS.map((factor) => ({
          ...factor,
          amount: null,
          ratio: null,
          share: null,
          conclusion: null,
          presentation: {
            bar_pct: null,
            ratio_pct: null,
            tone: "flat",
            sector_bar_fallback: false,
          },
        })),
        missing: [
          {
            code: "ASSET_ROW_BLOCKED",
            field: "period_start",
            severity: "blocker",
            reason: "期初资产行不可信（blocked）。",
            what_to_do: "请先在资产页处理阻断行后重试。",
          },
        ],
      }),
    );
    renderPage();

    await screen.findByTestId("attr-quality");
    expect(screen.getByTestId("attr-status-badge").textContent).toBe("阻断");
    expect(screen.queryByTestId("attr-summary")).toBeNull();
    expect(screen.queryByTestId("attr-residual")).toBeNull();
    expect(screen.getByTestId("attr-quality")).toBeTruthy();
    expect(screen.getByTestId("attr-missing").textContent).toContain("期初资产行不可信");
    expect(screen.getByTestId("attr-period-end").textContent).toContain("2026-06-30");
    expect(screen.queryByTestId("attr-pnl-bar")).toBeNull();
  });

  it("blocked 兜底：默认区间 + 有 data_as_of 时用其作期末自动重试一次，并写回 URL", async () => {
    const start = `${currentYearToken()}-01-01`;
    const defaultPeriod = `${start}..${currentDate()}`;
    const retriedPeriod = `${start}..2026-09-30`;
    getAttribution
      .mockResolvedValueOnce(blockedAttribution({ data_as_of: "2026-09-30" }))
      .mockResolvedValueOnce(
        attribution({
          period: retriedPeriod,
          period_start: start,
          period_end: "2026-09-30",
        }),
      );

    // StrictMode 双挂载下也只能有「首发 + 兜底」两次请求。
    renderPage("/attribution", { strict: true });

    await waitFor(() =>
      expect(screen.getByTestId("period-param").textContent).toBe(retriedPeriod),
    );
    await waitFor(() => expect(getAttribution).toHaveBeenCalledTimes(2));
    expect(getAttribution).toHaveBeenNthCalledWith(1, {
      period: defaultPeriod,
      classification_lookahead: "deny",
    });
    expect(getAttribution).toHaveBeenNthCalledWith(2, {
      period: retriedPeriod,
      classification_lookahead: "deny",
    });

    // 区间同时反映到 PeriodInput（自定义区间）。
    expect((screen.getByLabelText("开始日期") as HTMLInputElement).value).toBe(start);
    expect((screen.getByLabelText("结束日期") as HTMLInputElement).value).toBe("2026-09-30");
  });

  it("blocked 兜底：URL 自带 period 时不触发自动重试", async () => {
    getAttribution.mockResolvedValue(blockedAttribution({ data_as_of: "2026-06-30" }));

    renderPage("/attribution?period=2026-01-01..2026-06-30");

    await screen.findByTestId("attr-quality");
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(getAttribution).toHaveBeenCalledTimes(1);
    expect(getAttribution).toHaveBeenCalledWith({
      period: "2026-01-01..2026-06-30",
      classification_lookahead: "deny",
    });
    expect(screen.getByTestId("period-param").textContent).toBe("2026-01-01..2026-06-30");
  });

  it("blocked 兜底：二次仍 blocked 时不再继续重试", async () => {
    const start = `${currentYearToken()}-01-01`;
    const retriedPeriod = `${start}..2026-09-30`;
    getAttribution
      .mockResolvedValueOnce(blockedAttribution({ data_as_of: "2026-09-30" }))
      // 第二次再 blocked 且 data_as_of 变了：若守卫失效会拼出第三个区间。
      .mockResolvedValueOnce(blockedAttribution({ data_as_of: "2026-10-31" }));

    renderPage("/attribution");

    await waitFor(() =>
      expect(screen.getByTestId("period-param").textContent).toBe(retriedPeriod),
    );
    await waitFor(() => expect(getAttribution).toHaveBeenCalledTimes(2));
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(getAttribution).toHaveBeenCalledTimes(2);
    expect(screen.getByTestId("period-param").textContent).toBe(retriedPeriod);
  });

  it("blocked 兜底：没有 data_as_of 时不触发自动重试", async () => {
    getAttribution.mockResolvedValue(blockedAttribution({ data_as_of: null }));

    renderPage("/attribution");

    await screen.findByTestId("attr-quality");
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(getAttribution).toHaveBeenCalledTimes(1);
    expect(screen.getByTestId("period-param").textContent).toBe("");
  });

  it("blocked 兜底：data_as_of 早于默认起点时不重试、也不改 URL", async () => {
    const start = `${currentYearToken()}-01-01`;
    getAttribution.mockResolvedValue(blockedAttribution({ data_as_of: "2025-12-31" }));

    renderPage("/attribution");

    await screen.findByTestId("attr-quality");
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(getAttribution).toHaveBeenCalledTimes(1);
    expect(getAttribution).toHaveBeenCalledWith({
      period: `${start}..${currentDate()}`,
      classification_lookahead: "deny",
    });
    expect(screen.getByTestId("period-param").textContent).toBe("");
  });

  it("insufficient：金额照给，结论区用后端样本不足句（不在前端写死）", async () => {
    getAttribution.mockResolvedValue(
      attribution({
        summary: "本期可归因交易样本不足（6 段），暂不生成结论。",
        sample: {
          n_segments: 6,
          n_attributed_segments: 4,
          n_rounds: 1,
          n_symbols: 2,
          min_n: 10,
          sample_status: "insufficient",
        },
      }),
    );
    renderPage();

    expect((await screen.findByTestId("attr-summary-text")).textContent).toContain("样本不足");
    expect(screen.getByTestId("attr-factor-selection").textContent).toContain(
      "-1,900.00 元",
    );
  });

  it("空账户态：渲染后端固定句与零金额，不渲染缺失项", async () => {
    getAttribution.mockResolvedValue(
      attribution({
        status: "ok",
        total_pnl: "0.00",
        base_capital: "0.00",
        summary: "本期无交易/无持仓变化。",
        ratio_na_reason: "TOTAL_PNL_ZERO",
        residual: "0.00",
        residual_ratio: null,
        residual_breakdown: {
          corporate_action: "0.00",
          unattributed: "0.00",
          dividend: "0.00",
          interest: "0.00",
          other: "0.00",
          valuation_gap: "0.00",
        },
        residual_reconciliation: {
          unattributed_symbols_total: "0.00",
          listed_total: "0.00",
          others_count: 0,
          others_total: "0.00",
          display_limit: 5,
          account_level_total: "0.00",
          residual: "0.00",
        },
        factors: FACTORS.map((factor) => ({
          ...factor,
          amount: "0.00",
          ratio: null,
          share: null,
          conclusion: null,
          presentation: {
            bar_pct: "0.00%",
            ratio_pct: null,
            tone: "flat",
            sector_bar_fallback: false,
          },
        })),
        sample: {
          n_segments: 0,
          n_attributed_segments: 0,
          n_rounds: 0,
          n_symbols: 0,
          min_n: 10,
          sample_status: "insufficient",
        },
        coverage: {
          capital_total: "0.00",
          capital_attributed: "0.00",
          capital_excluded: "0.00",
          capital_ratio: null,
          base_basis: "market",
          segments_total: 0,
          segments_attributed: 0,
          symbols_total: 0,
          symbols_attributed: 0,
          symbols_participating: 0,
          unattributed: [],
        },
      }),
    );
    renderPage();

    expect((await screen.findByTestId("attr-summary-text")).textContent).toBe(
      "本期无交易/无持仓变化。",
    );
    expect(screen.getByTestId("attr-factor-selection").textContent).toContain("0.00");
    expect(screen.queryByTestId("attr-missing")).toBeNull();
    // 明细为空时对账行仍为 0 + 0 = 0（全部来自后端派生字段）。
    expect(screen.getByTestId("attr-reconciliation").textContent).toBe(
      "明细合计 0.00 元 + 账户级 0.00 元 = 0.00 元",
    );
    // 0 条：不渲染明细区，也无追加行。
    expect(screen.queryByTestId("attr-unattributed")).toBeNull();
    expect(screen.queryByTestId("attr-unattributed-others")).toBeNull();
  });

  it("残差去向：桶按金额降序、正负含义、残差比 >100% 提示（U-08）", async () => {
    getAttribution.mockResolvedValue(
      attribution({
        residual: "109609.30",
        residual_ratio_pct: "130.18%",
        residual_breakdown: {
          interest: "5.97",
          unattributed_price_pnl: "445625.33",
          valuation_gap: "-336022.00",
        },
        residual_breakdown_labels: {
          interest: "利息",
          unattributed_price_pnl: "未归因标的损益",
          valuation_gap: "估值差（未能解释）",
        },
        residual_reconciliation: {
          unattributed_symbols_total: "445625.33",
          listed_total: "445625.33",
          others_count: 0,
          others_total: "0.00",
          display_limit: 5,
          account_level_total: "-336016.03",
          residual: "109609.30",
        },
        // 与对账字段同源：5 条明细合计 445,625.33（无追加行）。
        coverage: {
          ...attribution().coverage!,
          unattributed: [
            { security_code: "600000", security_name: "浦发银行", symbol_class: "stock", reason_code: null, amount: "100000.00" },
            { security_code: "600036", symbol_class: "stock", reason_code: null, amount: "100000.00" },
            { security_code: "601318", symbol_class: "stock", reason_code: null, amount: "100000.00" },
            { security_code: "000001", symbol_class: "stock", reason_code: null, amount: "100000.00" },
            { security_code: "600519", symbol_class: "stock", reason_code: null, amount: "45625.33" },
          ],
        },
      }),
    );
    renderPage();

    await screen.findByText("残差去向");
    const amounts = Array.from(
      screen.getByTestId("attr-residual-buckets").querySelectorAll("li > span:last-child"),
    ).map((node) => node.textContent ?? "");
    expect(amounts[0]).toContain("445,625.33");
    expect(amounts[1]).toContain("5.97");
    expect(amounts[2]).toContain("-336,022.00");
    expect(screen.getByTestId("attr-residual").textContent).toContain("正数=未归因收益");
    expect(screen.getByTestId("attr-residual").textContent).toContain("残差大于本期总损益");
    // 对账行：标的 445,625.33 + 账户级（利息 5.97 − 估值差 336,022.00）= 残差 109,609.30。
    expect(screen.getByTestId("attr-reconciliation").textContent).toContain(
      "445,625.33 元 + 账户级 -336,016.03 元 = 109,609.30 元",
    );
  });

  it("打新收益桶：破发负值按后端标签展示，账户级对账含新桶（U-19）", async () => {
    getAttribution.mockResolvedValue(
      attribution({
        residual: "-5000.00",
        residual_breakdown: { ipo_pnl: "-5000.00", unattributed_price_pnl: "0.00" },
        residual_breakdown_labels: { ipo_pnl: "打新收益", unattributed_price_pnl: "未归因标的损益" },
        residual_reconciliation: {
          unattributed_symbols_total: "0.00",
          listed_total: "0.00",
          others_count: 0,
          others_total: "0.00",
          display_limit: 5,
          account_level_total: "-5000.00",
          residual: "-5000.00",
        },
        coverage: { ...attribution().coverage!, unattributed: [] },
      }),
    );
    renderPage();

    const buckets = await screen.findByTestId("attr-residual-buckets");
    expect(buckets.textContent).toContain("打新收益");
    expect(buckets.textContent).toContain("-5,000.00 元");
    // 新桶并入账户级：0.00 + (-5,000.00) = -5,000.00。
    expect(screen.getByTestId("attr-reconciliation").textContent).toContain(
      "明细合计 0.00 元 + 账户级 -5,000.00 元 = -5,000.00 元",
    );
  });

  it.each([
    { count: 6, othersCount: 1, othersTotal: "2.00" },
    { count: 20, othersCount: 15, othersTotal: "30.00" },
  ])(
    "明细超过展示上限（$count 条）：前 5 条 + 「其余 N 只」汇总行",
    async ({ count, othersCount, othersTotal }) => {
      // 构造用例（非真实数据）：后端只下发前 5 条（各 10.00），其余各 2.00 汇总在追加行。
      const listedTotal = "50.00";
      const total = (50 + 2 * othersCount).toFixed(2);
      const entries = Array.from({ length: Math.min(count, 5) }, (_, index) => ({
        security_code: `${600000 + index}`,
        symbol_class: "stock",
        reason_code: null,
        amount: "10.00",
      }));
      getAttribution.mockResolvedValue(
        attribution({
          residual: total,
          residual_reconciliation: {
            unattributed_symbols_total: total,
            listed_total: listedTotal,
            others_count: othersCount,
            others_total: othersTotal,
            display_limit: 5,
            account_level_total: "0.00",
            residual: total,
          },
          coverage: { ...attribution().coverage!, unattributed: entries },
        }),
      );
      renderPage();

      const list = await screen.findByTestId("attr-unattributed");
      expect(list.querySelectorAll("li:not(.attr-unattributed-others)")).toHaveLength(5);
      expect(screen.getByText(/最多 5 只/)).toBeTruthy();

      const others = screen.getByTestId("attr-unattributed-others");
      expect(others.textContent).toContain(`其余 ${othersCount} 只`);
      expect(others.textContent).toContain(`${othersTotal} 元`);
      // 追加行是非标的、不可点击，也不出现伪代码。
      expect(others.querySelector("a")).toBeNull();
      expect(others.textContent).not.toContain("pseudo");
      // 对账行仍展示「全部标的」合计（含被截断部分）。
      expect(screen.getByTestId("attr-reconciliation").textContent).toContain(
        `明细合计 ${total} 元`,
      );
    },
  );

  it("数据质量：阻断项优先、显示用户动作、开发命令折叠（U-10）", async () => {
    getAttribution.mockResolvedValue(
      attribution({
        status: "degraded",
        missing: [
          {
            code: "SECTOR_BAR_MISSING",
            field: "factors.sector.amount",
            field_label: "因子归因",
            severity: "warning",
            reason: "5 只标的缺板块指数行情。",
            what_to_do: "补板块日线",
          },
          {
            code: "BRIDGE_MISMATCH",
            field: "total_pnl",
            field_label: "总损益",
            severity: "blocker",
            reason: "MTM 损益与桥接式差额超过 1 分。",
            what_to_do: "对账页检查断链",
          },
        ],
      }),
    );
    renderPage();

    await screen.findByTestId("attr-missing");
    const items = Array.from(screen.getByTestId("attr-missing").querySelectorAll("li"));
    expect(items[0]?.getAttribute("data-severity")).toBe("blocker");
    expect(items[0]?.textContent).toContain("去对账页检查断链");
    expect(items[0]?.textContent).toContain("影响：总损益");
    const details = items[0]?.querySelector("details.attr-tech-details");
    expect(details).not.toBeNull();
    expect(details?.textContent).toContain("BRIDGE_MISMATCH");
  });

  it("数据质量：info 提示不计入缺口数，单独展示中性色提示标签", async () => {
    getAttribution.mockResolvedValue(
      attribution({
        // 后端 status 仍按 missing 存在性判为 degraded；info 只是展示分层，
        // 不参与数据质量缺口计数（也不把整页状态翻回 ok）。
        status: "degraded",
        missing: [
          {
            code: "SECTOR_MAPPING_MISSING",
            field: "factors",
            field_label: "因子归因",
            severity: "info",
            reason: "2 个标的无行业归属（已退市或不在可归因范围内，不影响归因口径）：600077,600636",
            what_to_do: "无需处理",
          },
        ],
      }),
    );
    renderPage();

    await screen.findByTestId("attr-quality");
    expect(screen.getByTestId("attr-quality-summary").textContent).toContain(
      "无数据质量缺口（1 条提示）",
    );
    const item = screen.getByTestId("attr-missing-SECTOR_MAPPING_MISSING");
    expect(item.getAttribute("data-severity")).toBe("info");
    expect(item.querySelector(".attr-severity")?.textContent).toContain("提示");
    expect(item.textContent).toContain("不影响归因口径");
  });

  it("加载态：骨架屏 + aria-busy（U-13）", async () => {
    getAttribution.mockReturnValue(new Promise(() => undefined));
    renderPage();

    expect(await screen.findByTestId("attr-skeleton")).toBeTruthy();
    expect(screen.getByTestId("attribution-page").getAttribute("aria-busy")).toBe("true");
  });

  it("快捷区间：上月按钮切换期间；开始晚于结束即时提示（U-14）", async () => {
    getAttribution.mockResolvedValue(attribution());
    renderPage();

    await screen.findByTestId("attr-pnl-value");
    fireEvent.click(screen.getByRole("button", { name: "上月" }));
    await waitFor(() =>
      expect(getAttribution).toHaveBeenLastCalledWith({
        period: latestCompletedMonth(),
        classification_lookahead: "deny",
      }),
    );

    fireEvent.change(screen.getByLabelText("期间类型"), { target: { value: "custom" } });
    fireEvent.change(await screen.findByLabelText("开始日期"), {
      target: { value: "2026-07-01" },
    });
    expect(screen.getByRole("alert").textContent).toContain("开始日期晚于结束日期");
  });

  it("错误态：渲染 RFC 7807 人话", async () => {
    getAttribution.mockRejectedValue({
      code: "VALIDATION_ERROR",
      status: 400,
      user_message: "期间格式不正确",
      what_to_do: "请使用 YYYY-MM 格式",
      retryable: false,
      request_id: "req_1",
      errors: [],
      detail: "",
      title: "",
      type: "about:blank",
    });
    renderPage();

    expect(await screen.findByText(/期间格式不正确/)).toBeTruthy();
  });

  it("零口径：页面源码不出现数值解析/格式化调用", () => {
    for (const forbidden of ["parseFloat", "parseInt", "Number(", "toFixed"]) {
      expect(pageSource).not.toContain(forbidden);
    }
  });

  it("数据起点：三源起点与请求区间起点分别渲染", async () => {
    getAttribution.mockResolvedValue(
      attribution({
        assumptions: {
          benchmark_id: "hs300_tr",
          data_sources: { asset_daily: "2026-06-30", market: "2026-06-30", sector: "2026-06-29" },
          data_starts: {
            period: "2026-06-01",
            asset_daily: "2025-01-02",
            market: "2026-05-06",
            sector: "2026-06-05",
          },
        },
      }),
    );
    renderPage();

    const starts = await screen.findByTestId("attr-data-starts");
    expect(starts.textContent).toContain("资产 2025-01-02");
    expect(starts.textContent).toContain("行情 2026-05-06");
    expect(starts.textContent).toContain("板块 2026-06-05");
    expect(starts.textContent).toContain("区间 2026-06-01");
    expect(screen.getByTestId("attr-caliber").textContent).toContain("板块 2026-06-05");
    expect(screen.getByTestId("attr-caliber").textContent).toContain("区间 2026-06-01");
  });

  it("板块因子：期初回退价标注", async () => {
    const factors = FACTORS.map((factor) =>
      factor.code === "sector"
        ? {
            ...factor,
            presentation: { ...factor.presentation, sector_bar_fallback: true },
          }
        : factor,
    );
    getAttribution.mockResolvedValue(attribution({ factors }));
    renderPage();

    const marker = await screen.findByTestId("attr-sector-fallback");
    expect(marker.textContent).toContain("期初回退价");
    expect(screen.getByTestId("attr-factor-sector").textContent).toContain("期初回退价");
  });

  it("lookahead：默认 deny，且无警告条", async () => {
    getAttribution.mockResolvedValue(attribution());
    renderPage();

    await screen.findByTestId("attr-summary-text");
    expect(getAttribution).toHaveBeenCalledWith({
      period: "2026-06",
      classification_lookahead: "deny",
    });
    expect(screen.queryByTestId("attr-lookahead-banner")).toBeNull();
    expect((screen.getByRole("checkbox") as HTMLInputElement).checked).toBe(false);
  });

  it("lookahead：URL 带 allow 时请求 allow、勾选并显示警告条", async () => {
    getAttribution.mockResolvedValue(
      attribution({
        // 回溯披露已降为 info：无 warning 级因素时整页仍为 ok（区别于 warning 聚合）。
        status: "ok",
        missing: [
          {
            code: "SECTOR_CLASSIFICATION_LOOKAHEAD",
            field: "classification_as_of",
            severity: "info",
            reason:
              "行业归属使用最新快照（2026-11-03）回溯历史区间，可能与当时实际归属不符；仅用于历史回看",
            what_to_do: "仅用于回看历史；考核用途请以当时时点成分复核",
          },
        ],
        assumptions: {
          benchmark_id: "hs300_tr",
          data_sources: { asset_daily: "2026-06-30", market: "2026-06-30", sector: "2026-06-29" },
          data_starts: {
            period: "2026-06-01",
            asset_daily: "2025-01-02",
            market: "2026-05-06",
            sector: "2026-06-05",
          },
          classification_lookahead: true,
        },
      }),
    );
    renderPage("/attribution?period=2026-06&lookahead=allow");

    const banner = await screen.findByTestId("attr-lookahead-banner");
    expect(banner.textContent).toContain("最新行业成分回溯历史");
    // 只有 info 提示不降级：徽标为「正常」。
    expect(screen.getByTestId("attr-status-badge").textContent).toBe("正常");
    expect(getAttribution).toHaveBeenCalledWith({
      period: "2026-06",
      classification_lookahead: "allow",
    });
    expect((screen.getByRole("checkbox") as HTMLInputElement).checked).toBe(true);
    const item = screen.getByTestId("attr-missing-SECTOR_CLASSIFICATION_LOOKAHEAD");
    expect(item.getAttribute("data-severity")).toBe("info");
    expect(item.textContent).toContain("ⓘ");
    expect(item.textContent).toContain("可能与当时实际归属不符");
    // info 不计入数据质量缺口。
    expect(screen.getByTestId("attr-quality-summary").textContent).toContain(
      "无数据质量缺口（1 条提示）",
    );
  });

  it("lookahead：勾选后切换为 allow 请求", async () => {
    getAttribution.mockResolvedValue(attribution());
    renderPage();

    await screen.findByTestId("attr-summary-text");
    fireEvent.click(screen.getByRole("checkbox"));
    await waitFor(() =>
      expect(getAttribution).toHaveBeenCalledWith({
        period: "2026-06",
        classification_lookahead: "allow",
      }),
    );
  });
});
