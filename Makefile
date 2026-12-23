# 统一命令入口（Architecture 附录 B / DEV-PLAN 附录 B）。本地可验证优先。
SHELL := /bin/bash
.DEFAULT_GOAL := help

UV := uv run
PY := $(UV) python
ALEMBIC := $(UV) alembic -c backend/alembic.ini
COMPOSE := docker compose -f infra/compose/docker-compose.dev.yml
PROD_ENV_FILE ?= infra/.env.prod
COMPOSE_PROD := docker compose --env-file $(PROD_ENV_FILE) -f infra/compose/docker-compose.prod.yml
COMPOSE_LOCAL := $(COMPOSE_PROD) -f infra/compose/docker-compose.local.yml -f infra/compose/docker-compose.metrics.yml
# deploy-prod 把替换前的 TAG 记到该文件，供 deploy-fallback-prod 回滚（gitignore）
PROD_OLD_TAG_FILE ?= infra/.deploy-prod.old-tag
ENV_FILE := .env
SUPERUSER ?= $(shell whoami)
DB_NAME ?= stock_analyze
DB_PORT ?= 5433

.PHONY: help
help:
	@echo "── 环境 ──────────────────────────────────────────────"
	@echo "  make db-up          启动开发用 PostgreSQL（docker compose，5433）"
	@echo "  make db-bootstrap   在本机 PostgreSQL 上创建角色/库（无 Docker 时的替代）"
	@echo "  make db-down        停止 DB"
	@echo "  make db-reset       重建开发数据库（5433=销毁卷重建；本机 5432=TRUNCATE 数据+迁移）"
	@echo "  make migrate        执行 Alembic 迁移（建 schema + 表 + RLS）"
	@echo "  make migrate-check  校验库版本是否等于代码 head"
	@echo "── 运行 ──────────────────────────────────────────────"
	@echo "  make dev            起 api(热重载) + worker + web（启动前校验库版本；SKIP_MIGRATE_CHECK=1 跳过）"
	@echo "  make api            仅起 FastAPI"
	@echo "  make worker         仅起任务消费者"
	@echo "  make web            仅起 Vite dev server"
	@echo "── 部署（Docker + 宿主 Caddy，见 docs/DEPLOYMENT.md）────"
	@echo "  make deploy-config  校验生产编排（需 infra/.env.prod）"
	@echo "  make deploy-prod    生产发布：记录旧 TAG → 按 git sha 构建 api/web → up -d --no-build"
	@echo "  make deploy-fallback-prod  回滚到上次 deploy-prod 记录的旧 TAG（只换镜像）"
	@echo "  make deploy-local   本地全套预演（HTTP，无 TLS；api 按 METRICS_BIND_IP 绑定 /metrics，默认 127.0.0.1）"
	@echo "  make deploy-scale N=2       扩 api 副本（nginx 自动发现）"
	@echo "  make deploy-down    停止生产编排（保留数据卷）"
	@echo "  make deploy-logs    跟踪生产日志"
	@echo "  make deploy-smoke   部署后冒烟（路由/探针/安全头）"
	@echo "  make sync-market-to-cloud  本地 market 缓存 → 云主机数据库（行数自动核对）"
	@echo "── 数据 ──────────────────────────────────────────────"
	@echo "  make seed-tenants   造体验账号(1234@dev.com)+A/B/admin 与账单"
	@echo "  make seed-demo      造体验账号 + 演示数据（含行情回放）"
	@echo "  make sync-market    收盘后增量同步本地行情缓存（先按目录过滤退市/不可搜索）"
	@echo "  make sync-instruments       同步证券目录 market.instrument（ARGS='--datasets index,etf,stock [--dry-run]'）"
	@echo "  make sync-sectors           同步板块公共数据（仅 SECTOR_MODE=live；ARGS='--dry-run'）"
	@echo "  make sync-sector-industry   只同步行业板块（同花顺）"
	@echo "  make sync-sector-concept    只同步概念板块（同花顺）"
	@echo "  make sync-sector-bars       只同步行业板块指数日线（ARGS='--start 2026-04-01 [--dry-run]'）"
	@echo "  make build-trade-flags      按月构建账单级旗标（ARGS='--month 2026-09 [--email x] [--dry-run]'）"
	@echo "── 质量 ──────────────────────────────────────────────"
	@echo "  make lint           ruff + eslint + frontend tsc"
	@echo "  make typecheck      mypy + tsc + import-linter"
	@echo "  make test           快速单测（无外部依赖）"
	@echo "  make test-core      core 内核单测 + 覆盖门禁"
	@echo "  make test-review    Period2 review 域单测 + rebuild/资产表增量集成测试"
	@echo "  make test-p2        Period2-01/02 全量断言（fifo/review/API/越权/契约）"
	@echo "  make test-chat      智能分析助手单测 + API 验收"
	@echo "  make test-metrics   07 指标全套（core 单测 + golden + oracle 三方 + 契约 kit）"
	@echo "  make test-perf      Pf-10 纯函数 microbench（≤2× 基线或 0.5ms）"
	@echo "  make test-api       API 验收套件（一期 + 二期已实现端点）"
	@echo "  make test-rls       RLS 隔离集成测试"
	@echo "  make test-isolation 越权负向矩阵"
	@echo "  make api-check      契约完整性检查（示例/错误码/operationId）"
	@echo "  make gate-endpoint  一期 30 端点 + 二期 07 端点（≥3 用例）覆盖门禁"
	@echo "  make gate-tenant    受保护端点越权（跨租户/401/admin）覆盖门禁"
	@echo "  make gate-rls       租户表 RLS 策略覆盖门禁"
	@echo "  make gate-golden    金标审批门禁（schema/hash/version + 人工签署 + 覆盖矩阵）"
	@echo "  make gate-golden-structure  金标结构门禁（PR-fast，无人工依赖）"
	@echo "  make sdk            由 openapi.json 生成前端 SDK"
	@echo "  make verify-p1      一期全部断言（一条命令全绿）"
	@echo "  make verify-p2      二期验收集成（P2 门禁逐项 PASS/FAIL/SKIP）"
	@echo "  make e2e            Playwright 关键路径（自动复用/启动服务 + seed-full）"
	@echo "  make verify-p3      三期验收集成（e2e + 变异 + 性能门禁，逐项清单）"
	@echo "  make demo-p1        5 分钟演示脚本"

# ── 环境 ────────────────────────────────────────────────────
.PHONY: env
env:
	@test -f $(ENV_FILE) || (cp infra/.env.example $(ENV_FILE) && echo "已生成 .env（本地默认值）")

.PHONY: db-up
db-up:
	@echo "→ 启动 docker compose PostgreSQL"
	@$(COMPOSE) up -d db
	@$(COMPOSE) exec -T db pg_isready -U postgres -d postgres -t 30

.PHONY: db-bootstrap
db-bootstrap:
	@echo "→ 在本机 PostgreSQL 创建角色与库（无 Docker 时的替代路径）"
	@psql -v ON_ERROR_STOP=1 -U $(SUPERUSER) -d postgres -v dbname=$(DB_NAME) -f scripts/db_bootstrap.sql

.PHONY: db-down
db-down:
	@$(COMPOSE) down

# db-reset 双模式：按有效端口选路径（环境变量 > .env > 默认 5433）。
# 5433（Docker compose）：销毁数据卷彻底重建；其余（本机 PG，如 5432）：TRUNCATE 全部
# 数据表（保留表结构与 schema_version）后重跑迁移。自动化测试的 TRUNCATE 只允许打
# Docker 开发库，本机库的清理由此显式人工入口承担。
.PHONY: db-reset
db-reset:
	@port="$${STOCK_DB_PORT:-$$(grep -E '^STOCK_DB_PORT=' $(ENV_FILE) 2>/dev/null | tail -n1 | cut -d= -f2)}"; \
	port="$${port:-5433}"; \
	if [ "$$port" = "5433" ]; then \
		echo "→ Docker PostgreSQL（$$port）：销毁数据卷并重建"; \
		$(COMPOSE) down -v && $(MAKE) db-up && $(MAKE) migrate; \
	else \
		echo "→ 本机 PostgreSQL（$$port）：TRUNCATE 全部数据表并重跑迁移（表结构保留）"; \
		$(PY) -m stock_api.cli db-truncate && $(MAKE) migrate; \
	fi

.PHONY: migrate
migrate:
	@$(ALEMBIC) upgrade head
	@$(ALEMBIC) current

.PHONY: migrate-check
migrate-check:
	@$(ALEMBIC) check

# ── 运行 ────────────────────────────────────────────────────
.PHONY: db-version-guard
db-version-guard:
	@if [ "$$SKIP_MIGRATE_CHECK" = "1" ]; then \
		echo "⚠️  SKIP_MIGRATE_CHECK=1：跳过数据库版本预检（仅用于前端/API 局部开发）"; \
		exit 0; \
	fi; \
	db_host="$${STOCK_DB_HOST:-$$(sed -n 's/^STOCK_DB_HOST=//p' $(ENV_FILE) 2>/dev/null | tail -n1)}"; \
	db_port="$${STOCK_DB_PORT:-$$(sed -n 's/^STOCK_DB_PORT=//p' $(ENV_FILE) 2>/dev/null | tail -n1)}"; \
	db_name="$${STOCK_DB_NAME:-$$(sed -n 's/^STOCK_DB_NAME=//p' $(ENV_FILE) 2>/dev/null | tail -n1)}"; \
	db_host="$${db_host:-127.0.0.1}"; db_port="$${db_port:-5432}"; db_name="$${db_name:-stock_analyze}"; \
	log=$$(mktemp); chk=$$(mktemp); \
	if $(MAKE) -s migrate-check >"$$chk" 2>&1; then \
		cur=$$($(ALEMBIC) current 2>/dev/null | awk 'NR==1{print $$1}'); \
		rm -f "$$log" "$$chk"; \
		echo "✅ 数据库版本检查通过：$${cur:-head}（$${db_host}:$${db_port}/$${db_name}）"; \
		exit 0; \
	fi; \
	if ! $(ALEMBIC) current >"$$log" 2>&1; then \
		echo "❌ 无法连接数据库：$${db_host}:$${db_port}/$${db_name}（来自 .env 的 STOCK_DB_* 或环境变量覆盖）"; \
		echo "   底层错误：$$(tail -n 1 "$$log")"; \
		echo "   处理：确认 PostgreSQL 已启动（make db-up）且端口/账号正确，改好后重试 make dev。"; \
		echo "   若只想起前端或 API（不校验库版本）：SKIP_MIGRATE_CHECK=1 make dev"; \
		rm -f "$$log" "$$chk"; \
		exit 2; \
	fi; \
	cur=$$(awk '!/^INFO/{print $$1; exit}' "$$log"); \
	head=$$($(ALEMBIC) heads 2>/dev/null | awk 'NR==1{print $$1}'); \
	if [ -n "$$cur" ] && [ "$$cur" = "$$head" ]; then \
		echo "❌ 数据库 schema 与模型不一致（版本同为 $$cur，$${db_host}:$${db_port}/$${db_name}）"; \
		echo "   alembic check：$$(grep -E '^(ERROR|FAILED)' "$$chk" | tail -n 1 | cut -c1-240)"; \
		echo "   处理：确认差异是手工对象还是漏写迁移；仅想启动可 SKIP_MIGRATE_CHECK=1 make dev。"; \
		rm -f "$$log" "$$chk"; \
		exit 2; \
	fi; \
	rm -f "$$log" "$$chk"; \
	echo "❌ 数据库版本落后：库 $${cur:-未初始化} / 代码 $${head:-未知}（$${db_host}:$${db_port}/$${db_name}）"; \
	echo "   请执行 make migrate 后重试 make dev。"; \
	exit 2

.PHONY: dev
dev: db-version-guard
	@echo "→ api:    http://127.0.0.1:8000/api/v1/openapi.json"
	@echo "→ web:    http://127.0.0.1:5173"
	@+$(MAKE) -j3 api worker web & \
	child=$$!; \
	trap 'kill -TERM $$child 2>/dev/null' INT TERM HUP; \
	wait $$child

.PHONY: api
api:
	@$(PY) -m uvicorn stock_api.app:create_app --factory --host 127.0.0.1 --port 8000 --reload

.PHONY: worker
worker:
	@$(PY) -m stock_worker

.PHONY: web
web:
	@cd frontend && pnpm --filter web dev

# ── 部署（Docker + 宿主 Caddy）────────────────────────────
.PHONY: deploy-env-check
deploy-env-check:
	@test -f $(PROD_ENV_FILE) || { \
		echo "❌ 缺少 $(PROD_ENV_FILE)"; \
		echo "   先执行：cp infra/.env.prod.example $(PROD_ENV_FILE) 并填写密钥（该文件已被 gitignore）"; \
		exit 2; \
	}
	@unset=$$(sed -n 's/^\([A-Z0-9_]*\)=REPLACE_ME.*/\1/p' $(PROD_ENV_FILE)); \
	if [ -n "$$unset" ]; then \
		echo "❌ $(PROD_ENV_FILE) 仍有未替换的占位符（REPLACE_ME*）:"; \
		echo "$$unset" | sed 's/^/   - /'; \
		echo "   逐项填写后重试；数据库地址配置见 docs/DEPLOYMENT.md §3.4"; \
		exit 2; \
	fi

.PHONY: deploy-config
deploy-config: deploy-env-check
	@$(COMPOSE_PROD) config -q
	@echo "✅ 生产编排配置有效（$(PROD_ENV_FILE)）"

# 生产发布（与 docs/DEPLOYMENT.md §6.2 一致）：
#   ① 记录当前 TAG 到 $(PROD_OLD_TAG_FILE)（回滚目标）
#   ② 把 $(PROD_ENV_FILE) 的 TAG 改为 git sha
#   ③ 构建 api/web 后 up -d --no-build（拉取与构建分离，避免 --build 隐式重建）
.PHONY: deploy-prod
deploy-prod: deploy-env-check
	@old=$$(sed -n 's/^TAG=//p' $(PROD_ENV_FILE) | head -n1); \
	if [ -n "$$old" ]; then \
		printf '%s\n' "$$old" > $(PROD_OLD_TAG_FILE); \
		echo "→ 已记录旧版本 TAG=$$old（回滚：make deploy-fallback-prod）"; \
	else \
		echo "ℹ️  $(PROD_ENV_FILE) 未配置 TAG，跳过旧版本记录"; \
	fi
	@new=$$(git rev-parse --short HEAD 2>/dev/null || date +%Y%m%d%H%M); \
	awk -v t="$$new" 'BEGIN{done=0} /^TAG=/{print "TAG=" t; done=1; next} {print} END{if(!done) print "TAG=" t}' \
		$(PROD_ENV_FILE) > $(PROD_ENV_FILE).tmp && mv $(PROD_ENV_FILE).tmp $(PROD_ENV_FILE); \
	echo "→ 本次发布 TAG=$$new"
	@$(COMPOSE_PROD) build api web
	@$(COMPOSE_PROD) up -d --no-build
	@echo "✅ 已替换为 TAG=$$(sed -n 's/^TAG=//p' $(PROD_ENV_FILE) | head -n1)"
	@echo "→ 冒烟：./scripts/deploy-smoke.sh（或 BASE_URL=https://<域名> ./scripts/deploy-smoke.sh）"

# 回滚到上一次 deploy-prod 记录的 TAG：只换镜像，不执行 alembic downgrade
# （expand-contract 前提：旧版本兼容当前 schema；含破坏性迁移的补救见 DEPLOYMENT §6.3）
.PHONY: deploy-fallback-prod
deploy-fallback-prod: deploy-env-check
	@test -s $(PROD_OLD_TAG_FILE) || { \
		echo "❌ 缺少 $(PROD_OLD_TAG_FILE)（没有可回滚的旧 TAG 记录）"; \
		echo "   该文件由 make deploy-prod 写入；也可手工 echo <旧TAG> > $(PROD_OLD_TAG_FILE)"; \
		exit 2; \
	}
	@old=$$(sed -n '1p' $(PROD_OLD_TAG_FILE)); \
	docker image inspect stock-analyze/api:"$$old" >/dev/null 2>&1 || { \
		echo "❌ 本机没有 stock-analyze/api:$$old 镜像（可能已被清理）"; \
		echo "   可回滚镜像：docker images stock-analyze/api / stock-analyze/web"; \
		exit 2; \
	}; \
	awk -v t="$$old" 'BEGIN{done=0} /^TAG=/{print "TAG=" t; done=1; next} {print} END{if(!done) print "TAG=" t}' \
		$(PROD_ENV_FILE) > $(PROD_ENV_FILE).tmp && mv $(PROD_ENV_FILE).tmp $(PROD_ENV_FILE); \
	echo "→ 回滚 TAG=$$old"
	@$(COMPOSE_PROD) up -d --no-build
	@echo "✅ 已回滚到 TAG=$$(sed -n 's/^TAG=//p' $(PROD_ENV_FILE) | head -n1)（未执行 alembic downgrade）"
	@echo "→ 冒烟：./scripts/deploy-smoke.sh"

.PHONY: deploy-local
deploy-local: deploy-env-check
	@$(COMPOSE_LOCAL) up -d --build
	@echo "→ http://localhost （HTTP 预演；TLS 必须上云验证，见 docs/DEPLOYMENT.md §4）"
	@echo "→ http://127.0.0.1:8000/metrics （默认回环；可用 METRICS_BIND_IP 指定内网地址；停止本机 make api 以免端口冲突）"

.PHONY: deploy-scale
deploy-scale: deploy-env-check
	@$(COMPOSE_PROD) up -d --scale api=$(or $(N),2)

.PHONY: deploy-down
deploy-down: deploy-env-check
	@$(COMPOSE_PROD) down

.PHONY: deploy-logs
deploy-logs: deploy-env-check
	@$(COMPOSE_PROD) logs -f --tail=200

.PHONY: deploy-smoke
deploy-smoke:
	@./scripts/deploy-smoke.sh

# 本地 market 公共缓存 → 云主机数据库（单事务替换 + 行数核对；REMOTE/SSH_KEY/REMOTE_DIR 可覆盖）
.PHONY: sync-market-to-cloud
sync-market-to-cloud:
	@./scripts/sync-market-to-cloud.sh

# ── 数据 ────────────────────────────────────────────────────
.PHONY: seed-tenants
seed-tenants:
	@$(PY) -m stock_api.cli seed-tenants

.PHONY: seed-demo
seed-demo:
	@$(PY) -m stock_api.cli seed-demo

# E2E / Playwright：重置业务数据 → 12 个月账单 → 派生数据 → 报告/聊天（可重复执行）
.PHONY: seed-full
seed-full:
	@$(PY) -m stock_api.cli seed-full

# 清空业务数据并校正 platform.schema_version（清库后 API 可直接启动）
.PHONY: seed-reset
seed-reset:
	@$(PY) -m stock_api.cli seed-reset

# 重建全部账号的 rounds/assets/nav/metrics/trade_flags（幂等）
.PHONY: seed-rebuild
seed-rebuild:
	@$(PY) -m stock_api.cli seed-rebuild

.PHONY: sync-market
sync-market:
	@$(PY) -m stock_api.cli sync-market $(ARGS)

.PHONY: sync-instruments
sync-instruments:
	@$(PY) -m stock_api.cli sync-instruments $(ARGS)

.PHONY: sync-sectors
sync-sectors:
	@$(PY) -m stock_api.cli sync-sectors $(ARGS)

.PHONY: sync-sector-industry
sync-sector-industry:
	@$(PY) -m stock_api.cli sync-sector-industry $(ARGS)

.PHONY: sync-sector-concept
sync-sector-concept:
	@$(PY) -m stock_api.cli sync-sector-concept $(ARGS)

.PHONY: sync-sector-bars
sync-sector-bars:
	@$(PY) -m stock_api.cli sync-sector-bars $(ARGS)

.PHONY: build-trade-flags
build-trade-flags:
	@$(PY) -m stock_api.cli build-trade-flags $(ARGS)

.PHONY: index-docs
index-docs:
	@$(PY) -m stock_api.cli index-docs $(ARGS)

.PHONY: purge-email-codes
purge-email-codes:
	@$(PY) -m stock_api.cli purge-email-codes $(ARGS)

.PHONY: purge-audit
purge-audit:
	@$(PY) -m stock_api.cli purge-audit $(ARGS)

# ── 质量 ────────────────────────────────────────────────────
.PHONY: lint
lint:
	@$(UV) ruff check backend
	@$(UV) ruff format --check backend
	@cd frontend && pnpm -r lint

.PHONY: format
format:
	@$(UV) ruff check --fix backend
	@$(UV) ruff format backend

.PHONY: typecheck
typecheck:
	@$(UV) mypy backend/packages backend/services
	@$(UV) lint-imports
	@cd frontend && pnpm -r typecheck

.PHONY: test
test:
	@$(UV) pytest -m "not integration and not api and not live" -q

.PHONY: test-core
test-core:
	@$(UV) pytest backend/tests/unit/core --cov=stock_core --cov-fail-under=100 -q

.PHONY: test-contracts
test-contracts:
	@$(UV) pytest backend/tests/unit/contracts -q

.PHONY: test-api
test-api:
	@$(UV) pytest backend/tests/api -q

.PHONY: test-integration
test-integration:
	@$(UV) pytest -m "integration and not live" -q

.PHONY: test-rls
test-rls:
	@$(UV) pytest backend/tests/integration/test_rls_isolation.py -q

.PHONY: test-isolation
test-isolation:
	@$(UV) pytest -m "isolation" -q

# ── Period2-01/02（FIFO 核心 + 回合落库/端点）────────────────
.PHONY: test-review
test-review:
	@$(UV) pytest backend/tests/unit/review backend/tests/integration/test_rounds_rebuild.py backend/tests/integration/test_assets_incremental.py -q

# ── Period2-05/06（指标注册表与执行引擎）────────────────────
.PHONY: test-engine
test-engine:
	@$(UV) pytest backend/tests/unit/core --cov=stock_core --cov-fail-under=100 -q
	@$(UV) pytest backend/tests/unit/review -q

# ── Period2-07（三域指标）：§11 验收剧本前置 ─────────────────
.PHONY: test-metrics
test-metrics:
	@$(UV) pytest backend/tests/unit/core --cov=stock_core --cov-fail-under=100 -q
	@$(UV) pytest backend/tests/unit/review -q
	@$(UV) pytest backend/tests/golden backend/tests/oracle -q
	@$(UV) pytest backend/tests/contract/test_metric_plugin.py -q
	@$(PY) scripts/ci/gate_golden_approval.py --mode structure

.PHONY: test-perf
test-perf:
	@$(UV) pytest backend/tests/perf -q

.PHONY: chat-events-cleanup
chat-events-cleanup:
	@$(PY) -m stock_api.cli chat-events-cleanup $(ARGS)

.PHONY: test-chat
test-chat:
	@$(UV) pytest backend/tests/unit/delivery/chat backend/tests/api/test_chat.py -q

.PHONY: test-p2
test-p2:
	@$(UV) pytest backend/tests/unit/core --cov=stock_core --cov-fail-under=100 -q
	@$(UV) pytest backend/tests/unit/review backend/tests/integration -m "not live" -q
	@$(UV) pytest backend/tests/api -q
	@$(UV) pytest -m "isolation" -q
	@$(UV) pytest backend/tests/contract -q
	@$(PY) scripts/ci/gate_endpoint_coverage.py
	@$(PY) scripts/ci/gate_tenant_coverage.py
	@$(PY) -m stock_api.cli api-check
	@$(PY) -m stock_api.cli api-snapshot --check

.PHONY: test-architecture
test-architecture:
	@$(UV) pytest backend/tests/architecture -q

.PHONY: api-check
api-check:
	@$(PY) -m stock_api.cli api-check

.PHONY: api-snapshot
api-snapshot:
	@$(PY) -m stock_api.cli api-snapshot

.PHONY: sdk
sdk:
	@$(PY) -m stock_api.cli sdk

.PHONY: api-coverage
api-coverage:
	@$(PY) -m stock_api.cli api-coverage

.PHONY: gate-endpoint
gate-endpoint:
	@$(PY) scripts/ci/gate_endpoint_coverage.py

.PHONY: gate-tenant
gate-tenant:
	@$(PY) scripts/ci/gate_tenant_coverage.py

.PHONY: gate-rls
gate-rls:
	@$(PY) scripts/ci/gate_rls_coverage.py

.PHONY: gate-golden
gate-golden:
	@$(PY) scripts/ci/gate_golden_approval.py

.PHONY: gate-golden-structure
gate-golden-structure:
	@$(PY) scripts/ci/gate_golden_approval.py --mode structure

# ── Period2-07（三域指标）变异测试（§8.9 / D-16）────────────
# mutation：PR 用——mutmut 自带按函数哈希的增量缓存，只重跑受影响 mutant。
# mutation-full：nightly 用——清缓存全量重跑。
# 软链：mutmut 3.8 要求「文件路径推导模块名 == 运行时 import 名」，monorepo 的
# backend/packages/core/src/stock_core 不满足，故在仓库根建同名软链（已 gitignore）。
.PHONY: mutation
mutation:
	@ln -sfn backend/packages/core/src/stock_core stock_core
	@$(UV) mutmut run
	@$(UV) mutmut export-cicd-stats
	@$(PY) scripts/ci/gate_mutation_score.py

.PHONY: mutation-full
mutation-full:
	@ln -sfn backend/packages/core/src/stock_core stock_core
	rm -rf mutants
	@$(UV) mutmut run
	@$(UV) mutmut export-cicd-stats
	@$(PY) scripts/ci/gate_mutation_score.py

.PHONY: verify-p1
verify-p1:
	@$(PY) -m stock_api.cli verify-p1

# ── 分期验收集成（逐项 PASS/FAIL/SKIP；失败非零退出）──────────
# verify-p2：test-p2 + test-metrics 拆成独立条目 + gate-golden（approval）
# e2e：Playwright 关键路径；无 E2E_BASE_URL 时自动 seed-full 并启动 api/worker/web
# verify-p3：e2e + 全量变异 + Pf-10 性能门禁，P3 未实现项显式 SKIP
.PHONY: verify-p2
verify-p2:
	@bash scripts/ci/verify_p2.sh

.PHONY: e2e
e2e:
	@bash scripts/ci/run_e2e.sh

.PHONY: verify-p3
verify-p3:
	@bash scripts/ci/verify_p3.sh

.PHONY: demo-p1
demo-p1:
	@$(PY) -m stock_api.cli demo-p1
