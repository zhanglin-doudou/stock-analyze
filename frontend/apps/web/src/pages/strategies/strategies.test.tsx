import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Outlet, Route, Routes, type RouteObject } from "react-router-dom";
import { QueryClientProvider } from "@tanstack/react-query";
import type {
  FeatureCatalog,
  StrategyDetail,
  StrategyEvalRun,
  StrategyRule,
  StrategySummary,
} from "@sa/api-client";
import { ApiProblemError } from "@sa/api-client";
import { createQueryClient, queryKeys } from "../../data/queryClient";
import { StrategyCenter } from "./StrategyCenter";
import { StrategyRules } from "./StrategyRules";
import { StrategyEditor } from "./StrategyEditor";
import { StrategyOverview } from "./StrategyOverview";
import { StrategyEvaluationReport } from "./StrategyEvaluationReport";
import { StrategyTemplates } from "./StrategyTemplates";
import { StrategyCompare } from "./StrategyCompare";
import { diffRows } from "./diff";
import { formatScaled } from "./format";
import { StrategyProblemView, ExtractionResultPanel } from "./shared";
import { jobErrorToProblem } from "../../ui/JobProgress";
import type { StrategyOutletContext } from "./StrategyLayout";
import { api } from "../../client";

vi.mock("../../client", () => ({
  api: {
    strategies: {
      list: vi.fn(),
      create: vi.fn(),
      get: vi.fn(),
      update: vi.fn(),
      rules: vi.fn(),
      versions: vi.fn(),
      version: vi.fn(),
      confirmRule: vi.fn(),
      rejectRule: vi.fn(),
      updateRule: vi.fn(),
      createRule: vi.fn(),
    },
    strategyTemplates: { list: vi.fn() },
    strategyEvaluations: { list: vi.fn(), get: vi.fn(), results: vi.fn(), evidence: vi.fn() },
    strategyComparisons: { get: vi.fn() },
    features: { catalog: vi.fn() },
    jobs: {
      // 缺口卡点击后挂载 JobProgress：SSE 立即结束 → 兜底轮询拿到成功终态。
      events: vi.fn(async function* () {}),
      get: vi.fn().mockResolvedValue({
        job_id: "job_1",
        status: "succeeded",
        progress: 100,
        stage: "done",
      }),
    },
  },
}));

const strategies = vi.mocked(api.strategies);
const templates = vi.mocked(api.strategyTemplates);
const evaluations = vi.mocked(api.strategyEvaluations);
const comparisons = vi.mocked(api.strategyComparisons);
const features = vi.mocked(api.features);


const CATALOG: FeatureCatalog = {
  feature_version: "features@1.1",
  rule_catalog_version: "rules@1.0",
  features: [],
  rule_types: [
    {
      rule_id: "R01",
      rule_type: "max_single_position_weight",
      feature_key: "holding.weight_mv_total",
      operator: "<=",
      scope: "daily",
      unit: "ratio",
      scale: 8,
      label: "单票权重上限（占总资产）",
      threshold_max_required: false,
      requires_rule_params: false,
    },
  ],
};

const DETAIL: StrategyDetail = {
  strategy_id: "s1",
  title: "我的策略",
  template_code: null,
  status: "draft",
  current_version_no: 1,
  current_version_id: "v1",
  content_sha256: "abc",
  archived_at: null,
  version: 1,
  created_at: "2026-12-19T00:00:00Z",
  updated_at: "2026-12-19T00:00:00Z",
  current_version: {
    version_id: "v1",
    strategy_id: "s1",
    version_no: 1,
    content_sha256: "abc",
    content_bytes: 12,
    change_note: null,
    extraction_status: "succeeded",
    created_at: "2026-12-19T00:00:00Z",
    content_md: "# 规则",
  },
  rule_counts: { draft: 1, confirmed: 0, rejected: 0, superseded: 0 },
  rules: [],
};

function renderWithProvider(routes: RouteObject[], entry: string, element: React.ReactElement) {
  const client = createQueryClient();
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[entry]}>
        <Routes>
          {routes.map((route) => (
            <Route key={route.path ?? "root"} path={route.path} element={route.element}>
              {route.children?.map((child) => (
                <Route key={child.path ?? "index"} path={child.path} element={child.element} />
              ))}
            </Route>
          ))}
          <Route path="*" element={element} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

function outletContext(): StrategyOutletContext {
  return {
    strategyId: "s1",
    detail: DETAIL,
    refresh: async () => undefined,
    archived: false,
  };
}

beforeEach(() => {
  vi.clearAllMocks();
  features.catalog.mockResolvedValue(CATALOG);
});

afterEach(cleanup);

describe("formatScaled 零口径", () => {
  it("按字符串插入小数点，不补零、不四舍五入", () => {
    expect(formatScaled({ value: "15000000", scale: 8 })).toBe("0.15");
    expect(formatScaled({ value: "-80000000", scale: 8 })).toBe("-0.8");
    expect(formatScaled({ value: "3", scale: 0 })).toBe("3");
    expect(formatScaled({ value: "0", scale: 8 })).toBe("0");
    expect(formatScaled(null)).toBe("—");
  });
});

describe("策略中心", () => {
  it("空态给出新建与模板入口", async () => {
    strategies.list.mockResolvedValue({ items: [], next_cursor: null });
    templates.list.mockResolvedValue({ items: [] });

    render(
      <QueryClientProvider client={createQueryClient()}>
        <MemoryRouter>
          <StrategyCenter />
        </MemoryRouter>
      </QueryClientProvider>,
    );

    expect(await screen.findByText("还没有策略")).toBeTruthy();
    expect(screen.getByText("浏览 3 个模板")).toBeTruthy();
    expect(screen.getAllByText("新建策略").length).toBeGreaterThan(0);
  });

  it("空白新建会带最小正文，避免后端 422", async () => {
    strategies.list.mockResolvedValue({ items: [], next_cursor: null });
    templates.list.mockResolvedValue({ items: [] });
    strategies.create.mockResolvedValue({ ...DETAIL, strategy_id: "new1" });

    render(
      <QueryClientProvider client={createQueryClient()}>
        <MemoryRouter>
          <Routes>
            <Route path="*" element={<StrategyCenter />} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    fireEvent.click((await screen.findAllByRole("button", { name: "新建策略" }))[0]);
    fireEvent.change(await screen.findByLabelText("策略名称"), {
      target: { value: "空白策略" },
    });
    fireEvent.click(screen.getByRole("button", { name: "创建并编辑" }));

    await waitFor(() => expect(strategies.create).toHaveBeenCalledTimes(1));
    const [body] = strategies.create.mock.calls[0];
    expect(body.title).toBe("空白策略");
    expect(body.template_code).toBeNull();
    expect(body.content_md).toContain("# 我的策略");
  });

  it("从画像带参数进入：有策略时展开评估指引 popover 并携带期间", async () => {
    const summary: StrategySummary = {
      strategy_id: "s1",
      title: "我的策略",
      template_code: null,
      status: "active",
      current_version_no: 1,
      current_version_id: "v1",
      content_sha256: "abc",
      archived_at: null,
      version: 1,
      created_at: "2026-12-19T00:00:00Z",
      updated_at: "2026-12-19T00:00:00Z",
    };
    strategies.list.mockResolvedValue({ items: [summary], next_cursor: null });
    templates.list.mockResolvedValue({ items: [] });
    strategies.get.mockResolvedValue({
      ...DETAIL,
      status: "active",
      rule_counts: { draft: 1, confirmed: 2, rejected: 0, superseded: 0 },
    });
    evaluations.list.mockResolvedValue({ items: [], next_cursor: null });

    render(
      <QueryClientProvider client={createQueryClient()}>
        <MemoryRouter
          initialEntries={[
            "/strategies?from=persona&guide=evaluate&period_start=2026-01-01&period_end=2026-06-30",
          ]}
        >
          <Routes>
            <Route path="*" element={<StrategyCenter />} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    const popover = await screen.findByTestId("strategy-eval-guide-popover");
    expect(popover.textContent).toContain("完成评估，补齐知行一致度");
    expect(screen.getByText("画像期间：2026-01-01 ~ 2026-06-30")).toBeTruthy();
    expect(screen.getByRole("link", { name: "完善认知策略" }).getAttribute("href")).toBe(
      "/strategies/s1",
    );
    expect(screen.getByRole("link", { name: "去完成评估" }).getAttribute("href")).toBe(
      "/strategies/s1/evaluations?period_start=2026-01-01&period_end=2026-06-30&from=persona",
    );
  });

  it("从画像带参数进入：没有策略时自动弹出新建认知策略对话框", async () => {
    strategies.list.mockResolvedValue({ items: [], next_cursor: null });
    templates.list.mockResolvedValue({ items: [] });

    render(
      <QueryClientProvider client={createQueryClient()}>
        <MemoryRouter initialEntries={["/strategies?from=persona&guide=evaluate"]}>
          <Routes>
            <Route path="*" element={<StrategyCenter />} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    expect(await screen.findByLabelText("策略名称")).toBeTruthy();
    expect(screen.getByText(/请先创建认知策略/)).toBeTruthy();
  });
});

describe("策略正文保存规则处置", () => {
  const currentRule: StrategyRule = {
    rule_id: "r1",
    rule_key: "rk_1",
    rule_version: 1,
    rule_type: "max_single_position_weight",
    clause_key: "c1",
    status: "confirmed",
    threshold: { value: "15000000", scale: 8 },
    threshold_max: null,
    unit: "ratio",
    sample_min: 3,
    rule_params: null,
    manual_edited: false,
    reconfirm_required: false,
    confirmed_at: "2026-12-19T00:00:00Z",
    source_version_id: "v1",
    source_quote: null,
    source_span: null,
    confidence_ppm: null,
    created_at: "2026-12-19T00:00:00Z",
    updated_at: "2026-12-19T00:00:00Z",
  };

  function renderEditor(detail: StrategyDetail): void {
    renderWithProvider(
      [
        {
          path: "/",
          element: <Outlet context={{ ...outletContext(), detail }} />,
          children: [{ path: "edit", element: <StrategyEditor /> }],
        },
      ],
      "/edit",
      <StrategyEditor />,
    );
  }

  it("已有规则时先弹窗，选择保留规则传 rule_action=keep", async () => {
    strategies.update.mockResolvedValue({ ...DETAIL, version: 2, current_version_no: 2 });
    renderEditor({ ...DETAIL, rules: [currentRule] });

    fireEvent.change(screen.getByLabelText("策略正文 Markdown"), {
      target: { value: "# 新正文" },
    });
    fireEvent.click(screen.getByRole("button", { name: "保存新版本" }));

    expect(strategies.update).not.toHaveBeenCalled();
    expect(await screen.findByText("保存新版本，如何处理已有规则？")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "保留规则" }));

    await waitFor(() => expect(strategies.update).toHaveBeenCalledTimes(1));
    const [, body, ifMatch] = strategies.update.mock.calls[0];
    expect(body).toMatchObject({
      content_md: "# 新正文",
      rule_action: "keep",
    });
    expect(ifMatch).toBe("1");
  });

  it("已有规则时选择清空规则传 rule_action=clear", async () => {
    strategies.update.mockResolvedValue({ ...DETAIL, version: 2, current_version_no: 2 });
    renderEditor({ ...DETAIL, rules: [currentRule] });

    fireEvent.change(screen.getByLabelText("策略正文 Markdown"), {
      target: { value: "# 新正文" },
    });
    fireEvent.click(screen.getByRole("button", { name: "保存新版本" }));
    fireEvent.click(await screen.findByRole("button", { name: "清空规则" }));

    await waitFor(() => expect(strategies.update).toHaveBeenCalledTimes(1));
    const [, body] = strategies.update.mock.calls[0];
    expect(body).toMatchObject({ rule_action: "clear" });
  });

  it("当前版本没有规则时直接保存不弹窗", async () => {
    strategies.update.mockResolvedValue({ ...DETAIL, version: 2, current_version_no: 2 });
    renderEditor({ ...DETAIL, rules: [] });

    fireEvent.change(screen.getByLabelText("策略正文 Markdown"), {
      target: { value: "# 新正文" },
    });
    fireEvent.click(screen.getByRole("button", { name: "保存新版本" }));

    expect(screen.queryByText("保存新版本，如何处理已有规则？")).toBeNull();
    await waitFor(() => expect(strategies.update).toHaveBeenCalledTimes(1));
    const [, body] = strategies.update.mock.calls[0];
    expect(body).toMatchObject({ rule_action: "keep" });
  });
});

describe("规则审核", () => {
  const rule: StrategyRule = {
    rule_id: "r1",
    rule_key: "R01-1",
    rule_version: 2,
    rule_type: "max_single_position_weight",
    clause_key: "c1",
    status: "draft",
    threshold: { value: "15000000", scale: 8 },
    threshold_max: null,
    unit: "ratio",
    sample_min: 3,
    rule_params: null,
    manual_edited: false,
    reconfirm_required: false,
    confirmed_at: null,
    source_version_id: "v1",
    source_quote: null,
    source_span: null,
    confidence_ppm: null,
    created_at: "2026-12-19T00:00:00Z",
    updated_at: "2026-12-19T00:00:00Z",
  };

  it("渲染规则并带 If-Match 确认", async () => {
    strategies.rules.mockResolvedValue({ items: [rule], next_cursor: null });
    strategies.confirmRule.mockResolvedValue({ ...rule, status: "confirmed" });

    renderWithProvider(
      [{ path: "/", element: <Outlet context={outletContext()} />, children: [{ path: "rules", element: <StrategyRules /> }] }],
      "/rules",
      <StrategyRules />,
    );

    expect(await screen.findByText("R01 · 单票权重上限（占总资产）")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "确认" }));

    await waitFor(() => expect(strategies.confirmRule).toHaveBeenCalledTimes(1));
    expect(strategies.confirmRule).toHaveBeenCalledWith("s1", "r1", "2", expect.any(String));
  });

  it("拒绝规则先弹二次确认，确认后才调用接口", async () => {
    strategies.rules.mockResolvedValue({ items: [rule], next_cursor: null });
    strategies.rejectRule.mockResolvedValue({ ...rule, status: "rejected" });

    renderWithProvider(
      [{ path: "/", element: <Outlet context={outletContext()} />, children: [{ path: "rules", element: <StrategyRules /> }] }],
      "/rules",
      <StrategyRules />,
    );

    await screen.findByText("R01 · 单票权重上限（占总资产）");
    fireEvent.click(screen.getByRole("button", { name: "拒绝" }));

    expect(await screen.findByRole("alertdialog")).toBeTruthy();
    expect(strategies.rejectRule).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: "确认拒绝" }));
    await waitFor(() => expect(strategies.rejectRule).toHaveBeenCalledTimes(1));
    expect(strategies.rejectRule).toHaveBeenCalledWith("s1", "r1", "2", expect.any(String));
  });

  it("已拒绝规则：按钮置灰、点击不确认，问号提示需先编辑", async () => {
    strategies.rules.mockResolvedValue({
      items: [{ ...rule, status: "rejected" }],
      next_cursor: null,
    });

    renderWithProvider(
      [{ path: "/", element: <Outlet context={outletContext()} />, children: [{ path: "rules", element: <StrategyRules /> }] }],
      "/rules",
      <StrategyRules />,
    );

    await screen.findByText("R01 · 单票权重上限（占总资产）");
    const confirmButton = screen.getByRole("button", { name: /^确认/ });
    expect(confirmButton.getAttribute("aria-disabled")).toBe("true");
    expect(screen.getByLabelText("已拒绝的规则需要编辑后才能再次确认")).toBeTruthy();
    fireEvent.click(confirmButton);
    expect(strategies.confirmRule).not.toHaveBeenCalled();
    expect(screen.queryByRole("button", { name: "拒绝" })).toBeNull();
  });

  it("状态 tab 显示当前版本各状态条数", async () => {
    strategies.rules.mockResolvedValue({
      items: [
        rule,
        { ...rule, rule_id: "r2", status: "draft" },
        { ...rule, rule_id: "r3", status: "confirmed" },
        { ...rule, rule_id: "r4", status: "rejected" },
        { ...rule, rule_id: "r5", status: "superseded" },
      ],
      next_cursor: null,
    });

    renderWithProvider(
      [{ path: "/", element: <Outlet context={outletContext()} />, children: [{ path: "rules", element: <StrategyRules /> }] }],
      "/rules",
      <StrategyRules />,
    );

    await screen.findByRole("button", { name: /^全部\s*5$/ });
    expect(screen.getByRole("button", { name: /^待确认\s*2$/ })).toBeTruthy();
    expect(screen.getByRole("button", { name: /^已确认\s*1$/ })).toBeTruthy();
    expect(screen.getByRole("button", { name: /^已拒绝\s*1$/ })).toBeTruthy();
    expect(screen.getByRole("button", { name: /^已替代\s*1$/ })).toBeTruthy();
  });

  it("409 版本冲突展示 7807 文案", async () => {
    strategies.rules.mockResolvedValue({ items: [rule], next_cursor: null });
    strategies.confirmRule.mockRejectedValue({
      type: "about:blank",
      title: "VERSION_CONFLICT",
      status: 409,
      code: "VERSION_CONFLICT",
      detail: "规则版本不匹配",
      user_message: "规则已被更新，请刷新后重试。",
      what_to_do: "刷新列表后重新确认。",
      retryable: true,
      request_id: "req_1",
    });

    renderWithProvider(
      [{ path: "/", element: <Outlet context={outletContext()} />, children: [{ path: "rules", element: <StrategyRules /> }] }],
      "/rules",
      <StrategyRules />,
    );

    await screen.findByText("R01 · 单票权重上限（占总资产）");
    fireEvent.click(screen.getByRole("button", { name: "确认" }));

    expect(await screen.findByText("规则已被更新，请刷新后重试。")).toBeTruthy();
  });
});

describe("规则审核（当前版本口径）", () => {
  it("只请求当前版本，避免跨版本同名规则重复", async () => {
    strategies.rules.mockResolvedValue({ items: [], next_cursor: null });

    renderWithProvider(
      [
        {
          path: "/",
          element: <Outlet context={outletContext()} />,
          children: [{ path: "rules", element: <StrategyRules /> }],
        },
      ],
      "/rules",
      <StrategyRules />,
    );

    await waitFor(() => expect(strategies.rules).toHaveBeenCalled());
    expect(strategies.rules).toHaveBeenCalledWith("s1", { status: undefined, version_id: "v1", limit: 200 });
    expect(await screen.findByText("仅当前版本 v1")).toBeTruthy();
  });

  it("回显抽取结果：采纳数、拒绝数与 rejected_reasons", async () => {
    strategies.rules.mockResolvedValue({ items: [], next_cursor: null });
    strategies.versions.mockResolvedValue({ items: [], next_cursor: null });
    const base = outletContext();
    const context: StrategyOutletContext = {
      ...base,
      detail: {
        ...base.detail,
        current_version: {
          ...base.detail.current_version!,
          extraction_summary: {
            clauses_total: 15,
            accepted: 2,
            rejected: 13,
            needs_review: 1,
            rejected_reasons: { INVALID_SCHEMA: 13 },
          },
        },
      },
    };

    renderWithProvider(
      [
        {
          path: "/",
          element: <Outlet context={context} />,
          children: [{ path: "rules", element: <StrategyRules /> }],
        },
      ],
      "/rules",
      <StrategyRules />,
    );

    fireEvent.click(await screen.findByRole("button", { name: "查看上次抽取结果" }));

    expect(await screen.findByText("采纳 2 条")).toBeTruthy();
    expect(screen.getByText("拒绝 13 条")).toBeTruthy();
    expect(screen.getByText(/clause 字段不完整或含多余字段/)).toBeTruthy();
    expect(screen.getByText(/模型返回 15 条 clause/)).toBeTruthy();
  });

  it("抽取结果默认折叠，revealSignal 触发后自动展开", async () => {
    const version = {
      ...DETAIL.current_version!,
      extraction_summary: { clauses_total: 3, accepted: 1, rejected: 2, needs_review: 0 },
    };
    const { rerender } = render(<ExtractionResultPanel version={version} />);

    expect(screen.getByRole("button", { name: "查看上次抽取结果" })).toBeTruthy();
    expect(screen.queryByText("采纳 1 条")).toBeNull();

    rerender(<ExtractionResultPanel version={version} revealSignal={1} />);

    expect(await screen.findByText("采纳 1 条")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "收起抽取结果" }));
    expect(screen.queryByText("采纳 1 条")).toBeNull();
    expect(screen.getByRole("button", { name: "查看抽取结果" })).toBeTruthy();
  });

  it("superseded 规则隐藏确认/拒绝/编辑操作", async () => {
    strategies.rules.mockResolvedValue({
      items: [
        {
          ...({
            rule_id: "r9",
            rule_key: "R01-1",
            rule_version: 4,
            rule_type: "max_single_position_weight",
            clause_key: "c9",
            status: "superseded",
            threshold: { value: "15000000", scale: 8 },
            threshold_max: null,
            unit: "ratio",
            sample_min: 3,
            rule_params: null,
            manual_edited: false,
            reconfirm_required: false,
            confirmed_at: null,
            created_at: "2026-12-19T00:00:00Z",
            updated_at: "2026-12-19T00:00:00Z",
          } as StrategyRule),
        },
      ],
      next_cursor: null,
    });

    renderWithProvider(
      [
        {
          path: "/",
          element: <Outlet context={outletContext()} />,
          children: [{ path: "rules", element: <StrategyRules /> }],
        },
      ],
      "/rules",
      <StrategyRules />,
    );

    expect(await screen.findByText(/重抽取替代，只读/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "确认" })).toBeNull();
    expect(screen.queryByRole("button", { name: "拒绝" })).toBeNull();
    expect(screen.queryByRole("button", { name: "编辑阈值" })).toBeNull();
  });
});

describe("概览（当前版本口径）", () => {
  it("当前版本无规则时给空态引导，不再显示跨版本确认数", async () => {
    strategies.rules.mockResolvedValue({ items: [], next_cursor: null });
    evaluations.list.mockResolvedValue({ items: [], next_cursor: null });

    render(
      <QueryClientProvider client={createQueryClient()}>
        <MemoryRouter initialEntries={["/"]}>
          <Routes>
            <Route path="/" element={<Outlet context={outletContext()} />}>
              <Route index element={<StrategyOverview />} />
            </Route>
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    expect(await screen.findByText(/当前版本还没有规则/)).toBeTruthy();
    expect(strategies.rules).toHaveBeenCalledWith("s1", { version_id: "v1", limit: 200 });
    // DETAIL.rule_counts 里是跨版本聚合（confirmed=0/draft=1），当前版本无规则时不应再当作当前版本口径。
    expect(screen.getByText("规则状态 · 当前版本 v1")).toBeTruthy();
  });
});

describe("任务失败码映射", () => {
  it("LLM_UNAVAILABLE 透出人话而不是 UNEXPECTED_ERROR", () => {
    const problem = jobErrorToProblem({ code: "LLM_UNAVAILABLE", detail: "LLM 未启用" }) as {
      code: string;
      user_message: string;
      retryable: boolean;
    };
    expect(problem.code).toBe("LLM_UNAVAILABLE");
    expect(problem.user_message).toContain("LLM 未启用");
    expect(problem.retryable).toBe(true);
  });

  it("未知任务错误保留后端 code 与 detail", () => {
    const problem = jobErrorToProblem({ code: "SOMETHING_NEW", detail: "后端细节" }) as {
      code: string;
      user_message: string;
    };
    expect(problem.code).toBe("SOMETHING_NEW");
    expect(problem.user_message).toBe("后端细节");
  });
});

describe("评估报告", () => {
  it("M<3 时不出总体符合度，并渲染结果与判定", async () => {
    const run: StrategyEvalRun = {
      run_id: "run1",
      strategy_id: "s1",
      strategy_version_id: "v1",
      period_start: "2026-01-01",
      period_end: "2026-03-31",
      status: "succeeded",
      engine_version: "strategy_engine@1.1.0",
      features_version: "features@1.1",
      inputs_hash: "hash",
      rules_hash: "rules",
      rule_catalog_version: "rules@1.0",
      data_as_of: "2026-04-01",
      sector_as_of: null,
      holdings_built_through: null,
      force: false,
      job_id: null,
      cancel_requested: false,
      error_code: null,
      error_detail: null,
      started_at: null,
      finished_at: null,
      created_at: "2026-04-01T00:00:00Z",
      summary: { N: 1, M: 1, rule_coverage: 100, data_coverage: 40, pass: 1, violation: 0, insufficient: 0, not_applicable: 0, rules_total: 1, sample_n: 4, applicable_n: 10 },
    };
    evaluations.get.mockResolvedValue(run);
    evaluations.results.mockResolvedValue({
      items: [
        {
          result_id: "res1",
          run_id: "run1",
          rule_id: "r1",
          verdict: "violation",
          measured: { value: "20000000", scale: 8 },
          threshold: { value: "15000000", scale: 8 },
          threshold_max: null,
          sample_n: 4,
          applicable_n: 10,
          sample_min: 3,
          evidence_summary: {},
          missing: [],
          explanation_md: null,
          computed_at: "2026-04-01T00:00:00Z",
        },
      ],
      next_cursor: null,
    });
    strategies.rules.mockResolvedValue({
      items: [
        {
          rule_id: "r1",
          rule_key: "R01-1",
          rule_version: 1,
          rule_type: "max_single_position_weight",
          clause_key: "c1",
          status: "confirmed",
          threshold: { value: "15000000", scale: 8 },
          threshold_max: null,
          unit: "ratio",
          sample_min: 3,
          rule_params: null,
          manual_edited: false,
          reconfirm_required: false,
          confirmed_at: null,
          source_version_id: "v1",
          source_quote: "单票不超过 15%",
          source_span: { start: 4, end: 12 },
          confidence_ppm: 920000,
          created_at: "2026-12-19T00:00:00Z",
          updated_at: "2026-12-19T00:00:00Z",
        },
      ],
      next_cursor: null,
    });

    renderWithProvider(
      [
        {
          path: "/",
          element: <Outlet context={outletContext()} />,
          children: [
            {
              path: "strategies/:strategyId/evaluations/:runId",
              element: <StrategyEvaluationReport />,
            },
          ],
        },
      ],
      "/strategies/s1/evaluations/run1",
      <StrategyEvaluationReport />,
    );

    expect(await screen.findByText(/暂不出总体符合度/)).toBeTruthy();
    expect(screen.getAllByText("违背").length).toBeGreaterThan(0);
    expect(screen.getAllByText(/R01 · 单票权重上限/).length).toBeGreaterThan(0);
  });
});

describe("版本前端 diff", () => {
  it("标记删除/新增/相同行，超长返回 null", () => {
    const rows = diffRows("a\nb\nc", "a\nx\nc");
    expect(rows?.map((row) => row.kind)).toEqual(["equal", "remove", "add", "equal"]);
    expect(rows?.[1]).toEqual({ kind: "remove", left: "b", right: null });
    expect(rows?.[2]).toEqual({ kind: "add", left: null, right: "x" });
    expect(diffRows("same", "same")?.every((row) => row.kind === "equal")).toBe(true);
    expect(diffRows(Array.from({ length: 1501 }, () => "x").join("\n"), "y")).toBeNull();
  });
});

describe("模板正文", () => {
  it("展示后端 content_md 并可复制；新建仍走 template_code", async () => {
    templates.list.mockResolvedValue({
      items: [
        {
          code: "balanced_v1",
          name: "均衡配置",
          description: "分散持仓",
          applicable: "多行业",
          rule_count_min: 8,
          rule_count_max: 12,
          content_sha256: "a1b2c3d4e5f6",
          content_md: "单票不超过 15%",
          is_default: true,
        },
      ],
    });

    render(
      <QueryClientProvider client={createQueryClient()}>
        <MemoryRouter>
          <StrategyTemplates />
        </MemoryRouter>
      </QueryClientProvider>,
    );

    fireEvent.click(await screen.findByRole("button", { name: "查看正文" }));
    expect(await screen.findByText("单票不超过 15%")).toBeTruthy();
    expect(screen.getByRole("button", { name: "复制正文" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "用这个模板新建" })).toBeTruthy();
  });
});

describe("规则来源与置信度", () => {
  it("展示 source_quote、span 高亮与置信度分档", async () => {
    strategies.rules.mockResolvedValue({
      items: [
        {
          rule_id: "r1",
          rule_key: "R01-1",
          rule_version: 1,
          rule_type: "max_single_position_weight",
          clause_key: "c1",
          status: "draft",
          threshold: { value: "15000000", scale: 8 },
          threshold_max: null,
          unit: "ratio",
          sample_min: 3,
          rule_params: null,
          manual_edited: false,
          reconfirm_required: false,
          confirmed_at: null,
          source_version_id: "v1",
          source_quote: "单票不超过15%",
          source_span: { start: 0, end: 8 },
          confidence_ppm: 920000,
          created_at: "2026-12-19T00:00:00Z",
          updated_at: "2026-12-19T00:00:00Z",
        },
      ],
      next_cursor: null,
    });
    strategies.versions.mockResolvedValue({
      items: [
        {
          version_id: "v1",
          strategy_id: "s1",
          version_no: 1,
          content_sha256: "sha",
          content_bytes: 20,
          change_note: null,
          extraction_status: "succeeded",
          created_at: "2026-12-19T00:00:00Z",
        },
      ],
      next_cursor: null,
    });
    strategies.version.mockResolvedValue({
      version_id: "v1",
      strategy_id: "s1",
      version_no: 1,
      content_sha256: "sha",
      content_bytes: 20,
      change_note: null,
      extraction_status: "succeeded",
      created_at: "2026-12-19T00:00:00Z",
      content_md: "单票不超过15%",
    });

    renderWithProvider(
      [
        {
          path: "/",
          element: <Outlet context={outletContext()} />,
          children: [{ path: "rules", element: <StrategyRules /> }],
        },
      ],
      "/rules",
      <StrategyRules />,
    );

    expect(await screen.findByText("置信度 高 · 920000 ppm")).toBeTruthy();
    expect(await screen.findByText("单票不超过15%")).toBeTruthy();
    expect(await screen.findByLabelText("原文高亮")).toBeTruthy();
    await waitFor(() => expect(document.querySelector("mark")?.textContent).toBe("单票不超过15%"));
  });
});

describe("取消中", () => {
  it("cancel_requested=true 显示 PRD 文案并禁用取消", async () => {
    const run: StrategyEvalRun = {
      run_id: "run1",
      strategy_id: "s1",
      strategy_version_id: "v1",
      period_start: "2026-01-01",
      period_end: "2026-03-31",
      status: "running",
      engine_version: "e",
      features_version: "f",
      inputs_hash: "h",
      rules_hash: "r",
      rule_catalog_version: "rules@1.0",
      data_as_of: null,
      sector_as_of: null,
      holdings_built_through: null,
      force: false,
      job_id: null,
      cancel_requested: true,
      error_code: null,
      error_detail: null,
      started_at: null,
      finished_at: null,
      created_at: "2026-04-01T00:00:00Z",
      summary: {},
    };
    evaluations.get.mockResolvedValue(run);
    evaluations.results.mockResolvedValue({ items: [], next_cursor: null });
    strategies.rules.mockResolvedValue({ items: [], next_cursor: null });

    renderWithProvider(
      [
        {
          path: "/",
          element: <Outlet context={outletContext()} />,
          children: [
            { path: "strategies/:strategyId/evaluations/:runId", element: <StrategyEvaluationReport /> },
          ],
        },
      ],
      "/strategies/s1/evaluations/run1",
      <StrategyEvaluationReport />,
    );

    expect(
      await screen.findByText("取消请求已提交，任务将在安全点停止；已提交结果不会回滚。"),
    ).toBeTruthy();
    const button = screen.getByRole("button", { name: "已提交取消请求" });
    expect((button as HTMLButtonElement).disabled).toBe(true);
  });
});

describe("admin 403", () => {
  it("策略域 403 使用 PRD v2.4 文案", () => {
    const error = new ApiProblemError({
      type: "about:blank",
      title: "ADMIN_CANNOT_READ_TRADES",
      status: 403,
      detail: "admin 不能读交易数据",
      code: "ADMIN_CANNOT_READ_TRADES",
      user_message: "管理员账号不能查看交易明细。",
      what_to_do: "用数据所有者账号访问。",
      retryable: false,
      request_id: "req",
    });
    render(<StrategyProblemView error={error} />);
    expect(screen.getByText("管理员账号不能查看该策略数据。")).toBeTruthy();
    expect(screen.getByText("用数据所有者账号访问。")).toBeTruthy();
    expect(screen.queryByText("管理员账号不能查看交易明细。")).toBeNull();
  });
});

describe("错误与空态互斥", () => {
  it("策略中心列表失败时不再显示「还没有策略」", async () => {
    strategies.list.mockRejectedValue(
      new ApiProblemError({
        type: "about:blank",
        title: "INTERNAL",
        status: 500,
        detail: "列表异常",
        code: "INTERNAL",
        user_message: "策略列表加载失败。",
        what_to_do: "稍后重试。",
        retryable: true,
        request_id: "req_list",
      }),
    );
    templates.list.mockResolvedValue({ items: [] });

    render(
      <QueryClientProvider client={createQueryClient()}>
        <MemoryRouter>
          <StrategyCenter />
        </MemoryRouter>
      </QueryClientProvider>,
    );

    expect(await screen.findByText("策略列表加载失败。", {}, { timeout: 3000 })).toBeTruthy();
    expect(screen.queryByText("还没有策略")).toBeNull();
  });

  it("概览规则加载失败时不出空态、0 KPI 与假的未就绪提示", async () => {
    strategies.rules.mockRejectedValue(
      new ApiProblemError({
        type: "about:blank",
        title: "INTERNAL",
        status: 500,
        detail: "规则异常",
        code: "INTERNAL",
        user_message: "规则加载失败。",
        what_to_do: "稍后重试。",
        retryable: true,
        request_id: "req_rules",
      }),
    );
    evaluations.list.mockResolvedValue({ items: [], next_cursor: null });

    render(
      <QueryClientProvider client={createQueryClient()}>
        <MemoryRouter initialEntries={["/"]}>
          <Routes>
            <Route path="/" element={<Outlet context={outletContext()} />}>
              <Route index element={<StrategyOverview />} />
            </Route>
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    expect(await screen.findByText("规则加载失败。", {}, { timeout: 3000 })).toBeTruthy();
    expect(screen.queryByText(/当前版本还没有规则/)).toBeNull();
    expect(screen.queryByText(/STRATEGY_EVAL_NOT_READY/)).toBeNull();
  });
});

describe("策略对比版本状态机", () => {
  const SUMMARY: StrategySummary = {
    strategy_id: "s1",
    title: "我的策略",
    template_code: null,
    status: "active",
    current_version_no: 2,
    current_version_id: "v2",
    content_sha256: "sha",
    archived_at: null,
    version: 3,
    created_at: "2026-12-19T00:00:00Z",
    updated_at: "2026-12-19T00:00:00Z",
  };

  function renderCompare() {
    render(
      <QueryClientProvider client={createQueryClient()}>
        <MemoryRouter initialEntries={["/strategies/compare?strategy_id=s1"]}>
          <StrategyCompare />
        </MemoryRouter>
      </QueryClientProvider>,
    );
  }

  it("初始版本为空占位，未选择时提交只给校验错误，不发请求", async () => {
    strategies.list.mockResolvedValue({ items: [SUMMARY], next_cursor: null });
    evaluations.list.mockResolvedValue({ items: [], next_cursor: null });
    strategies.versions.mockResolvedValue({
      items: [
        {
          version_id: "v2",
          strategy_id: "s1",
          version_no: 2,
          content_sha256: "sha2",
          content_bytes: 20,
          change_note: null,
          extraction_status: "succeeded",
          created_at: "2026-12-19T00:00:00Z",
        },
      ],
      next_cursor: null,
    });

    renderCompare();

    fireEvent.change(await screen.findByLabelText("对比模式"), {
      target: { value: "version" },
    });
    const versionA = (await screen.findByLabelText("版本 A")) as HTMLSelectElement;
    expect(versionA.value).toBe("");

    fireEvent.click(screen.getByRole("button", { name: "开始对比" }));

    expect(await screen.findByText("版本 A/B 需要选择正整数版本号")).toBeTruthy();
    expect(comparisons.get).not.toHaveBeenCalled();
  });

  it("下拉查询失败时渲染错误与重试，而不是静默空列表", async () => {
    strategies.list.mockRejectedValue(
      new ApiProblemError({
        type: "about:blank",
        title: "INTERNAL",
        status: 500,
        detail: "策略列表异常",
        code: "INTERNAL",
        user_message: "策略下拉加载失败。",
        what_to_do: "稍后重试。",
        retryable: true,
        request_id: "req_compare",
      }),
    );

    renderCompare();

    expect(await screen.findByText("策略下拉加载失败。", {}, { timeout: 3000 })).toBeTruthy();
    expect(screen.getByRole("button", { name: "重试" })).toBeTruthy();
  });
});

describe("总体结论由后端 overall_available 决定", () => {
  function runWith(summary: Record<string, unknown>): StrategyEvalRun {
    return {
      run_id: "run1",
      strategy_id: "s1",
      strategy_version_id: "v1",
      period_start: "2026-01-01",
      period_end: "2026-03-31",
      status: "succeeded",
      engine_version: "strategy_engine@1.1.0",
      features_version: "features@1.1",
      inputs_hash: "hash",
      rules_hash: "rules",
      rule_catalog_version: "rules@1.0",
      data_as_of: "2026-04-01",
      sector_as_of: null,
      holdings_built_through: null,
      force: false,
      job_id: null,
      cancel_requested: false,
      error_code: null,
      error_detail: null,
      started_at: null,
      finished_at: null,
      created_at: "2026-04-01T00:00:00Z",
      summary,
    } as StrategyEvalRun;
  }

  function renderReport() {
    renderWithProvider(
      [
        {
          path: "/",
          element: <Outlet context={outletContext()} />,
          children: [
            {
              path: "strategies/:strategyId/evaluations/:runId",
              element: <StrategyEvaluationReport />,
            },
          ],
        },
      ],
      "/strategies/s1/evaluations/run1",
      <StrategyEvaluationReport />,
    );
  }

  it("M/覆盖率足够但 overall_available=false 时仍不出总体结论", async () => {
    evaluations.get.mockResolvedValue(
      runWith({ N: 2, M: 4, rule_coverage: 100, data_coverage: 90, overall_available: false }),
    );
    evaluations.results.mockResolvedValue({ items: [], next_cursor: null });
    strategies.rules.mockResolvedValue({ items: [], next_cursor: null });

    renderReport();

    expect(await screen.findByText(/暂不出总体符合度/)).toBeTruthy();
  });

  it("overall_available=true 时即使 M/覆盖率很低也展示后端结论", async () => {
    evaluations.get.mockResolvedValue(
      runWith({ N: 0, M: 1, rule_coverage: 10, data_coverage: 5, overall_available: true }),
    );
    evaluations.results.mockResolvedValue({ items: [], next_cursor: null });
    strategies.rules.mockResolvedValue({ items: [], next_cursor: null });

    renderReport();

    expect(await screen.findByText(/条可判定规则符合/)).toBeTruthy();
    expect(screen.queryByText(/暂不出总体符合度/)).toBeNull();
  });
});

describe("queryKeys 带上 limit", () => {
  it("不同 limit 使用不同 key，避免列表被截断复用", () => {
    expect(queryKeys.strategies("", "", 50)).not.toEqual(queryKeys.strategies("", "", 100));
    expect(queryKeys.strategyEvaluations("s1", 3)).not.toEqual(
      queryKeys.strategyEvaluations("s1", 50),
    );
  });
});
