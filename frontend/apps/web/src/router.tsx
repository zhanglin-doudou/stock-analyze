import { lazy, Suspense, useEffect, type ReactElement } from "react";
import { Navigate, createBrowserRouter, useLocation, type RouteObject } from "react-router-dom";
import { AppShell } from "./layout/AppShell";
import { OnboardingGate } from "./layout/OnboardingGate";
import { useIsAuthenticated } from "./store/session";
import { FeaturePlaceholder } from "./pages/ComingSoon";
import { Reports } from "./pages/Reports";
import { ForgotPassword } from "./pages/ForgotPassword";
import { Login } from "./pages/Login";
import { Register } from "./pages/Register";

/** 整页跳转公开引导页：/guide 是独立静态页，不在 SPA 路由表内，必须整页跳转，否则会被 * 通配吞回 / 造成死循环。 */
function RedirectToGuide(): null {
  useEffect(() => {
    window.location.replace("/guide");
  }, []);
  return null;
}

/** 登录守卫：无 token 时，仅根路径 → /guide；深层受保护页 → /login（带 next 供登录后回跳）。导出供路由测试直接渲染。 */
export function RequireAuth({ children }: { children: ReactElement }): ReactElement {
  const authenticated = useIsAuthenticated();
  const location = useLocation();
  if (!authenticated) {
    if (location.pathname === "/") return <RedirectToGuide />;
    const next = encodeURIComponent(location.pathname + location.search);
    return <Navigate to={`/login?next=${next}`} replace />;
  }
  return children;
}

/** 应用外壳（Phase 1b 起为 AppShell）。导出供测试断言导航与登录守卫。 */
export function Layout(): ReactElement {
  return <AppShell />;
}

// 页面级 code-splitting：登录后页面按需加载，首屏只保留外壳与当前路由。
const Dashboard = lazy(() => import("./pages/Dashboard").then((m) => ({ default: m.Dashboard })));
const Trades = lazy(() => import("./pages/Trades").then((m) => ({ default: m.Trades })));
const Rounds = lazy(() => import("./pages/Rounds").then((m) => ({ default: m.Rounds })));
const RoundDetail = lazy(() =>
  import("./pages/RoundDetail").then((m) => ({ default: m.RoundDetail })),
);
const RoundInsights = lazy(() =>
  import("./pages/RoundInsights").then((m) => ({ default: m.RoundInsights })),
);
const NavPage = lazy(() => import("./pages/Nav").then((m) => ({ default: m.Nav })));
const Assets = lazy(() => import("./pages/Assets").then((m) => ({ default: m.Assets })));
const Metrics = lazy(() => import("./pages/Metrics").then((m) => ({ default: m.Metrics })));
const Sectors = lazy(() => import("./pages/Sectors").then((m) => ({ default: m.Sectors })));
const AttributionPage = lazy(() =>
  import("./pages/Attribution").then((m) => ({ default: m.AttributionPage })),
);
const MetricDetail = lazy(() =>
  import("./pages/MetricDetail").then((m) => ({ default: m.MetricDetail })),
);
const MetricsCatalog = lazy(() =>
  import("./pages/MetricsCatalog").then((m) => ({ default: m.MetricsCatalog })),
);
const Import = lazy(() => import("./pages/Import").then((m) => ({ default: m.Import })));
const Imports = lazy(() => import("./pages/Imports").then((m) => ({ default: m.Imports })));
const Settings = lazy(() => import("./pages/Settings").then((m) => ({ default: m.Settings })));
const ChatHistory = lazy(() =>
  import("./pages/ChatHistory").then((m) => ({ default: m.ChatHistory })),
);
const ChatPage = lazy(() =>
  import("./pages/ChatPage").then((m) => ({ default: m.ChatPage })),
);
const Audit = lazy(() => import("./pages/Audit").then((m) => ({ default: m.Audit })));
const SharedReport = lazy(() =>
  import("./pages/SharedReport").then((m) => ({ default: m.SharedReport })),
);
const SharedPersonaEntry = lazy(() =>
  import("./pages/SharedPersona").then((m) => ({ default: m.SharedPersonaEntry })),
);
const NotFound = lazy(() =>
  import("./pages/NotFound").then((m) => ({ default: m.NotFound })),
);
const StrategyCenter = lazy(() =>
  import("./pages/strategies/StrategyCenter").then((m) => ({ default: m.StrategyCenter })),
);
const StrategyTemplates = lazy(() =>
  import("./pages/strategies/StrategyTemplates").then((m) => ({ default: m.StrategyTemplates })),
);
const PersonaPage = lazy(() =>
  import("./pages/persona/PersonaPage").then((m) => ({ default: m.PersonaPage })),
);
const StrategyCompare = lazy(() =>
  import("./pages/strategies/StrategyCompare").then((m) => ({ default: m.StrategyCompare })),
);
const StrategyLayout = lazy(() =>
  import("./pages/strategies/StrategyLayout").then((m) => ({ default: m.StrategyLayout })),
);
const StrategyOverview = lazy(() =>
  import("./pages/strategies/StrategyOverview").then((m) => ({ default: m.StrategyOverview })),
);
const StrategyEditor = lazy(() =>
  import("./pages/strategies/StrategyEditor").then((m) => ({ default: m.StrategyEditor })),
);
const StrategyRules = lazy(() =>
  import("./pages/strategies/StrategyRules").then((m) => ({ default: m.StrategyRules })),
);
const StrategyVersions = lazy(() =>
  import("./pages/strategies/StrategyVersions").then((m) => ({ default: m.StrategyVersions })),
);
const StrategyEvaluations = lazy(() =>
  import("./pages/strategies/StrategyEvaluations").then((m) => ({ default: m.StrategyEvaluations })),
);
const StrategyEvaluationReport = lazy(() =>
  import("./pages/strategies/StrategyEvaluationReport").then((m) => ({
    default: m.StrategyEvaluationReport,
  })),
);

/** 路由表（导出供测试用 memory router 复放；顺序即匹配优先级）。 */
export const appRoutes: RouteObject[] = [
  { path: "/login", element: <Login /> },
  { path: "/register", element: <Register /> },
  { path: "/forgot-password", element: <ForgotPassword /> },
  // 公开只读分享页：必须在通配 `*` 之前，且不能包在 RequireAuth/AppShell 内。
  {
    path: "/s",
    element: (
      <Suspense fallback={<p className="shell-loading">加载中…</p>}>
        <SharedPersonaEntry />
      </Suspense>
    ),
  },
  {
    path: "/s/:token",
    element: (
      <Suspense fallback={<p className="shell-loading">加载中…</p>}>
        <SharedReport />
      </Suspense>
    ),
  },
  {
    path: "/404",
    element: (
      <Suspense fallback={<p className="shell-loading">加载中…</p>}>
        <NotFound />
      </Suspense>
    ),
  },
  {
    path: "/",
    element: (
      <RequireAuth>
        <Layout />
      </RequireAuth>
    ),
    children: [
      { index: true, element: <OnboardingGate /> },
      { path: "dashboard", element: <Dashboard /> },
      { path: "trades", element: <Trades /> },
      { path: "rounds", element: <Rounds /> },
      // 回合洞察是一级页面：独立路径，不再挂在 /rounds/insights 下。
      { path: "rounds-insights", element: <RoundInsights /> },
      { path: "rounds/:roundId", element: <RoundDetail /> },
      { path: "nav", element: <NavPage /> },
      { path: "assets", element: <Assets /> },
      { path: "metrics", element: <Metrics /> },
      { path: "sectors", element: <Sectors /> },
      // 人物画像是独立一级页。
      { path: "persona", element: <PersonaPage /> },
      // 认知策略：/strategies/compare 必须先于 /strategies/:strategyId。
      { path: "strategies", element: <StrategyCenter /> },
      { path: "strategies/templates", element: <StrategyTemplates /> },
      { path: "strategies/compare", element: <StrategyCompare /> },
      {
        path: "strategies/:strategyId",
        element: <StrategyLayout />,
        children: [
          { index: true, element: <StrategyOverview /> },
          { path: "edit", element: <StrategyEditor /> },
          { path: "rules", element: <StrategyRules /> },
          { path: "versions", element: <StrategyVersions /> },
          { path: "evaluations", element: <StrategyEvaluations /> },
          { path: "evaluations/:runId", element: <StrategyEvaluationReport /> },
        ],
      },
      { path: "metrics/catalog", element: <MetricsCatalog /> },
      { path: "metrics/:metricId", element: <MetricDetail /> },
      { path: "import", element: <Import /> },
      { path: "imports", element: <Imports /> },
      { path: "chat", element: <ChatPage /> },
      { path: "chat/history", element: <ChatHistory /> },
      { path: "reports", element: <Reports /> },
      { path: "audit", element: <Audit /> },
      {
        path: "exports",
        element: (
          <FeaturePlaceholder
            title="导出"
            dependency="Period2-10 导出（依赖 Period2-13）"
            description="账单/指标/报告导出尚未实现；此处仅预留入口。"
          />
        ),
      },
      {
        path: "attribution",
        element: <AttributionPage />,
      },
      { path: "settings", element: <Settings /> },
    ],
  },
  { path: "*", element: <Navigate to="/" replace /> },
];

export const router = createBrowserRouter(appRoutes);
