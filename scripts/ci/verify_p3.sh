#!/usr/bin/env bash
# make verify-p3：三期验收集成。
#
# 依据 DEV-PLAN §4.1/§4.2（Period3-12）：Playwright 关键路径 + make verify-p3 +
# 全量变异测试（core 变异分 ≥80%）。P3 剧本中的日志闭环 / /trends breaks / 告警 /
# LLM_PROVIDER=none 问答 / 429 Retry-After / 审计 / load-test p95 尚未实现，
# 显式记为 SKIP，不伪造通过。

set -u
cd "$(dirname "$0")/../.." || exit 2
# shellcheck source=scripts/ci/_verify_lib.sh
source scripts/ci/_verify_lib.sh

echo "== make verify-p3：三期验收集成 =="

run_step "Playwright 关键路径（make e2e）" make e2e
run_step "core 变异测试（make mutation，击杀率 ≥80%）" make mutation
run_step "Pf-10 纯函数性能门禁" uv run pytest backend/tests/perf -q

skip_step "P3 剧本：日志闭环 / /trends breaks / 告警" \
  "三期功能未实现（DEV-PLAN §4.1）"
skip_step "P3 剧本：LLM_PROVIDER=none 问答降级 / 429 + Retry-After / 审计" \
  "三期功能未实现（DEV-PLAN §4.1）"
skip_step "P3 剧本：load-test p95（make load-test）" \
  "Makefile 尚无 load-test 目标（Period3 未开始）"

verify_summary "verify-p3"
