import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./App";
// 旧 styles.css 先加载，tokens 后加载以覆盖旧的 :root 变量（A+ 浅色/深色同一套语义变量）。
// 暗色不再用独立补丁文件：全部由 tokens.css 的 [data-theme="dark"] 同名变量覆盖。
import "./styles.css";
import "./styles/tokens.css";
import "./styles/print.css";
// 全局 Tailwind（tw- 前缀 / preflight:false）：所有页面共享，按需生成工具类。
import "./styles/tailwind.css";
import { initPreferences } from "./theme/theme";
import { initAegis } from "./lib/aegis";

// 启动即应用主题/密度/涨跌色偏好；tokens.css 负责视觉映射。
initPreferences();

// 腾讯云监控 Aegis（PV / 接口测速 / 静态资源测速）；失败不阻断应用。
void initAegis();

const container = document.getElementById("root");
if (!container) throw new Error("找不到 #root 挂载点");
createRoot(container).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
