#!/usr/bin/env bash
# make verify-p2：二期验收集成。
#
# 组成 = test-p2（core/review/integration/API/隔离/契约 + gate-endpoint/gate-tenant
# + api-check/api-snapshot）+ test-metrics（golden/oracle + 金标结构门禁）
# + gate-golden（approval，47/47 已签署）。逐项打印 PASS/FAIL/SKIP，失败非零退出。

set -u
cd "$(dirname "$0")/../.." || exit 2
# shellcheck source=scripts/ci/_verify_lib.sh
source scripts/ci/_verify_lib.sh

echo "== make verify-p2：二期验收集成 =="

has_db=1
if db_reachable; then
  echo "→ 数据库可达（集成/API/隔离门禁将执行）"
else
  has_db=0
  echo "⚠️  数据库不可达（默认 127.0.0.1:5433）；依赖库的门禁将标记 SKIP"
fi

run_step "core 单测 + 100% 覆盖率" \
  uv run pytest backend/tests/unit/core --cov=stock_core --cov-fail-under=100 -q
run_step "review 域单测" \
  uv run pytest backend/tests/unit/review -q
run_step "指标 golden/oracle 三方一致" \
  uv run pytest backend/tests/golden backend/tests/oracle -q
run_step "指标/契约 kit" \
  uv run pytest backend/tests/contract -q
run_step "契约完整性（api-check）" \
  uv run python -m stock_api.cli api-check
run_step "契约快照一致（api-snapshot --check）" \
  uv run python -m stock_api.cli api-snapshot --check
run_step "端点覆盖门禁（gate-endpoint）" \
  uv run python scripts/ci/gate_endpoint_coverage.py
run_step "金标审批门禁（gate-golden，人工签署）" \
  uv run python scripts/ci/gate_golden_approval.py
run_step "金标结构门禁（gate-golden-structure）" \
  uv run python scripts/ci/gate_golden_approval.py --mode structure

if [ "$has_db" = 1 ]; then
  run_step "integration 集成测试（非 live）" \
    uv run pytest backend/tests/integration -m "not live" -q
  run_step "API 验收套件" \
    uv run pytest backend/tests/api -q
  run_step "越权负向矩阵（isolation）" \
    uv run pytest -m "isolation" -q
  run_step "租户覆盖门禁（gate-tenant）" \
    uv run python scripts/ci/gate_tenant_coverage.py
else
  skip_step "integration 集成测试（非 live）" "数据库 127.0.0.1:5433 不可达"
  skip_step "API 验收套件" "数据库 127.0.0.1:5433 不可达"
  skip_step "越权负向矩阵（isolation）" "数据库 127.0.0.1:5433 不可达"
  skip_step "租户覆盖门禁（gate-tenant）" "数据库 127.0.0.1:5433 不可达"
fi

verify_summary "verify-p2"
