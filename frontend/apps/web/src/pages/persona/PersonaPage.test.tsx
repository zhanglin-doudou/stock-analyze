import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { QueryClientProvider } from "@tanstack/react-query";
import type { PersonaSummary, PromptTemplateOut } from "@sa/api-client";
import { ApiProblemError } from "@sa/api-client";
import { createQueryClient } from "../../data/queryClient";
import { PersonaPage } from "./PersonaPage";
import { api } from "../../client";
import { toast } from "../../ui/Toast";

vi.mock("../../client", () => ({
  api: {
    persona: { get: vi.fn(), history: vi.fn(), rebuild: vi.fn() },
    personaShares: { getForPeriod: vi.fn(), create: vi.fn(), revoke: vi.fn() },
    shares: { screenshot: vi.fn() },
    promptTemplates: { get: vi.fn(), put: vi.fn(), revert: vi.fn() },
    assets: { list: vi.fn(), build: vi.fn() },
    tradeContexts: { rebuild: vi.fn() },
    settings: { rebuildTradeFlags: vi.fn() },
    jobs: {
      events: vi.fn(async function* () {}),
      get: vi.fn().mockResolvedValue({
        job_id: "job_persona",
        status: "succeeded",
        progress: 100,
        stage: "done",
      }),
    },
  },
}));

const personaApi = vi.mocked(api.persona);
const promptApi = vi.mocked(api.promptTemplates);
const assetsApi = vi.mocked(api.assets);

const DIMENSIONS: Array<[string, string]> = [
  ["position_level", "仓位水平"],
  ["concentration", "持仓集中度"],
  ["industry_structure", "行业结构"],
  ["entry_timing", "入场时机"],
  ["decision_bias", "决策倾向"],
  ["loss_exit_style", "亏损退出风格"],
  ["profit_exit_style", "盈利退出风格"],
  ["holding_patience", "持有耐心"],
  ["risk_profile", "风险特征"],
  ["rule_consistency", "知行一致度"],
];

function makeSnapshot(
  overrides: Partial<Record<string, unknown>> = {},
): PersonaSummary {
  return {
    persona_id: "p1",
    period_start: "2026-01-01",
    period_end: "2026-06-30",
    status: "partial",
    engine_version: "persona_engine@1.2.0",
    features_version: "features@1.1",
    sample: {
      period_kind: "half",
      days: 60,
      entries: 16,
      exits: 15,
      rounds: 15,
      flags: 20,
      rule_measurable: 2,
      rule_data_coverage: 60,
    },
    dimensions: DIMENSIONS.map(([dimension, label], index) => ({
      dimension,
      label,
      status: index === 9 ? "insufficient" : "ok",
      sample: index === 9 ? { n: 2, min: 3 } : { n: 60, min: 40 },
      main_tag:
        index === 9
          ? null
          : {
              code: `${dimension}_main`,
              dimension,
              label: index === 0 ? "仓位适中" : `${label}标签`,
              definition: `${label}定义`,
            },
      aux_tags: index === 0
        ? [{ code: "aux", dimension, label: "辅助标签", definition: "辅助定义" }]
        : [],
      evidence:
        index === 0 ? { avg_position_ratio_units: 60_000_000, scale: 8 } : {},
    })),
    tags: [
      { code: "position_mid", dimension: "position_level", label: "仓位适中", definition: "" },
    ],
    comparison: {},
    missing: [],
    computed_at: "2026-12-20T10:00:00+08:00",
    ...overrides,
  } as unknown as PersonaSummary;
}

function makeComment(status: "ok" | "disabled" | "unavailable" | "not_generated") {
  if (status === "ok") {
    return {
      status,
      text: "本期仓位适中、持仓均衡；知行一致度样本不足，暂不判断。",
      reason_code: null,
      generated_at: "2026-12-20T10:00:00+08:00",
    };
  }
  if (status === "unavailable") {
    return { status, text: null, reason_code: "LLM_RATE_LIMITED", generated_at: null };
  }
  return { status, text: null, reason_code: null, generated_at: null };
}

function renderPage() {
  return render(
    <QueryClientProvider client={createQueryClient()}>
      <MemoryRouter>
        <PersonaPage />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

function mockCurrent(
  snapshot: PersonaSummary | null,
  comment: ReturnType<typeof makeComment> | null = makeComment("ok"),
  missing: Array<{ code: string }> = [],
) {
  const payload = { snapshot, comment, missing };
  personaApi.get.mockImplementation((query: { period_start?: string } = {}) =>
    Promise.resolve(query.period_start ? payload : payload),
  );
}

// 无历史时默认「今年」年度，冻结基准日避免跨年导致断言漂移。
const FROZEN_NOW = new Date(2026, 11, 15, 12, 0, 0);

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(FROZEN_NOW);
  window.localStorage.clear();
  vi.clearAllMocks();
  personaApi.history.mockResolvedValue({ items: [], next_cursor: null } as never);
  vi.mocked(api.personaShares.getForPeriod).mockResolvedValue({ share: null });
  personaApi.rebuild.mockResolvedValue({
    job_id: "job_persona",
    type: "persona_build",
    status: "pending",
    links: { self: "/api/v1/jobs/job_persona", events: "/api/v1/jobs/job_persona/events" },
  } as never);
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

describe("人物画像页（/persona）", () => {
  it("初始化按最近快照回填期间，并展示四个模块固定顺序与四行标签", async () => {
    const snap = makeSnapshot();
    mockCurrent(snap);
    renderPage();

    expect(await screen.findByText("总体概览")).toBeTruthy();
    await waitFor(() =>
      expect(personaApi.get).toHaveBeenCalledWith({
        period_start: "2026-01-01",
        period_end: "2026-06-30",
      }),
    );
    expect(personaApi.get).toHaveBeenCalledWith({});

    const overview = screen.getByTestId("persona-overview");
    const evidence = screen.getByTestId("persona-data-evidence");
    const compare = screen.getByTestId("persona-compare");
    const history = screen.getByTestId("persona-history");
    expect(
      overview.compareDocumentPosition(evidence) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
    expect(
      evidence.compareDocumentPosition(compare) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
    expect(
      compare.compareDocumentPosition(history) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();

    // 四行标签，每行有图标；无页内锚点跳转
    for (const group of ["structure", "entry", "exit", "rule"]) {
      const row = screen.getByTestId(`persona-tag-row-${group}`);
      expect(row.querySelector("svg")).toBeTruthy();
    }
    expect(screen.getAllByText("仓位适中").length).toBeGreaterThan(0);
    expect(screen.getAllByText("辅助标签").length).toBeGreaterThan(0);
    expect(screen.getAllByText("样本不足").length).toBeGreaterThan(0);
    expect(document.querySelectorAll('a[href^="#"]').length).toBe(0);

    // 证据平铺 10 张卡、底部标签、无页内跳转
    expect(screen.getAllByTestId("persona-evidence-card")).toHaveLength(10);
    expect(screen.getAllByTestId("persona-evidence-card")[0].textContent).toContain("平均仓位（比例）");
    expect(screen.getAllByTestId("persona-evidence-card")[0].textContent).toContain("0.6");

    // 短评 ok
    expect(screen.getByText(/本期仓位适中、持仓均衡/)).toBeTruthy();
    // 无上期同类型对比
    expect(screen.getByText(/暂无可对比的上一期同类型画像/)).toBeTruthy();
    expect(screen.getByText("还没有历史快照。")).toBeTruthy();
  });

  it("按当前精确区间生成链接并展示分享链接", async () => {
    mockCurrent(makeSnapshot(), makeComment("ok"));
    const getShare = vi.mocked(api.personaShares.getForPeriod);
    const createShare = vi.mocked(api.personaShares.create);
    createShare.mockResolvedValue({
      share: {
        share_id: "psh_1",
        url: "http://localhost:5173/s?token=shr_x&type=persona",
        token_prefix: "shr_",
        period_start: "2026-01-01",
        period_end: "2026-06-30",
        created_at: "2026-12-28T08:00:00+08:00",
        expires_at: null,
      },
    });
    renderPage();

    await screen.findByText("总体概览");
    await waitFor(() =>
      expect(getShare).toHaveBeenCalledWith("2026-01-01", "2026-06-30"),
    );
    fireEvent.click(screen.getByRole("button", { name: "生成分享链接" }));
    const createButtons = await screen.findAllByRole("button", { name: "生成分享链接" });
    fireEvent.click(createButtons[createButtons.length - 1]);
    await waitFor(() =>
      expect(createShare).toHaveBeenCalledWith({
        period_start: "2026-01-01",
        period_end: "2026-06-30",
      }),
    );
    expect(
      await screen.findByDisplayValue("http://localhost:5173/s?token=shr_x&type=persona"),
    ).toBeTruthy();
    expect(screen.getByRole("button", { name: "查看分享链接" })).toBeTruthy();
  });

  it("缺少规则评估时展示调整认知策略入口并携带期间参数", async () => {
    const snap = makeSnapshot({ missing: [{ code: "PERSONA_NO_EVAL_RUN" }] });
    mockCurrent(snap, makeComment("ok"), [{ code: "PERSONA_NO_EVAL_RUN" }]);
    renderPage();

    const link = await screen.findByRole("link", { name: "调整认知策略" });
    expect(link.getAttribute("href")).toBe(
      "/strategies?from=persona&guide=evaluate&period_start=2026-01-01&period_end=2026-06-30",
    );
  });

  it("无历史时默认今年年度并展示空态 + 缺账单优先引导导入", async () => {
    mockCurrent(null, null, [
      { code: "PERSONA_NO_LEDGER_DATA" },
      { code: "PERSONA_NO_EXPOSURE_DATA" },
    ]);
    renderPage();

    expect(await screen.findByText("所选时间窗口还没有可展示的画像")).toBeTruthy();
    const year = String(new Date().getFullYear());
    await waitFor(() =>
      expect(personaApi.get).toHaveBeenCalledWith({
        period_start: `${year}-01-01`,
        period_end: `${year}-12-31`,
      }),
    );
    const link = await screen.findByRole("link", { name: "去导入账单" });
    expect(link.getAttribute("href")).toBe("/import");
    expect(screen.queryByText("构建资产表")).toBeNull();
    expect(screen.queryByText("构建逐笔上下文")).toBeNull();
  });

  it("缺资产表时展示构建入口与状态回显", async () => {
    mockCurrent(null, null, [{ code: "PERSONA_NO_EXPOSURE_DATA" }]);
    assetsApi.list.mockResolvedValue({
      items: [],
      next_cursor: null,
      has_more: false,
      definition_version: "2.9",
      data_as_of: "2026-01-31",
      build: {
        state: "current",
        definition_version: "2.9",
        has_new_market_data: false,
        last_rows_written: 0,
        rows_count: 0,
        last_status: "degraded",
        last_built_through: "2026-01-31",
      },
    } as never);
    const snap = makeSnapshot({ missing: [{ code: "PERSONA_NO_EXPOSURE_DATA" }] });
    mockCurrent(snap, makeComment("disabled"), [{ code: "PERSONA_NO_EXPOSURE_DATA" }]);
    renderPage();

    expect(await screen.findByText("构建资产表")).toBeTruthy();
    await waitFor(() =>
      expect(screen.getByTestId("persona-gap-exposure-status").textContent).toContain(
        "最近构建：降级",
      ),
    );
    expect(screen.getByRole("link", { name: "查看资产详情" }).getAttribute("href")).toBe(
      "/assets",
    );
  });

  it.each([
    ["disabled", "本次重建未开启 LLM 短评", "生成短评"],
    ["not_generated", "还没有生成短评", "生成短评"],
    ["unavailable", "LLM 服务不可用", "重试生成短评"],
  ] as const)("短评状态 %s 展示降级文案并可触发 use_llm=true 重建", async (status, text, button) => {
    mockCurrent(makeSnapshot(), makeComment(status));
    renderPage();

    expect(await screen.findByText(new RegExp(text))).toBeTruthy();
    fireEvent.click(await screen.findByRole("button", { name: button }));
    await waitFor(() =>
      expect(personaApi.rebuild).toHaveBeenCalledWith(
        { period_start: "2026-01-01", period_end: "2026-06-30", use_llm: true },
        expect.any(String),
      ),
    );
  });

  it("use_llm 默认开启并记住选择；重建请求带当前值", async () => {
    mockCurrent(makeSnapshot(), makeComment("ok"));
    renderPage();

    const toggle = (await screen.findByRole("checkbox", {
      name: "重建时生成 LLM 短评",
    })) as HTMLInputElement;
    expect(toggle.checked).toBe(true);

    fireEvent.click(toggle);
    expect(toggle.checked).toBe(false);
    expect(window.localStorage.getItem("sa.persona.use_llm")).toBe("false");

    fireEvent.click(screen.getByRole("button", { name: "重建画像" }));
    await waitFor(() =>
      expect(personaApi.rebuild).toHaveBeenCalledWith(
        { period_start: "2026-01-01", period_end: "2026-06-30", use_llm: false },
        expect.any(String),
      ),
    );
  });

  it("历史年度卡片按固定顺序取前 4，超过 4 期弹窗展示全部并切换期间", async () => {
    const snap = makeSnapshot();
    mockCurrent(snap);
    const historyItems = [
      makeSnapshot({ persona_id: "h1", period_start: "2026-01-01", period_end: "2026-06-30" }),
      makeSnapshot({ persona_id: "h2", period_start: "2026-07-01", period_end: "2026-12-31", computed_at: "2026-12-21T10:00:00+08:00" }),
      makeSnapshot({ persona_id: "y", period_start: "2026-01-01", period_end: "2026-12-31", computed_at: "2026-12-22T10:00:00+08:00" }),
      makeSnapshot({ persona_id: "c1", period_start: "2026-03-01", period_end: "2026-03-31", computed_at: "2026-12-23T10:00:00+08:00" }),
      makeSnapshot({ persona_id: "c2", period_start: "2026-04-01", period_end: "2026-04-30", computed_at: "2026-12-24T10:00:00+08:00" }),
      makeSnapshot({ persona_id: "c3", period_start: "2026-05-01", period_end: "2026-05-31", computed_at: "2026-12-25T10:00:00+08:00" }),
    ];
    personaApi.history.mockResolvedValue({ items: historyItems, next_cursor: null } as never);
    renderPage();

    expect(await screen.findByTestId("persona-history-card-2026-H1")).toBeTruthy();
    expect(screen.getByTestId("persona-history-card-2026-H2")).toBeTruthy();
    expect(screen.getByTestId("persona-history-card-2026-Y")).toBeTruthy();
    expect(screen.getByTestId("persona-history-card-2026-C1")).toBeTruthy();
    expect(screen.queryByTestId("persona-history-card-2026-C2")).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "查看全部 6 期" }));
    expect(await screen.findByText("2026 年全部画像")).toBeTruthy();
    const table = screen.getByTestId("persona-history-all-table");
    expect(table.tagName).toBe("TABLE");
    expect(table.querySelectorAll("thead th")).toHaveLength(3);
    expect(table.querySelectorAll("tbody tr")).toHaveLength(6);
    expect(screen.queryByText(/· 自定义期间/)).toBeNull();
    const allButtons = screen.getAllByRole("button", { name: /自定义期间|年度|上半年|下半年/ });
    // 弹窗列出全部 6 期（含自定义期间 1/2/3）
    expect(allButtons.length).toBeGreaterThanOrEqual(6);

    fireEvent.click(screen.getAllByRole("button", { name: "自定义期间2" }).at(-1)!);
    await waitFor(() =>
      expect(personaApi.get).toHaveBeenCalledWith({
        period_start: "2026-04-01",
        period_end: "2026-04-30",
      }),
    );
  });

  it("标签按负面度着色：>0.5 红底透明度=值-0.5，<0.5 绿底透明度=0.5-值，0.5 无底色", async () => {
    const snapshot = makeSnapshot();
    snapshot.dimensions[0].main_tag = {
      code: "position_high",
      dimension: "position_level",
      label: "仓位偏高",
      definition: "期间平均仓位≥80%",
      negativity: 0.7,
    };
    snapshot.dimensions[1].main_tag = {
      code: "concentration_low",
      dimension: "concentration",
      label: "较分散",
      definition: "权益 HHI≤0.10 且 Top1≤15%",
      negativity: 0.3,
    };
    snapshot.dimensions[2].main_tag = {
      code: "industry_balanced",
      dimension: "industry_structure",
      label: "行业均衡",
      definition: "Top1 行业权重 25%~50%",
      negativity: 0.5,
    };
    mockCurrent(snapshot);
    renderPage();

    const negative = (await screen.findAllByText("仓位偏高")).find(
      (el) => el.classList.contains("persona-tag"),
    )!;
    expect(negative.classList.contains("is-negative")).toBe(true);
    expect(negative.style.getPropertyValue("--tag-alpha")).toBe("0.2");

    const positive = screen.getAllByText("较分散").find((el) => el.classList.contains("persona-tag"))!;
    expect(positive.classList.contains("is-positive")).toBe(true);
    expect(positive.style.getPropertyValue("--tag-alpha")).toBe("0.2");

    const neutral = screen.getAllByText("行业均衡").find((el) => el.classList.contains("persona-tag"))!;
    expect(neutral.classList.contains("is-negative")).toBe(false);
    expect(neutral.classList.contains("is-positive")).toBe(false);
    expect(neutral.style.getPropertyValue("--tag-alpha")).toBe("");
  });

  it("与上期对比展示同类型上一期标签变化", async () => {
    const current = makeSnapshot();
    const previous = makeSnapshot({
      persona_id: "prev",
      period_start: "2025-07-01",
      period_end: "2025-12-31",
      dimensions: makeSnapshot().dimensions.map((dim) =>
        dim.dimension === "position_level" && dim.main_tag
          ? { ...dim, main_tag: { ...dim.main_tag, label: "仓位偏高" } }
          : dim,
      ),
    });
    mockCurrent(current, makeComment("ok"));
    personaApi.history.mockResolvedValue({ items: [current, previous], next_cursor: null } as never);
    renderPage();

    expect(await screen.findByText(/上一期：2025 下半年/)).toBeTruthy();
    // 对比区域位于证据之后
    const evidence = screen.getByTestId("persona-data-evidence");
    const compare = screen.getByTestId("persona-compare");
    expect(
      evidence.compareDocumentPosition(compare) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
    const change = await screen.findByTestId("persona-change-item");
    expect(change.textContent).toContain("仓位水平");
    expect(change.textContent).toContain("仓位偏高");
    expect(change.textContent).toContain("仓位适中");
  });

  it("编辑提示词弹窗：读取通用模板、保存带 If-Match、412 冲突提示、恢复默认", async () => {
    mockCurrent(makeSnapshot(), makeComment("ok"));
    const template: PromptTemplateOut = {
      purpose: "persona",
      template_key: "comment",
      content: "默认 {{tags}}",
      default_content: "默认 {{tags}}",
      content_hash: "sha256:" + "a".repeat(64),
      is_default: true,
      variables: ["period", "tags", "sample", "evidence", "missing"],
      system_prompt: "固定系统提示词",
      max_length: 4000,
      updated_at: null,
    };
    promptApi.get.mockResolvedValue(template);
    promptApi.put.mockResolvedValue({ ...template, content: "新提示词 {{tags}}", is_default: false });
    promptApi.revert.mockResolvedValue(template);
    renderPage();

    fireEvent.click(await screen.findByRole("button", { name: "编辑提示词" }));
    await waitFor(() => expect(promptApi.get).toHaveBeenCalledWith("persona", "comment"));
    expect(await screen.findByText("固定系统提示词")).toBeTruthy();
    const textarea = screen.getByLabelText("用户提示词模板") as HTMLTextAreaElement;
    expect(textarea.readOnly).toBe(false);
    fireEvent.change(textarea, { target: { value: "新提示词 {{tags}}" } });
    expect(screen.getByText(/有未保存的修改/)).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "保存提示词" }));
    await waitFor(() =>
      expect(promptApi.put).toHaveBeenCalledWith(
        "persona",
        "comment",
        { content: "新提示词 {{tags}}" },
        template.content_hash,
      ),
    );

    // 412 冲突
    promptApi.put.mockRejectedValueOnce(
      new ApiProblemError({
        type: "about:blank",
        title: "PROMPT_TEMPLATE_CONFLICT",
        status: 412,
        detail: "conflict",
        code: "PROMPT_TEMPLATE_CONFLICT",
        user_message: "提示词刚被改过。",
        what_to_do: "刷新后重试。",
        retryable: false,
        request_id: "req_1",
      }),
    );
    fireEvent.change(textarea, { target: { value: "再次修改 {{tags}}" } });
    fireEvent.click(screen.getByRole("button", { name: "保存提示词" }));
    expect(await screen.findByText(/提示词已被其他标签页修改/)).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "恢复默认" }));
    await waitFor(() => expect(promptApi.revert).toHaveBeenCalledWith("persona", "comment"));
  });

  it("进入页面加载最近历史画像时 toast 提示期间", async () => {
    const infoSpy = vi.spyOn(toast, "info");
    mockCurrent(makeSnapshot());
    renderPage();

    expect(await screen.findByText("总体概览")).toBeTruthy();
    expect(infoSpy).toHaveBeenCalledWith("已加载了「2026 上半年」期间的人物画像");
    infoSpy.mockRestore();
  });

  it("当前期间有 missing 时重建先弹窗提醒，返回处理不重建、仍然构建才重建", async () => {
    const snap = makeSnapshot({ missing: [{ code: "PERSONA_NO_EVAL_RUN" }] });
    mockCurrent(snap, makeComment("ok"), [{ code: "PERSONA_NO_LEDGER_DATA" }]);
    renderPage();

    await screen.findByText("总体概览");
    fireEvent.click(screen.getByRole("button", { name: "重建画像" }));
    expect(await screen.findByText("当前期间存在数据缺失")).toBeTruthy();
    const back = screen.getByRole("button", { name: "返回处理" });
    expect(back.className).toContain("tw-bg-primary");
    expect(personaApi.rebuild).not.toHaveBeenCalled();

    fireEvent.click(back);
    await waitFor(() =>
      expect(screen.queryByText("当前期间存在数据缺失")).toBeNull(),
    );
    expect(personaApi.rebuild).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: "重建画像" }));
    fireEvent.click(await screen.findByRole("button", { name: "仍然构建" }));
    await waitFor(() =>
      expect(personaApi.rebuild).toHaveBeenCalledWith(
        { period_start: "2026-01-01", period_end: "2026-06-30", use_llm: true },
        expect.any(String),
      ),
    );
  });

  it("无 missing 但当前期间已有历史构建时提示覆盖，取消为主要按钮", async () => {
    const snap = makeSnapshot();
    mockCurrent(snap);
    personaApi.history.mockResolvedValue({ items: [snap], next_cursor: null } as never);
    renderPage();

    await screen.findByText("总体概览");
    fireEvent.click(screen.getByRole("button", { name: "重建画像" }));
    expect(await screen.findByText("覆盖已有人物画像")).toBeTruthy();
    const cancel = screen.getByRole("button", { name: "取消" });
    expect(cancel.className).toContain("tw-bg-primary");
    expect(personaApi.rebuild).not.toHaveBeenCalled();

    fireEvent.click(cancel);
    await waitFor(() => expect(screen.queryByText("覆盖已有人物画像")).toBeNull());

    fireEvent.click(screen.getByRole("button", { name: "重建画像" }));
    fireEvent.click(await screen.findByRole("button", { name: "覆盖" }));
    await waitFor(() =>
      expect(personaApi.rebuild).toHaveBeenCalledWith(
        { period_start: "2026-01-01", period_end: "2026-06-30", use_llm: true },
        expect.any(String),
      ),
    );
  });

  it("点击历史卡片切换到历史画像并滚动到顶部", async () => {
    const current = makeSnapshot();
    const other = makeSnapshot({
      persona_id: "h2",
      period_start: "2026-07-01",
      period_end: "2026-12-31",
      computed_at: "2026-12-21T10:00:00+08:00",
    });
    const scrollSpy = vi.spyOn(window, "scrollTo").mockImplementation(() => {});
    mockCurrent(current);
    personaApi.history.mockResolvedValue({ items: [current, other], next_cursor: null } as never);
    renderPage();

    const card = await screen.findByTestId("persona-history-card-2026-H2");
    fireEvent.click(card);
    await waitFor(() =>
      expect(personaApi.get).toHaveBeenCalledWith({
        period_start: "2026-07-01",
        period_end: "2026-12-31",
      }),
    );
    expect(scrollSpy).toHaveBeenCalledWith({ top: 0, behavior: "smooth" });
    scrollSpy.mockRestore();
  });

  it("指定画像对比：先选年度再选年度内画像，展示标签变化并提示年度归属口径", async () => {
    const current = makeSnapshot();
    const target = makeSnapshot({
      persona_id: "target",
      period_start: "2026-07-01",
      period_end: "2026-12-31",
      computed_at: "2026-12-21T10:00:00+08:00",
      dimensions: makeSnapshot().dimensions.map((dim) =>
        dim.dimension === "position_level" && dim.main_tag
          ? { ...dim, main_tag: { ...dim.main_tag, label: "仓位偏高" } }
          : dim,
      ),
    });
    mockCurrent(current);
    personaApi.history.mockResolvedValue({ items: [current, target], next_cursor: null } as never);
    renderPage();

    fireEvent.click(await screen.findByRole("button", { name: "指定画像对比" }));
    expect(await screen.findByTestId("persona-custom-compare-dialog")).toBeTruthy();
    expect(screen.getByText("以期间结束时间分类到指定年度")).toBeTruthy();

    fireEvent.change(screen.getByLabelText("年度"), { target: { value: "2026" } });
    const slotSelect = screen.getByLabelText("画像历史") as HTMLSelectElement;
    expect(Array.from(slotSelect.options).some((o) => o.value === "2026-H2")).toBe(true);
    expect(Array.from(slotSelect.options).some((o) => o.value === "2026-H1")).toBe(false);

    fireEvent.change(slotSelect, { target: { value: "2026-H2" } });
    const change = await screen.findByTestId("persona-custom-change-item");
    expect(change.textContent).toContain("仓位水平");
    expect(change.textContent).toContain("仓位适中");
    expect(change.textContent).toContain("仓位偏高");
  });
});
