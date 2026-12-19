import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import type {
  ImportBatch,
  ImportTemplateOut,
  JobAccepted,
  JobEvent,
  Preview,
  RevokeResult,
} from "@sa/api-client";
import { Import, templateChoiceForBroker } from "./Import";
import { api } from "../client";

vi.mock("../client", () => ({
  api: {
    imports: {
      preview: vi.fn(),
      commit: vi.fn(),
      getBatch: vi.fn(),
      revoke: vi.fn(),
      listTemplates: vi.fn().mockResolvedValue({
        items: [],
        system: [],
        next_cursor: null,
        has_more: false,
      }),
    },
    jobs: {
      events: vi.fn(async function* (): AsyncGenerator<JobEvent, void, void> {
        yield { id: "1", event: "done", data: { job_id: "job_1", status: "succeeded", result_ref: null } };
      }),
    },
  },
}));

const preview = vi.mocked(api.imports.preview);
const commit = vi.mocked(api.imports.commit);
const getBatch = vi.mocked(api.imports.getBatch);
const revoke = vi.mocked(api.imports.revoke);

function makePreview(): Preview {
  return {
    preview_id: "prv_1",
    file: { name: "huatai_2024.xlsx", sha256: "a".repeat(64), bytes: 2048 },
    columns: [
      {
        index: 1,
        name: "成交日期",
        sample: ["2024-01-02"],
        suggested_field: "trade_date",
        confidence: 0.99,
      },
    ],
    date_format: "YYYY-MM-DD",
    warnings: [],
    estimated: { parsed: 328, inserted: 326, skipped: 0, quarantined: 2, discarded: 0, estimated_available: true },
    cash_balance_available: true,
    can_commit: true,
    expires_at: "2026-10-21T01:00:00Z",
    broker: "huatai",
    stage: "ready",
    discarded_count: 0,
    mapping_version: 1,
    requires_reimport_ack: false,
  };
}

function makeBatch(overrides: Partial<ImportBatch> = {}): ImportBatch {
  return {
    batch_id: "bat_1",
    status: "succeeded",
    mode: "full",
    broker: "huatai",
    file_name: "huatai_2024.xlsx",
    counts: { parsed: 328, inserted: 326, skipped: 0, quarantined: 2, discarded: 0 },
    filled_count: 0,
    warnings: [],
    assumptions: {},
    created_at: "2026-10-21T00:00:00Z",
    finished_at: "2026-10-21T00:00:05Z",
    revoked_at: null,
    can_revoke: true,
    mapping_source: "manual",
    ...overrides,
  };
}

const acceptedJob: JobAccepted = {
  job_id: "job_1",
  type: "import_commit",
  status: "pending",
  batch_id: "bat_1",
  links: { self: "/api/v1/jobs/job_1", events: "/api/v1/jobs/job_1/events" },
};

function revokeResult(): RevokeResult {
  return {
    batch_id: "bat_1",
    status: "revoked",
    reverted: { inserted: 326, updated: 0 },
    revoked_at: "2026-10-21T00:01:00Z",
  };
}

function renderPage(): ReturnType<typeof render> {
  return render(
    <MemoryRouter initialEntries={["/import"]}>
      <Import />
    </MemoryRouter>,
  );
}

async function uploadAndCommit(): Promise<void> {
  const input = document.querySelector('input[type="file"]');
  if (!(input instanceof HTMLInputElement)) throw new Error("找不到文件输入框");
  fireEvent.change(input, { target: { files: [new File(["x"], "huatai_2024.xlsx")] } });
  fireEvent.click(await screen.findByRole("button", { name: "确认导入" }));
}

beforeEach(() => {
  vi.clearAllMocks();
  preview.mockResolvedValue(makePreview());
  commit.mockResolvedValue(acceptedJob);
  getBatch.mockResolvedValue(makeBatch());
  revoke.mockResolvedValue(revokeResult());
});

afterEach(cleanup);

describe("Import 导入页结果区", () => {
  it("底部挂载账单导入指南，默认折叠且不影响上传区", () => {
    renderPage();
    const toggle = screen.getByRole("button", { name: /账单导入指南/ });
    expect(toggle.getAttribute("aria-expanded")).toBe("false");
    expect(screen.queryByRole("table")).toBeNull();
    // 上传步骤仍在，指南只挂载在页面主体之后。
    expect(screen.getByText("1 · 上传")).toBeTruthy();
  });

  it("任务成功后展示批次号/插入行数/隔离数，并提供「查看批次」「撤销本次导入」入口", async () => {
    renderPage();
    await uploadAndCommit();

    // 任务 done 事件后拉批次详情
    expect(await screen.findByText(/插入 326 行/)).toBeTruthy();
    expect(screen.getByText("bat_1")).toBeTruthy();
    expect(screen.getByText(/隔离 2 行/)).toBeTruthy();
    expect(getBatch).toHaveBeenCalledWith("bat_1");

    const link = screen.getByRole("link", { name: "查看批次" });
    expect(link.getAttribute("href")).toBe("/imports?batch=bat_1");
    expect(screen.getByRole("button", { name: "撤销本次导入" })).toBeTruthy();
    // Period2-02：导入成功后后台自动建回合，结果区给出回合查询入口。
    expect(screen.getByRole("link", { name: "查看回合" }).getAttribute("href")).toBe("/rounds");
    expect(screen.getByText(/回合已由后台自动按 FIFO 建立/)).toBeTruthy();
  });

  it("账单存在缺失时展示系统补差清单（side=missing 提示）", async () => {
    getBatch.mockResolvedValue(
      makeBatch({
        filled_count: 1,
        fills: [
          {
            trade_id: "trd_fill",
            trade_date: "2026-06-02",
            line_no: 3,
            amount: "-3000.00",
            cash_balance: "97000.00",
            summary: "对账自动补差",
          },
        ],
        warnings: ["RECONCILIATION_AUTOFILLED"],
      }),
    );
    renderPage();
    await uploadAndCommit();

    expect(await screen.findByRole("alert")).toBeTruthy();
    expect(screen.getByText(/账单存在缺失/)).toBeTruthy();
    expect(screen.getByText(/系统已自动补差 1 笔/)).toBeTruthy();
    expect(screen.getByText(/2026-06-02/)).toBeTruthy();
    expect(screen.getByText(/-3000.00/)).toBeTruthy();
  });

  it("「撤销本次导入」二次确认后调用 revoke、刷新批次并提示回退行数", async () => {
    getBatch
      .mockResolvedValueOnce(makeBatch({ can_revoke: true }))
      .mockResolvedValueOnce(makeBatch({ status: "revoked", can_revoke: false, revoked_at: "2026-10-21T00:01:00Z" }));

    renderPage();
    await uploadAndCommit();

    fireEvent.click(await screen.findByRole("button", { name: "撤销本次导入" }));
    expect(revoke).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "确认撤销" }));

    await waitFor(() => expect(revoke).toHaveBeenCalledWith("bat_1"));
    expect(await screen.findByText(/回退流水 326 行/)).toBeTruthy();
    // 撤销后刷新批次：can_revoke=false → 按钮消失
    await waitFor(() => expect(screen.queryByRole("button", { name: "撤销本次导入" })).toBeNull());
    expect(getBatch).toHaveBeenCalledTimes(2);
  });
});

describe("Import 预览 loading", () => {
  it("选择文件后展示预览接口 loading，预览返回后消失", async () => {
    let resolvePreview: (value: Preview) => void = () => undefined;
    preview.mockReturnValueOnce(
      new Promise<Preview>((resolve) => {
        resolvePreview = resolve;
      }),
    );
    renderPage();

    const input = document.querySelector('input[type="file"]');
    if (!(input instanceof HTMLInputElement)) throw new Error("找不到文件输入框");
    fireEvent.change(input, { target: { files: [new File(["x"], "huatai_2024.xlsx")] } });

    expect((await screen.findByRole("status")).textContent).toContain("正在解析文件并生成预览");

    resolvePreview(makePreview());
    await waitFor(() => expect(screen.queryByRole("status")).toBeNull());
  });
});

const pinganPreset: ImportTemplateOut = {
  template_id: "sys:pingan",
  broker: "pingan",
  signature: "93142b97ae9e1045",
  header_count: 22,
  date_format: "YYYY-MM-DD",
  preset_key: "pingan",
  preset_version: 1,
  source: "system",
  has_user_overrides: false,
};

describe("Import 券商模板切换", () => {
  it("上传区字段独立分组，窄屏纵排且选择器占满可用宽度", () => {
    renderPage();

    const broker = screen.getByLabelText("券商");
    const template = screen.getByLabelText("列对应模板");
    const brokerGroup = broker.parentElement;
    const templateGroup = template.parentElement;
    expect(brokerGroup).not.toBe(templateGroup);
    for (const group of [brokerGroup, templateGroup]) {
      expect(group?.classList.contains("tw-flex-col")).toBe(true);
      expect(group?.classList.contains("sm:tw-flex-row")).toBe(true);
    }
    expect(broker.classList.contains("tw-w-full")).toBe(true);
    expect(broker.classList.contains("sm:tw-w-40")).toBe(true);
    expect(template.classList.contains("tw-w-full")).toBe(true);
    expect(template.classList.contains("sm:tw-w-60")).toBe(true);
    expect(screen.getByText("券商模板").classList.contains("tw-shrink-0")).toBe(true);
    expect(screen.getByText("列对应模板").classList.contains("tw-shrink-0")).toBe(true);
    expect(screen.getByRole("button", { name: "选择账单文件" }).parentElement?.classList.contains("uploader")).toBe(true);
  });

  it("按券商匹配系统预设：平安走 sys:pingan，自动/通用各有口径", () => {
    expect(templateChoiceForBroker("auto", [pinganPreset])).toBe("auto");
    expect(templateChoiceForBroker("generic", [pinganPreset])).toBe("none");
    expect(templateChoiceForBroker("pingan", [pinganPreset])).toBe("sys:pingan");
    // 预设还没加载时退回自动匹配（按表头签名仍可命中）。
    expect(templateChoiceForBroker("huatai", [])).toBe("auto");
  });

  it("切换券商后带着新模板重新预览，页面列/类型映射随之刷新", async () => {
    vi.mocked(api.imports.listTemplates).mockResolvedValue({
      items: [],
      system: [pinganPreset],
      next_cursor: null,
      has_more: false,
    });
    preview.mockResolvedValue(makePreview());
    renderPage();

    const input = document.querySelector('input[type="file"]');
    if (!(input instanceof HTMLInputElement)) throw new Error("找不到文件输入框");
    fireEvent.change(input, { target: { files: [new File(["x"], "huatai_2024.xlsx")] } });
    await waitFor(() => expect(preview).toHaveBeenCalledTimes(1));

    const trigger = screen.getByLabelText("券商");
    fireEvent.keyDown(trigger, { key: "ArrowDown" });
    fireEvent.click(await screen.findByText("平安证券"));

    await waitFor(() =>
      expect(preview).toHaveBeenLastCalledWith(expect.any(File), {
        broker: "pingan",
        reuse_template: false,
        template_id: "sys:pingan",
      }),
    );
  });

  it("已有本人模板时锁定券商，并按首次模板的券商发起预览", async () => {
    vi.mocked(api.imports.listTemplates).mockResolvedValue({
      items: [{ ...pinganPreset, template_id: "tpl_1", source: "user", preset_key: null }],
      system: [pinganPreset],
      next_cursor: null,
      has_more: false,
    });
    preview.mockResolvedValue(makePreview());
    renderPage();

    await waitFor(() =>
      expect((screen.getByLabelText("券商") as HTMLButtonElement).disabled).toBe(true),
    );

    const input = document.querySelector('input[type="file"]');
    if (!(input instanceof HTMLInputElement)) throw new Error("找不到文件输入框");
    fireEvent.change(input, { target: { files: [new File(["x"], "huatai_2024.xlsx")] } });

    await waitFor(() =>
      expect(preview).toHaveBeenCalledWith(expect.any(File), {
        broker: "pingan",
        reuse_template: true,
        template_id: undefined,
      }),
    );
  });
});
