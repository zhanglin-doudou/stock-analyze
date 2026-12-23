import type { IconName } from "../ui/icons";

export interface NavItem {
  to: string;
  label: string;
  icon: IconName;
  /** 二期未完成功能的占位入口：可见、可测试、文案标注“占位”。 */
  placeholder?: boolean;
}

export interface NavGroup {
  id: string;
  label: string;
  icon: IconName;
  items: NavItem[];
}

/**
 * 两级导航信息架构：一级分组（核心/分析/数据）+ 二级页面。
 * 顺序即侧栏顺序；设置固定在底部单独渲染。
 *
 * 图标约定：分组图标与任何二级图标**不得同名、不得同形**
 * （例如分组「核心」不能复用「看板」的 grid）；唯一性由 navigation.test.ts 兜底。
 */
export const NAV_GROUPS: NavGroup[] = [
  {
    id: "core",
    label: "核心",
    icon: "core",
    items: [
      { to: "/dashboard", label: "看板", icon: "grid" },
      { to: "/strategies", label: "认知策略", icon: "strategies" },
      { to: "/rounds-insights", label: "回合洞察", icon: "insights" },
      { to: "/attribution", label: "归因", icon: "attribution" },
      { to: "/reports", label: "报告", icon: "report" },
      { to: "/chat", label: "星星助手", icon: "star", },
    ],
  },
  {
    id: "analysis",
    label: "分析",
    icon: "pulse",
    items: [
      { to: "/assets", label: "资产", icon: "assets" },
      { to: "/rounds", label: "回合", icon: "rounds" },
      { to: "/nav", label: "净值与收益", icon: "nav" },
      { to: "/metrics", label: "指标", icon: "metrics" },
      { to: "/sectors", label: "板块", icon: "sectors" },
      { to: "/strategies/profile", label: "人物画像", icon: "persona" },
    ],
  },
  {
    id: "data",
    label: "数据",
    icon: "database",
    items: [
      { to: "/trades", label: "交易流水", icon: "trades" },
      { to: "/import", label: "导入账单", icon: "import" },
      { to: "/imports", label: "导入记录", icon: "history" },
      { to: "/chat/history", label: "问答历史", icon: "chat" },
      { to: "/audit", label: "本人审计", icon: "audit" },
      // { to: "/exports", label: "导出", icon: "export", placeholder: true },
    ],
  },
];

export const SETTINGS_ITEM: NavItem = { to: "/settings", label: "设置", icon: "settings" };

/**
 * 菜单激活匹配：
 * - `/rounds-insights` 是一级路由，按精确匹配，不会被 `/rounds` 前缀吃掉；
 * - `/rounds/:id` 仍归属「回合」，`/metrics/:id` 与 `/metrics/catalog` 归属「指标」；
 * - `/chat` 与 `/chat/history` 各自精确匹配，避免一级聊天页抢走历史菜单；
 * - `/import` 与 `/imports`、`/nav` 等按精确匹配。
 */
export function isNavItemActive(pathname: string, to: string): boolean {
  if (pathname === to) return true;
  if (to === "/rounds") {
    return pathname.startsWith("/rounds/");
  }
  if (to === "/metrics") {
    return pathname.startsWith("/metrics/");
  }
  if (to === "/strategies") {
    // 人物画像已提为「分析」组独立菜单项，不再算作策略中心子页，避免双高亮。
    return (
      pathname === "/strategies" ||
      (pathname.startsWith("/strategies/") && pathname !== "/strategies/profile")
    );
  }
  return false;
}

/** 当前路径所属的一级菜单；没有匹配返回 undefined。 */
export function activeGroupId(pathname: string): string | undefined {
  return NAV_GROUPS.find((group) =>
    group.items.some((item) => isNavItemActive(pathname, item.to)),
  )?.id;
}

export interface Crumb {
  label: string;
  /** 中间层级的 SPA 路由；根与当前页不设（不可点）。 */
  to?: string;
}

export interface PageMeta {
  title: string;
  /** 含根「交易复盘」的完整层级，最后一项是当前页。 */
  breadcrumb: Crumb[];
}

const ROOT_CRUMB: Crumb = { label: "交易复盘" };

/** 一级页面：直接挂在 `/` 下，无返回按钮。 */
const TOP_LEVEL_PAGES: Record<string, string> = {
  "/dashboard": "看板",
  "/rounds": "回合",
  "/rounds-insights": "回合洞察",
  "/nav": "净值与收益",
  "/metrics": "指标",
  "/strategies": "认知策略",
  "/sectors": "板块分析",
  "/attribution": "归因",
  "/assets": "资产",
  "/trades": "交易流水",
  "/import": "导入账单",
  "/imports": "导入记录",
  "/chat": "星星助手",
  "/reports": "报告",
  "/audit": "本人审计",
  "/exports": "导出",
  "/settings": "设置",
};

/** 固定二级页面：parent 必须是同一层级路由。 */
const SECOND_LEVEL_PAGES: Record<string, { label: string; parent: string }> = {
  "/metrics/catalog": { label: "指标目录", parent: "/metrics" },
  "/strategies/templates": { label: "模板库", parent: "/strategies" },
  "/strategies/profile": { label: "人物画像", parent: "/strategies" },
  "/strategies/compare": { label: "策略对比", parent: "/strategies" },
  "/chat/history": { label: "问答历史", parent: "/chat" },
};

/** 策略详情下的三级页标签；`evaluations/:runId` 单独成四级但面包屑同样完整。 */
const STRATEGY_TAB_LABELS: Record<string, string> = {
  edit: "编辑正文",
  rules: "规则确认",
  versions: "版本",
  evaluations: "评估",
};

function withParents(title: string, parents: Crumb[], current: string): PageMeta {
  return { title, breadcrumb: [ROOT_CRUMB, ...parents, { label: current }] };
}

/** 由路径推导页面标题/完整面包屑；面包屑层级即路由层级。 */
export function pageMeta(pathname: string): PageMeta {
  const top = TOP_LEVEL_PAGES[pathname];
  if (top) return withParents(top, [], top);

  const second = SECOND_LEVEL_PAGES[pathname];
  if (second) {
    const parentLabel = TOP_LEVEL_PAGES[second.parent] ?? second.parent;
    return withParents(second.label, [{ label: parentLabel, to: second.parent }], second.label);
  }

  const parts = pathname.split("/").filter(Boolean);
  if (parts[0] === "rounds" && parts.length === 2) {
    return withParents("回合详情", [{ label: "回合", to: "/rounds" }], "详情");
  }
  if (parts[0] === "metrics" && parts.length === 2) {
    return withParents("指标详情", [{ label: "指标", to: "/metrics" }], "详情");
  }
  if (parts[0] === "strategies" && parts.length >= 2) {
    const base = `/strategies/${parts[1]}`;
    const parents: Crumb[] = [
      { label: "认知策略", to: "/strategies" },
      { label: "策略详情", to: base },
    ];
    if (parts.length === 2) return withParents("认知策略", [parents[0]], "策略详情");
    if (parts[2] === "evaluations" && parts.length === 4) {
      const evaluationCrumb: Crumb = { label: "评估", to: `${base}/evaluations` };
      return withParents("评估报告", [...parents, evaluationCrumb], "报告");
    }
    const tab = STRATEGY_TAB_LABELS[parts[2]] ?? "详情";
    return withParents(tab, parents, tab);
  }

  // 未登记深层路径：只保留根，避免拼出错误层级。
  return { title: "交易复盘", breadcrumb: [ROOT_CRUMB] };
}

/** 返回按钮目标：最近的可点击上级；一级页（无上级）返回 null。 */
export function parentLink(pathname: string): Crumb | null {
  const crumbs = pageMeta(pathname).breadcrumb;
  for (let index = crumbs.length - 2; index >= 0; index -= 1) {
    const crumb = crumbs[index];
    if (crumb.to) return crumb;
  }
  return null;
}
