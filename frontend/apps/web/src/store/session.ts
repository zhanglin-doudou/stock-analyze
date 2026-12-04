import { useSyncExternalStore } from "react";

import { setAegisUin } from "../lib/aegis";

/**
 * 会话状态：access token 只存内存，refresh token 由后端 HttpOnly cookie 承载。
 * 页面刷新后 access 丢失，由 `api.session.restore()` 用 cookie 静默换回。
 */
export interface Tokens {
  access: string | null;
}

const LEGACY_KEYS = ["sa.access_token", "sa.refresh_token"];

/** 清理旧版本落在 localStorage 的令牌，避免升级后继续残留。 */
function purgeLegacyTokens(): void {
  try {
    for (const key of LEGACY_KEYS) window.localStorage.removeItem(key);
  } catch {
    /* 隐私模式等场景忽略 */
  }
}

purgeLegacyTokens();

let access: string | null = null;

const listeners = new Set<() => void>();
function emit(): void {
  for (const listener of listeners) listener();
}

export function getTokens(): Tokens {
  return { access };
}

export function isAuthenticated(): boolean {
  return access !== null;
}

export function saveTokens(tokens: {
  access_token: string;
  user?: { id: string };
}): void {
  access = tokens.access_token;
  if (tokens.user) setAegisUin(tokens.user.id);
  emit();
}

export function clearSession(): void {
  access = null;
  purgeLegacyTokens();
  setAegisUin(null);
  emit();
}

export function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export function useIsAuthenticated(): boolean {
  return useSyncExternalStore(subscribe, isAuthenticated, () => false);
}
