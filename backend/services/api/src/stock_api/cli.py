"""`stock_api.cli` —— 本地运维 / 演示命令入口（对应 Makefile 目标）。

全部子命令都用 `uv run python -m stock_api.cli <cmd>` 调用；只依赖标准库
（`argparse` + `asyncio`），不引入 `click`/`typer` 等三方 CLI 依赖。

子命令一览：seed-tenants / seed-demo / seed-full / seed-reset / seed-rebuild /
sync-market / sync-instruments / sync-benchmark / sync-sectors / sync-sector-bars /
api-check / api-snapshot / sdk / api-coverage / verify-p1 / demo-p1 / db-truncate /
chat-events-cleanup / purge-email-codes / purge-audit。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Callable, Coroutine
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import create_async_engine
from stock_contracts.clock import SHANGHAI, FrozenClock, SystemClock
from stock_contracts.enums import ImportBatchStatus, Role
from stock_contracts.errors import CATALOG, ApiError
from stock_core.values import Ratio
from stock_ledger.application.imports import commit_batch
from stock_ledger.application.preview import (
    create_preview,
    default_object_store,
    save_mapping,
    save_types,
)
from stock_ledger.fixtures import generate_e2e_bill, generate_huatai_bill, generate_market_quotes
from stock_ledger.market import create_market_source
from stock_ledger.models import Trade
from stock_ledger.parsers.mapping import MappingItem, MappingPlan
from stock_ledger.repositories.imports import ImportBatchRepository
from stock_ledger.repositories.rules import seed_system_rules
from stock_platform.config import REPO_ROOT, get_settings
from stock_platform.db import Database
from stock_platform.jobs import JobQueue
from stock_platform.kb.indexer import IndexDocsError, index_docs
from stock_platform.market_live import (
    ADJUST,
    CURRENT_DAY_PULL_AFTER,
    sync_pull_end,
    validate_symbols,
)
from stock_platform.market_models import BenchmarkMember, DailyBar, Instrument
from stock_platform.models import (
    ChatConversation,
    ChatLlmCall,
    ChatMessage,
    ChatToolCall,
    ChatTurn,
    ChatTurnEvent,
)
from stock_platform.repositories.chat import ChatRepository
from stock_platform.repositories.email_codes import (
    EmailCodeThrottleRepository,
    EmailVerificationRepository,
)
from stock_platform.repositories.users import UserRepository
from stock_platform.sector_fixture import generate_sector_fixture
from stock_platform.sector_source import create_live_sector_source
from stock_platform.security import hasher_for
from stock_platform.symbols import needs_quote
from stock_review.application.report_build import build_period
from stock_review.metrics.context import parse_period_label
from stock_review.models import Report
from stock_review.trade_flags import build_trade_flags_for_user, load_flag_config

from stock_api.version import APP_VERSION, SCHEMA_VERSION

# ── 常量 ────────────────────────────────────────────────────────
API_PREFIX = "/api/v1"
ROOT_MARK = "（根）"
OPENAPI_SELF_REF = "/openapi.json"
DEMO_CLOCK = "2026-10-01T09:30:00+08:00"
# 固定本地测试/体验账号：1234@dev.com / 1234（仅在本地 seed 使用，禁止生产）。
DEFAULT_PASSWORD = "1234"
# 邮箱必须满足 EmailStr（带点的域名），否则 seed 出来的账号无法经 API 登录。
DEMO_ACCOUNTS: tuple[tuple[str, str, Role, int | None], ...] = (
    ("1234@dev.com", "体验账号（有业务数据）", Role.USER, 7),
    ("a@demo.example.com", "隔离对照账号 A（有业务数据）", Role.USER, 7),
    ("b@demo.example.com", "隔离对照账号 B（有业务数据）", Role.USER, 13),
    ("admin@demo.example.com", "运维管理员（不可读写业务明细）", Role.ADMIN, None),
)
DEMO_EMAIL = "1234@dev.com"

CATALOG_PATH = REPO_ROOT / "docs/architecture/v2/API-Catalog.md"
DEV_PLAN_PATH = REPO_ROOT / "docs/DEV-PLAN-v2.md"
CONTRACTS_PATH = REPO_ROOT / "contracts/openapi.json"
MARKET_DIR = REPO_ROOT / "fixtures/market"
# E2E（Playwright）账单：12 个自然月、5 只证券、买卖配对；CLI 导入与自动化上传共用。
E2E_BILL_NAME = "bill_e2e_12m.xlsx"
SDK_OUTPUT = REPO_ROOT / "frontend/packages/api-client/src/api/generated/schema.d.ts"
SDK_INPUT_REL = "../contracts/openapi.json"


def emit(*parts: object) -> None:
    """统一输出行（绕过 ruff T20：CLI 大量输出，集中在此处）。"""
    sys.stdout.write(" ".join(str(part) for part in parts) + "\n")


def fail(message: str) -> int:
    emit(f"❌ {message}")
    return 1


# ── Markdown 文档解析 ───────────────────────────────────────────
def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _section(text: str, number: int) -> str:
    match = re.search(rf"^## §{number}\b(.*?)(?=^## §|\Z)", text, re.S | re.M)
    if match is None:
        raise SystemExit(f"无法在 {CATALOG_PATH.name} 中定位 §{number}")
    return match.group(1)


def _table_rows(block: str, ncols: int) -> list[list[str]]:
    """严格解析 Markdown 表格：只取「恰好 ncols 列」的数据行（避开代码块里的 `|`）。"""
    rows: list[list[str]] = []
    for line in block.splitlines():
        stripped = line.strip()
        if not stripped.startswith("|") or not stripped.endswith("|"):
            continue
        cells = [cell.strip() for cell in stripped.strip("|").split("|")]
        if len(cells) != ncols:
            continue
        if all(set(cell) <= set("-: ") for cell in cells):
            continue
        rows.append(cells)
    return rows


def _norm_path(raw: str) -> str:
    return raw.replace(ROOT_MARK, "").strip().strip("`").strip()


def load_catalog() -> tuple[list[dict[str, Any]], dict[str, str], set[str]]:
    """返回（§1 端点行, §6 API-ID→P, §3 错误码集合）。"""
    text = _read(CATALOG_PATH)
    endpoints: list[dict[str, Any]] = []
    for cells in _table_rows(_section(text, 1), 10):
        if cells[0] == "API-ID":
            continue
        endpoints.append(
            {
                "api_id": cells[0],
                "method": cells[1].upper(),
                "path": _norm_path(cells[2]),
                "root": ROOT_MARK in cells[2],
                "fr": cells[4],
                "priority": cells[8],
            }
        )
    acceptance = {
        cells[0]: cells[4]
        for cells in _table_rows(_section(text, 6), 5)
        if cells[0].startswith("API-")
    }
    codes = {
        cells[0] for cells in _table_rows(_section(text, 3), 6) if cells[0] and cells[0] != "code"
    }
    return endpoints, acceptance, codes


def load_phases() -> dict[str, str]:
    """DEV-PLAN 附录 A.1：API-ID → 期次（一/二/三）。"""
    text = _read(DEV_PLAN_PATH)
    match = re.search(r"^### A\.1\b(.*?)(?=^### |^## |\Z)", text, re.S | re.M)
    if match is None:
        return {}
    phases: dict[str, str] = {}
    for cells in _table_rows(match.group(1), 6):
        for index in (0, 3):
            if cells[index].startswith("API-"):
                phases[cells[index]] = cells[index + 1]
    return phases


# ── OpenAPI 契约 ───────────────────────────────────────────────
def openapi_spec() -> dict[str, Any]:
    from stock_api.app import create_app

    return create_app().openapi()


def spec_operations(spec: dict[str, Any]) -> list[tuple[str, str, dict[str, Any]]]:
    operations: list[tuple[str, str, dict[str, Any]]] = []
    for path, item in spec.get("paths", {}).items():
        for method, operation in item.items():
            if method.lower() in ("get", "post", "put", "patch", "delete"):
                operations.append((method.lower(), path, operation))
    return operations


def coverage_map(
    endpoints: list[dict[str, Any]], spec_set: set[tuple[str, str]]
) -> dict[str, bool]:
    covered: dict[str, bool] = {}
    for row in endpoints:
        path = row["path"]
        if path.endswith(OPENAPI_SELF_REF):
            # OpenAPI 文档端点（契约快照）：FastAPI 自引用，不列入 spec.paths，视为已实现
            covered[row["api_id"]] = True
            continue
        if path.startswith(API_PREFIX):
            candidates = [path]
        elif row["root"]:
            # 标注「根」的端点：真实路径不在公共前缀下（如 /healthz、/version）
            candidates = [path, API_PREFIX + path]
        else:
            # 总表 Path 省略公共前缀，真实路径一定带前缀
            candidates = [API_PREFIX + path]
        method = row["method"].lower()
        covered[row["api_id"]] = any((method, cand) in spec_set for cand in candidates)
    return covered


# ── api-check ──────────────────────────────────────────────────
def _api_check() -> int:
    spec = openapi_spec()
    operations = spec_operations(spec)
    spec_set = {(method, path) for method, path, _ in operations}
    endpoints, acceptance, section3_codes = load_catalog()
    phases = load_phases()
    covered = coverage_map(endpoints, spec_set)

    emit("== 契约完整性检查（api-check）==")
    emit(f"spec：{len(spec.get('paths', {}))} 条路径 / {len(operations)} 个操作")
    emit(f"文档：{len(endpoints)} 个 API-ID（§1）/ {len(acceptance)} 条验收（§6）")

    # (a) 端点覆盖：一期缺失只报「未实现」不判失败（以 §6 P0/P1 且属于一期 为口径）
    missing_required: list[dict[str, Any]] = []
    missing_later: list[dict[str, Any]] = []
    for row in endpoints:
        if covered[row["api_id"]]:
            continue
        required = phases.get(row["api_id"]) == "一" and acceptance.get(row["api_id"]) in (
            "P0",
            "P1",
        )
        (missing_required if required else missing_later).append(row)
    emit(
        f"[a] 端点覆盖：已实现 {sum(covered.values())}/{len(endpoints)}；"
        f"一期未实现 {len(missing_required)} 个；后续期次未实现 {len(missing_later)} 个"
    )
    for row in missing_required:
        emit(
            f"    · 未实现（一期 {acceptance.get(row['api_id'], '?')}）："
            f"{row['api_id']} {row['method']} {row['path']}"
        )
    if missing_later:
        listed = "、".join(row["api_id"] for row in missing_later)
        emit(f"    · 未实现（后续期次，非本期范围）：{listed}")
    for row in endpoints:
        if row["path"].endswith(OPENAPI_SELF_REF):
            emit(
                f"    · {row['api_id']} {row['path']}：契约快照端点，"
                "FastAPI OpenAPI 自引用不列入 paths（按已实现计）"
            )

    # (b) operationId 唯一
    # spec 是 FastAPI 生成的动态 dict，`.get()` 静态为 `Any | None`；标注 list[Any]
    # 以便下游 sorted/join 通过（运行时不做转换，语义与原先一致）。
    operation_ids: list[Any] = [operation.get("operationId") for _, _, operation in operations]
    duplicates = sorted({oid for oid in operation_ids if operation_ids.count(oid) > 1})

    # (c) §3 错误码 vs stock_contracts.errors.CATALOG
    catalog_codes = {code.value for code in CATALOG}
    codes_missing_in_catalog = sorted(section3_codes - catalog_codes)
    codes_extra_in_catalog = sorted(catalog_codes - section3_codes)
    emit(
        f"[c] 错误码：§3={len(section3_codes)} CATALOG={len(catalog_codes)}"
        f"（§3 缺于 CATALOG {len(codes_missing_in_catalog)} 个；"
        f"CATALOG 多于 §3 {len(codes_extra_in_catalog)} 个）"
    )
    if codes_extra_in_catalog:
        emit(
            "    · 提示：以下 code 已在 CATALOG 实现但 §3 表未收录，建议补录文档："
            + "、".join(codes_extra_in_catalog)
        )

    # (d) 非运维端点必须用 application/problem+json 声明错误响应（RFC 7807）
    without_problem: list[tuple[str, str, str]] = []
    for method, path, operation in operations:
        if "ops" in (operation.get("tags") or []):
            continue
        responses = operation.get("responses", {})
        has_problem = any(
            not str(code).startswith("2")
            and "application/problem+json" in (response.get("content") or {})
            for code, response in responses.items()
        )
        if not has_problem:
            without_problem.append((method, path, str(operation.get("operationId"))))
    emit(
        f"[d] 错误响应：非运维端点 {len(operations) - _ops_count(operations)} 个，"
        f"缺 problem+json {len(without_problem)} 个"
    )
    for method, path, oid in without_problem:
        emit(f"    · {method.upper()} {path}（{oid}）无 application/problem+json 错误响应")

    # (e) §7.4 契约元数据：2xx 示例 / x-* / Error schema / problem+json 引用 / 码一致
    from stock_api.openapi_meta import validate_contract

    contract_violations = validate_contract(spec)
    emit(f"[e] 契约元数据（§7.4）：违规 {len(contract_violations)} 条")
    for violation in contract_violations[:20]:
        emit(f"    · {violation}")
    if len(contract_violations) > 20:
        emit(f"    · … 其余 {len(contract_violations) - 20} 条省略")

    failures: list[str] = []
    if missing_required:
        missing_ids = "、".join(row["api_id"] for row in missing_required)
        failures.append(f"一期端点未实现：{missing_ids}")
    if duplicates:
        failures.append(f"operationId 不唯一：{'、'.join(duplicates)}")
    if codes_missing_in_catalog:
        failures.append(f"§3 错误码未在 CATALOG 实现：{'、'.join(codes_missing_in_catalog)}")
    if without_problem:
        failures.append(f"{len(without_problem)} 个端点缺少 problem+json 错误响应")
    if contract_violations:
        failures.append(f"契约元数据违规 {len(contract_violations)} 条（见 [e]）")

    emit("")
    if failures:
        emit("❌ api-check 失败：")
        for item in failures:
            emit(f"    - {item}")
        return 1
    emit("✅ api-check 通过（端点覆盖 / operationId 唯一 / 错误码一致 / 示例与 x-* 齐备）")
    if missing_required:
        emit(
            f"⚠ 注意：{len(missing_required)} 个一期端点尚未实现（见上文 [a] 段），"
            "按约定只报「未实现」，不阻断。"
        )
    return 0


def _ops_count(operations: list[tuple[str, str, dict[str, Any]]]) -> int:
    return sum(1 for _, _, operation in operations if "ops" in (operation.get("tags") or []))


# ── api-coverage ───────────────────────────────────────────────
def _api_coverage() -> int:
    spec = openapi_spec()
    spec_set = {(method, path) for method, path, _ in spec_operations(spec)}
    endpoints, _, _ = load_catalog()
    covered = coverage_map(endpoints, spec_set)
    phases = load_phases()

    order = ["L1", "L2", "L3", "L4", "L5", "其他（L6+/非 L）"]
    groups: dict[str, list[dict[str, Any]]] = {key: [] for key in order}
    for row in endpoints:
        match = re.search(r"L(\d+)", row["fr"])
        key = f"L{match.group(1)}" if match else order[-1]
        if key not in groups:
            key = order[-1]
        groups[key].append(row)

    emit("== API 覆盖（api-coverage，按 §1 FR 的 L 值分组）==")
    for key in order:
        items = groups[key]
        if not items:
            continue
        done = sum(1 for row in items if covered[row["api_id"]])
        emit(f"\n[{key}] 覆盖 {done}/{len(items)}")
        for row in items:
            mark = "✓" if covered[row["api_id"]] else "✗"
            phase = phases.get(row["api_id"], "?")
            emit(f"  {mark} {row['api_id']} {row['method']} {row['path']}（{phase}期）")
    return 0


# ── api-snapshot ───────────────────────────────────────────────
def _normalized_spec() -> str:
    spec = openapi_spec()
    return json.dumps(spec, sort_keys=True, indent=2, ensure_ascii=False) + "\n"


def _git_drift() -> int | None:
    try:
        result = subprocess.run(
            ["git", "diff", "--exit-code", "--", "contracts/openapi.json"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
    except FileNotFoundError:  # pragma: no cover - 无 git 环境
        return None
    return result.returncode


def _api_snapshot(check: bool) -> int:
    text = _normalized_spec()
    if check:
        if not CONTRACTS_PATH.exists():
            return fail(
                f"{CONTRACTS_PATH.relative_to(REPO_ROOT)} 不存在；"
                "请先运行 `uv run python -m stock_api.cli api-snapshot` 生成快照"
            )
        current = CONTRACTS_PATH.read_text(encoding="utf-8")
        if current != text:
            emit("契约快照与当前实现不一致（存在漂移）：")
            emit(f"  已提交/工作区 {len(current)} 字节 vs 重新生成 {len(text)} 字节")
            emit("  重新运行 api-snapshot 覆盖，或确认变更后提交 contracts/openapi.json")
            return 1
        emit("✅ 契约快照无漂移（与 create_app().openapi() 规范化结果一致）")
        return 0

    CONTRACTS_PATH.parent.mkdir(parents=True, exist_ok=True)
    CONTRACTS_PATH.write_text(text, encoding="utf-8")
    emit(f"已写入 {CONTRACTS_PATH.relative_to(REPO_ROOT)}（{len(text)} 字节）")
    drift = _git_drift()
    if drift == 0:
        emit("git diff --exit-code：快照与版本库一致，无未提交漂移")
    elif drift == 1:
        emit("git diff --exit-code：存在未提交漂移（刚生成的快照尚未提交）")
    else:
        emit("git diff --exit-code：当前非 git 工作区，跳过漂移判定")
    return 0


# ── sdk ────────────────────────────────────────────────────────
def _sdk() -> int:
    if not CONTRACTS_PATH.exists():
        return fail(
            "contracts/openapi.json 不存在；请先运行 `uv run python -m stock_api.cli api-snapshot`"
        )
    SDK_OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    # 生成器固定在 frontend/packages/api-client 的 devDependencies（7.4.4），
    # 走 workspace 本地 bin，避免 `pnpm dlx` 临时下载导致的版本漂移/离线不可复现。
    command = [
        "pnpm",
        "--filter",
        "@sa/api-client",
        "exec",
        "openapi-typescript",
        str(CONTRACTS_PATH),
        "-o",
        str(SDK_OUTPUT),
    ]
    emit(f"→ 在 frontend/ 执行：{' '.join(command)}")
    try:
        result = subprocess.run(
            command,
            cwd=REPO_ROOT / "frontend",
            capture_output=True,
            text=True,
            check=False,
        )
    except FileNotFoundError:
        return fail(
            "未找到 pnpm 可执行文件。请安装 pnpm（https://pnpm.io）后重试："
            "`cd frontend && pnpm dlx openapi-typescript ...`"
        )
    if result.returncode != 0:
        emit(result.stdout.strip())
        emit(result.stderr.strip())
        return fail(
            "openapi-typescript 生成失败（常见原因：frontend 依赖未安装）。"
            "请执行 `cd frontend && pnpm install` 后重试："
            "`cd frontend && pnpm --filter @sa/api-client exec openapi-typescript "
            "../contracts/openapi.json -o packages/api-client/src/api/generated/schema.d.ts`"
        )
    emit(f"✅ 已生成 {SDK_OUTPUT.relative_to(REPO_ROOT)}")
    return 0


# ── verify-p1 ──────────────────────────────────────────────────
# 一期 DoD 的完整门禁：静态检查 + 分层测试 + 一期 API 验收 + 越权/RLS +
# 契约完整性/快照一致性 + 前端 tsc/vitest/build。缺任一环都不算“一期验收通过”。
VERIFY_STEPS: tuple[tuple[str, list[str]], ...] = (
    ("ruff check", ["uv", "run", "ruff", "check", "backend"]),
    ("ruff format --check", ["uv", "run", "ruff", "format", "--check", "backend"]),
    ("mypy (strict)", ["uv", "run", "mypy", "backend/packages", "backend/services"]),
    ("import-linter (L1~L5)", ["uv", "run", "lint-imports"]),
    (
        "pytest 单测（不含 api/integration/live）",
        ["uv", "run", "pytest", "-m", "not integration and not api and not live", "-q"],
    ),
    (
        "core 覆盖率 100%",
        [
            "uv",
            "run",
            "pytest",
            "backend/tests/unit/core",
            "--cov=stock_core",
            "--cov-fail-under=100",
            "-q",
        ],
    ),
    (
        "pytest 一期 API 验收",
        ["uv", "run", "pytest", "backend/tests/api", "-m", "not live", "-q"],
    ),
    ("pytest 越权矩阵", ["uv", "run", "pytest", "-m", "isolation", "-q"]),
    (
        "pytest RLS 直连",
        [
            "uv",
            "run",
            "pytest",
            "backend/tests/integration/test_rls_isolation.py",
            "-m",
            "not live",
            "-q",
        ],
    ),
    ("pytest 架构约束", ["uv", "run", "pytest", "backend/tests/architecture", "-q"]),
    (
        "契约快照无漂移",
        ["uv", "run", "python", "-m", "stock_api.cli", "api-snapshot", "--check"],
    ),
    (
        "api-check（覆盖/错误码/示例/x-*）",
        ["uv", "run", "python", "-m", "stock_api.cli", "api-check"],
    ),
    (
        "gate 端点覆盖（Period1 30/30）",
        ["uv", "run", "python", "scripts/ci/gate_endpoint_coverage.py"],
    ),
    (
        "gate 越权覆盖（受保护端点）",
        ["uv", "run", "python", "scripts/ci/gate_tenant_coverage.py"],
    ),
    (
        "gate RLS 覆盖（platform/ledger/review）",
        ["uv", "run", "python", "scripts/ci/gate_rls_coverage.py"],
    ),
    ("前端 tsc typecheck", ["pnpm", "-C", "frontend", "-r", "typecheck"]),
    ("前端 vitest", ["pnpm", "-C", "frontend", "-r", "test"]),
    ("前端生产构建", ["pnpm", "-C", "frontend", "-r", "build"]),
)


def _verify_p1() -> int:
    emit("== verify-p1：一期质量门禁（一条命令全绿）==")
    emit(f"共 {len(VERIFY_STEPS)} 步；任一步失败即中止并打印已通过清单。\n")
    passed: list[str] = []
    for index, (name, command) in enumerate(VERIFY_STEPS, start=1):
        emit(f"[{index}/{len(VERIFY_STEPS)}] ▶ {name}")
        emit(f"          $ {' '.join(command)}")
        result = subprocess.run(command, cwd=REPO_ROOT, check=False)
        if result.returncode != 0:
            emit(f"\n❌ verify-p1 中止：步骤 «{name}» 失败（exit {result.returncode}）")
            emit(f"   失败命令：{' '.join(command)}")
            emit("\n勾选清单：")
            for done in passed:
                emit(f"  [x] {done}")
            emit(f"  [ ] {name}  ← 失败")
            for remaining in VERIFY_STEPS[index:]:
                emit(f"  [ ] {remaining[0]}")
            return 1
        passed.append(name)
        emit(f"          ✅ {name} 通过\n")

    emit("✅ verify-p1 全绿（一期 DoD 全部门禁通过）")
    emit("\n勾选清单：")
    for done in passed:
        emit(f"  [x] {done}")
    emit(
        "\n一期端点：30/30 已实现（见 api-check 输出）；API 验收用例覆盖见 backend/tests/api/*.py。"
    )
    return 0


# ── seed-tenants / seed-demo ───────────────────────────────────
def _seed_plan() -> list[str]:
    return [
        "1. 写入系统分类规则（ledger.summary_rule，幂等）",
        "2. 体验账号 1234@dev.com（user）：导入一份正常账单",
        "3. 隔离对照 A a@demo.example.com（user）：导入一份正常账单",
        "4. 隔离对照 B b@demo.example.com（user）：导入一份正常账单",
        "5. admin@demo.example.com（admin）：仅建账号，无业务数据",
        "6. 按 FIFO 建立回合（review.round / round_fill，幂等重建）",
        f"统一口令：{DEFAULT_PASSWORD}（四个账号共用；仅限本地）",
    ]


async def _ensure_user(db: Database, email: str, note: str, role: Role, password_hash: str) -> Any:
    async with db.session(user_id=None) as session:
        repo = UserRepository(session)
        user = await repo.by_email(email)
        if user is None:
            user = await repo.create(
                email=email, password_hash=password_hash, role=role, display_name=note
            )
            emit(f"  + 新建账号 {email}（{role}）")
        else:
            # 本地 seed 账号固定口令：已存在账号也重置到当前 DEFAULT_PASSWORD，
            # 避免旧库沿用历史弱口令导致“文档写 1234、实际登不上”。
            user.password_hash = password_hash
            await session.flush()
            emit(f"  = 账号已存在 {email}（{user.role}），口令已重置")
        return user.id


async def _import_bill(
    db: Database, clock: FrozenClock, user_id: Any, data: bytes, file_name: str
) -> None:
    async with db.session(user_id=user_id) as session:
        stats = await ImportBatchRepository(session).aggregate_stats(user_id)
        existing = sum(stats.values())
        if existing > 0:
            emit(f"  = 已有 {existing} 个导入批次，跳过导入（幂等）")
            return
        queue = JobQueue(db, clock)
        preview = await create_preview(
            session,
            clock=clock,
            settings=get_settings(),
            user_id=user_id,
            data=data,
            file_name=file_name,
            object_store=default_object_store(),
        )
        if preview.stage != "ready":
            preview = await save_mapping(
                session,
                clock=clock,
                user_id=user_id,
                preview_id=preview.preview_id,
                plan=MappingPlan(
                    header_row_index=preview.header_row_index or 0,
                    items=tuple(MappingItem.from_dict(item) for item in preview.mapping_items),
                    ignored=tuple(preview.ignored_columns),
                ),
                broker=preview.broker,
                date_format=preview.date_format,
                ack_unmapped=True,
                expected_mapping_version=preview.mapping_version,
                object_store=default_object_store(),
            )
        if preview.stage != "ready":
            preview = await save_types(
                session,
                clock=clock,
                user_id=user_id,
                preview_id=preview.preview_id,
                resolutions=[
                    {
                        "type_key": item["type_key"],
                        "discard": bool(item.get("discard")),
                        "category": item.get("category")
                        or item.get("suggested_category")
                        or "other",
                    }
                    for item in preview.type_resolutions
                ],
                expected_mapping_version=preview.mapping_version,
                object_store=default_object_store(),
            )
        emit(
            f"  预览：{preview.row_count} 行 / 解析 {preview.parsed_count} 行 / "
            f"隔离 {preview.quarantined_count} 行 / 预估新增 {preview.estimated_inserted} 行"
        )
        params: dict[str, Any] = {
            "preview_id": preview.preview_id,
            "mode": "full",
            "stage": preview.stage,
            "date_format": preview.date_format,
            "broker": preview.broker,
            "mapping_version": preview.mapping_version,
            "signature": preview.signature,
            "header_row_index": preview.header_row_index,
            "mapping_fingerprint": preview.mapping_fingerprint,
            "mapping_items": preview.mapping_items,
            "type_resolutions": preview.type_resolutions,
            "ignored_columns": preview.ignored_columns,
            "template_id": preview.template_id,
            "mapping_source": "template" if preview.template_id else "manual",
        }
        job_id, _ = await queue.enqueue(
            session,
            kind="import_commit",
            user_id=user_id,
            scope_key=f"{user_id}:{preview.preview_id}",
            params=params,
        )
        job = {"id": job_id, "user_id": str(user_id), "params": params}
        # 同步导入与 enqueue 共用一个未提交事务：此时不能让 commit_batch 走
        # `progress_committed`（它另开连接写 job_event，看不到未提交的 job/queued 事件，
        # 会撞 uq_job_event_seq 并等待本事务 → 跨连接自等待）。终态事件仍由
        # 本事务内的 queue.finish 写出。
        result = await commit_batch(queue, session, job, clock, publish_progress=False)
        emit(f"  提交结果：{json.dumps(result, ensure_ascii=False, default=str)}")

        emit("  分类：已按类型确认结果写入")

        # 导入成功即建立回合（CLI 直接调用 commit_batch，不经过 worker 的自动入队，
        # 因此这里显式跑一次全量重建；与 worker 路径同样幂等）。
        if result.get("status") == ImportBatchStatus.SUCCEEDED.value:
            from stock_review.application.rebuild import rebuild_rounds_for_user

            rebuilt = await rebuild_rounds_for_user(
                session, user_id=user_id, clock=clock, scope="full"
            )
            emit(
                f"  回合：{rebuilt.rounds_closed} 个已平仓 / {rebuilt.rounds_open} 个持仓中 / "
                f"{rebuilt.fills} 笔 FIFO 配对"
            )


async def _seed(db: Database, clock: FrozenClock, market_bill: bool) -> int:
    async with db.session(user_id=None) as session:
        seeded = await seed_system_rules(session)
    emit(f"系统分类规则：新增 {seeded} 条（幂等，重复执行为 0）")

    password_hash = hasher_for().hash(DEFAULT_PASSWORD)
    for email, note, role, seed in DEMO_ACCOUNTS:
        emit(f"\n账号 {email}：{note}")
        user_id = await _ensure_user(db, email, note, role, password_hash)
        if seed is None:
            emit("  = 管理员仅建账号，不写入业务数据")
            continue
        async with db.session(user_id=user_id) as session:
            trade_count = await session.scalar(
                select(func.count())
                .select_from(Trade)
                .where(Trade.user_id == user_id, Trade.deleted_at.is_(None))
            )
        if trade_count:
            emit(f"  = 已有 {trade_count} 条有效流水，跳过导入")
            continue
        data = generate_huatai_bill(seed=seed, months=3, count=120)
        file_name = "bill_huatai.xlsx" if market_bill else "huatai_2024.xlsx"
        await _import_bill(db, clock, user_id, data, file_name)
    return 0


def _ensure_fixture(path: Path, factory: Callable[[], bytes]) -> bool:
    """夹具只在缺失时生成；已存在一律跳过（返回是否新建）。

    不同 openpyxl 版本写 xlsx 的 docProps/zip 元数据字节可能不同（内容等价），
    无条件重写会把已跟踪的夹具标脏。夹具是仓库资产：需要升级内容时由人删除后重跑。
    """
    if path.exists():
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(factory())
    return True


def write_market_fixtures() -> dict[str, Path]:
    """确定性行情/账单夹具（离线可复现，写入 fixtures/market/）。

    行情 JSON 与 `stock_ledger.market.ReplayMarketDataSource` 的读取契约同源：
    由 `generate_market_quotes()` 生成（固定日期/排序、无运行时刻戳）。
    已存在的文件不重写（避免本机 openpyxl/生成器差异产生非确定性 git diff）；
    缺失时才按生成器补齐。
    """
    bill = MARKET_DIR / "bill_huatai.xlsx"
    _ensure_fixture(bill, lambda: generate_huatai_bill(seed=42, months=3, count=120))
    quotes = MARKET_DIR / "quotes.json"
    _ensure_fixture(quotes, generate_market_quotes)
    sectors = MARKET_DIR / "sectors.json"
    _ensure_fixture(sectors, generate_sector_fixture)
    return {"bill": bill, "quotes": quotes, "sectors": sectors}


async def _run_seed(label: str, market_bill: bool) -> int:
    db = Database(get_settings(), role="app")
    try:
        await _seed(db, FrozenClock(DEMO_CLOCK), market_bill=market_bill)
    except Exception as exc:
        emit(f"\n❌ {label} 失败：{type(exc).__name__}: {exc}")
        if isinstance(exc, KeyError) and str(exc) == "4":
            emit(
                "   上游缺口：stock_core/values.py 的 _QUANT 缺 scale=4（数量 1e-4 定点），"
                "导致 Qty.__str__ 抛 KeyError；"
            )
            emit(
                '   需上游在 `_QUANT` 中补齐 `4: Decimal("0.0001")` 后，'
                "账单预览/导入方能跑通（本 CLI 不越权修改 packages）。"
            )
        else:
            emit("   请检查本地 PostgreSQL 可用性与 .env 配置。")
        return 1
    finally:
        await db.dispose()
    emit(f"\n✅ {label} 完成")
    return 0


async def _seed_demo() -> int:
    fixtures = write_market_fixtures()
    emit("行情回放夹具已写入：")
    for key, path in fixtures.items():
        emit(f"  - {key}: {path.relative_to(REPO_ROOT)}")
    return await _run_seed("seed-demo（演示数据 + 行情回放就绪）", market_bill=True)


async def _seed_tenants() -> int:
    return await _run_seed("seed-tenants（体验账号 / A / B / admin 就绪）", market_bill=False)


# ── seed-full / seed-reset / seed-rebuild（E2E / Playwright）──────────
def _seed_full_plan() -> list[str]:
    return [
        "1. 清空本地业务数据（保留表结构、platform.schema_version、market.instrument 别名）",
        "2. 写确定性夹具：12 个月 E2E 账单 + 5 只证券/基准行情 + 板块",
        "3. 写入系统分类规则、4 个账号（1234@dev.com / A / B / admin）",
        "4. 导入 12 个月账单（5 只证券买卖配对、不超卖），每账号 60 个已平仓回合 + 1 个持仓",
        "5. 按月重建 rounds → assets → nav → metrics，并构建 trade_flag",
        "6. 种子月报（succeeded + failed）与聊天回放（turn/tool/LLM trace）",
        "统一口令：1234（仅限本地）",
    ]


def _display_path(path: Path) -> str:
    """仓库内路径显示为相对路径；测试/临时目录回退为绝对路径。"""
    try:
        return str(path.relative_to(REPO_ROOT))
    except ValueError:
        return str(path)


def _write_e2e_bill() -> Path:
    """准备 E2E 账单（与 API 上传共用同一份；已存在不重写，缺失才生成）。"""
    path = MARKET_DIR / E2E_BILL_NAME
    _ensure_fixture(path, generate_e2e_bill)
    return path


async def _reset_business_data() -> str:
    """清空业务/缓存数据并恢复 schema_version（owner 连接，仅本机）。

    与 `db-truncate` 的区别：额外把 `platform.schema_version` 校正到当前代码版本，
    保证清库后 API 能直接启动（`_check_schema_version` 要求 id=1 且版本一致）。
    """
    settings = get_settings()
    url = make_url(settings.owner_dsn())
    if url.host not in _RESET_ALLOWED_HOSTS:
        raise RuntimeError(f"seed-reset 只允许本机目标，当前 owner DSN 指向 {url.host}")
    engine = create_async_engine(settings.owner_dsn(), pool_pre_ping=True)
    try:
        async with engine.begin() as conn:
            rows = (
                await conn.execute(
                    text(
                        "select table_schema, table_name from information_schema.tables "
                        "where table_schema = any(:schemas) and table_type = 'BASE TABLE'"
                    ),
                    {"schemas": list(_RESET_SCHEMAS)},
                )
            ).all()
            targets = [
                f'"{schema}"."{name}"'
                for schema, name in rows
                if (schema, name) not in _RESET_EXCLUDE
            ]
            if not targets:
                raise RuntimeError("未发现可清空的数据表（迁移未执行？请先 make migrate）")
            await conn.execute(
                text(f"TRUNCATE TABLE {', '.join(targets)} RESTART IDENTITY CASCADE")
            )
            await conn.execute(
                text(
                    "insert into platform.schema_version (id, version, app_version) "
                    "values (1, :version, :app) "
                    "on conflict (id) do update set version = excluded.version, "
                    "app_version = excluded.app_version, applied_at = now()"
                ),
                {"version": SCHEMA_VERSION, "app": APP_VERSION},
            )
    finally:
        await engine.dispose()
    return str(url.host)


async def _user_months(db: Database, user_id: uuid.UUID) -> list[str]:
    """该用户有流水的月份（YYYY-MM，升序）；本轮重建按月份逐月幂等执行。"""
    async with db.session(user_id=user_id, begin=False) as session:
        rows = await session.execute(
            select(func.to_char(Trade.trade_date, "YYYY-MM"))
            .where(Trade.user_id == user_id, Trade.deleted_at.is_(None))
            .distinct()
            .order_by(text("1"))
        )
    return [str(row[0]) for row in rows]


async def _rebuild_user(
    db: Database, clock: FrozenClock, user_id: uuid.UUID, months: list[str] | None = None
) -> dict[str, int]:
    """按月执行 rounds→assets→nav→metrics + trade_flag（幂等，可重复执行）。"""
    labels = months if months is not None else await _user_months(db, user_id)
    market = create_market_source(get_settings(), session_factory=db.session, clock=clock)
    totals = {"months": 0, "rounds_closed": 0, "assets_rows": 0, "metrics": 0, "flag_rows": 0}
    for label in labels:
        async with db.session(user_id=user_id, begin=True) as session:
            built = await build_period(
                session, user_id=user_id, clock=clock, market_data=market, period=label
            )
            period = parse_period_label(label, today=clock.today())
            config, _ = await load_flag_config(session, user_id)
            flags = await build_trade_flags_for_user(
                session,
                user_id,
                period=period,
                market_data=market,
                clock=clock,
                config=config,
            )
        totals["months"] += 1
        totals["rounds_closed"] += int(built["rounds"]["rounds_closed"])
        totals["assets_rows"] += int(built["assets"]["rows_written"])
        totals["metrics"] += int(built["metrics"]["persisted"])
        totals["flag_rows"] += int(flags.rows)
    return totals


def _seed_chat_id(prefix: str, user_id: uuid.UUID, suffix: str = "") -> str:
    return f"{prefix}_{user_id.hex[:16]}{suffix}"[:40]


async def _seed_report_and_chat(db: Database, clock: FrozenClock, user_id: uuid.UUID) -> None:
    """种子一份成功的 2026-06 月报、一份失败月报和一段聊天回放（含 tool/LLM trace）。"""
    now = clock.now()
    report_id = _seed_chat_id("rpt_seed", user_id, "_202606")
    async with db.session(user_id=user_id, begin=True) as session:
        existing = await session.scalar(
            select(Report.report_id).where(
                Report.user_id == user_id,
                Report.type == "monthly",
                Report.period == "2026-06",
            )
        )
        if existing:
            emit("  = 月报/聊天种子已存在，跳过")
            return

        report_conv = _seed_chat_id("cnv_seedrep", user_id)
        chat_conv = _seed_chat_id("cnv_seedchat", user_id)
        session.add(
            ChatConversation(
                id=report_conv,
                user_id=user_id,
                kind="report",
                title="月报 2026-06",
                summary="",
                summary_tokens=0,
                summary_version=0,
                focus={},
                window_turns=10,
                turn_count=2,
            )
        )
        session.add(
            ChatConversation(
                id=chat_conv,
                user_id=user_id,
                kind="chat",
                title="我的复盘",
                summary="",
                summary_tokens=0,
                summary_version=0,
                focus={},
                window_turns=10,
                turn_count=1,
            )
        )
        await session.flush()

        # ① 成功月报 / ② 失败月报 / ③ 普通问答回放（含 tool/LLM trace）
        # 先落 turn 再落子表，避免无 ORM relationship 时 UoW 不保证 FK 顺序。
        turn_ok = _seed_chat_id("trn_seedrep", user_id, "_ok")
        turn_fail = _seed_chat_id("trn_seedrep", user_id, "_fail")
        turn_chat = _seed_chat_id("trn_seedchat", user_id, "_1")
        msg_user_ok = _seed_chat_id("msg_seedrep", user_id, "_u")
        msg_asst_ok = _seed_chat_id("msg_seedrep", user_id, "_a")
        msg_user_fail = _seed_chat_id("msg_seedrep", user_id, "_fu")
        msg_asst_fail = _seed_chat_id("msg_seedrep", user_id, "_fa")
        msg_user_chat = _seed_chat_id("msg_seedchat", user_id, "_u")
        msg_asst_chat = _seed_chat_id("msg_seedchat", user_id, "_a")
        body = (
            "## 一句话结论\n"
            "2026-06 组合净值上涨 3.8%，主要来自宁德时代与贵州茅台；最大回撤 -1.2%。\n\n"
            "## 关键数据\n"
            "- 期末总资产：1,086,420.00 元\n"
            "- 当月 TWR：+3.81%\n"
            "- 已平仓回合：5 个（盈利 3 / 亏损 2）\n\n"
            "## 下月动作\n"
            "1. 控制单票仓位不超过 25%；\n"
            "2. 止损线维持 -8%；\n"
            "3. 复盘亏损回合的买入理由。\n"
        )
        session.add_all(
            [
                ChatTurn(
                    id=turn_ok,
                    conversation_id=report_conv,
                    user_id=user_id,
                    user_message_id=msg_user_ok,
                    assistant_message_id=msg_asst_ok,
                    question="生成 2026-06 月报",
                    resolved_query="生成 2026-06 月报",
                    understanding={"intent": "report_generate", "period": "2026-06"},
                    context_manifest={"kinds": ["rounds", "nav", "metrics"]},
                    plan={"steps": ["trades_query", "rounds_query", "compose"]},
                    planner="rules",
                    status="ok",
                    llm_used=False,
                    fallback=False,
                    latency_ms=1200,
                    created_at=now,
                ),
                ChatTurn(
                    id=turn_fail,
                    conversation_id=report_conv,
                    user_id=user_id,
                    user_message_id=msg_user_fail,
                    assistant_message_id=msg_asst_fail,
                    question="生成 2026-05 月报",
                    resolved_query="生成 2026-05 月报",
                    understanding={"intent": "report_generate", "period": "2026-05"},
                    status="failed",
                    degrade_reason=None,
                    llm_used=True,
                    fallback=False,
                    latency_ms=30000,
                    created_at=now,
                ),
                ChatTurn(
                    id=turn_chat,
                    conversation_id=chat_conv,
                    user_id=user_id,
                    user_message_id=msg_user_chat,
                    assistant_message_id=msg_asst_chat,
                    question="我最近 3 个月的收益怎么样？",
                    resolved_query="最近 3 个月收益",
                    understanding={"intent": "returns_query", "window": "3m"},
                    context_manifest={"kinds": ["nav"]},
                    plan={"steps": ["nav_query", "answer"]},
                    planner="rules",
                    status="ok",
                    llm_used=True,
                    fallback=False,
                    latency_ms=860,
                    created_at=now,
                ),
            ]
        )
        await session.flush()

        session.add_all(
            [
                ChatMessage(
                    id=msg_user_ok,
                    conversation_id=report_conv,
                    user_id=user_id,
                    turn_id=turn_ok,
                    role="user",
                    content="生成 2026-06 月报",
                    token_count=8,
                    status="ok",
                    created_at=now,
                ),
                ChatMessage(
                    id=msg_asst_ok,
                    conversation_id=report_conv,
                    user_id=user_id,
                    turn_id=turn_ok,
                    role="assistant",
                    content=body,
                    token_count=180,
                    status="ok",
                    created_at=now,
                ),
                ChatMessage(
                    id=msg_user_fail,
                    conversation_id=report_conv,
                    user_id=user_id,
                    turn_id=turn_fail,
                    role="user",
                    content="生成 2026-05 月报",
                    token_count=8,
                    status="ok",
                    created_at=now,
                ),
                ChatMessage(
                    id=msg_asst_fail,
                    conversation_id=report_conv,
                    user_id=user_id,
                    turn_id=turn_fail,
                    role="assistant",
                    content="报告生成失败：上游模型超时，请稍后重试。",
                    token_count=24,
                    status="error",
                    created_at=now,
                ),
                ChatMessage(
                    id=msg_user_chat,
                    conversation_id=chat_conv,
                    user_id=user_id,
                    turn_id=turn_chat,
                    role="user",
                    content="我最近 3 个月的收益怎么样？",
                    token_count=12,
                    status="ok",
                    created_at=now,
                ),
                ChatMessage(
                    id=msg_asst_chat,
                    conversation_id=chat_conv,
                    user_id=user_id,
                    turn_id=turn_chat,
                    role="assistant",
                    content="最近 3 个月时间加权收益 +6.2%，最大回撤 -1.8%；盈利主要来自宁德时代。",
                    token_count=48,
                    status="ok",
                    created_at=now,
                ),
                ChatToolCall(
                    id=_seed_chat_id("tool_seed", user_id, "_r1"),
                    turn_id=turn_ok,
                    user_id=user_id,
                    seq=1,
                    tool_name="rounds_query",
                    args={"period": "2026-06"},
                    result={"items": 5, "status": "ok"},
                    status="ok",
                    row_count=5,
                    result_bytes=256,
                    latency_ms=18,
                    created_at=now,
                ),
                ChatLlmCall(
                    id=_seed_chat_id("llm_seed", user_id, "_r1"),
                    turn_id=turn_ok,
                    user_id=user_id,
                    seq=1,
                    purpose="compose",
                    provider="seed",
                    model="seed-fixture",
                    prompt_version="report.compose.v1",
                    request={"period": "2026-06"},
                    response={"chars": len(body)},
                    prompt_tokens=800,
                    completion_tokens=180,
                    total_tokens=980,
                    latency_ms=1100,
                    status="ok",
                    created_at=now,
                ),
                ChatToolCall(
                    id=_seed_chat_id("tool_seed", user_id, "_c1"),
                    turn_id=turn_chat,
                    user_id=user_id,
                    seq=1,
                    tool_name="nav_query",
                    args={"period": "2026-04..2026-06"},
                    result={"twr": "0.062", "points": 63, "status": "ok"},
                    status="ok",
                    row_count=63,
                    result_bytes=512,
                    latency_ms=22,
                    created_at=now,
                ),
                ChatLlmCall(
                    id=_seed_chat_id("llm_seed", user_id, "_c1"),
                    turn_id=turn_chat,
                    user_id=user_id,
                    seq=1,
                    purpose="answer",
                    provider="seed",
                    model="seed-fixture",
                    prompt_version="chat.answer.v1",
                    request={"question": "我最近 3 个月的收益怎么样？"},
                    response={"chars": 48},
                    prompt_tokens=420,
                    completion_tokens=48,
                    total_tokens=468,
                    latency_ms=820,
                    status="ok",
                    created_at=now,
                ),
                ChatTurnEvent(
                    id=_seed_chat_id("evt_seed", user_id, "_c1"),
                    turn_id=turn_chat,
                    user_id=user_id,
                    seq=1,
                    kind="understand",
                    phase="done",
                    payload={"intent": "returns_query"},
                    created_at=now,
                ),
                ChatTurnEvent(
                    id=_seed_chat_id("evt_seed", user_id, "_c2"),
                    turn_id=turn_chat,
                    user_id=user_id,
                    seq=2,
                    kind="tool",
                    phase="done",
                    payload={"tool": "nav_query", "rows": 63},
                    created_at=now,
                ),
                ChatTurnEvent(
                    id=_seed_chat_id("evt_seed", user_id, "_c3"),
                    turn_id=turn_chat,
                    user_id=user_id,
                    seq=3,
                    kind="answer",
                    phase="done",
                    payload={"chars": 48},
                    created_at=now,
                ),
            ]
        )
        await session.flush()

        session.add_all(
            [
                Report(
                    report_id=report_id,
                    user_id=user_id,
                    conversation_id=report_conv,
                    turn_id=turn_ok,
                    type="monthly",
                    period="2026-06",
                    trigger="manual",
                    status="succeeded",
                    skill_hash="seed-full-skill-v1",
                    skill_content="# 月报模板（seed-full）",
                    data_as_of=date(2026, 6, 30),
                    created_at=now,
                    started_at=now,
                    finished_at=now,
                ),
                Report(
                    report_id=_seed_chat_id("rpt_seed", user_id, "_202605"),
                    user_id=user_id,
                    conversation_id=report_conv,
                    turn_id=turn_fail,
                    type="monthly",
                    period="2026-05",
                    trigger="manual",
                    status="failed",
                    skill_hash="seed-full-skill-v1",
                    skill_content="# 月报模板（seed-full）",
                    data_as_of=None,
                    error="LLM_TIMEOUT",
                    created_at=now,
                    started_at=now,
                    finished_at=now,
                ),
            ]
        )
    emit("  + 月报 succeeded/failed + 聊天回放（tool/LLM trace）已写入")


async def _seed_benchmark_members(db: Database, clock: FrozenClock) -> int:
    """写入 hs300_tr 基准成分权重（5 只证券，确定性；表空时插入）。"""
    weights: tuple[tuple[str, str], ...] = (
        ("600519", "0.05320000"),
        ("000858", "0.01980000"),
        ("000001", "0.02100000"),
        ("300750", "0.03650000"),
        ("601318", "0.04020000"),
    )
    as_of = date(2026, 6, 30)
    async with db.session(begin=True) as session:
        existing = await session.scalar(select(func.count()).select_from(BenchmarkMember))
        if existing:
            return 0
        for symbol, weight in weights:
            session.add(
                BenchmarkMember(
                    benchmark_id="hs300_tr",
                    symbol=symbol,
                    effective_from=as_of,
                    weight_units=Ratio.from_str(weight).units,
                    weight_as_of=as_of,
                    effective_to=None,
                    source="fixture",
                    pulled_at=clock.now(),
                )
            )
    return len(weights)


async def _list_seed_user_ids() -> list[uuid.UUID]:
    """owner 连接列出有流水的账号（无 RLS，避免 app 角色在无租户上下文时读不到）。"""
    settings = get_settings()
    engine = create_async_engine(settings.owner_dsn(), pool_pre_ping=True)
    try:
        async with engine.connect() as conn:
            rows = (
                await conn.execute(
                    text(
                        "select distinct user_id from ledger.trade where deleted_at is null "
                        "order by user_id"
                    )
                )
            ).all()
    finally:
        await engine.dispose()
    return [row[0] for row in rows]


async def _emit_seed_inventory() -> None:
    """打印种子规模（owner 连接；无 RLS，便于一次性核对）。"""
    settings = get_settings()
    engine = create_async_engine(settings.owner_dsn(), pool_pre_ping=True)
    queries: tuple[tuple[str, str], ...] = (
        ("platform.user", "platform.user"),
        ("ledger.import_batch", "ledger.import_batch"),
        ("ledger.trade", "ledger.trade"),
        ("review.round", "review.round"),
        ("review.round_fill", "review.round_fill"),
        ("review.asset_daily", "review.asset_daily"),
        ("review.nav_daily", "review.nav_daily"),
        ("review.metric_result", "review.metric_result"),
        ("review.trade_flag", "review.trade_flag"),
        ("review.report", "review.report"),
        ("platform.chat_turn", "platform.chat_turn"),
        ("platform.chat_tool_call", "platform.chat_tool_call"),
        ("platform.chat_llm_call", "platform.chat_llm_call"),
        ("market.benchmark_member", "market.benchmark_member"),
    )
    try:
        async with engine.connect() as conn:
            emit("\n== seed-full 数据清单 ==")
            for label, table in queries:
                count = await conn.scalar(text(f"select count(*) from {table}"))
                emit(f"  {label:26s} {int(count or 0)}")
    finally:
        await engine.dispose()


async def _seed_full() -> int:
    """E2E 全量种子：重置业务数据 → 夹具 → 账号/账单 → 派生重建 → 报告/聊天。"""
    settings = get_settings()
    clock = FrozenClock(DEMO_CLOCK)
    host = await _reset_business_data()
    emit(
        f"1) 已清空 {host} 的业务数据（保留表结构、platform.schema_version={SCHEMA_VERSION}、"
        "market.instrument 别名）"
    )
    fixtures = write_market_fixtures()
    e2e_path = _write_e2e_bill()
    emit("2) 确定性夹具：")
    for key, path in fixtures.items():
        emit(f"  - {key}: {_display_path(path)}")
    emit(f"  - e2e_bill: {_display_path(e2e_path)}（12 个月 / 5 只证券）")

    db = Database(settings, role="app")
    try:
        async with db.session(user_id=None) as session:
            seeded = await seed_system_rules(session)
        emit(f"3) 系统分类规则：新增 {seeded} 条（幂等）")
        password_hash = hasher_for().hash(DEFAULT_PASSWORD)
        bill = generate_e2e_bill()
        data_user_ids: list[uuid.UUID] = []
        for email, note, role, seed in DEMO_ACCOUNTS:
            emit(f"\n账号 {email}：{note}")
            user_id = await _ensure_user(db, email, note, role, password_hash)
            if seed is None:
                emit("  = 管理员仅建账号，不写入业务数据")
                continue
            await _import_bill(db, clock, user_id, bill, E2E_BILL_NAME)
            totals = await _rebuild_user(db, clock, user_id)
            emit(
                f"  重建：{totals['months']} 个月 / 已平仓回合 {totals['rounds_closed']} / "
                f"资产行 {totals['assets_rows']} / 指标 {totals['metrics']} / "
                f"旗标 {totals['flag_rows']}"
            )
            data_user_ids.append(user_id)
        members = await _seed_benchmark_members(db, clock)
        emit(f"4) hs300_tr 基准成分：{members} 条（market.benchmark_member）")
        if data_user_ids:
            await _seed_report_and_chat(db, clock, data_user_ids[0])
    except Exception as exc:
        emit(f"\n❌ seed-full 失败：{type(exc).__name__}: {exc}")
        emit("   请检查本地 PostgreSQL 可用性、迁移版本与 .env 配置。")
        return 1
    finally:
        await db.dispose()
    await _emit_seed_inventory()
    emit("\n✅ seed-full 完成（12 个月账单 / 5 只证券 / 派生数据 / 报告 / 聊天回放）")
    return 0


async def _seed_reset() -> int:
    host = await _reset_business_data()
    emit(f"✅ 已清空 {host} 的业务数据；platform.schema_version 已校正为 {SCHEMA_VERSION}")
    emit("  下一步：make seed-full（或 seed-tenants / seed-demo）")
    return 0


async def _seed_rebuild() -> int:
    """重建全部有流水账号的派生数据（rounds→assets→nav→metrics + trade_flag）。"""
    settings = get_settings()
    clock = FrozenClock(DEMO_CLOCK)
    user_ids = await _list_seed_user_ids()
    if not user_ids:
        emit("ℹ️  没有可重建的流水（先跑 make seed-full / seed-tenants）")
        return 0
    db = Database(settings, role="app")
    try:
        for user_id in user_ids:
            totals = await _rebuild_user(db, clock, user_id)
            emit(
                f"  {user_id}：{totals['months']} 个月 / 已平仓回合 {totals['rounds_closed']} / "
                f"资产行 {totals['assets_rows']} / 指标 {totals['metrics']} / "
                f"旗标 {totals['flag_rows']}"
            )
    except Exception as exc:
        emit(f"\n❌ seed-rebuild 失败：{type(exc).__name__}: {exc}")
        return 1
    finally:
        await db.dispose()
    emit(f"✅ seed-rebuild 完成：{len(user_ids)} 个账号")
    return 0


# ── demo-p1 ────────────────────────────────────────────────────
def demo_steps(base: str, bill: Path) -> list[tuple[str, str, str]]:
    """返回（步骤标题, 待执行命令, 预期输出）。命令均在仓库根目录执行。"""
    rel_bill = bill.relative_to(REPO_ROOT)
    return [
        (
            "1) 服务探活",
            f"curl -s {base}{API_PREFIX}/version",
            '{"version":"0.1.0", ...}（200）',
        ),
        (
            "2) 注册演示账号",
            f"curl -s -X POST {base}{API_PREFIX}/auth/register "
            "-H 'Content-Type: application/json' "
            f"""-d '{{"email":"{DEMO_EMAIL}","password":"{DEFAULT_PASSWORD}","accept_tos":true}}'""",
            "201 + role=user（重复注册返回 409 EMAIL_TAKEN）",
        ),
        (
            "3) 登录换取令牌",
            f"curl -s -X POST {base}{API_PREFIX}/auth/login "
            "-H 'Content-Type: application/json' "
            f"""-d '{{"email":"{DEMO_EMAIL}","password":"{DEFAULT_PASSWORD}"}}'""",
            "200 + access_token / expires_in=900（refresh 走 HttpOnly cookie）",
        ),
        (
            "4) 上传预览（同步）",
            f"curl -s -X POST {base}{API_PREFIX}/imports/preview "
            f'-H "Authorization: Bearer $TOKEN" -F "file=@{rel_bill}"',
            "200 + preview_id / columns / estimated / quarantined_count",
        ),
        (
            "5) 确认导入（异步）",
            f"curl -s -X POST {base}{API_PREFIX}/imports "
            "-H \"Authorization: Bearer $TOKEN\" -H 'Content-Type: application/json' "
            "-H 'Idempotency-Key: <32+ chars>' "
            """-d '{"preview_id":"<preview_id>","mode":"full"}'""",
            "202 + batch_id / job_id",
        ),
        (
            "6) 轮询任务",
            f'curl -s {base}{API_PREFIX}/jobs/<job_id> -H "Authorization: Bearer $TOKEN"',
            "200 + status=succeeded / progress=100 / stage=done",
        ),
        (
            "7) 查询流水",
            f"curl -s '{base}{API_PREFIX}/trades?limit=5' -H \"Authorization: Bearer $TOKEN\"",
            "200 + items 含金额（定点字符串）/ 分类 / 批次",
        ),
        (
            "8) 查询回合（导入后自动建立）",
            f"curl -s '{base}{API_PREFIX}/rounds?limit=5' -H \"Authorization: Bearer $TOKEN\"",
            "200 + items 含 pnl / return_rate / holding_days；FIFO 配对见 /rounds/{id}/fills",
        ),
        (
            "9) SSE 观察事件流",
            f'curl -N {base}{API_PREFIX}/jobs/<job_id>/events -H "Authorization: Bearer $TOKEN"',
            "事件流：queued → progress → succeeded（Last-Event-ID 可续传）",
        ),
        (
            "10) 越权核对",
            "用 b@demo.example.com 令牌 GET /trades（应只见自己的数据）；用 admin@demo.example.com 令牌 GET /trades",
            "B 看不到 A（隔离）；admin 读业务明细被拒",
        ),
    ]


def _is_up(base: str) -> bool:
    try:
        with urllib.request.urlopen(f"{base}{API_PREFIX}/version", timeout=2) as resp:
            return int(resp.status) == 200
    except (urllib.error.URLError, OSError):
        return False


def _http_json(
    method: str,
    url: str,
    payload: dict[str, Any] | None = None,
    token: str | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, Any]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    request = urllib.request.Request(url, data=data, method=method)
    request.add_header("Content-Type", "application/json")
    for name, value in (headers or {}).items():
        request.add_header(name, value)
    if token:
        request.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(request, timeout=10) as resp:
            body = resp.read().decode("utf-8")
            return resp.status, json.loads(body or "null")
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8") or "null")


def _run_demo(base: str, bill: Path) -> int:
    emit("→ 实际执行 curl 序列（对照上文命令与预期输出）")
    status, _ = _http_json("GET", f"{base}{API_PREFIX}/version")
    emit(f"  [1] version → {status}")
    status, body = _http_json(
        "POST",
        f"{base}{API_PREFIX}/auth/register",
        {"email": DEMO_EMAIL, "password": DEFAULT_PASSWORD, "accept_tos": True},
    )
    emit(f"  [2] register → {status} {json.dumps(body, ensure_ascii=False)[:160]}")
    if status not in (201, 409):
        return fail(f"注册演示账号失败（{status}）：{json.dumps(body, ensure_ascii=False)}")
    status, body = _http_json(
        "POST",
        f"{base}{API_PREFIX}/auth/login",
        {"email": DEMO_EMAIL, "password": DEFAULT_PASSWORD},
    )
    if status != 200:
        return fail(f"登录失败（{status}）：{json.dumps(body, ensure_ascii=False)}")
    token = body["access_token"]
    emit(f"  [3] login → {status}（拿到 access_token）")
    upload = subprocess.run(
        [
            "curl",
            "-s",
            "-X",
            "POST",
            f"{base}{API_PREFIX}/imports/preview",
            "-H",
            f"Authorization: Bearer {token}",
            "-F",
            f"file=@{bill}",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    emit(f"  [4] upload preview → {upload.stdout.strip()[:200]}")
    if upload.returncode != 0:
        return fail(f"上传预览失败：{upload.stderr.strip()}")
    preview_id = json.loads(upload.stdout)["preview_id"]
    idem_key = "demo-" + uuid.uuid4().hex
    status, body = _http_json(
        "POST",
        f"{base}{API_PREFIX}/imports",
        {"preview_id": preview_id, "mode": "full"},
        token=token,
        headers={"Idempotency-Key": idem_key},
    )
    emit(f"  [5] commit → {status} {json.dumps(body, ensure_ascii=False)}")
    job_id = body.get("job_id")
    if status != 202 or not job_id:
        return fail(f"提交导入失败（{status}）：{json.dumps(body, ensure_ascii=False)}")

    job: dict[str, Any] = {}
    deadline = time.time() + 30
    while time.time() < deadline:
        status, job = _http_json("GET", f"{base}{API_PREFIX}/jobs/{job_id}", token=token)
        if job.get("status") in ("succeeded", "failed", "cancelled"):
            break
        time.sleep(0.5)
    emit(f"  [6] job → {status} status={job.get('status')} progress={job.get('progress')}")
    if job.get("status") != "succeeded":
        return fail(f"导入任务未成功：{json.dumps(job, ensure_ascii=False)}")
    status, body = _http_json("GET", f"{base}{API_PREFIX}/trades?limit=5", token=token)
    count = len(body.get("items", [])) if isinstance(body, dict) else 0
    emit(f"  [7] trades → {status} items={count}")
    if status != 200 or count == 0:
        return fail(f"导入后流水为空（{status}）：{json.dumps(body, ensure_ascii=False)[:200]}")
    # 回合由 import_commit 成功后自动入队的 rebuild_rounds 任务建立，故轮询一次任务终态。
    status, jobs = _http_json(
        "GET", f"{base}{API_PREFIX}/jobs?status=pending,running&limit=50", token=token
    )
    active = list(jobs.get("items", [])) if isinstance(jobs, dict) else []
    deadline = time.time() + 30
    while active and time.time() < deadline:
        time.sleep(0.5)
        status, jobs = _http_json(
            "GET", f"{base}{API_PREFIX}/jobs?status=pending,running&limit=50", token=token
        )
        active = list(jobs.get("items", [])) if isinstance(jobs, dict) else []
    status, body = _http_json("GET", f"{base}{API_PREFIX}/rounds?limit=5", token=token)
    rounds = body.get("items", []) if isinstance(body, dict) else []
    emit(f"  [8] rounds → {status} items={len(rounds)}")
    if status != 200 or not rounds:
        return fail(
            f"导入后未生成回合（{status}）：请确认 worker 正在运行（make worker）；"
            f"{json.dumps(body, ensure_ascii=False)[:200]}"
        )
    emit(
        f"  [9] SSE：curl -N {base}{API_PREFIX}/jobs/{job_id}/events "
        f'-H "Authorization: Bearer $TOKEN"（用 -N 观察事件流）'
    )
    emit("✅ demo-p1 执行完毕")
    return 0


def _demo_p1(dry_run: bool, run: bool) -> int:
    base = os.environ.get("STOCK_API_BASE", "http://127.0.0.1:8000")
    fixtures = write_market_fixtures()
    bill = fixtures["bill"]
    emit("== demo-p1：5 分钟演示脚本 ==")
    emit(f"基础地址：{base}（可用 STOCK_API_BASE 覆盖）")
    emit(f"演示账单夹具：{bill.relative_to(REPO_ROOT)}（由 seed-demo 生成，确定性）")
    emit("前置：先 `make seed-tenants`（或 make seed-demo）造好体验账号/A/B/admin + 数据")
    emit("")
    for title, command, expected in demo_steps(base, bill):
        emit(title)
        emit(f"  $ {command}")
        emit(f"  预期：{expected}")
    emit("")
    if dry_run:
        emit("（--dry-run：仅说明，不实际执行）")
        return 0
    if not _is_up(base):
        emit(
            "⚠ 未检测到 API 服务（默认 http://127.0.0.1:8000）。"
            "离线说明已给出；如需实跑请先 `make api` 或 `make dev` 后重试。"
        )
        return 0
    if not run:
        emit("如需按上述序列实跑，追加 --run；当前仅输出脚本与预期（离线可用）。")
        return 0
    return _run_demo(base, bill)


# ── 行情同步（收盘后本地缓存）─────────────────────────────────
BENCHMARK_PROXY_SYMBOLS: tuple[str, ...] = ("510300", "510500", "512100")


async def _catalog_blocked_codes(session: Any, codes: list[str]) -> dict[str, str]:
    """返回目录里明确退市/不可搜索的代码 → 原因（设计 v1.3 §9.4 目录筛选）。

    只看 `source='akshare'` 的 ETF/个股行；同一代码若仍有任一在市且可搜索的目录行
    则不跳过。目录未覆盖的代码（场外基金等）不返回，照常同步，避免误杀。
    """
    if not codes:
        return {}
    rows = await session.scalars(
        select(Instrument)
        .where(Instrument.kind.in_(("etf", "stock")))
        .where(Instrument.code.in_(codes))
        .where(Instrument.source == "akshare")
    )
    usable: set[str] = set()
    reasons: dict[str, str] = {}
    for row in rows:
        if row.is_active and row.is_searchable:
            usable.add(row.code)
        elif not row.is_active:
            reasons.setdefault(row.code, "退市")
        else:
            reasons.setdefault(row.code, "不可搜索")
    return {code: reason for code, reason in reasons.items() if code not in usable}


async def _sync_market(
    *, start: date | None = None, symbols: tuple[str, ...] | None = None, dry_run: bool = False
) -> int:
    """收盘后把持仓/基准日线的缺口同步进本地 ``market.daily_bar``。

    读路径（API/worker 的 metrics/assets）默认只读本地缓存，盘中不拉第三方；
    本命令是**增量**同步入口：先读目录 ``market.instrument``，退市（``is_active=false``）
    或不可搜索的持仓代码跳过、不发请求；本地最新行情已到本次可拉取日（16:30 前为
    昨天）的标的直接跳过、不发请求；显式 ``--start`` 视为历史回补，不做该短路。
    收盘后拉当天仍受发布窗口约束。同步结束输出「最新行情未到可拉取日」的证券代码与名称。
    """
    settings = get_settings()
    clock = SystemClock()
    _prepare_sync_network()
    # 运维命令：owner 连接跨租户读全库持仓代码；market 缓存为公共表。
    db = Database(settings, role="owner")
    market = create_market_source(settings, session_factory=db.session, clock=clock)
    try:
        if not hasattr(market, "sync_daily_bars"):
            return fail("当前 MARKET_MODE 不是 live+缓存；replay 模式无需同步")
        skipped: dict[str, str] = {}
        async with db.session(begin=True) as session:
            rows = (
                await session.execute(
                    select(Trade.security_code, Trade.security_name)
                    .where(Trade.deleted_at.is_(None))
                    .distinct(Trade.security_code)
                    .order_by(Trade.security_code, Trade.trade_date.desc())
                )
            ).all()
            min_trade_date = await session.scalar(select(func.min(Trade.trade_date)))
            names = {
                str(code): str(name).strip()
                for code, name in rows
                if code and name and str(name).strip()
            }
            codes = sorted({str(code) for code, _name in rows if code and needs_quote(str(code))})
            # 先读目录 `market.instrument` 筛选：退市/不可搜索的标的不再发行情请求。
            skipped = await _catalog_blocked_codes(session, codes)
            codes = [code for code in codes if code not in skipped]
        wanted = symbols or tuple(validate_symbols((*codes, *BENCHMARK_PROXY_SYMBOLS)))
        sync_start = start or min_trade_date or (clock.today() - timedelta(days=365))
        skipped_note = "、".join(f"{code}（{reason}）" for code, reason in sorted(skipped.items()))
        if dry_run:
            emit("== sync-market（--dry-run：仅打印计划）==")
            emit(f"  区间：{sync_start} ~ {clock.today()}（盘中自动截到昨天）")
            emit(f"  标的：{len(wanted)} 个")
            if skipped:
                emit(f"  目录跳过（退市/不可搜索）{len(skipped)} 个：{skipped_note}")
            return 0
        if skipped:
            emit(f"ℹ️  目录跳过（退市/不可搜索）{len(skipped)} 个：{skipped_note}")
        # 显式 --start 视为历史回补：不做「最新已到当日即跳过」的增量短路。
        bars, failed = await market.sync_daily_bars(
            wanted, sync_start, clock.today(), skip_up_to_date=start is None
        )
        emit(f"✅ 行情同步完成：{bars} 根 bar，{len(wanted)} 个标的")
        now_sh = clock.now().astimezone(SHANGHAI)
        pull_end = sync_pull_end(clock)
        if (now_sh.hour, now_sh.minute) < CURRENT_DAY_PULL_AFTER:
            pull_after = f"{CURRENT_DAY_PULL_AFTER[0]:02d}:{CURRENT_DAY_PULL_AFTER[1]:02d}"
            emit(
                f"ℹ️  当前在东八区 {pull_after}（收盘数据发布窗口）前：本次已自动截到昨天，"
                f"当天行情请在 {pull_after} 后重跑 make sync-market。"
            )
        if failed:
            emit(f"⚠️  失败 {len(failed)} 个：{', '.join(failed)}")
        async with db.session(begin=True) as session:
            latest_rows = (
                await session.execute(
                    select(DailyBar.symbol, func.max(DailyBar.trade_date))
                    .where(DailyBar.symbol.in_(wanted), DailyBar.adjust == ADJUST)
                    .group_by(DailyBar.symbol)
                )
            ).all()
        latest = {str(symbol): last for symbol, last in latest_rows}
        stale = [
            (symbol, latest.get(symbol))
            for symbol in wanted
            if latest.get(symbol) is None or latest[symbol] < pull_end
        ]
        if stale:
            emit(f"⚠️  最新行情未到 {pull_end} 的证券 {len(stale)} 个：")
            for symbol, last in stale:
                name = names.get(symbol) or "—"
                mark = "（同步失败）" if symbol in failed else ""
                emit(f"  {symbol} {name}  最新 {last or '无行情'}{mark}")
        else:
            emit(f"✅ 全部 {len(wanted)} 个标的最新行情已到 {pull_end}")
        return 0
    finally:
        await db.dispose()


async def _build_trade_flags(*, month: str, email: str | None, dry_run: bool) -> int:
    """按月批量构建账单级旗标（幂等；缺省扫当月有流水的全部用户）。"""
    settings = get_settings()
    clock = SystemClock()
    try:
        period = parse_period_label(month, today=clock.today())
    except ApiError as exc:
        return fail(f"{exc.code}: {exc.detail}")
    db = Database(settings, role="owner")
    market = create_market_source(settings, session_factory=db.session, clock=clock)
    try:
        async with db.session(begin=False) as session:
            if email:
                user = await UserRepository(session).by_email(email)
                if user is None:
                    return fail(f"账号不存在：{email}")
                user_ids = [user.id]
            else:
                rows = await session.execute(
                    select(Trade.user_id)
                    .where(
                        Trade.deleted_at.is_(None),
                        Trade.trade_date >= period.start,
                        Trade.trade_date <= period.end,
                    )
                    .distinct()
                )
                user_ids = sorted({row[0] for row in rows})
        if not user_ids:
            emit(f"ℹ️  {period.label} 没有买入/卖出流水，无需构建")
            return 0
        emit(f"== build-trade-flags {period.label}{'（dry-run）' if dry_run else ''} ==")
        total_trades = 0
        total_rows = 0
        for user_id in user_ids:
            async with db.session(user_id=user_id, begin=True) as session:
                # 逐用户读取生效阈值：不同用户的 20 码判定口径可以不同。
                config, config_hash = await load_flag_config(session, user_id)
                result = await build_trade_flags_for_user(
                    session,
                    user_id,
                    period=period,
                    market_data=market,
                    clock=clock,
                    dry_run=dry_run,
                    config=config,
                )
            total_trades += result.trades
            total_rows += result.rows
            if result.trades:
                emit(
                    f"  {user_id}：{result.trades} 笔账单 / {result.rows} 行旗标"
                    f"（flags_hash={config_hash}）"
                )
        emit(
            f"✅ {'预演' if dry_run else '构建'}完成：{len(user_ids)} 个账号，"
            f"{total_trades} 笔账单，{total_rows} 行旗标"
        )
        return 0
    finally:
        await db.dispose()


# ── 证券目录 / 基准行情同步（2026-12-20 基准设计 §4.2/§10.3）──────
_CATALOG_DATASETS: dict[str, str] = {
    "index": "catalog_index",
    "etf": "catalog_etf",
    "stock": "catalog_stock",
}


def _market_suffix(code: str) -> str:
    if code.startswith(("6", "9")):
        return "SH"
    if code.startswith(("0", "2", "3")):
        return "SZ"
    return "BJ"


def _fetch_catalog_rows(dataset_key: str) -> list[Any]:
    """在线抓取目录（仅在非 dry-run 时调用；akshare 缺失/网络失败 → 抛错）。"""
    import akshare as ak  # 延迟 import：dry-run 不要求安装/联网
    from stock_platform.benchmark_catalog import InstrumentSnapshotRow

    rows: list[InstrumentSnapshotRow] = []
    if dataset_key == "catalog_index":
        # 2026-12-21 真实返回核对：列名是英文 `index_code/display_name/publish_date`。
        frame = ak.index_stock_info()
        for item in frame.to_dict("records"):
            code = str(item.get("index_code") or item.get("指数代码") or "").strip()
            name = str(item.get("display_name") or item.get("指数简称") or "").strip()
            if not code.isdigit() or not name:
                continue
            exchange = "SZ" if code.startswith("399") else "SH"
            rows.append(
                InstrumentSnapshotRow(
                    instrument_id=f"idx:{code}",
                    kind="index",
                    code=code,
                    exchange=exchange,
                    name=name,
                    return_basis="price",
                    price_precision=2,
                    bar_symbol=f"idx:{code}",
                    vendor_api="akshare_index",
                    vendor_symbol=code,
                )
            )
    elif dataset_key == "catalog_etf":
        # `fund_etf_spot_em` 的 push2delay 域名会被 WAF 直接断开（2026-12-21 实测），
        # 改用同一数据源（东财）的 ETF 目录接口，列名 `基金代码/基金简称`。
        frame = ak.fund_etf_fund_daily_em()
        for item in frame.to_dict("records"):
            code = str(item.get("基金代码") or item.get("代码") or "").strip()
            name = str(item.get("基金简称") or item.get("名称") or "").strip()
            if not code.isdigit() or not name:
                continue
            rows.append(
                InstrumentSnapshotRow(
                    instrument_id=f"etf:{code}",
                    kind="etf",
                    code=code,
                    exchange=_market_suffix(code),
                    name=name,
                    return_basis="price",
                    price_precision=3,
                    bar_symbol=code,
                    vendor_api="eastmoney",
                    vendor_symbol=code,
                )
            )
    elif dataset_key == "catalog_stock":
        frame = ak.stock_info_a_code_name()
        for item in frame.to_dict("records"):
            code = str(item.get("code") or "").strip()
            name = str(item.get("name") or "").strip()
            if not code.isdigit() or not name:
                continue
            rows.append(
                InstrumentSnapshotRow(
                    instrument_id=f"stock:{code}",
                    kind="stock",
                    code=code,
                    exchange=_market_suffix(code),
                    name=name,
                    return_basis="price",
                    price_precision=2,
                    bar_symbol=code,
                    vendor_api="eastmoney",
                    vendor_symbol=code,
                )
            )
    return rows


async def _sync_instruments(
    *,
    datasets: tuple[str, ...] | None = None,
    dry_run: bool = False,
    guard_override: bool = False,
    guard_override_reason: str | None = None,
) -> int:
    """同步 `market.instrument` 目录（upsert + tombstone + 完整性守卫）。"""
    settings = get_settings()
    clock = SystemClock()
    wanted = datasets or ("index", "etf", "stock")
    unknown = [item for item in wanted if item not in _CATALOG_DATASETS]
    if unknown:
        return fail(f"未知目录：{unknown}；仅支持 index/etf/stock")
    db = Database(settings, role="owner")
    if dry_run:
        emit("== sync-instruments（--dry-run：仅打印计划）==")
        for kind in wanted:
            emit(f"  {kind} → {_CATALOG_DATASETS[kind]}")
        if guard_override and not guard_override_reason:
            return fail("--override 必须同时提供 --reason")
        return 0
    if guard_override and not guard_override_reason:
        return fail("--override 必须同时提供 --reason")
    # dry-run 不建连、不联网；仅真实同步前才做代理探测/UA 治理。
    _prepare_sync_network()
    from stock_platform.benchmark_catalog import apply_catalog_snapshot

    try:
        for kind in wanted:
            dataset_key = _CATALOG_DATASETS[kind]
            try:
                rows = await asyncio.to_thread(_fetch_catalog_rows, dataset_key)
            except Exception as exc:
                # 系统代理 TCP 可达但按域名拒绝（实测中证指数页面被代理断开）：
                # 单次绕过代理重试，避免整类目录因代理分流规则缺失而失败。
                os.environ["NO_PROXY"] = "*"
                try:
                    rows = await asyncio.to_thread(_fetch_catalog_rows, dataset_key)
                except Exception as retry_exc:
                    emit(f"⚠️  {dataset_key} 抓取失败：{exc}；绕过代理重试仍失败：{retry_exc}")
                    continue
            if not rows:  # 列名/结构变更或上游空返回：整批不写，保留旧目录
                emit(f"⚠️  {dataset_key} 目录为空（列名/结构可能变更），跳过写入")
                continue
            async with db.session(begin=True) as session:
                result = await apply_catalog_snapshot(
                    session,
                    dataset_key=dataset_key,
                    rows=rows,
                    now=clock.now(),
                    guard_override=guard_override,
                    guard_override_reason=guard_override_reason,
                )
            emit(
                f"✅ {dataset_key}: status={result.status} 实体={result.entity_count} "
                f"墓碑={result.tombstone_count} guard={result.guard_status}"
                + (f"（{result.guard_reason}）" if result.guard_reason else "")
            )
    finally:
        await db.dispose()
    return 0


async def _sync_benchmark(*, start: date | None = None, dry_run: bool = False) -> int:
    """同步「默认 + 用户在用的基准 + 历史别名」日线（`index_v1` 独立覆盖）。

    历史别名/默认永不 `not_found` 跳过（H-r3-01）：目录行缺失时回退内置代理行情键。
    """
    from stock_contracts.benchmark import (
        DEFAULT_USER_BENCHMARK_ID,
        LEGACY_BENCHMARK_BAR_SYMBOLS,
        LEGACY_BENCHMARK_IDS,
    )
    from stock_platform.repositories.instruments import InstrumentRepository

    settings = get_settings()
    clock = SystemClock()
    db = Database(settings, role="owner")
    market = create_market_source(settings, session_factory=db.session, clock=clock)
    async with db.session(begin=True) as session:
        user_ids = await InstrumentRepository(session).distinct_user_benchmark_ids()
        targets = sorted({DEFAULT_USER_BENCHMARK_ID, *LEGACY_BENCHMARK_IDS, *user_ids})
        repo = InstrumentRepository(session)
        symbols: list[str] = []
        not_found: list[str] = []
        for instrument_id in targets:
            instrument = await repo.get(instrument_id)
            if instrument is not None:
                symbols.append(instrument.bar_symbol)
            elif instrument_id in LEGACY_BENCHMARK_BAR_SYMBOLS:
                # 默认/历史别名永不跳过：目录行缺失也回退内置代理，避免误判 not_found。
                symbols.append(LEGACY_BENCHMARK_BAR_SYMBOLS[instrument_id])
            else:
                not_found.append(instrument_id)
    symbols = sorted(set(symbols))
    sync_start = start or (clock.today() - timedelta(days=365))
    if dry_run:
        emit("== sync-benchmark（--dry-run：仅打印计划）==")
        emit(f"  区间：{sync_start} ~ {clock.today()}")
        emit(f"  行情键：{', '.join(symbols) if symbols else '(无)'}")
        if not_found:
            emit(f"  ⚠️ 目录缺失（仅用户自选，跳过）：{', '.join(not_found)}")
        return 0
    if not hasattr(market, "sync_benchmark_bars"):
        return fail("当前 MARKET_MODE 不是 live+缓存；replay 模式无需同步")
    # dry-run 不建连、不联网；仅真实同步前才做代理探测/UA 治理。
    _prepare_sync_network()
    bars, failed = await market.sync_benchmark_bars(
        symbols, sync_start, clock.today(), skip_up_to_date=start is None
    )
    emit(f"✅ 基准行情同步完成：{bars} 根 bar，{len(symbols)} 个行情键")
    if not_found:
        emit(f"ℹ️ 夜间跳过 not_found 用户基准：{', '.join(not_found)}")
    if failed:
        emit(f"⚠️ 失败 {len(failed)} 个：{', '.join(failed)}")
    return 0


# ── 板块同步（公共参考数据，仅 live）───────────────────────────
_SYNC_BROWSER_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)


def _proxy_reachable(proxy_url: str, *, timeout: float = 1.5) -> bool:
    """探测代理端口是否可用（仅 TCP 建连，不发数据；非法 URL 视为不可达）。"""
    import socket
    from urllib.parse import urlparse

    try:
        host = urlparse(proxy_url if "://" in proxy_url else f"http://{proxy_url}")
        hostname = host.hostname
        port = host.port or 80  # 非法端口（如 no_proxy 里的 `::1`）此处抛 ValueError
    except ValueError:
        return False
    if not hostname:
        return False
    try:
        with socket.create_connection((hostname, port), timeout=timeout):
            return True
    except OSError:
        return False


def _prepare_sync_network() -> None:
    """为 akshare/requests 出站做进程内网络治理（仅同步 CLI）。

    1. **代理探测**：requests 经 urllib `getproxies()` 会读取 macOS 系统代理。
       代理进程不可达时所有出站以 ProxyError 失败 → 置 `NO_PROXY=*` 绕过；
       代理可用时保留（用户可能在代理端为行情域名配置了节点分流规则）。
       用户显式设置过 NO_PROXY 时尊重其配置。
    2. **强制 IPv4**：`push2.eastmoney.com` 等优先解析到 IPv6，但本机/运营商的
       v6 路径可能"能握手、无数据"（连接建立后被重置）。urllib3 提供
       `allowed_gai_family` 钩子，限定 AF_INET 即强制走 IPv4。
    3. **浏览器 UA**：`python-requests/x.y` 默认 UA 易被行情 API 的 WAF 标记，
       同步进程内把 requests 默认 UA 换成桌面浏览器串。
    """
    from urllib.request import getproxies

    # 只探测真实代理 URL：`no_proxy` 是逗号分隔的绕过清单（含 `::1`），不是代理，
    # 误当 URL 解析会抛 ValueError（曾导致 sync-instruments 随机崩溃）。
    proxies = {url for scheme, url in getproxies().items() if scheme != "no" and url}
    if proxies and not any(_proxy_reachable(url) for url in proxies):
        os.environ.setdefault("NO_PROXY", "*")
    try:
        import socket

        import urllib3.util.connection as urllib3_connection

        urllib3_connection.allowed_gai_family = lambda: socket.AF_INET
    except ImportError:  # pragma: no cover - urllib3 是 requests 的传递依赖
        pass
    try:
        import requests.utils

        requests.utils.default_user_agent = lambda name="python-requests": _SYNC_BROWSER_UA
    except ImportError:  # pragma: no cover
        pass


async def _sync_sectors(
    *,
    start: date | None = None,
    taxonomies: tuple[str, ...] | None = None,
    dry_run: bool = False,
) -> int:
    """把行业 / 概念 / 基准权重同步进 ``market.*`` 缓存（唯一外呼入口）。

    ``taxonomies`` 只含 ``industry`` 或只含 ``concept`` 时可分开同步，
    互不依赖（概念板块数多、耗时远长于行业，分开跑更可控）。
    """
    settings = get_settings()
    clock = SystemClock()
    today = clock.business_today()
    if settings.sector_mode != "live":
        emit(
            f"SECTOR_MODE={settings.sector_mode}：板块数据来自 replay 夹具，"
            "无需同步（live 环境才需要 make sync-sectors）"
        )
        return 0
    _prepare_sync_network()
    # 运维命令：owner 连接写 market 公共表（无 user_id / 无 RLS）。
    db = Database(settings, role="owner")
    try:
        source = create_live_sector_source(settings, session_factory=db.session, clock=clock)
        if start is not None:
            emit(f"  板块日线回填：自 {start.isoformat()} 起（仅行业板块，概念不回填）")
        report = await source.sync_to_cache(
            today=today, dry_run=dry_run, taxonomies=taxonomies, bars_start=start
        )
    except Exception as exc:
        emit(f"\n❌ sync-sectors 失败：{type(exc).__name__}: {exc}")
        return 1
    finally:
        await db.dispose()
    if dry_run:
        emit("== sync-sectors（--dry-run：仅做配置/DB 检查）==")
    emit(f"  目标 as_of={report.as_of.isoformat()}；状态={report.status}")
    if report.entity_count or report.member_count:
        emit(f"  目录 {report.entity_count} 行；成分 {report.member_count} 行")
    if report.message:
        emit(f"  {report.message}")
    if report.status == "failed":
        return 1
    emit("✅ 板块同步完成")
    return 0


async def _sync_sector_bars(*, start: date | None = None, dry_run: bool = False) -> int:
    """只同步行业板块指数日线（08a 行情入口；不跑目录/成分同步）。"""
    settings = get_settings()
    clock = SystemClock()
    today = clock.business_today()
    if settings.sector_mode != "live":
        emit(
            f"SECTOR_MODE={settings.sector_mode}：板块数据来自 replay 夹具，"
            "无需同步（live 环境才需要 make sync-sector-bars）"
        )
        return 0
    _prepare_sync_network()
    # 运维命令：owner 连接写 market 公共表（无 user_id / 无 RLS）。
    db = Database(settings, role="owner")
    try:
        source = create_live_sector_source(settings, session_factory=db.session, clock=clock)
        report = await source.sync_bars_to_cache(today=today, start=start, dry_run=dry_run)
    except Exception as exc:
        emit(f"\n❌ sync-sector-bars 失败：{type(exc).__name__}: {exc}")
        return 1
    finally:
        await db.dispose()
    if dry_run:
        emit("== sync-sector-bars（--dry-run：仅做配置/DB 检查）==")
    emit(f"  目标 as_of={report.as_of.isoformat()}；状态={report.status}")
    if report.message:
        emit(f"  {report.message}")
    if report.status == "failed":
        return 1
    if dry_run:
        emit("✅ 检查完成（未联网、未写库）")
    elif report.status == "skipped":
        emit("ℹ️ 未写入新数据（原因见上方 message）")
    else:
        emit("✅ 板块日线同步完成")
    return 0


# ── db-truncate（本机 db-reset 路径）────────────────────────────
# 清空这 4 个 schema 的全部数据表；以下表**永不清空**：
# - `platform.schema_version`：API 启动校验依赖；
# - `market.instrument` / `market.instrument_sync_state`：迁移 0038 seed 的基准目录
#   不可再生（Alembic 不重跑），清空会让默认/legacy 别名永久丢失、`verify-p2` 非幂等。
_RESET_SCHEMAS = ("platform", "ledger", "review", "market")
_RESET_EXCLUDE = {
    ("platform", "schema_version"),
    ("market", "instrument"),
    ("market", "instrument_sync_state"),
}
_RESET_ALLOWED_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


async def _db_truncate() -> int:
    """清空本机开发库全部业务/缓存数据（保留表结构与 ``platform.schema_version``）。

    只服务「本机 PostgreSQL」路径的 ``make db-reset``（Docker 路径直接销毁卷重建）。
    表清单实时查 ``information_schema``，避免随迁移漂移漏清新表。
    安全边界：owner DSN 指向非 localhost 一律拒绝，防止误清远端/生产库。
    """
    settings = get_settings()
    url = make_url(settings.owner_dsn())
    if url.host not in _RESET_ALLOWED_HOSTS:
        return fail(f"db-truncate 只允许本机目标，当前 owner DSN 指向 {url.host}，已拒绝")
    engine = create_async_engine(settings.owner_dsn(), pool_pre_ping=True)
    try:
        async with engine.begin() as conn:
            rows = (
                await conn.execute(
                    text(
                        "select table_schema, table_name from information_schema.tables "
                        "where table_schema = any(:schemas) and table_type = 'BASE TABLE'"
                    ),
                    {"schemas": list(_RESET_SCHEMAS)},
                )
            ).all()
            targets = [
                f'"{schema}"."{name}"'
                for schema, name in rows
                if (schema, name) not in _RESET_EXCLUDE
            ]
            if not targets:
                return fail("未发现可清空的数据表（迁移未执行？请先 make migrate）")
            await conn.execute(
                text(f"TRUNCATE TABLE {', '.join(targets)} RESTART IDENTITY CASCADE")
            )
    finally:
        await engine.dispose()
    emit(
        f"✅ 已清空 {url.host}:{url.port}/{url.database} 的 {len(targets)} 张数据表"
        "（platform.schema_version、market.instrument 别名保留）"
    )
    emit("  下一步：make migrate 校验迁移版本；make seed-tenants / seed-demo 重新造数")
    return 0


# ── 参数解析 / 分发 ────────────────────────────────────────────
async def _purge_email_codes(*, older_than_hours: int, dry_run: bool) -> int:
    """清理过期验证码与不再使用的节流行（幂等）。"""
    settings = get_settings()
    before = SystemClock().now() - timedelta(hours=max(1, older_than_hours))
    db = Database(settings, role="owner")
    if dry_run:
        emit(f"== purge-email-codes（dry-run）== cutoff={before.isoformat()}")
        return 0
    async with db.session(begin=True) as session:
        codes = await EmailVerificationRepository(session).purge(before=before)
        throttles = await EmailCodeThrottleRepository(session).purge(before=before)
    emit(
        f"✅ purge-email-codes 完成：验证码 {codes} 行、节流 {throttles} 行"
        f"（cutoff={before.isoformat()}）"
    )
    return 0


async def _index_docs(args: argparse.Namespace) -> int:
    """帮助中心文档离线索引（RAG over pgvector）。

    退出码：0 成功；2 参数/目录错误；3 已有任务持锁；4 未配置 key；
    5 向量扩展缺失；6 有文档失败（旧索引保留）。
    """
    try:
        stats = await index_docs(
            get_settings(),
            dry_run=args.dry_run,
            force=args.force,
            path=args.path,
            max_files=args.max_files,
        )
    except IndexDocsError as exc:
        emit(f"index-docs 失败：{exc}")
        return exc.exit_code
    if args.dry_run:
        emit("== index-docs（--dry-run：不联网不写库）==")
        for line in stats.details:
            emit(f"  {line}")
    emit(f"index-docs: {stats.as_line()}")
    return 6 if stats.failed else 0


async def _cleanup_chat_events(*, days: int, dry_run: bool) -> int:
    """清理超过保留期的聊天时间线事件；聊天正文不动（P0-4）。"""
    settings = get_settings()
    cutoff = SystemClock().now() - timedelta(days=days)
    db = Database(settings, role="owner")
    if dry_run:
        from sqlalchemy import func, select
        from stock_platform.models import ChatTurnEvent

        async with db.session(begin=False) as session:
            count = await session.scalar(
                select(func.count())
                .select_from(ChatTurnEvent)
                .where(ChatTurnEvent.created_at < cutoff)
            )
        emit(f"== chat-events-cleanup（dry-run）== cutoff={cutoff.isoformat()} 待删={count or 0}")
        return 0
    async with db.session(begin=True) as session:
        count = await ChatRepository(session).delete_events_before(cutoff)
    emit(f"✅ chat-events-cleanup 完成：删除 {count} 条事件（cutoff={cutoff.isoformat()}）")
    return 0


_AUDIT_PURGE_BATCH_SQL = text(
    """
    DELETE FROM platform.audit_log
    WHERE id IN (
        SELECT id FROM platform.audit_log
        WHERE at < :cutoff
          AND action <> 'account.delete'
        ORDER BY at, id
        LIMIT :batch_size
        FOR UPDATE SKIP LOCKED
    )
    RETURNING id
    """
)

_AUDIT_PURGE_RETRY_ATTEMPTS = 3


async def _delete_audit_batch(db: Database, *, cutoff: datetime, batch_size: int) -> int:
    """删除一批可清理审计行；连接类错误重试，事务失败由外层回滚。"""
    for attempt in range(1, _AUDIT_PURGE_RETRY_ATTEMPTS + 1):
        try:
            async with db.session(begin=True) as session:
                result = await session.execute(
                    _AUDIT_PURGE_BATCH_SQL,
                    {"cutoff": cutoff, "batch_size": batch_size},
                )
                return len(result.fetchall())
        except OperationalError:
            if attempt == _AUDIT_PURGE_RETRY_ATTEMPTS:
                raise
            await asyncio.sleep(float(attempt))
    return 0


async def _audit_purge_counts(db: Database, *, cutoff: datetime) -> tuple[int, int]:
    """返回 (可清理行数, 永久保留的 account.delete 行数)。"""
    async with db.session(begin=False) as session:
        purgeable = (
            await session.execute(
                text(
                    "select count(*) from platform.audit_log "
                    "where at < :cutoff and action <> 'account.delete'"
                ),
                {"cutoff": cutoff},
            )
        ).scalar_one()
        skipped = (
            await session.execute(
                text(
                    "select count(*) from platform.audit_log "
                    "where at < :cutoff and action = 'account.delete'"
                ),
                {"cutoff": cutoff},
            )
        ).scalar_one()
    return int(purgeable), int(skipped)


async def _purge_audit(
    *,
    days: int = 90,
    batch_size: int = 5000,
    sleep_ms: int = 200,
    dry_run: bool = False,
    now: datetime | None = None,
) -> int:
    """按保留期硬删审计事件；`account.delete` 永久保留（幂等）。"""
    if days < 1:
        return fail("--days 必须 >= 1")
    if batch_size < 1:
        return fail("--batch-size 必须 >= 1")
    if sleep_ms < 0:
        return fail("--sleep-ms 必须 >= 0")

    cutoff = (now or SystemClock().now()) - timedelta(days=days)
    db = Database(get_settings(), role="owner")
    remaining, skipped = await _audit_purge_counts(db, cutoff=cutoff)

    if dry_run:
        emit(
            f"== purge-audit（dry-run）== cutoff={cutoff.isoformat()} days={days} "
            f"batch_size={batch_size}"
        )
        emit(
            f"scan={remaining + skipped} would_delete={remaining} "
            f"skipped_account_delete={skipped} remaining={remaining}"
        )
        return 0

    emit(
        f"== purge-audit == cutoff={cutoff.isoformat()} days={days} "
        f"batch_size={batch_size} sleep_ms={sleep_ms}"
    )
    deleted = 0
    batches = 0
    while True:
        count = await _delete_audit_batch(db, cutoff=cutoff, batch_size=batch_size)
        if count == 0:
            break
        batches += 1
        deleted += count
        remaining, skipped = await _audit_purge_counts(db, cutoff=cutoff)
        emit(
            f"batch={batches} deleted={count} total_deleted={deleted} "
            f"remaining={remaining} skipped_account_delete={skipped}"
        )
        if sleep_ms:
            await asyncio.sleep(sleep_ms / 1000)

    remaining, skipped = await _audit_purge_counts(db, cutoff=cutoff)
    emit(
        f"✅ purge-audit 完成：scan={deleted + remaining + skipped} deleted={deleted} "
        f"skipped_account_delete={skipped} remaining={remaining} batches={batches} "
        f"cutoff={cutoff.isoformat()}"
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="stock_api.cli",
        description="个人交易复盘平台 —— 本地运维 / 演示命令（Makefile 目标）",
    )
    subparsers = parser.add_subparsers(dest="command")

    subparsers.add_parser("seed-tenants", help="造体验账号/A/B/admin 与账单（幂等）")
    subparsers.add_parser("seed-demo", help="造演示数据（含行情回放夹具）")
    subparsers.add_parser(
        "seed-full", help="E2E 全量种子：12 个月账单 + 派生数据 + 报告/聊天（先重置业务数据）"
    )
    subparsers.add_parser("seed-reset", help="清空业务数据并校正 platform.schema_version")
    subparsers.add_parser("seed-rebuild", help="重建全部账号的 rounds/assets/nav/metrics/旗标")
    subparsers.add_parser(
        "db-truncate",
        help="清空本机库全部数据表（保留表结构与 schema_version；本机 db-reset 路径）",
    )
    sync = subparsers.add_parser(
        "sync-market", help="收盘后增量同步本地行情缓存（最新已到当日则跳过；读路径不联网）"
    )
    sync.add_argument("--start", type=date.fromisoformat, default=None, help="起始日 YYYY-MM-DD")
    sync.add_argument("--symbols", default=None, help="逗号分隔代码（默认全库持仓 + 基准代理）")
    sync.add_argument("--dry-run", action="store_true", help="只打印计划")
    instruments = subparsers.add_parser(
        "sync-instruments", help="同步证券目录 market.instrument（指数/ETF/个股，含墓碑守卫）"
    )
    instruments.add_argument(
        "--datasets", default=None, help="逗号分隔：index,etf,stock（默认全部）"
    )
    instruments.add_argument("--dry-run", action="store_true", help="只打印计划")
    instruments.add_argument("--override", action="store_true", help="人工覆盖完整性守卫")
    instruments.add_argument("--reason", default=None, help="覆盖守卫的原因（--override 必填）")
    benchmark_sync = subparsers.add_parser(
        "sync-benchmark", help="同步默认/用户在用/历史别名基准日线（index_v1 独立覆盖）"
    )
    benchmark_sync.add_argument(
        "--start", type=date.fromisoformat, default=None, help="起始日 YYYY-MM-DD"
    )
    benchmark_sync.add_argument("--dry-run", action="store_true", help="只打印计划")
    sectors = subparsers.add_parser(
        "sync-sectors", help="同步板块公共数据到 market.* 缓存（仅 SECTOR_MODE=live）"
    )
    sectors.add_argument(
        "--start", type=date.fromisoformat, default=None, help="板块日线回填起始日（P1）"
    )
    sectors.add_argument(
        "--taxonomies", default=None, help="逗号分隔：industry,concept（默认全部）"
    )
    sectors.add_argument("--dry-run", action="store_true", help="只做配置/DB 检查，不联网不写库")
    sector_industry = subparsers.add_parser(
        "sync-sector-industry", help="只同步行业板块（同花顺，扁平一级 + 成分）"
    )
    sector_industry.add_argument(
        "--dry-run", action="store_true", help="只做配置/DB 检查，不联网不写库"
    )
    sector_concept = subparsers.add_parser(
        "sync-sector-concept", help="只同步概念板块（同花顺，多归属 + 成分）"
    )
    sector_concept.add_argument(
        "--dry-run", action="store_true", help="只做配置/DB 检查，不联网不写库"
    )
    sector_bars = subparsers.add_parser(
        "sync-sector-bars", help="只同步行业板块指数日线到 market.sector_bar（不跑目录/成分）"
    )
    sector_bars.add_argument(
        "--start",
        type=date.fromisoformat,
        default=None,
        help="回填起始日 YYYY-MM-DD（缺省从 bar_as_of 次日续传）",
    )
    sector_bars.add_argument(
        "--dry-run", action="store_true", help="只做配置/DB 检查，不联网不写库"
    )
    trade_flags = subparsers.add_parser(
        "build-trade-flags", help="按月批量构建账单级旗标（幂等，可重跑）"
    )
    trade_flags.add_argument("--month", required=True, help="目标月份 YYYY-MM")
    trade_flags.add_argument(
        "--email", default=None, help="只构建该账号（缺省=当月有流水的全部用户）"
    )
    trade_flags.add_argument("--dry-run", action="store_true", help="只计算并打印统计，不写库")
    cleanup = subparsers.add_parser("chat-events-cleanup", help="清理过期聊天时间线事件")
    cleanup.add_argument(
        "--days", type=int, default=0, help="保留天数；0 使用 CHAT_TIMELINE_RETENTION_DAYS"
    )
    cleanup.add_argument("--dry-run", action="store_true")
    index_docs_parser = subparsers.add_parser(
        "index-docs", help="帮助中心文档离线索引（RAG over pgvector）"
    )
    index_docs_parser.add_argument(
        "--dry-run", action="store_true", help="只打印计划，不联网不写库"
    )
    index_docs_parser.add_argument("--force", action="store_true", help="忽略 checksum 全量重建")
    index_docs_parser.add_argument(
        "--path", default=None, help="只处理 KB_DOCS_DIR 下的子路径（文件或目录）"
    )
    index_docs_parser.add_argument(
        "--max-files", type=int, default=None, help="最多处理文件数（调试用）"
    )
    purge_codes = subparsers.add_parser("purge-email-codes", help="清理过期验证码与旧节流行")
    purge_codes.add_argument(
        "--older-than-hours", type=int, default=24, help="早于多少小时（默认 24）"
    )
    purge_codes.add_argument("--dry-run", action="store_true")
    purge_audit = subparsers.add_parser(
        "purge-audit", help="按保留期硬删审计事件（account.delete 永久保留）"
    )
    purge_audit.add_argument("--days", type=int, default=90, help="保留天数（默认 90）")
    purge_audit.add_argument("--batch-size", type=int, default=5000, help="每批行数（默认 5000）")
    purge_audit.add_argument("--sleep-ms", type=int, default=200, help="批间休眠毫秒（默认 200）")
    purge_audit.add_argument("--dry-run", action="store_true", help="只统计不删除")
    subparsers.add_parser("api-check", help="契约完整性检查（路径/operationId/错误码/错误响应）")
    snapshot = subparsers.add_parser("api-snapshot", help="规范化写出 contracts/openapi.json")
    snapshot.add_argument("--check", action="store_true", help="只比对不写，漂移则退出码 1")
    subparsers.add_parser("sdk", help="由 contracts/openapi.json 生成前端 TS 类型")
    subparsers.add_parser("api-coverage", help="按 L1~L5 分组打印 API-ID 覆盖情况")
    subparsers.add_parser("verify-p1", help="一期质量门禁（ruff + pytest + api-check）")
    demo = subparsers.add_parser("demo-p1", help="5 分钟演示脚本（curl 序列）")
    demo.add_argument("--dry-run", action="store_true", help="只打印脚本，不执行")
    demo.add_argument("--run", action="store_true", help="按脚本实际执行 curl 序列")

    for name in ("seed-tenants", "seed-demo", "seed-full"):
        subparsers.choices[name].add_argument(
            "--dry-run", action="store_true", help="只打印计划，不写数据库"
        )
    return parser


async def _dispatch(args: argparse.Namespace) -> int:
    command: str = args.command
    if command == "seed-tenants":
        if args.dry_run:
            emit("== seed-tenants（--dry-run：仅打印计划）==")
            for line in _seed_plan():
                emit(f"  {line}")
            return 0
        return await _seed_tenants()
    if command == "seed-demo":
        if args.dry_run:
            emit("== seed-demo（--dry-run：仅打印计划）==")
            emit(f"  fixtures/market/ 写入确定性行情/账单夹具：{MARKET_DIR}")
            for line in _seed_plan():
                emit(f"  {line}")
            return 0
        return await _seed_demo()
    if command == "seed-full":
        if args.dry_run:
            emit("== seed-full（--dry-run：仅打印计划）==")
            emit(f"  fixtures/market/{E2E_BILL_NAME}（12 个月 / 5 只证券 / 买卖配对）")
            for line in _seed_full_plan():
                emit(f"  {line}")
            return 0
        return await _seed_full()
    if command == "seed-reset":
        return await _seed_reset()
    if command == "seed-rebuild":
        return await _seed_rebuild()
    if command == "sync-market":
        symbols = args.symbols
        explicit = tuple(validate_symbols(symbols.split(","))) if symbols else None
        return await _sync_market(start=args.start, symbols=explicit, dry_run=args.dry_run)
    if command == "sync-instruments":
        wanted = (
            tuple(item.strip() for item in args.datasets.split(",") if item.strip())
            if args.datasets
            else None
        )
        return await _sync_instruments(
            datasets=wanted,
            dry_run=args.dry_run,
            guard_override=args.override,
            guard_override_reason=args.reason,
        )
    if command == "sync-benchmark":
        return await _sync_benchmark(start=args.start, dry_run=args.dry_run)
    if command == "sync-sectors":
        wanted = (
            tuple(item.strip() for item in args.taxonomies.split(",") if item.strip())
            if args.taxonomies
            else None
        )
        return await _sync_sectors(start=args.start, taxonomies=wanted, dry_run=args.dry_run)
    if command == "sync-sector-industry":
        return await _sync_sectors(taxonomies=("industry",), dry_run=args.dry_run)
    if command == "sync-sector-concept":
        return await _sync_sectors(taxonomies=("concept",), dry_run=args.dry_run)
    if command == "sync-sector-bars":
        return await _sync_sector_bars(start=args.start, dry_run=args.dry_run)
    if command == "build-trade-flags":
        return await _build_trade_flags(month=args.month, email=args.email, dry_run=args.dry_run)
    if command == "db-truncate":
        return await _db_truncate()
    if command == "index-docs":
        return await _index_docs(args)
    if command == "chat-events-cleanup":
        days = args.days or get_settings().chat_timeline_retention_days
        return await _cleanup_chat_events(days=days, dry_run=args.dry_run)
    if command == "purge-email-codes":
        return await _purge_email_codes(
            older_than_hours=args.older_than_hours, dry_run=args.dry_run
        )
    if command == "purge-audit":
        return await _purge_audit(
            days=args.days,
            batch_size=args.batch_size,
            sleep_ms=args.sleep_ms,
            dry_run=args.dry_run,
        )
    if command == "api-check":
        return _api_check()
    if command == "api-snapshot":
        return _api_snapshot(check=args.check)
    if command == "sdk":
        return _sdk()
    if command == "api-coverage":
        return _api_coverage()
    if command == "verify-p1":
        return _verify_p1()
    if command == "demo-p1":
        return _demo_p1(dry_run=args.dry_run, run=args.run)
    raise SystemExit(f"未知子命令：{command}")


COMMANDS: dict[str, Callable[[argparse.Namespace], Coroutine[Any, Any, int]]] = dict.fromkeys(
    (
        "seed-tenants",
        "seed-demo",
        "seed-full",
        "seed-reset",
        "seed-rebuild",
        "sync-market",
        "sync-instruments",
        "sync-benchmark",
        "sync-sectors",
        "sync-sector-industry",
        "sync-sector-concept",
        "sync-sector-bars",
        "build-trade-flags",
        "index-docs",
        "chat-events-cleanup",
        "purge-email-codes",
        "purge-audit",
        "db-truncate",
        "api-check",
        "api-snapshot",
        "sdk",
        "api-coverage",
        "verify-p1",
        "demo-p1",
    ),
    _dispatch,
)


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command is None:
        parser.print_help()
        return 2
    return asyncio.run(COMMANDS[args.command](args))


if __name__ == "__main__":
    raise SystemExit(main())
