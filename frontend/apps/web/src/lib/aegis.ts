/**
 * 腾讯云监控 Aegis 接入。
 *
 * - 登录用户：`uin` 使用后端用户 ID（登录/注册成功后由 `saveTokens` 写入）。
 * - 未登录：`uin` 使用前端本次打开应用的会话 ID（sessionStorage，标签页会话内稳定）。
 * - SDK 通过动态 import 加载：不进测试/SSR 模块图，也不阻塞首屏主 chunk。
 */
import type AegisType from "aegis-web-sdk";

const AEGIS_ID = "aZ48GSDlDPZ2OgjpQ7";
const HOST_URL = "https://rumt-zh.com";

const UIN_KEY = "sa.aegis.uin";
const SESSION_KEY = "sa.aegis.session_id";

let instance: AegisType | null = null;
let initialized = false;
let memorySessionId: string | null = null;

function readStorage(storage: "local" | "session", key: string): string | null {
  try {
    return window[storage === "local" ? "localStorage" : "sessionStorage"].getItem(key);
  } catch {
    return null;
  }
}

function writeStorage(storage: "local" | "session", key: string, value: string | null): void {
  try {
    const store = window[storage === "local" ? "localStorage" : "sessionStorage"];
    if (value === null) store.removeItem(key);
    else store.setItem(key, value);
  } catch {
    /* 隐私模式等场景忽略读写失败 */
  }
}

function newSessionId(): string {
  try {
    if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
      return crypto.randomUUID();
    }
  } catch {
    /* 非安全上下文等场景回落到随机串 */
  }
  return `anon-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
}

/** 未登录场景的应用会话 ID：同一标签页会话内稳定。 */
function getAegisSessionId(): string {
  const existing = readStorage("session", SESSION_KEY);
  if (existing) return existing;
  memorySessionId ??= newSessionId();
  writeStorage("session", SESSION_KEY, memorySessionId);
  return memorySessionId;
}

function currentUin(): string {
  return readStorage("local", UIN_KEY) ?? getAegisSessionId();
}

/** 登录成功后传用户 ID；登出传 null 回落到匿名会话 ID。 */
export function setAegisUin(userId: string | null): void {
  writeStorage("local", UIN_KEY, userId);
  instance?.setConfig({ uin: userId ?? getAegisSessionId() });
}

/** 应用启动时调用一次；失败不阻断业务。 */
export async function initAegis(): Promise<void> {
  if (initialized || typeof window === "undefined") return;
  initialized = true;
  try {
    const { default: Aegis } = await import("aegis-web-sdk");
    instance = new Aegis({
      id: AEGIS_ID,
      uin: currentUin(),
      reportApiSpeed: true,
      reportAssetSpeed: true,
      spa: true,
      hostUrl: HOST_URL,
    });
  } catch {
    /* 监控初始化失败不影响应用可用性 */
  }
}
