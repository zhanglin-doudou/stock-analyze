import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { PatToken, SectorCatalogPage, SettingsOut } from "@sa/api-client";
import { Settings } from "./Settings";
import { api } from "../client";
import { clearSession, saveTokens } from "../store/session";
import { Toaster, toast } from "../ui/Toast";

vi.mock("../client", () => ({
  api: {
    auth: {
      me: vi.fn(),
      updateMe: vi.fn(),
      logout: vi.fn(),
    },
    tokens: {
      list: vi.fn(),
      create: vi.fn(),
      revoke: vi.fn(),
    },
    settings: {
      get: vi.fn(),
      patch: vi.fn(),
      putBenchmark: vi.fn(),
      rebuildTradeFlags: vi.fn(),
      resetBillData: vi.fn(),
    },
    benchmarks: {
      search: vi.fn(),
    },
    jobs: {
      get: vi.fn(),
    },
    sectors: {
      list: vi.fn(),
      overview: vi.fn(),
    },
  },
}));

const getMe = vi.mocked(api.auth.me);
const updateMe = vi.mocked(api.auth.updateMe);
const listTokens = vi.mocked(api.tokens.list);
const getSettings = vi.mocked(api.settings.get);
const patchSettings = vi.mocked(api.settings.patch);
const rebuildTradeFlags = vi.mocked(api.settings.rebuildTradeFlags);
const resetBillData = vi.mocked(api.settings.resetBillData);
const putBenchmark = vi.mocked(api.settings.putBenchmark);
const searchBenchmarks = vi.mocked(api.benchmarks.search);
const getJob = vi.mocked(api.jobs.get);
const listSectors = vi.mocked(api.sectors.list);

function makeToken(): PatToken {
  return {
    token_id: "pat_1",
    name: "本地脚本",
    prefix: "pat_abcd",
    scopes: ["read"],
    expires_at: "2026-12-31T00:00:00Z",
    created_at: "2026-10-01T00:00:00Z",
    last_used_at: null,
    revoked_at: null,
  };
}

function makeSettings(overrides: DeepPartial<SettingsOut> = {}): SettingsOut {
  const base: SettingsOut = {
    version: 2,
    updated_at: "2026-11-13T00:00:00Z",
    appearance: { theme: "light", density: "cozy", trend: "red-up" },
    bill_flags: {
      near_equal_tolerance_pct: "1.00%",
      chase_margin_pct: "1.00%",
      stop_loss_margin_pct: "1.00%",
      short_term_margin_pct: "5.00%",
      window_trading_days: "5",
      flags_hash: "c425bc5b871f59f5",
      is_default: true,
    },
    market_sessions: {
      sessions: [
        { open: "09:30", close: "11:30" },
        { open: "13:00", close: "15:00" },
      ],
      data_ready_after: "16:30",
      session_notice_enabled: true,
      timezone: "Asia/Shanghai",
    },
    concept_filters: { mode: "off", excluded: [] },
    report_auto: { monthly_enabled: false, annual_enabled: false },
    llm: {
      provider: "",
      model: "",
      enabled: true,
      default_provider: "zhipu",
      default_model: "glm-4.7-flash",
      providers: [
        { id: "zhipu", name: "智谱", available: true, models: ["glm-4.7-flash", "glm-4-flash"] },
        {
          id: "xiaomi",
          name: "小米",
          available: false,
          models: ["mimo-v2.6-flash", "mimo-v2.6-pro"],
        },
      ],
    },
    benchmark: {
      benchmark_id: "hs300_tr",
      display_name: "沪深300（全收益代理）",
      kind: "index",
      return_basis: "price_proxy",
      price_precision: 2,
      status: "ok",
      source: "default",
      last_available_date: "2026-09-30",
      unavailable_reason: null,
      coverage_pct: 100,
      window: 200,
    },
    privacy_flags: {},
  };
  return {
    ...base,
    ...overrides,
    bill_flags: { ...base.bill_flags, ...overrides.bill_flags },
    market_sessions: { ...base.market_sessions, ...overrides.market_sessions },
    concept_filters: { ...base.concept_filters, ...overrides.concept_filters },
    appearance: { ...base.appearance, ...overrides.appearance },
    report_auto: { ...base.report_auto, ...overrides.report_auto },
    llm: { ...base.llm, ...overrides.llm },
    benchmark: { ...base.benchmark, ...overrides.benchmark },
  };
}

type DeepPartial<T> = {
  [K in keyof T]?: T[K] extends object ? Partial<T[K]> : T[K];
};

function emptyCatalog(): SectorCatalogPage {
  return {
    as_of: "2026-11-13",
    taxonomy: "concept",
    catalog_version: null,
    sector_data_state: "current",
    items: [],
    next_cursor: null,
    has_more: false,
    missing: [],
  };
}

beforeEach(() => {
  vi.clearAllMocks();
  window.localStorage.clear();
  document.documentElement.removeAttribute("data-theme");
  document.documentElement.removeAttribute("data-density");
  document.documentElement.removeAttribute("data-trend");
  listTokens.mockResolvedValue({ items: [makeToken()], total: 1 });
  listSectors.mockResolvedValue(emptyCatalog());
  getMe.mockResolvedValue({
    user: {
      id: "018f6b1c-7d2e-7a4b-9c3f-0a1b2c3d4e5f",
      email: "profile@example.com",
      role: "user",
      email_verified: true,
      created_at: "2026-11-01T00:00:00Z",
      display_name: null,
      last_login_at: "2026-12-01T08:30:00Z",
    },
    settings: {},
  });
  updateMe.mockResolvedValue({
    id: "018f6b1c-7d2e-7a4b-9c3f-0a1b2c3d4e5f",
    email: "profile@example.com",
    role: "user",
    email_verified: true,
    created_at: "2026-11-01T00:00:00Z",
    display_name: "复盘者",
    last_login_at: "2026-12-01T08:30:00Z",
  });
});

afterEach(() => {
  cleanup();
  clearSession();
  vi.unstubAllGlobals();
  window.localStorage.clear();
  document.documentElement.removeAttribute("data-theme");
  document.documentElement.removeAttribute("data-density");
  document.documentElement.removeAttribute("data-trend");
});

describe("Settings（Phase 3）", () => {
  it("展示外观偏好并可切换密度/涨跌色（立即写根属性 + localStorage）", async () => {
    render(<Settings />);

    expect(screen.getByRole("heading", { name: "设置" })).toBeTruthy();
    const densityGroup = screen.getByRole("group", { name: "表格密度" });
    expect(densityGroup).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "紧凑" }));
    expect(document.documentElement.dataset.density).toBe("compact");
    expect(window.localStorage.getItem("sa.density")).toBe("compact");

    fireEvent.click(screen.getByRole("button", { name: "绿涨红跌" }));
    expect(document.documentElement.dataset.trend).toBe("green-up");
    expect(window.localStorage.getItem("sa.trend")).toBe("green-up");

    fireEvent.click(screen.getByRole("button", { name: "深色" }));
    expect(document.documentElement.dataset.theme).toBe("dark");
    expect(window.localStorage.getItem("sa.theme")).toBe("dark");
  });

  it("支持跟随系统：持久化 system，根属性写系统解析后的主题", () => {
    vi.stubGlobal("matchMedia", (query: string) => ({
      matches: true,
      media: query,
      onchange: null,
      addListener: () => undefined,
      removeListener: () => undefined,
      addEventListener: () => undefined,
      removeEventListener: () => undefined,
      dispatchEvent: () => false,
    }));
    render(<Settings />);

    fireEvent.click(screen.getByRole("button", { name: "跟随系统" }));
    expect(window.localStorage.getItem("sa.theme")).toBe("system");
    expect(document.documentElement.dataset.theme).toBe("dark");
  });

  it("渲染 PAT 列表并保留撤销入口", async () => {
    render(<Settings />);
    await waitFor(() => expect(listTokens).toHaveBeenCalled());
    expect(await screen.findByText("本地脚本")).toBeTruthy();
    expect(screen.getByText("pat_abcd")).toBeTruthy();
    expect(screen.getByRole("button", { name: "撤销" })).toBeTruthy();
  });

  it("未登录不请求云端配置，只渲染外观与 PAT", async () => {
    render(<Settings />);
    await waitFor(() => expect(listTokens).toHaveBeenCalled());
    expect(getSettings).not.toHaveBeenCalled();
    expect(getMe).not.toHaveBeenCalled();
    expect(screen.queryByRole("heading", { name: "账单旗标阈值" })).toBeNull();
  });
});

describe("Settings（个人信息，API-005/121）", () => {
  beforeEach(() => {
    saveTokens({ access_token: "access-token" });
    getSettings.mockResolvedValue({ settings: makeSettings(), etag: 'W/"2"', notModified: false } as never);
  });

  it("展示邮箱与上次登录时间，并带退出登录入口", async () => {
    render(<Settings />);

    expect(await screen.findByText("profile@example.com")).toBeTruthy();
    expect(screen.getByText(/2026-12-01/)).toBeTruthy();
    expect(screen.getByRole("button", { name: "退出登录" })).toBeTruthy();
  });

  it("修改昵称后调用 API-121 保存并回填", async () => {
    render(<Settings />);
    await screen.findByText("profile@example.com");

    fireEvent.change(screen.getByLabelText("昵称"), { target: { value: "复盘者" } });
    fireEvent.click(screen.getByRole("button", { name: "保存昵称" }));

    await waitFor(() =>
      expect(updateMe).toHaveBeenCalledWith({ display_name: "复盘者" }),
    );
    await waitFor(() =>
      expect((screen.getByLabelText("昵称") as HTMLInputElement).value).toBe("复盘者"),
    );
  });

  it("昵称保存成功时给出成功 toast", async () => {
    toast.clear();
    render(
      <>
        <Settings />
        <Toaster />
      </>,
    );
    await screen.findByText("profile@example.com");

    fireEvent.change(screen.getByLabelText("昵称"), { target: { value: "复盘者" } });
    fireEvent.click(screen.getByRole("button", { name: "保存昵称" }));

    expect(await screen.findByText("昵称已保存。")).toBeTruthy();
  });
});

describe("Settings（偏好四组，API-055/096）", () => {
  beforeEach(() => {
    saveTokens({ access_token: "access-token" });
    getSettings.mockResolvedValue({ settings: makeSettings(), etag: 'W/"2"', notModified: false } as never);
  });

  it("登录后从云端回填四组表单", async () => {
    render(<Settings />);

    expect(await screen.findByRole("heading", { name: "账单旗标阈值" })).toBeTruthy();
    expect(screen.getByRole("heading", { name: /行情时段/ })).toBeTruthy();
    expect(screen.getByRole("heading", { name: "概念板块过滤" })).toBeTruthy();
    expect((screen.getByLabelText("追高阈值") as HTMLInputElement).value).toBe("1.00%");
    expect((screen.getByLabelText("取窗交易日数") as HTMLSelectElement).value).toBe("5");
    expect(screen.getByText("当前为默认阈值")).toBeTruthy();
  });

  it("服务端返回缺 report_auto 的旧缓存体（304 旧响应）时不崩，按关闭渲染", async () => {
    const stale = makeSettings();
    delete (stale as { report_auto?: unknown }).report_auto;
    getSettings.mockResolvedValue({ settings: stale, etag: 'W/"16"', notModified: false } as never);

    render(<Settings />);

    expect(await screen.findByRole("heading", { name: "自动报告" })).toBeTruthy();
    expect(screen.queryByText("UNEXPECTED_ERROR")).toBeNull();
    expect((screen.getByLabelText("自动生成月报") as HTMLInputElement).checked).toBe(false);
  });

  it("只提交脏字段（阈值）并在非默认时提示重建账单旗标", async () => {
    const next = makeSettings({
      version: 3,
      bill_flags: { chase_margin_pct: "2.00%", flags_hash: "newhash000000000", is_default: false },
    });
    patchSettings.mockResolvedValue({ settings: next, etag: 'W/"3"' } as never);

    render(<Settings />);
    await screen.findByRole("heading", { name: "账单旗标阈值" });

    fireEvent.change(screen.getByLabelText("追高阈值"), { target: { value: "2.00%" } });
    fireEvent.click(screen.getByRole("button", { name: "保存阈值" }));

    await waitFor(() => expect(patchSettings).toHaveBeenCalledTimes(1));
    expect(patchSettings).toHaveBeenCalledWith(
      { bill_flags: { chase_margin_pct: "2.00%" } },
      { version: 2, idempotencyKey: expect.any(String) },
    );
    expect(await screen.findByRole("status")).toBeTruthy();
    expect(screen.getByText("需重建账单旗标")).toBeTruthy();
    expect(screen.getByText(/配置指纹 newhash000000000/)).toBeTruthy();
  });

  it("窗口用下拉框，保存时发字符串窗口值", async () => {
    patchSettings.mockResolvedValue({
      settings: makeSettings({
        version: 3,
        bill_flags: { window_trading_days: "10", is_default: false },
      }),
      etag: 'W/"3"',
    } as never);

    render(<Settings />);
    await screen.findByRole("heading", { name: "账单旗标阈值" });

    fireEvent.change(screen.getByLabelText("取窗交易日数"), { target: { value: "10" } });
    fireEvent.click(screen.getByRole("button", { name: "保存阈值" }));

    await waitFor(() => expect(patchSettings).toHaveBeenCalled());
    expect(patchSettings).toHaveBeenCalledWith(
      { bill_flags: { window_trading_days: "10" } },
      expect.objectContaining({ version: 2 }),
    );
  });

  it("行情时段只提交改动的就绪时间，并做前端交叉校验", async () => {
    patchSettings.mockResolvedValue({
      settings: makeSettings({
        version: 3,
        market_sessions: { data_ready_after: "17:00" },
      }),
      etag: 'W/"3"',
    } as never);

    render(<Settings />);
    await screen.findByRole("heading", { name: /行情时段/ });

    fireEvent.change(screen.getByLabelText("盘后就绪时间"), { target: { value: "09:00" } });
    expect(screen.getByText("盘后就绪时间不能早于收盘时间")).toBeTruthy();
    expect((screen.getByRole("button", { name: "保存时段" }) as HTMLButtonElement).disabled).toBe(true);

    fireEvent.change(screen.getByLabelText("盘后就绪时间"), { target: { value: "17:00" } });
    fireEvent.click(screen.getByRole("button", { name: "保存时段" }));

    await waitFor(() => expect(patchSettings).toHaveBeenCalled());
    expect(patchSettings).toHaveBeenCalledWith(
      { market_sessions: { data_ready_after: "17:00" } },
      expect.objectContaining({ version: 2 }),
    );
  });

  it("自动报告开关保存 report_auto 组", async () => {
    patchSettings.mockResolvedValue({
      settings: makeSettings({
        version: 3,
        report_auto: { monthly_enabled: true, annual_enabled: false },
      }),
      etag: 'W/"3"',
    } as never);

    render(<Settings />);
    await screen.findByRole("heading", { name: "自动报告" });

    fireEvent.click(screen.getByLabelText("自动生成月报"));
    fireEvent.click(screen.getByRole("button", { name: "保存自动报告" }));

    await waitFor(() => expect(patchSettings).toHaveBeenCalled());
    expect(patchSettings).toHaveBeenCalledWith(
      { report_auto: { monthly_enabled: true, annual_enabled: false } },
      expect.objectContaining({ version: 2 }),
    );
  });

  it("概念过滤：数组发全量，失效项标记目录中未找到", async () => {
    getSettings.mockResolvedValue({
      settings: makeSettings({
        concept_filters: {
          mode: "hide",
          excluded: [
            { code: "BK0001", name: "旧概念", resolved: false },
            { code: "BK0002", name: "在册概念", resolved: true },
          ],
        },
      }),
      etag: 'W/"2"',
      notModified: false,
    } as never);
    listSectors.mockResolvedValue({
      ...emptyCatalog(),
      items: [
        {
          sector_code: "BK0003",
          sector_name: "新概念",
          taxonomy: "concept",
          level: 1,
          parent_code: null,
          path: [],
          member_count: 10,
          source: "em",
          classification_version: "v1",
          is_active: true,
        },
      ],
    } as never);
    patchSettings.mockResolvedValue({
      settings: makeSettings({
        version: 3,
        concept_filters: {
          mode: "hide",
          excluded: [
            { code: "BK0001", name: "旧概念", resolved: false },
            { code: "BK0002", name: "在册概念", resolved: true },
            { code: "BK0003", name: "新概念", resolved: true },
          ],
        },
      }),
      etag: 'W/"3"',
    } as never);

    render(<Settings />);
    await screen.findByRole("heading", { name: "概念板块过滤" });
    expect(screen.getByText("目录中未找到")).toBeTruthy();

    fireEvent.click(await screen.findByLabelText(/新概念/));
    fireEvent.click(screen.getByRole("button", { name: "保存过滤" }));

    await waitFor(() => expect(patchSettings).toHaveBeenCalled());
    expect(patchSettings).toHaveBeenCalledWith(
      {
        concept_filters: {
          excluded: [
            { code: "BK0001", name: "旧概念" },
            { code: "BK0002", name: "在册概念" },
            { code: "BK0003", name: "新概念" },
          ],
        },
      },
      expect.objectContaining({ version: 2 }),
    );
  });

  it("恢复默认用 null 让后端回填默认值", async () => {
    patchSettings.mockResolvedValue({
      settings: makeSettings({ version: 3 }),
      etag: 'W/"3"',
    } as never);

    render(<Settings />);
    await screen.findByRole("heading", { name: "账单旗标阈值" });

    const resetButtons = screen.getAllByRole("button", { name: "恢复默认" });
    fireEvent.click(resetButtons[0] as HTMLButtonElement);

    await waitFor(() => expect(patchSettings).toHaveBeenCalled());
    expect(patchSettings).toHaveBeenCalledWith(
      {
        bill_flags: {
          near_equal_tolerance_pct: null,
          chase_margin_pct: null,
          stop_loss_margin_pct: null,
          short_term_margin_pct: null,
          window_trading_days: null,
        },
      },
      expect.objectContaining({ version: 2 }),
    );
  });

  it("409 冲突时重取版本并重试一次", async () => {
    const { ApiProblemError } = await import("@sa/api-client");
    patchSettings.mockRejectedValueOnce(
      new ApiProblemError({
        type: "about:blank",
        title: "Conflict",
        status: 409,
        detail: "",
        code: "VERSION_CONFLICT",
        user_message: "版本冲突",
        what_to_do: "重试",
        retryable: false,
        request_id: "",
      }),
    );
    getSettings
      .mockResolvedValueOnce({ settings: makeSettings(), etag: 'W/"2"', notModified: false } as never)
      .mockResolvedValueOnce({
        settings: makeSettings({ version: 4 }),
        etag: 'W/"4"',
        notModified: false,
      } as never);
    patchSettings.mockResolvedValueOnce({
      settings: makeSettings({ version: 5, bill_flags: { chase_margin_pct: "3.00%" } }),
      etag: 'W/"5"',
    } as never);

    render(<Settings />);
    await screen.findByRole("heading", { name: "账单旗标阈值" });
    fireEvent.change(screen.getByLabelText("追高阈值"), { target: { value: "3.00%" } });
    fireEvent.click(screen.getByRole("button", { name: "保存阈值" }));

    await waitFor(() => expect(patchSettings).toHaveBeenCalledTimes(2));
    expect(patchSettings).toHaveBeenLastCalledWith(
      { bill_flags: { chase_margin_pct: "3.00%" } },
      expect.objectContaining({ version: 4 }),
    );
  });

  it("「立即重算」调用 API-097 并轮询到成功后刷新设置", async () => {
    rebuildTradeFlags.mockResolvedValue({
      job_id: "job_rebuild",
      type: "rebuild_trade_flags",
      status: "pending",
      links: {
        self: "/api/v1/jobs/job_rebuild",
        events: "/api/v1/jobs/job_rebuild/events",
      },
    } as never);
    getJob.mockResolvedValue({
      job_id: "job_rebuild",
      type: "rebuild_trade_flags",
      status: "succeeded",
      progress: 100,
      stage: "done",
      error: null,
    } as never);

    render(<Settings />);
    await screen.findByRole("heading", { name: "账单旗标阈值" });

    fireEvent.click(screen.getByTestId("settings-rebuild"));

    await waitFor(() =>
      expect(rebuildTradeFlags).toHaveBeenCalledWith(
        { scope: "all", mode: "full" },
        expect.any(String),
      ),
    );
    expect(await screen.findByTestId("settings-rebuild-done")).toBeTruthy();
    await waitFor(() => expect(getSettings).toHaveBeenCalledTimes(2));
  });
});

describe("Settings（重置账单数据，API-110）", () => {
  beforeEach(() => {
    saveTokens({ access_token: "access-token" });
    getSettings.mockResolvedValue({
      settings: makeSettings(),
      etag: 'W/"2"',
      notModified: false,
    } as never);
  });

  it("二次确认前禁用提交，确认后调用并展示删除行数", async () => {
    resetBillData.mockResolvedValue({ deleted: { trade: 3 }, total: 3 });

    render(<Settings />);
    await screen.findByRole("heading", { name: "账单旗标阈值" });

    fireEvent.click(screen.getByTestId("settings-reset"));
    const confirm = screen.getByTestId("settings-reset-confirm") as HTMLButtonElement;
    expect(confirm.disabled).toBe(true);

    fireEvent.change(screen.getByLabelText("输入「重置」确认"), { target: { value: "重置" } });
    expect(confirm.disabled).toBe(false);
    fireEvent.click(confirm);

    await waitFor(() => expect(resetBillData).toHaveBeenCalledTimes(1));
    expect(await screen.findByTestId("settings-reset-done")).toBeTruthy();
    expect(screen.getByText("已删除 3 行账单数据。")).toBeTruthy();
  });
});

describe("Settings（助手模型，2026-11-22）", () => {
  beforeEach(() => {
    saveTokens({ access_token: "access-token" });
    getSettings.mockResolvedValue({
      settings: makeSettings(),
      etag: 'W/"2"',
      notModified: false,
    } as never);
  });

  it("渲染模型目录：缺 key 的供应商不可选，选择后成对提交 provider/model", async () => {
    patchSettings.mockResolvedValue({
      settings: makeSettings({ version: 3, llm: { provider: "zhipu", model: "glm-4-flash" } }),
      etag: 'W/"3"',
    } as never);

    render(<Settings />);
    await screen.findByRole("heading", { name: "助手模型" });

    const providerSelect = screen.getByLabelText("供应商") as HTMLSelectElement;
    expect(providerSelect.value).toBe("");
    const xiaomi = within(providerSelect).getByRole("option", { name: /小米/ }) as HTMLOptionElement;
    expect(xiaomi.disabled).toBe(true);

    fireEvent.change(providerSelect, { target: { value: "zhipu" } });
    const modelSelect = screen.getByLabelText("模型") as HTMLSelectElement;
    expect(modelSelect.value).toBe("glm-4.7-flash");
    fireEvent.change(modelSelect, { target: { value: "glm-4-flash" } });

    fireEvent.click(screen.getByRole("button", { name: "保存模型" }));
    await waitFor(() => expect(patchSettings).toHaveBeenCalledTimes(1));
    expect(patchSettings).toHaveBeenCalledWith(
      { llm: { provider: "zhipu", model: "glm-4-flash" } },
      expect.objectContaining({ version: 2 }),
    );
    expect(await screen.findByText("保存后使用 zhipu · glm-4-flash")).toBeTruthy();
  });

  it("恢复默认发 null 对，让后端删键回到部署默认", async () => {
    patchSettings.mockResolvedValue({
      settings: makeSettings({ version: 3 }),
      etag: 'W/"3"',
    } as never);

    render(<Settings />);
    const heading = await screen.findByRole("heading", { name: "助手模型" });
    const card = heading.closest("section") as HTMLElement;
    expect(within(card).getAllByText(/glm-4.7-flash/).length).toBeGreaterThan(0);

    fireEvent.click(within(card).getByRole("button", { name: "恢复默认" }));
    await waitFor(() => expect(patchSettings).toHaveBeenCalledTimes(1));
    expect(patchSettings).toHaveBeenCalledWith(
      { llm: { provider: null, model: null } },
      expect.objectContaining({ version: 2 }),
    );
  });
});

describe("Settings（行情时段与基准，API-163 / API-056）", () => {
  beforeEach(() => {
    saveTokens({ access_token: "access-token" });
    getSettings.mockResolvedValue({
      settings: makeSettings(),
      etag: 'W/"2"',
      notModified: false,
    } as never);
  });

  it("搜索结果显示 idx:/etf: 类型与名称；只有可用标的能设为基准", async () => {
    searchBenchmarks.mockResolvedValue({
      status: "ok",
      degraded: false,
      catalog_as_of: "2026-12-19",
      items: [
        {
          instrument_id: "idx:000300",
          display_name: "沪深300",
          kind: "index",
          return_basis: "price",
          price_precision: 2,
          status: "ok",
          coverage_pct: 100,
          unavailable_reason: null,
        },
        {
          instrument_id: "etf:510300",
          display_name: "沪深300ETF",
          kind: "etf",
          return_basis: "price",
          price_precision: 3,
          status: "unavailable",
          coverage_pct: 40,
          unavailable_reason: "insufficient_history",
        },
      ],
    });

    render(<Settings />);
    await screen.findByRole("heading", { name: /行情时段/ });
    fireEvent.change(screen.getByLabelText("搜索基准标的"), {
      target: { value: "沪深300" },
    });

    const results = await screen.findByTestId("settings-benchmark-results");
    expect(results.textContent).toContain("idx:");
    expect(results.textContent).toContain("etf:");
    expect(results.textContent).toContain("沪深300");
    expect(results.textContent).toContain("指数");
    expect(results.textContent).toContain("ETF");

    const buttons = within(results).getAllByRole("button", { name: "设为基准" });
    expect((buttons[0] as HTMLButtonElement).disabled).toBe(false);
    expect((buttons[1] as HTMLButtonElement).disabled).toBe(true);
    expect(results.textContent).toContain("数据不可用");
  });

  it("保存基准使用 If-Match 版本；成功后回填并失效相关缓存", async () => {
    searchBenchmarks.mockResolvedValue({
      status: "ok",
      degraded: false,
      catalog_as_of: "2026-12-19",
      items: [
        {
          instrument_id: "idx:000300",
          display_name: "沪深300",
          kind: "index",
          return_basis: "price",
          price_precision: 2,
          status: "ok",
          coverage_pct: 100,
          unavailable_reason: null,
        },
      ],
    });
    putBenchmark.mockResolvedValue({
      settings: makeSettings({
        version: 3,
        benchmark: {
          benchmark_id: "idx:000300",
          display_name: "沪深300",
          kind: "index",
          return_basis: "price",
          price_precision: 2,
          status: "ok",
          source: "user",
          last_available_date: "2026-12-19",
          unavailable_reason: null,
          coverage_pct: 100,
          window: 200,
        },
      }),
      etag: 'W/"3"',
      changed: true,
    } as never);

    render(<Settings />);
    await screen.findByRole("heading", { name: /行情时段/ });
    fireEvent.change(screen.getByLabelText("搜索基准标的"), {
      target: { value: "000300" },
    });
    const results = await screen.findByTestId("settings-benchmark-results");
    fireEvent.click(within(results).getByRole("button", { name: "设为基准" }));
    fireEvent.click(screen.getByTestId("settings-benchmark-confirm"));

    await waitFor(() =>
      expect(putBenchmark).toHaveBeenCalledWith(
        { benchmark_id: "idx:000300", window: 200 },
        expect.objectContaining({ version: 2 }),
      ),
    );
    await waitFor(() =>
      expect(screen.getByTestId("settings-benchmark").textContent).toContain("我的设置"),
    );
  });

  it("恢复系统默认发送 benchmark_id=null，并展示 source=default", async () => {
    putBenchmark.mockResolvedValue({
      settings: makeSettings({
        version: 3,
        benchmark: {
          benchmark_id: "hs300_tr",
          display_name: "沪深300（默认）",
          source: "default",
          status: "ok",
        },
      }),
      etag: 'W/"3"',
      changed: true,
    } as never);

    render(<Settings />);
    await screen.findByRole("heading", { name: /行情时段/ });
    fireEvent.click(screen.getByTestId("settings-benchmark-reset"));
    fireEvent.click(screen.getByTestId("settings-benchmark-confirm"));

    await waitFor(() =>
      expect(putBenchmark).toHaveBeenCalledWith(
        { benchmark_id: null, window: 200 },
        expect.objectContaining({ version: 2 }),
      ),
    );
    await waitFor(() => {
      const text = screen.getByTestId("settings-benchmark").textContent ?? "";
      expect(text).toContain("系统默认");
      expect(text).toContain("沪深300（默认）");
    });
  });

  it("409 版本冲突展示冲突提示并刷新设置", async () => {
    const { ApiProblemError } = await import("@sa/api-client");
    searchBenchmarks.mockResolvedValue({
      status: "ok",
      degraded: false,
      catalog_as_of: "2026-12-19",
      items: [
        {
          instrument_id: "idx:000300",
          display_name: "沪深300",
          kind: "index",
          return_basis: "price",
          price_precision: 2,
          status: "ok",
          coverage_pct: 100,
          unavailable_reason: null,
        },
      ],
    });
    putBenchmark.mockRejectedValueOnce(
      new ApiProblemError({
        type: "about:blank",
        title: "Conflict",
        status: 409,
        detail: "",
        code: "VERSION_CONFLICT",
        user_message: "这条数据刚被改过。",
        what_to_do: "重新获取最新版本后再提交。",
        retryable: false,
        request_id: "",
      }),
    );
    getSettings.mockResolvedValue({
      settings: makeSettings({ version: 7 }),
      etag: 'W/"7"',
      notModified: false,
    } as never);

    render(<Settings />);
    await screen.findByRole("heading", { name: /行情时段/ });
    fireEvent.change(screen.getByLabelText("搜索基准标的"), {
      target: { value: "000300" },
    });
    const results = await screen.findByTestId("settings-benchmark-results");
    fireEvent.click(within(results).getByRole("button", { name: "设为基准" }));
    fireEvent.click(screen.getByTestId("settings-benchmark-confirm"));

    const error = await screen.findByTestId("settings-benchmark-error");
    expect(error.textContent).toContain("版本冲突");
    expect(error.textContent).toContain("这条数据刚被改过。");
    await waitFor(() => expect(getSettings.mock.calls.length).toBeGreaterThan(1));
  });

  it("目录未同步时给出目录状态提示，不误报“全部不存在”", async () => {
    searchBenchmarks.mockResolvedValue({
      status: "catalog_missing",
      degraded: true,
      catalog_as_of: null,
      items: [],
    });

    render(<Settings />);
    await screen.findByRole("heading", { name: /行情时段/ });
    fireEvent.change(screen.getByLabelText("搜索基准标的"), {
      target: { value: "沪深300" },
    });

    expect((await screen.findByTestId("settings-benchmark-catalog")).textContent).toContain(
      "证券目录未同步",
    );
    expect((await screen.findByTestId("settings-benchmark-empty")).textContent).toContain(
      "未找到匹配",
    );
  });
});
