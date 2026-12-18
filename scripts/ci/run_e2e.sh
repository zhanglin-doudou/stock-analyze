#!/usr/bin/env bash
# make e2e：Playwright 关键路径封装。
#
# 行为：
#   1) 已设置 E2E_BASE_URL → 直接复用该地址跑用例（不启动服务、不改数据）；
#   2) 未设置 → 检查/安装前端依赖，seed-full 写入 12 个月账单与派生数据，
#      按需启动 api/worker/web，等待就绪后跑用例，退出时清理本次启动的进程；
#   3) E2E_BROWSER_CHANNEL=chrome 或本机无 Playwright Chromium 时自动回退本机 Chrome；
#   4) 失败保留 Playwright trace/screenshot/video（配置已设 retain-on-failure）。

set -euo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$ROOT"

# 先记住调用方是否显式给了外部地址；后面会为本脚本启动的本地 web 设置同名变量。
EXTERNAL_BASE_URL="${E2E_BASE_URL:-}"
WEB_URL="${EXTERNAL_BASE_URL:-http://127.0.0.1:5173}"
API_URL="${E2E_API_URL:-http://127.0.0.1:8000}"
API_PORT="${E2E_API_PORT:-8000}"
WEB_PORT="${E2E_WEB_PORT:-5173}"
CHANNEL="${E2E_BROWSER_CHANNEL:-}"
E2E_DIR="$ROOT/frontend/e2e"

log() { printf '%s\n' "$*"; }

http_ok() {
  curl -fsS -o /dev/null --max-time 3 "$1" >/dev/null 2>&1
}

wait_http() {
  local url="$1" name="$2" timeout="${3:-90}" i
  for ((i = 1; i <= timeout; i++)); do
    if http_ok "$url"; then
      log "✅ $name 就绪：$url"
      return 0
    fi
    sleep 1
  done
  log "❌ $name 在 ${timeout}s 内未就绪：$url"
  return 1
}

# Playwright 浏览器兜底：优先用自带 Chromium；缺失时回退本机 Chrome/Chromium。
if [ -z "$CHANNEL" ]; then
  if ! compgen -G "$HOME/.cache/ms-playwright/chromium-*" >/dev/null; then
    if command -v google-chrome >/dev/null || command -v chromium >/dev/null || command -v chromium-browser >/dev/null; then
      CHANNEL=chrome
      log "⚠️  未发现 Playwright 自带 Chromium，回退 E2E_BROWSER_CHANNEL=chrome"
    fi
  fi
fi
export E2E_BASE_URL="$WEB_URL"
if [ -n "$CHANNEL" ]; then
  export E2E_BROWSER_CHANNEL="$CHANNEL"
fi

run_tests() {
  log "→ 运行 Playwright（E2E_BASE_URL=$WEB_URL${CHANNEL:+，channel=$CHANNEL}）"
  (cd frontend && pnpm --filter @sa/e2e exec playwright test "$@")
}

# ── 模式 1：外部环境，只跑用例 ────────────────────────────────
if [ -n "$EXTERNAL_BASE_URL" ]; then
  log "→ 复用 E2E_BASE_URL=$EXTERNAL_BASE_URL（不启动服务、不执行 seed-full）"
  run_tests
  exit $?
fi

# ── 模式 2：本地全自动 ────────────────────────────────────────
if [ ! -d frontend/node_modules ]; then
  log "→ 安装前端依赖（pnpm install --frozen-lockfile）"
  (cd frontend && pnpm install --frozen-lockfile)
fi

if [ -z "$CHANNEL" ] && ! compgen -G "$HOME/.cache/ms-playwright/chromium-*" >/dev/null; then
  log "→ 安装 Playwright Chromium（失败时请改设 E2E_BROWSER_CHANNEL=chrome）"
  (cd frontend && pnpm --filter @sa/e2e exec playwright install chromium) || true
fi

if ! (source scripts/ci/_verify_lib.sh && db_reachable); then
  log "❌ 数据库不可达（默认 127.0.0.1:5433）：e2e 需要 seed-full 数据。"
  log "   先执行：make db-up && make migrate（或设置 STOCK_DB_HOST/STOCK_DB_PORT）"
  exit 2
fi

started_pids=()
logs_dir="$(mktemp -d -t sa-e2e-logs.XXXXXX)"

cleanup() {
  local pid
  for pid in "${started_pids[@]:-}"; do
    [ -n "$pid" ] || continue
    kill -- "-$pid" 2>/dev/null || kill "$pid" 2>/dev/null || true
  done
  started_pids=()
}
trap cleanup EXIT INT TERM

api_already=0
web_already=0
if http_ok "$API_URL/readyz"; then api_already=1; fi
if http_ok "$WEB_URL"; then web_already=1; fi

if [ "$api_already" = 1 ] && [ "$web_already" = 1 ]; then
  log "→ 复用已运行的 api（$API_URL）与 web（$WEB_URL）"
  if [ "${E2E_SEED:-0}" = "1" ]; then
    log "→ E2E_SEED=1：重置并写入 seed-full 数据"
    uv run python -m stock_api.cli seed-full
  else
    log "ℹ️  未重置数据；若账号/数据不完整请用 E2E_SEED=1 make e2e"
  fi
else
  log "→ 准备数据库结构并写入 seed-full 数据"
  uv run alembic -c backend/alembic.ini upgrade head
  uv run python -m stock_api.cli seed-full
fi

if [ "$api_already" = 0 ]; then
  log "→ 启动 api（:$API_PORT）"
  setsid uv run python -m uvicorn stock_api.app:create_app --factory \
    --host 127.0.0.1 --port "$API_PORT" >"$logs_dir/api.log" 2>&1 &
  started_pids+=("$!")
fi

if [ "$web_already" = 0 ]; then
  log "→ 启动 web（:$WEB_PORT）"
  (cd frontend && exec setsid pnpm --filter web dev -- --host 127.0.0.1 --port "$WEB_PORT") \
    >"$logs_dir/web.log" 2>&1 &
  started_pids+=("$!")
fi

# worker 仅在本次自启 api 时拉起（外部环境不接管既有 worker）。
if [ "$api_already" = 0 ]; then
  log "→ 启动 worker"
  setsid uv run python -m stock_worker >"$logs_dir/worker.log" 2>&1 &
  started_pids+=("$!")
fi

if [ "$api_already" = 0 ]; then
  wait_http "$API_URL/readyz" "api" 120 || { tail -n 40 "$logs_dir/api.log"; exit 1; }
fi
if [ "$web_already" = 0 ]; then
  wait_http "$WEB_URL" "web" 120 || { tail -n 40 "$logs_dir/web.log"; exit 1; }
fi

set +e
run_tests "$@"
rc=$?
set -e

if [ "$rc" -ne 0 ]; then
  log ""
  log "❌ Playwright 失败（exit $rc）。失败现场已保留："
  log "   trace/截图/录像：$E2E_DIR/test-results"
  log "   HTML 报告：      $E2E_DIR/playwright-report"
  [ -f "$logs_dir/api.log" ] && log "   api 日志：       $logs_dir/api.log"
  [ -f "$logs_dir/web.log" ] && log "   web 日志：       $logs_dir/web.log"
  [ -f "$logs_dir/worker.log" ] && log "   worker 日志：    $logs_dir/worker.log"
fi

exit "$rc"
