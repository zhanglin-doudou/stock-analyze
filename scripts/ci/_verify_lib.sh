#!/usr/bin/env bash
# 分期验收集成的公共记账逻辑：逐项打印 PASS/FAIL/SKIP，最后汇总退出码。
#
# 退出码：0 = 全部 PASS；1 = 存在 FAIL；2 = 无 FAIL 但存在 SKIP（不算全绿）。
# 用法：在脚本里 `source scripts/ci/_verify_lib.sh`，然后调用 run_step/skip_step/verify_summary。

set -u

VERIFY_PASS=0
VERIFY_FAIL=0
VERIFY_SKIP=0
VERIFY_FAILED=()
VERIFY_SKIPPED=()

run_step() {
  local name="$1"
  shift
  local start=${SECONDS}
  printf '\n── %s ──\n' "$name"
  if "$@"; then
    VERIFY_PASS=$((VERIFY_PASS + 1))
    printf '✅ PASS  %s（%ss）\n' "$name" "$((SECONDS - start))"
  else
    local rc=$?
    VERIFY_FAIL=$((VERIFY_FAIL + 1))
    VERIFY_FAILED+=("$name")
    printf '❌ FAIL  %s（exit %s，%ss）\n' "$name" "$rc" "$((SECONDS - start))"
  fi
}

skip_step() {
  local name="$1"
  local reason="$2"
  VERIFY_SKIP=$((VERIFY_SKIP + 1))
  VERIFY_SKIPPED+=("$name：$reason")
  printf '\n⏭️  SKIP  %s（%s）\n' "$name" "$reason"
}

verify_summary() {
  local title="$1"
  printf '\n==== %s 结果 ====\n' "$title"
  printf 'PASS %d / FAIL %d / SKIP %d\n' "$VERIFY_PASS" "$VERIFY_FAIL" "$VERIFY_SKIP"
  if [ "$VERIFY_FAIL" -gt 0 ]; then
    printf '失败项：\n'
    printf '  - %s\n' "${VERIFY_FAILED[@]}"
  fi
  if [ "$VERIFY_SKIP" -gt 0 ]; then
    printf 'SKIP 项（未验证，不计入通过）：\n'
    printf '  - %s\n' "${VERIFY_SKIPPED[@]}"
  fi
  if [ "$VERIFY_FAIL" -gt 0 ]; then
    printf '结论：FAIL\n'
    return 1
  fi
  if [ "$VERIFY_SKIP" -gt 0 ]; then
    printf '结论：未全绿（存在 SKIP）\n'
    return 2
  fi
  printf '结论：PASS\n'
  return 0
}

# 数据库可达性：与后端一致，集成/API/隔离门禁必须打到 5433 开发库。
db_reachable() {
  local host="${STOCK_DB_HOST:-$(sed -n 's/^STOCK_DB_HOST=//p' .env 2>/dev/null | tail -n1)}"
  local port="${STOCK_DB_PORT:-$(sed -n 's/^STOCK_DB_PORT=//p' .env 2>/dev/null | tail -n1)}"
  host="${host:-127.0.0.1}"
  port="${port:-5433}"
  (exec 3<>"/dev/tcp/${host}/${port}") 2>/dev/null
}
