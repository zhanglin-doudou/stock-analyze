"""用户偏好设置端点（API-055 GET / API-096 PATCH，设计 2026-11-11）。

一个读取入口 + 一个通用局部更新入口：typed 列只更新出现键、JSONB 走 RFC 7396
合并；`If-Match: W/"<version>"` 必填（CAS 乐观锁），`Idempotency-Key` 可选。
admin 与普通用户一样只能管理**自己的**偏好（不调用 `forbid_admin_trades`）。
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable, Mapping
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, Query, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession
from stock_contracts.benchmark import (
    DEFAULT_USER_BENCHMARK_ID,
    L3_WINDOW_DEFAULT,
    L3_WINDOW_MAX,
)
from stock_contracts.errors import ApiError, ErrorCode, FieldError
from stock_core.preferences import (
    PreferenceValidationError,
    apply_patch,
    canonical_json,
    resolve,
)
from stock_ledger.models import (
    ImportBatch,
    ImportBillType,
    ImportColumnRule,
    ImportPreview,
    ImportTemplate,
    QuarantineRow,
    Reconciliation,
    SummaryRule,
    Trade,
    TradeHistory,
)
from stock_platform import audit
from stock_platform.idempotency import IdempotencyStore
from stock_platform.llm_registry import LlmRegistry
from stock_platform.market_models import TAXONOMY_CONCEPT, Sector
from stock_platform.models import UserSetting
from stock_platform.obs import current_request_id
from stock_platform.repositories.users import UserSettingRepository
from stock_platform.tenant import TenantContext
from stock_review.application.benchmark import (
    assert_benchmark_writable,
    resolve_benchmark,
)
from stock_review.models import (
    AssetBuildState,
    AssetDaily,
    MetricDependency,
    MetricResult,
    NavDaily,
    PersonaShare,
    PersonaSnapshot,
    PromptTemplate,
    Round,
    RoundBuildState,
    RoundFill,
    TradeFlag,
    TradeForwardReturn,
    TradeReason,
)
from stock_review.trade_flags import load_flag_config, trade_flag_rebuild_status

from stock_api.deps import get_market_data, get_state, get_tenant
from stock_api.routing import StrictQueryRoute
from stock_api.schemas import (
    AppearancePrefsOut,
    BenchmarkOut,
    BenchmarkSettingsIn,
    BillDataResetOut,
    BillFlagsPrefsOut,
    ConceptExcludedOut,
    ConceptFiltersPrefsOut,
    JobLinks,
    LlmPrefsOut,
    LlmProviderCatalogOut,
    MarketSessionsPrefsOut,
    ReportAutoPrefsOut,
    SettingsOut,
    SettingsPatchIn,
    TradeFlagCountOut,
    TradeFlagRebuildAccepted,
    TradeFlagRebuildIn,
    TradeFlagRebuildReasonOut,
    TradeFlagRebuildStatusOut,
)

router = APIRouter(tags=["settings"], route_class=StrictQueryRoute)

_ENDPOINT_PATCH = "settings.patch"
_ENDPOINT_BENCHMARK = "PUT /settings/benchmark"
_ENDPOINT_REBUILD = "POST /settings/trade-flags/rebuild"
_ENDPOINT_RESET = "POST /settings/reset-bill-data"
_JOBS_PREFIX = "/api/v1/jobs"
_MAX_REBUILD_MONTHS = 120
_MONTH_LABEL = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")

#: 重置账单数据的删除顺序：先子表后父表（`metric_dependency`→`metric_result`、
#: `round_fill`→`round`、`trade_history`→`trade`），review 与 ledger 各自独立。
_RESET_TABLES: tuple[tuple[str, type[Any]], ...] = (
    ("prompt_template", PromptTemplate),
    ("persona_share", PersonaShare),
    ("persona_snapshot", PersonaSnapshot),
    ("metric_dependency", MetricDependency),
    ("metric_result", MetricResult),
    ("round_fill", RoundFill),
    ("round", Round),
    ("asset_daily", AssetDaily),
    ("asset_build_state", AssetBuildState),
    ("round_build_state", RoundBuildState),
    ("nav_daily", NavDaily),
    ("trade_flag", TradeFlag),
    ("trade_reason", TradeReason),
    ("trade_forward_return", TradeForwardReturn),
    ("trade_history", TradeHistory),
    ("trade", Trade),
    ("quarantine_row", QuarantineRow),
    ("reconciliation", Reconciliation),
    ("summary_rule", SummaryRule),
    ("import_bill_type", ImportBillType),
    ("import_column_rule", ImportColumnRule),
    ("import_template", ImportTemplate),
    ("import_preview", ImportPreview),
    ("import_batch", ImportBatch),
)

#: `platform.user_setting` 参与偏好解析的列（只读回显列不在此列）。
_SETTING_COLUMNS: tuple[str, ...] = (
    "display_prefs",
    "market_session_prefs",
    "concept_filter_prefs",
    "llm_prefs",
    "report_auto_prefs",
    "bill_near_equal_tolerance_bps",
    "bill_chase_margin_bps",
    "bill_stop_loss_margin_bps",
    "bill_short_term_margin_bps",
    "bill_window_trading_days",
)


def _etag(version: int) -> str:
    return f'W/"{version}"'


def _parse_if_match(if_match: str | None) -> int:
    """PATCH 必填整数版本；缺失/`*`/非法 → 422。"""
    if if_match is None:
        raise ApiError(
            ErrorCode.VALIDATION_ERROR,
            detail="PATCH 必须携带 If-Match 版本",
            errors=[FieldError("If-Match", "required", "缺少 If-Match")],
        )
    cleaned = if_match.strip()
    if cleaned.startswith("W/"):
        cleaned = cleaned[2:]
    cleaned = cleaned.strip('"')
    try:
        return int(cleaned)
    except ValueError as exc:
        raise ApiError(
            ErrorCode.VALIDATION_ERROR,
            detail="If-Match 必须是版本号",
            errors=[FieldError("If-Match", "invalid", 'If-Match 必须形如 W/"1"')],
        ) from exc


def _stored_of(setting: UserSetting | None) -> dict[str, Any]:
    if setting is None:
        return {}
    return {column: getattr(setting, column) for column in _SETTING_COLUMNS}


async def _resolved_codes(session: AsyncSession, codes: Iterable[str]) -> set[str]:
    """按当前概念目录判定被排除概念是否存在（未知 code 只标 `resolved=false`）。"""
    wanted = sorted(set(codes))
    if not wanted:
        return set()
    rows = await session.scalars(
        select(Sector.sector_code).where(
            Sector.taxonomy == TAXONOMY_CONCEPT,
            Sector.sector_code.in_(wanted),
        )
    )
    return set(rows)


def _llm_out(stored: dict[str, Any], registry: LlmRegistry, *, enabled: bool) -> LlmPrefsOut:
    """llm 组回显：用户原始选择（空 = 跟随默认）+ 目录快照（不含 key/base_url）。"""
    effective = resolve(stored)
    catalog = registry.catalog()
    return LlmPrefsOut(
        provider=str(effective.llm["provider"]),
        model=str(effective.llm["model"]),
        enabled=enabled,
        default_provider=str(catalog["default_provider"]),
        default_model=str(catalog["default_model"]),
        providers=[LlmProviderCatalogOut(**item) for item in catalog["providers"]],
    )


def _validate_llm_patch(patch: Mapping[str, Any], registry: LlmRegistry) -> None:
    """目录成员校验（core 只做形状）：provider 存在且 model 属于该 provider。"""
    group = patch.get("llm")
    if not isinstance(group, Mapping):
        return
    provider = group.get("provider")
    model = group.get("model")
    if provider is None or model is None:
        return  # 缺键由 core 的「必须同时提交」拦截
    if registry.get_provider(str(provider)) is None:
        raise ApiError(
            ErrorCode.VALIDATION_ERROR,
            detail=f"未知模型供应商：{provider}",
            errors=[FieldError("llm.provider", "invalid", "不在可用模型目录内")],
        )
    if not registry.has_model(str(provider), str(model)):
        raise ApiError(
            ErrorCode.VALIDATION_ERROR,
            detail=f"模型 {model} 不属于供应商 {provider}",
            errors=[FieldError("llm.model", "invalid", "不在该供应商的模型目录内")],
        )


async def _settings_out(
    session: AsyncSession,
    setting: UserSetting | None,
    registry: LlmRegistry,
    *,
    enabled: bool,
    user_id: Any,
    benchmark_window: int = L3_WINDOW_DEFAULT,
    market_data: Any = None,
    clock: Any = None,
) -> SettingsOut:
    stored = _stored_of(setting)
    effective = resolve(stored)
    excluded = effective.concept_filters["excluded"]
    resolved = await _resolved_codes(session, [str(item["code"]) for item in excluded])
    benchmark = await resolve_benchmark(
        session,
        user_id,
        window=benchmark_window,
        market_data=market_data,
        clock=clock,
        with_coverage=market_data is not None,
    )
    return SettingsOut(
        version=setting.version if setting is not None else 1,
        updated_at=setting.updated_at if setting is not None else None,
        appearance=AppearancePrefsOut(**effective.appearance),
        bill_flags=BillFlagsPrefsOut(**effective.bill_flags),
        market_sessions=MarketSessionsPrefsOut(**effective.market_sessions),
        concept_filters=ConceptFiltersPrefsOut(
            mode=str(effective.concept_filters["mode"]),
            excluded=[
                ConceptExcludedOut(
                    code=str(item["code"]),
                    name=str(item["name"]),
                    resolved=str(item["code"]) in resolved,
                )
                for item in excluded
            ],
        ),
        llm=_llm_out(stored, registry, enabled=enabled),
        report_auto=ReportAutoPrefsOut(**effective.report_auto),
        benchmark=BenchmarkOut(
            benchmark_id=benchmark.benchmark_id,
            display_name=benchmark.display_name,
            kind=benchmark.kind,
            return_basis=benchmark.return_basis,
            price_precision=benchmark.price_precision,
            status=benchmark.status,
            source=benchmark.source,
            last_available_date=benchmark.last_available_date,
            unavailable_reason=benchmark.unavailable_reason,
            coverage_pct=benchmark.coverage_pct,
            window=benchmark.window,
        ),
        privacy_flags=setting.privacy_flags if setting is not None else {},
    )


@router.get("/settings", response_model=SettingsOut, operation_id="getSettings")
async def get_settings(
    request: Request,
    response: Response,
    ctx: Annotated[TenantContext, Depends(get_tenant)],
    if_none_match: Annotated[str | None, Header(alias="If-None-Match")] = None,
    benchmark_window: Annotated[int, Query(ge=20, le=L3_WINDOW_MAX)] = L3_WINDOW_DEFAULT,
) -> SettingsOut | Response:
    """API-055：四组偏好生效值 + 只读回显 + `version`/ETag；无行返回默认视图。"""
    user_id = ctx.require_user()
    state = get_state(request)
    async with state.db.session(user_id=user_id, begin=True) as session:
        setting = await UserSettingRepository(session).get_for_read(user_id)
        version = setting.version if setting is not None else 1
        etag = _etag(version)
        if if_none_match is not None and if_none_match.strip() == etag:
            # 响应体带 schema 演进（新增偏好组）时 ETag 版本可能不变；禁用浏览器存储，
            # 避免 304 命中后继续用旧缓存体（缺新字段）渲染。
            return Response(status_code=304, headers={"ETag": etag, "Cache-Control": "no-store"})
        out = await _settings_out(
            session,
            setting,
            state.llm_registry,
            enabled=state.settings.llm_enabled,
            user_id=user_id,
            benchmark_window=benchmark_window,
            market_data=state.market_data,
            clock=state.clock,
        )
    response.headers["ETag"] = etag
    response.headers["Cache-Control"] = "no-store"
    return out


@router.patch("/settings", response_model=SettingsOut, operation_id="patchSettings")
async def patch_settings(
    payload: SettingsPatchIn,
    request: Request,
    response: Response,
    ctx: Annotated[TenantContext, Depends(get_tenant)],
    if_match: Annotated[str | None, Header(alias="If-Match")] = None,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> SettingsOut | JSONResponse:
    """API-096：局部更新偏好（typed 局部列 + JSONB merge patch，CAS 版本）。"""
    user_id = ctx.require_write()
    state = get_state(request)
    expected_version = _parse_if_match(if_match)
    patch = payload.model_dump(exclude_unset=True)
    # 基准改走 PUT /settings/benchmark；PATCH 携带 benchmark_id 只做兼容忽略。
    benchmark_id_given = "benchmark_id" in payload.model_fields_set
    patch.pop("benchmark_id", None)
    if not patch and not benchmark_id_given:
        raise ApiError(
            ErrorCode.VALIDATION_ERROR,
            detail="没有可修改的字段",
            errors=[FieldError("body", "empty", "请至少提供一个配置组")],
        )
    if idempotency_key is not None and not 16 <= len(idempotency_key) <= 128:
        raise ApiError(
            ErrorCode.VALIDATION_ERROR,
            errors=[FieldError("Idempotency-Key", "invalid", "幂等键长度必须为 16~128")],
        )

    request_hash = hashlib.sha256(
        canonical_json(
            {
                "method": "PATCH",
                "path": "/settings",
                "if_match": if_match,
                "body": patch,
            }
        ).encode("utf-8")
    ).hexdigest()

    async with state.db.session(user_id=user_id, begin=True) as session:
        if idempotency_key is not None:
            record = await state.idempotency.begin(
                session,
                user_id=user_id,
                endpoint=_ENDPOINT_PATCH,
                key=idempotency_key,
                request_hash=request_hash,
            )
            if record is not None:
                replayed = IdempotencyStore.payload_of(record) or {}
                replay_version = int(replayed.get("version", expected_version))
                return JSONResponse(
                    content=replayed,
                    status_code=IdempotencyStore.status_of(record),
                    headers={
                        "ETag": _etag(replay_version),
                        "Idempotency-Replayed": "true",
                        "X-Settings-Changed": str(replay_version > expected_version).lower(),
                    },
                )

        repo = UserSettingRepository(session)
        setting = await repo.get_for_read(user_id)
        _validate_llm_patch(patch, state.llm_registry)
        updated_columns: dict[str, object] = {}
        changed_fields: list[str] = []
        changed = False
        if patch:
            try:
                result = apply_patch(_stored_of(setting), patch)
            except PreferenceValidationError as exc:
                raise ApiError(
                    ErrorCode.VALIDATION_ERROR,
                    detail=exc.message,
                    errors=[FieldError(exc.field, "invalid", exc.message)],
                ) from exc
            updated_columns = dict(result.columns)
            changed_fields = list(result.changed)
            changed = bool(changed_fields)
        if not changed:
            out = await _settings_out(
                session,
                setting,
                state.llm_registry,
                enabled=state.settings.llm_enabled,
                user_id=user_id,
                clock=state.clock,
            )
            body = out.model_dump(mode="json")
            if idempotency_key is not None:
                await state.idempotency.complete(
                    session,
                    user_id=user_id,
                    endpoint=_ENDPOINT_PATCH,
                    key=idempotency_key,
                    status_code=200,
                    body=body,
                )
            version = setting.version if setting is not None else 1
        else:
            updated = await repo.update_patch(
                user_id, columns=updated_columns, expected_version=expected_version
            )
            if updated is None:
                raise ApiError(
                    ErrorCode.VERSION_CONFLICT,
                    detail=f"设置版本冲突：提交 {expected_version}",
                )
            await audit.record(
                session,
                action="settings.patch",
                actor_id=user_id,
                target_type="user_setting",
                target_id=str(user_id),
                meta={
                    "changed": changed_fields,
                    "from_version": expected_version,
                    "to_version": updated.version,
                },
                request_id=current_request_id(),
                source="api",
            )
            out = await _settings_out(
                session,
                updated,
                state.llm_registry,
                enabled=state.settings.llm_enabled,
                user_id=user_id,
                clock=state.clock,
            )
            body = out.model_dump(mode="json")
            if idempotency_key is not None:
                await state.idempotency.complete(
                    session,
                    user_id=user_id,
                    endpoint=_ENDPOINT_PATCH,
                    key=idempotency_key,
                    status_code=200,
                    body=body,
                )
            version = updated.version

    response.headers["ETag"] = _etag(version)
    response.headers["X-Settings-Changed"] = str(changed).lower()
    return out


@router.put(
    "/settings/benchmark",
    response_model=SettingsOut,
    operation_id="putBenchmarkSetting",
)
async def put_benchmark_setting(
    payload: BenchmarkSettingsIn,
    request: Request,
    response: Response,
    ctx: Annotated[TenantContext, Depends(get_tenant)],
    if_match: Annotated[str | None, Header(alias="If-Match")] = None,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> SettingsOut | JSONResponse:
    """API-056：设置用户收益基准（CAS + 幂等 + 审计 + 重算指标 job）。"""
    user_id = ctx.require_write()
    state = get_state(request)
    expected_version = _parse_if_match(if_match)
    if idempotency_key is not None and not 16 <= len(idempotency_key) <= 128:
        raise ApiError(
            ErrorCode.VALIDATION_ERROR,
            errors=[FieldError("Idempotency-Key", "invalid", "幂等键长度必须为 16~128")],
        )
    request_hash = hashlib.sha256(
        canonical_json(
            {
                "method": "PUT",
                "path": "/settings/benchmark",
                "if_match": if_match,
                "body": payload.model_dump(mode="json"),
            }
        ).encode("utf-8")
    ).hexdigest()

    async with state.db.session(user_id=user_id, begin=True) as session:
        if idempotency_key is not None:
            record = await state.idempotency.begin(
                session,
                user_id=user_id,
                endpoint=_ENDPOINT_BENCHMARK,
                key=idempotency_key,
                request_hash=request_hash,
            )
            if record is not None:
                replayed = IdempotencyStore.payload_of(record) or {}
                replay_version = int(replayed.get("version", expected_version))
                return JSONResponse(
                    content=replayed,
                    status_code=IdempotencyStore.status_of(record),
                    headers={
                        "ETag": _etag(replay_version),
                        "Idempotency-Replayed": "true",
                        "X-Settings-Changed": str(replay_version > expected_version).lower(),
                    },
                )

        if payload.benchmark_id is None:
            # AC-18：恢复系统默认（保留 CAS/审计/幂等/409）。
            target_id = DEFAULT_USER_BENCHMARK_ID
            columns: dict[str, object] = {
                "benchmark_id": target_id,
                "benchmark_source": "default",
                "benchmark_set_at": None,
            }
            action = "settings.benchmark.reset"
        else:
            ref = await resolve_benchmark(
                session,
                user_id,
                payload.benchmark_id,
                window=payload.window,
                market_data=state.market_data,
                clock=state.clock,
                with_coverage=True,
            )
            assert_benchmark_writable(ref)
            target_id = payload.benchmark_id
            columns = {
                "benchmark_id": target_id,
                "benchmark_source": "user",
                "benchmark_set_at": state.clock.now(),
            }
            action = "settings.benchmark.set"
        savepoint = await session.begin_nested()
        repo = UserSettingRepository(session)
        updated = await repo.update_patch(
            user_id,
            columns=columns,
            expected_version=expected_version,
        )
        if updated is None:
            await savepoint.rollback()
            raise ApiError(
                ErrorCode.VERSION_CONFLICT,
                detail=f"设置版本冲突：提交 {expected_version}",
            )
        await savepoint.commit()
        await audit.record(
            session,
            action=action,
            actor_id=user_id,
            target_type="user_setting",
            target_id=str(user_id),
            meta={
                "benchmark_id": target_id,
                "from_version": expected_version,
                "to_version": updated.version,
            },
            request_id=current_request_id(),
            source="api",
        )
        await state.queue.enqueue(
            session,
            kind="refresh_round_insights",
            user_id=user_id,
            scope_key="benchmark-change",
            params={"scope": "all", "reason": "benchmark_change"},
        )
        out = await _settings_out(
            session,
            updated,
            state.llm_registry,
            enabled=state.settings.llm_enabled,
            user_id=user_id,
            benchmark_window=payload.window,
            market_data=state.market_data,
            clock=state.clock,
        )
        body = out.model_dump(mode="json")
        if idempotency_key is not None:
            await state.idempotency.complete(
                session,
                user_id=user_id,
                endpoint=_ENDPOINT_BENCHMARK,
                key=idempotency_key,
                status_code=200,
                body=body,
            )
        version = updated.version

    response.headers["ETag"] = _etag(version)
    response.headers["X-Settings-Changed"] = "true"
    return out


@router.get(
    "/settings/trade-flags/status",
    response_model=TradeFlagRebuildStatusOut,
    operation_id="getTradeFlagRebuildStatus",
)
async def get_trade_flag_rebuild_status(
    request: Request,
    ctx: Annotated[TenantContext, Depends(get_tenant)],
) -> TradeFlagRebuildStatusOut:
    """API-111：账单旗标是否需要重建 + 库内旗标统计（纯读）。"""
    ctx.forbid_admin_trades()
    user_id = ctx.require_user()
    state = get_state(request)
    async with state.db.session(user_id=user_id, begin=True) as session:
        _, flags_hash = await load_flag_config(session, user_id)
        status = await trade_flag_rebuild_status(
            session,
            user_id,
            market_data=get_market_data(request),
            flags_hash=flags_hash,
        )
    return TradeFlagRebuildStatusOut(
        needs_rebuild=status.needs_rebuild,
        reasons=[
            TradeFlagRebuildReasonOut(code=item.code, message=item.message)
            for item in status.reasons
        ],
        definition_version=status.definition_version,
        flags_hash=status.flags_hash,
        has_bill_data=status.has_bill_data,
        bill_count=status.bill_count,
        current_flag_rows=status.current_flag_rows,
        legacy_flag_rows=status.legacy_flag_rows,
        pending_count=status.pending_count,
        pending_covered_count=status.pending_covered_count,
        pending_months=list(status.pending_months),
        uncovered_count=status.uncovered_count,
        uncovered_months=list(status.uncovered_months),
        market_as_of=status.market_as_of,
        flag_kinds=status.flag_kinds,
        flag_total=status.flag_total,
        flags=[
            TradeFlagCountOut(code=item.code, label_zh=item.label_zh, count=item.count)
            for item in status.flags
        ],
    )


def _normalized_months(scope: str, raw: list[str]) -> list[str]:
    """校验并规范化重建范围：`months` 去重排序、`YYYY-MM`、≤120；`all` 不接受 months。"""
    if scope == "all":
        if raw:
            raise ApiError(
                ErrorCode.VALIDATION_ERROR,
                detail="scope=all 时不能指定 months",
                errors=[FieldError("months", "invalid", "scope=all 覆盖全部历史月份")],
            )
        return []
    if not raw:
        raise ApiError(
            ErrorCode.VALIDATION_ERROR,
            detail="scope=months 时必须给出 months",
            errors=[FieldError("months", "required", "请至少指定一个月份")],
        )
    for index, month in enumerate(raw):
        if not _MONTH_LABEL.match(month):
            raise ApiError(
                ErrorCode.VALIDATION_ERROR,
                detail=f"months[{index}] 不是 YYYY-MM：{month}",
                errors=[FieldError("months", "invalid", f"months[{index}] 必须形如 2026-01")],
            )
    months = sorted(set(raw))
    if len(months) > _MAX_REBUILD_MONTHS:
        raise ApiError(
            ErrorCode.VALIDATION_ERROR,
            detail=f"单次最多重建 {_MAX_REBUILD_MONTHS} 个月",
            errors=[FieldError("months", "too_many", f"最多 {_MAX_REBUILD_MONTHS} 个月")],
        )
    return months


@router.post(
    "/settings/trade-flags/rebuild",
    status_code=202,
    response_model=TradeFlagRebuildAccepted,
    responses={
        202: {
            "model": TradeFlagRebuildAccepted,
            "description": "已入队重建；同参数复用已有任务时返回 X-Job-Reused: true",
            "headers": {
                "Location": {"description": "任务详情（/api/v1/jobs/{job_id}）"},
                "Retry-After": {"description": "建议轮询间隔（秒）"},
                "X-Job-Reused": {"description": "true 表示复用了同参数的在途/已完成任务"},
            },
        }
    },
    operation_id="rebuildTradeFlags",
)
async def rebuild_trade_flags(
    payload: TradeFlagRebuildIn,
    request: Request,
    response: Response,
    ctx: Annotated[TenantContext, Depends(get_tenant)],
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> TradeFlagRebuildAccepted | JSONResponse:
    """API-097：按当前生效阈值重建账单旗标（202 + Location）。"""
    user_id = ctx.require_write()
    state = get_state(request)
    if not idempotency_key or not 16 <= len(idempotency_key) <= 128:
        raise ApiError(
            ErrorCode.VALIDATION_ERROR,
            errors=[FieldError("Idempotency-Key", "required", "该操作必须携带幂等键(16~128)")],
        )
    if payload.mode == "auto" and payload.scope != "all":
        raise ApiError(
            ErrorCode.VALIDATION_ERROR,
            detail="mode=auto 仅支持 scope=all",
            errors=[FieldError("mode", "invalid", "自动更新只能覆盖全部历史月份")],
        )
    months = _normalized_months(payload.scope, payload.months)
    request_hash = hashlib.sha256(
        canonical_json(
            {
                "method": "POST",
                "path": "/settings/trade-flags/rebuild",
                "body": {"scope": payload.scope, "months": months, "mode": payload.mode},
            }
        ).encode("utf-8")
    ).hexdigest()

    async with state.db.session(user_id=user_id, begin=True) as session:
        try:
            record = await state.idempotency.begin(
                session,
                user_id=user_id,
                endpoint=_ENDPOINT_REBUILD,
                key=idempotency_key,
                request_hash=request_hash,
            )
        except ApiError as exc:
            if exc.code is ErrorCode.IDEMPOTENCY_IN_PROGRESS:
                job_ref = exc.metadata.get("job_id")
                raise ApiError(
                    ErrorCode.IDEMPOTENCY_IN_PROGRESS,
                    detail="该幂等键正在处理中",
                    headers={"X-Job-Id": str(job_ref)} if job_ref else {},
                ) from exc
            raise
        if record is not None:
            replayed = IdempotencyStore.payload_of(record)
            if replayed is not None:
                return JSONResponse(
                    content=replayed,
                    status_code=IdempotencyStore.status_of(record),
                    headers={
                        "Idempotency-Replayed": "true",
                        "Location": f"{_JOBS_PREFIX}/{replayed.get('job_id')}",
                        "Retry-After": "1",
                    },
                )

        job_id, reused = await state.queue.enqueue(
            session,
            kind="rebuild_trade_flags",
            user_id=user_id,
            scope_key=f"{user_id}:trade_flags",
            params={"scope": payload.scope, "months": months, "mode": payload.mode},
        )
        accepted = TradeFlagRebuildAccepted(
            job_id=job_id,
            links=JobLinks(
                self=f"{_JOBS_PREFIX}/{job_id}",
                events=f"{_JOBS_PREFIX}/{job_id}/events",
            ),
        )
        await state.idempotency.complete(
            session,
            user_id=user_id,
            endpoint=_ENDPOINT_REBUILD,
            key=idempotency_key,
            status_code=202,
            body=accepted.model_dump(mode="json"),
            job_id=job_id,
        )

    response.headers["Location"] = f"{_JOBS_PREFIX}/{job_id}"
    response.headers["Retry-After"] = "1"
    if reused:
        response.headers["X-Job-Reused"] = "true"
    return accepted


async def _delete_user_rows(session: AsyncSession, user_id: Any) -> dict[str, int]:
    """按依赖顺序删除该用户在 ledger/review schema 的所有业务行，返回非零计数。"""
    deleted: dict[str, int] = {}
    for table, model in _RESET_TABLES:
        result = await session.execute(delete(model).where(model.user_id == user_id))
        # AsyncSession.execute 静态返回 Result（不含 rowcount）；运行时实为 CursorResult。
        count = int(getattr(result, "rowcount", 0) or 0)
        if count:
            deleted[table] = count
    return deleted


@router.post(
    "/settings/reset-bill-data",
    response_model=BillDataResetOut,
    operation_id="resetBillData",
)
async def reset_bill_data(
    request: Request,
    ctx: Annotated[TenantContext, Depends(get_tenant)],
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> BillDataResetOut | JSONResponse:
    """API-110：清空本人 ledger + review 数据（账单/导入/回合/指标/资产等）。

    不可撤销：前端必须二次确认；服务端强制 `Idempotency-Key`，重放返回首次结果。
    """
    user_id = ctx.require_write()
    ctx.forbid_admin_trades()
    state = get_state(request)
    if not idempotency_key or not 16 <= len(idempotency_key) <= 128:
        raise ApiError(
            ErrorCode.VALIDATION_ERROR,
            errors=[FieldError("Idempotency-Key", "required", "该操作必须携带幂等键(16~128)")],
        )
    request_hash = hashlib.sha256(
        canonical_json(
            {"method": "POST", "path": "/settings/reset-bill-data", "user_id": str(user_id)}
        ).encode("utf-8")
    ).hexdigest()

    async with state.db.session(user_id=user_id, begin=True) as session:
        record = await state.idempotency.begin(
            session,
            user_id=user_id,
            endpoint=_ENDPOINT_RESET,
            key=idempotency_key,
            request_hash=request_hash,
        )
        if record is not None:
            return JSONResponse(
                content=IdempotencyStore.payload_of(record) or {},
                status_code=IdempotencyStore.status_of(record),
                headers={"Idempotency-Replayed": "true"},
            )

        deleted = await _delete_user_rows(session, user_id)
        out = BillDataResetOut(deleted=deleted, total=sum(deleted.values()))
        await audit.record(
            session,
            action="settings.reset_bill_data",
            actor_id=user_id,
            target_type="user",
            target_id=str(user_id),
            meta={"deleted": deleted, "total": out.total},
            request_id=current_request_id(),
            source="api",
        )
        await state.idempotency.complete(
            session,
            user_id=user_id,
            endpoint=_ENDPOINT_RESET,
            key=idempotency_key,
            status_code=200,
            body=out.model_dump(mode="json"),
        )
    return out


__all__ = ["router"]
