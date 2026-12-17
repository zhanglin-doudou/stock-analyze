import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { AuditEvent, AuditLogPage } from "@sa/api-client";
import { Audit } from "./Audit";
import { api } from "../client";

vi.mock("../client", () => ({
  api: {
    audit: {
      list: vi.fn(),
    },
  },
}));

const list = vi.mocked(api.audit.list);

function makeEvent(overrides: Partial<AuditEvent> = {}): AuditEvent {
  return {
    event_id: 10241,
    actor: { id: "1f0c9e0a-0000-4000-8000-000000000001" },
    action: "auth.login",
    target: { type: "user", id: "1f0c9e0a-0000-4000-8000-000000000001" },
    at: "2026-12-17T01:31:02.184Z",
    request_id: "req_01J9Z6",
    ip_hash: "9f2c",
    source: "api",
    metadata: { device_name: "Chrome" },
    ...overrides,
  };
}

function pageOf(items: AuditEvent[], extra: Partial<AuditLogPage> = {}): AuditLogPage {
  return { items, next_cursor: null, has_more: false, ...extra };
}

beforeEach(() => {
  vi.clearAllMocks();
});

afterEach(cleanup);

describe("Audit 本人审计页", () => {
  it("首屏按 limit 请求并渲染事件；source=null 显示「未记录」、空字段占位", async () => {
    list.mockResolvedValue(
      pageOf([
        makeEvent(),
        makeEvent({
          event_id: 10240,
          action: "import.commit",
          target: null,
          source: null,
          request_id: null,
          ip_hash: null,
          metadata: {},
        }),
      ]),
    );

    render(<Audit />);

    expect(await screen.findByText("auth.login")).toBeTruthy();
    expect(screen.getByText("import.commit")).toBeTruthy();
    expect(screen.getByText("未记录")).toBeTruthy();
    expect(screen.getByText("user · 1f0c9e0a-0000-4000-8000-000000000001")).toBeTruthy();
    expect(list).toHaveBeenCalledWith({
      limit: 50,
      cursor: undefined,
      action: undefined,
      target_type: undefined,
      from: undefined,
      to: undefined,
    });
  });

  it("筛选按动作/对象类型/时间提交，时间转成 UTC RFC3339", async () => {
    list.mockResolvedValue(pageOf([makeEvent()]));

    render(<Audit />);
    await screen.findByText("auth.login");

    fireEvent.change(screen.getByLabelText("动作"), { target: { value: "token.revoke" } });
    fireEvent.change(screen.getByLabelText("对象类型"), { target: { value: "token" } });
    fireEvent.change(screen.getByLabelText("起始时间"), { target: { value: "2026-12-01T09:00" } });
    fireEvent.change(screen.getByLabelText("截止时间"), { target: { value: "2026-12-02T09:00" } });
    fireEvent.click(screen.getByRole("button", { name: "查询" }));

    await waitFor(() => expect(list).toHaveBeenCalledTimes(2));
    expect(list).toHaveBeenLastCalledWith({
      limit: 50,
      cursor: undefined,
      action: "token.revoke",
      target_type: "token",
      from: new Date("2026-12-01T09:00").toISOString(),
      to: new Date("2026-12-02T09:00").toISOString(),
    });
  });

  it("游标翻页透传 next_cursor，has_more=false 时禁用下一页", async () => {
    list.mockResolvedValueOnce(pageOf([makeEvent()], { next_cursor: "cur_1", has_more: true }));
    list.mockResolvedValueOnce(
      pageOf([makeEvent({ event_id: 10239, action: "token.revoke" })], { has_more: false }),
    );

    render(<Audit />);
    await screen.findByText("auth.login");

    fireEvent.click(screen.getByRole("button", { name: "下一页" }));

    expect(await screen.findByText("token.revoke")).toBeTruthy();
    expect(list).toHaveBeenLastCalledWith(expect.objectContaining({ cursor: "cur_1" }));
    expect((screen.getByRole("button", { name: "下一页" }) as HTMLButtonElement).disabled).toBe(true);
  });

  it("空结果显示空态文案", async () => {
    list.mockResolvedValue(pageOf([]));

    render(<Audit />);

    expect(await screen.findByText("没有符合条件的审计事件")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "下一页" })).toBeTruthy();
  });

  it("错误展示 RFC 7807 文案并可重试", async () => {
    list.mockRejectedValueOnce({
      type: "about:blank",
      title: "INVALID_CURSOR",
      status: 400,
      code: "INVALID_CURSOR",
      detail: "分页游标无效。",
      user_message: "分页游标无效。",
      what_to_do: "从第一页重新翻页。",
      retryable: true,
      request_id: "req_1",
    });
    list.mockResolvedValueOnce(pageOf([makeEvent()]));

    render(<Audit />);

    expect(await screen.findByText("分页游标无效。")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "重试" }));

    expect(await screen.findByText("auth.login")).toBeTruthy();
  });
});
