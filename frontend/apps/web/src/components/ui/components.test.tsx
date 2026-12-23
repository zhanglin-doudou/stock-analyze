import { afterEach, describe, expect, it } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import {
  Badge,
  Button,
  Checkbox,
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
  Input,
  Popover,
  PopoverContent,
  PopoverTrigger,
  QuestionText,
  Tabs,
  TabsContent,
  TabsList,
  TabsTrigger,
  Tag,
  HintTooltip,
  Tooltip,
  TooltipContent,
  TooltipTrigger,
} from ".";
import { cn } from "@/lib/utils";

afterEach(() => {
  cleanup();
});

describe("UI 包装组件", () => {
  it("Button / Input / Badge 可渲染并保留语义", () => {
    render(
      <div>
        <Button>保存</Button>
        <Input aria-label="证券代码" />
        <Badge variant="success">已完成</Badge>
      </div>,
    );
    expect(screen.getByRole("button", { name: "保存" })).toBeTruthy();
    expect(screen.getByRole("textbox", { name: "证券代码" })).toBeTruthy();
    expect(screen.getByText("已完成")).toBeTruthy();
  });

  it("Button loading：禁用交互并标记 aria-busy，文案由调用方控制", () => {
    render(<Button loading>确认中…</Button>);
    const button = screen.getByRole("button", { name: "确认中…" }) as HTMLButtonElement;
    expect(button.disabled).toBe(true);
    expect(button.getAttribute("aria-busy")).toBe("true");
  });

  it("Tag 内置色调与数字徽标：色调落 tokens、计数原样透出", () => {
    render(
      <div>
        <Tag color="green" count={2}>
          抄底
        </Tag>
        <Tag color="warning">收益回撤</Tag>
      </div>,
    );
    const counted = screen.getByText("抄底");
    expect(counted.textContent).toBe("抄底×2");
    expect(counted.className).toContain("tw-bg-ok-soft");
    expect(screen.getByText("收益回撤").className).toContain("tw-bg-warn-soft");
  });

  it("cn 能用项目语义类覆盖默认字号/圆角", () => {
    expect(cn("tw-text-sm", "tw-text-body")).toBe("tw-text-body");
    expect(cn("tw-rounded-md", "tw-rounded-card")).toBe("tw-rounded-card");
  });

  it("Checkbox 点击后进入选中态", async () => {
    const user = userEvent.setup();
    render(<Checkbox aria-label="同意" />);
    const checkbox = screen.getByRole("checkbox", { name: "同意" });
    await user.click(checkbox);
    expect(checkbox.getAttribute("data-state")).toBe("checked");
  });

  it("Dialog 打开后暴露 dialog/title/description", async () => {
    const user = userEvent.setup();
    render(
      <Dialog>
        <DialogTrigger asChild>
          <Button>打开</Button>
        </DialogTrigger>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>确认导入</DialogTitle>
            <DialogDescription>导入后不可撤销。</DialogDescription>
          </DialogHeader>
        </DialogContent>
      </Dialog>,
    );
    await user.click(screen.getByRole("button", { name: "打开" }));
    const dialog = screen.getByRole("dialog");
    expect(dialog.className).toContain("tw-flex-col");
    expect(dialog.className).toContain("tw-overflow-hidden");
    expect(screen.getByText("确认导入")).toBeTruthy();
    expect(screen.getByText("导入后不可撤销。")).toBeTruthy();

    // Header 固定不滚动，内容区 flex:1 + overflow-y-auto；关闭按钮钉在右上角。
    const header = screen.getByText("确认导入").parentElement;
    expect(header?.className).toContain("tw-shrink-0");
    const body = dialog.querySelector(".tw-overflow-y-auto");
    expect(body?.className).toContain("tw-flex-1");
    const close = screen.getByRole("button", { name: "关闭" });
    expect(close.className).toContain("tw-absolute");
    expect(close.className).toContain("tw-cursor-pointer");
  });

  it("Tabs 切换后显示对应内容", async () => {
    const user = userEvent.setup();
    render(
      <Tabs defaultValue="a">
        <TabsList>
          <TabsTrigger value="a">A</TabsTrigger>
          <TabsTrigger value="b">B</TabsTrigger>
        </TabsList>
        <TabsContent value="a">内容 A</TabsContent>
        <TabsContent value="b">内容 B</TabsContent>
      </Tabs>,
    );
    await user.click(screen.getByRole("tab", { name: "B" }));
    expect(screen.getByText("内容 B")).toBeTruthy();
  });

  it("DropdownMenu 打开后暴露 menu/menuitem", async () => {
    const user = userEvent.setup();
    render(
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <Button>操作</Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent>
          <DropdownMenuItem>导出</DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>,
    );
    await user.click(screen.getByRole("button", { name: "操作" }));
    expect(await screen.findByRole("menu")).toBeTruthy();
    expect(screen.getByRole("menuitem", { name: "导出" })).toBeTruthy();
  });

  it("Popover 打开后显示内容", async () => {
    const user = userEvent.setup();
    render(
      <Popover>
        <PopoverTrigger asChild>
          <Button>筛选</Button>
        </PopoverTrigger>
        <PopoverContent>筛选内容</PopoverContent>
      </Popover>,
    );
    await user.click(screen.getByRole("button", { name: "筛选" }));
    expect(await screen.findByText("筛选内容")).toBeTruthy();
  });

  it("HintTooltip：键盘聚焦触发区后显示主题色说明", async () => {
    const user = userEvent.setup();
    render(
      <HintTooltip content="因子释义" label="释义">
        <span>ⓘ</span>
      </HintTooltip>,
    );
    await user.tab();
    expect(await screen.findByRole("tooltip")).toBeTruthy();
    expect(screen.getByText("因子释义")).toBeTruthy();
  });

  it("QuestionText：问号图标复用 HintTooltip，聚焦后显示说明", async () => {
    const user = userEvent.setup();
    render(<QuestionText text="已拒绝的规则需要编辑后才能再次确认" />);
    await user.tab();
    expect(await screen.findByRole("tooltip")).toBeTruthy();
    expect(screen.getByText("已拒绝的规则需要编辑后才能再次确认")).toBeTruthy();
  });

  it("Tooltip hover 后暴露 tooltip 文案", async () => {
    const user = userEvent.setup();
    render(
      <Tooltip delayDuration={0}>
        <TooltipTrigger asChild>
          <Button>帮助</Button>
        </TooltipTrigger>
        <TooltipContent>口径说明</TooltipContent>
      </Tooltip>,
    );
    await user.hover(screen.getByRole("button", { name: "帮助" }));
    expect(await screen.findByRole("tooltip")).toBeTruthy();
    expect(screen.getByText("口径说明")).toBeTruthy();
  });
});
