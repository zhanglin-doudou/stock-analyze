import { useEffect, useState, type ReactNode } from "react";
import { QueryClientProvider } from "@tanstack/react-query";
import type { QueryClient } from "@tanstack/react-query";
import { RouterProvider } from "react-router-dom";
import { api } from "./client";
import { queryClient } from "./data/queryClient";
import { router } from "./router";
import { Toaster } from "./ui/Toast";

/**
 * 启动引导：access 只存内存，刷新页面后先用 HttpOnly refresh cookie 静默恢复会话，
 * 再挂载路由，避免守卫把已登录用户误判为未登录。
 */
function SessionBootstrap({ children }: { children: ReactNode }) {
  const [ready, setReady] = useState(false);

  useEffect(() => {
    let active = true;
    void api.session.restore().finally(() => {
      if (active) setReady(true);
    });
    return () => {
      active = false;
    };
  }, []);

  if (!ready) return null;
  return <>{children}</>;
}

/**
 * Phase 1 · 应用根：会话恢复 + QueryClientProvider + 路由。
 * `client` 可注入，便于页面/集成测试构造隔离缓存。
 */
export function App({ client = queryClient }: { client?: QueryClient } = {}) {
  return (
    <SessionBootstrap>
      <QueryClientProvider client={client}>
        <RouterProvider router={router} />
        <Toaster />
      </QueryClientProvider>
    </SessionBootstrap>
  );
}
