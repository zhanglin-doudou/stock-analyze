"""认知策略 P1 端点：features / 文档 CRUD / 版本 / 激活 / 归档 / 模板。

覆盖 API-137~145、151（2026-12-18 设计 §10）；抽取（146~150、162）、评估（152~157）、
画像/对比（158~161）不在本任务。

约定：
- `If-Match: "<version>"` 乐观锁：缺头 422 `VALIDATION_ERROR`、不匹配 409
  `VERSION_CONFLICT`（不用 428）；归档后编辑/激活 409 `STRATEGY_DOC_ARCHIVED`。
- POST 必须带 `Idempotency-Key`（16~128），同键同体重放返回原响应。
- 跨账号/不存在统一 404 `NOT_FOUND`；admin 读写业务数据 403 `ADMIN_CANNOT_READ_TRADES`。
- 响应数值均为标度整数边界表示（`{value, scale}`），本层不做 float 运算。
"""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import date, datetime
from typing import Annotated, Any, Literal, cast

from fastapi import APIRouter, Depends, Header, Path, Query, Request, Response
from fastapi.responses import JSONResponse
from stock_contracts.errors import ApiError, ErrorCode, FieldError
from stock_contracts.features import (
    FEATURE_VERSION,
    FeatureScope,
    FeatureSource,
    list_features,
)
from stock_contracts.strategy_persona import (
    DIMENSION_LABELS,
    MISSING_NO_EXPOSURE_DATA,
    MISSING_NO_LEDGER_DATA,
    MISSING_SNAPSHOT_NOT_BUILT,
    PERSONA_DIMENSIONS,
    TAG_CATALOG,
    classify_persona_period,
)
from stock_contracts.strategy_rules import RULE_CATALOG_VERSION, RULE_TYPES
from stock_contracts.strategy_templates import TEMPLATES
from stock_platform.cursor import decode_cursor, encode_cursor
from stock_platform.idempotency import IdempotencyStore
from stock_platform.tenant import TenantContext
from stock_review.application import persona as app_persona
from stock_review.application import strategy_comparison as app_compare
from stock_review.application import strategy_docs as app_strategy
from stock_review.application import strategy_eval as app_eval
from stock_review.application import strategy_rules as app_rules

from stock_api.deps import get_state, get_tenant
from stock_api.routing import StrictQueryRoute
from stock_api.schemas import (
    ComparisonItemOut,
    ComparisonSideOut,
    FeatureCatalogOut,
    FeatureOut,
    JobLinks,
    PersonaCommentOut,
    PersonaDimensionOut,
    PersonaMissingOut,
    PersonaOut,
    PersonaPageOut,
    PersonaRebuildAccepted,
    PersonaRebuildIn,
    PersonaSampleOut,
    PersonaSummaryOut,
    PersonaTagOut,
    RuleTypeOut,
    ScaledOut,
    SourceSpanOut,
    StrategyComparisonOut,
    StrategyCreateIn,
    StrategyDetailOut,
    StrategyEvalAcceptedOut,
    StrategyEvalCreateIn,
    StrategyEvalEvidenceOut,
    StrategyEvalEvidencePageOut,
    StrategyEvalPageOut,
    StrategyEvalResultOut,
    StrategyEvalResultPageOut,
    StrategyEvalRunOut,
    StrategyExtractAccepted,
    StrategyExtractIn,
    StrategyPageOut,
    StrategyRuleCreateIn,
    StrategyRuleOut,
    StrategyRulePageOut,
    StrategyRulePatchIn,
    StrategySummaryOut,
    StrategyTemplateOut,
    StrategyTemplatePageOut,
    StrategyUpdateIn,
    StrategyVersionDetailOut,
    StrategyVersionOut,
    StrategyVersionPageOut,
)

router = APIRouter(tags=["strategies"], route_class=StrictQueryRoute)

_STRATEGY_TEMPLATE_PREFIX = "/strategy-templates"
_STRATEGIES_PREFIX = "/strategies"
_IDEMPOTENCY_ENDPOINT_CREATE = "strategy.create"
_IDEMPOTENCY_ENDPOINT_ACTIVATE = "strategy.activate"
_IDEMPOTENCY_ENDPOINT_ARCHIVE = "strategy.archive"
_IDEMPOTENCY_ENDPOINT_EXTRACT = "strategy.extract"
_IDEMPOTENCY_ENDPOINT_RULE_CREATE = "strategy.rule.create"
_IDEMPOTENCY_ENDPOINT_RULE_CONFIRM = "strategy.rule.confirm"
_IDEMPOTENCY_ENDPOINT_RULE_REJECT = "strategy.rule.reject"
_IDEMPOTENCY_ENDPOINT_EVAL_CREATE = "strategy.eval.create"
_IDEMPOTENCY_ENDPOINT_EVAL_CANCEL = "strategy.eval.cancel"
_IDEMPOTENCY_ENDPOINT_PERSONA_REBUILD = "persona.rebuild"
_JOBS_PREFIX = "/api/v1/jobs"


# ── 边界辅助 ──────────────────────────────────────────────
def _require_version(if_match: str | None) -> int:
    """If-Match 必填：缺头/非法 → 422（不使用 428）。"""
    if if_match is None:
        raise ApiError(
            ErrorCode.VALIDATION_ERROR,
            detail="If-Match required",
            errors=[FieldError("If-Match", "required", "该操作必须携带 If-Match 版本")],
        )
    cleaned = if_match.strip()
    if cleaned.startswith("W/"):
        cleaned = cleaned[2:]
    cleaned = cleaned.strip('"').strip()
    try:
        return int(cleaned)
    except ValueError as exc:
        raise ApiError(
            ErrorCode.VALIDATION_ERROR,
            detail="If-Match 必须是版本号",
            errors=[FieldError("If-Match", "invalid", "If-Match 必须是整数版本号")],
        ) from exc


def _require_idempotency_key(value: str | None) -> str:
    if value is None or not 16 <= len(value) <= 128:
        raise ApiError(
            ErrorCode.VALIDATION_ERROR,
            detail="Idempotency-Key 长度必须为 16~128",
            errors=[FieldError("Idempotency-Key", "required", "该操作必须携带幂等键")],
        )
    return value


def _request_hash(payload: dict[str, Any]) -> str:
    body = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def _document_cursor(cursor: str | None) -> tuple[datetime, uuid.UUID] | None:
    if cursor is None:
        return None
    payload = decode_cursor(cursor)
    try:
        updated_at = datetime.fromisoformat(payload["u"])
        strategy_id = uuid.UUID(payload["i"])
    except (KeyError, ValueError) as exc:
        raise ApiError(ErrorCode.INVALID_CURSOR, detail="游标内容非法") from exc
    return updated_at, strategy_id


def _document_cursor_out(cursor: tuple[datetime, uuid.UUID] | None) -> str | None:
    if cursor is None:
        return None
    updated_at, strategy_id = cursor
    return encode_cursor({"u": updated_at.isoformat(), "i": str(strategy_id)})


def _version_cursor(cursor: str | None) -> int | None:
    if cursor is None:
        return None
    payload = decode_cursor(cursor)
    try:
        return int(payload["v"])
    except (KeyError, ValueError) as exc:
        raise ApiError(ErrorCode.INVALID_CURSOR, detail="游标内容非法") from exc


def _rule_cursor(cursor: str | None) -> tuple[datetime, uuid.UUID] | None:
    if cursor is None:
        return None
    payload = decode_cursor(cursor)
    try:
        created_at = datetime.fromisoformat(payload["c"])
        rule_id = uuid.UUID(payload["i"])
    except (KeyError, ValueError) as exc:
        raise ApiError(ErrorCode.INVALID_CURSOR, detail="游标内容非法") from exc
    return created_at, rule_id


def _rule_cursor_out(cursor: tuple[datetime, uuid.UUID] | None) -> str | None:
    if cursor is None:
        return None
    created_at, rule_id = cursor
    return encode_cursor({"c": created_at.isoformat(), "i": str(rule_id)})


def _run_cursor(cursor: str | None) -> tuple[datetime, uuid.UUID] | None:
    if cursor is None:
        return None
    payload = decode_cursor(cursor)
    try:
        return datetime.fromisoformat(payload["u"]), uuid.UUID(payload["i"])
    except (KeyError, ValueError) as exc:
        raise ApiError(ErrorCode.INVALID_CURSOR, detail="游标内容非法") from exc


def _run_cursor_out(cursor: tuple[datetime, uuid.UUID] | None) -> str | None:
    if cursor is None:
        return None
    created_at, run_id = cursor
    return encode_cursor({"u": created_at.isoformat(), "i": str(run_id)})


def _result_cursor(cursor: str | None) -> tuple[datetime, uuid.UUID] | None:
    if cursor is None:
        return None
    payload = decode_cursor(cursor)
    try:
        return datetime.fromisoformat(payload["c"]), uuid.UUID(payload["i"])
    except (KeyError, ValueError) as exc:
        raise ApiError(ErrorCode.INVALID_CURSOR, detail="游标内容非法") from exc


def _result_cursor_out(cursor: tuple[datetime, uuid.UUID] | None) -> str | None:
    if cursor is None:
        return None
    computed_at, result_id = cursor
    return encode_cursor({"c": computed_at.isoformat(), "i": str(result_id)})


def _evidence_cursor(cursor: str | None) -> tuple[str, int, uuid.UUID] | None:
    if cursor is None:
        return None
    payload = decode_cursor(cursor)
    try:
        return str(payload["r"]), int(payload["k"]), uuid.UUID(payload["i"])
    except (KeyError, ValueError) as exc:
        raise ApiError(ErrorCode.INVALID_CURSOR, detail="游标内容非法") from exc


def _evidence_cursor_out(cursor: tuple[str, int, uuid.UUID] | None) -> str | None:
    if cursor is None:
        return None
    result_id, rank, evidence_id = cursor
    return encode_cursor({"r": result_id, "k": str(rank), "i": str(evidence_id)})


def _summary_out(row: dict[str, Any]) -> StrategySummaryOut:
    return StrategySummaryOut(
        strategy_id=row["strategy_id"],
        title=row["title"],
        template_code=row["template_code"],
        status=row["status"],
        current_version_no=int(row["current_version_no"]),
        current_version_id=row["current_version_id"],
        content_sha256=row["content_sha256"],
        archived_at=row["archived_at"],
        version=int(row["version"]),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _version_out(row: dict[str, Any]) -> StrategyVersionOut:
    payload = {key: value for key, value in row.items() if key != "content_md"}
    return StrategyVersionOut(**payload)


def _version_detail_out(row: dict[str, Any]) -> StrategyVersionDetailOut:
    payload = {key: value for key, value in row.items() if key != "content_md"}
    return StrategyVersionDetailOut(**{**payload, "content_md": row["content_md"]})


def _source_span(raw: Any) -> SourceSpanOut | None:
    if not isinstance(raw, dict) or raw.get("start") is None or raw.get("end") is None:
        return None
    return SourceSpanOut(start=int(raw["start"]), end=int(raw["end"]))


def _rule_out(row: dict[str, Any]) -> StrategyRuleOut:
    threshold_max = None
    if row["threshold_max_units"] is not None and row["threshold_max_scale"] is not None:
        threshold_max = ScaledOut(
            value=str(row["threshold_max_units"]), scale=int(row["threshold_max_scale"])
        )
    return StrategyRuleOut(
        rule_id=row["rule_id"],
        rule_key=row["rule_key"],
        rule_version=int(row["rule_version"]),
        rule_type=row["rule_type"],
        clause_key=row["clause_key"],
        status=row["status"],
        threshold=ScaledOut(value=str(row["threshold_units"]), scale=int(row["threshold_scale"])),
        threshold_max=threshold_max,
        unit=row["unit"],
        sample_min=int(row["sample_min"]),
        rule_params=row["rule_params"] or None,
        source_version_id=row["source_version_id"],
        source_span=_source_span(row.get("source_span")),
        source_quote=row.get("source_quote"),
        confidence_ppm=row.get("confidence_ppm"),
        manual_edited=bool(row["manual_edited"]),
        reconfirm_required=bool(row["reconfirm_required"]),
        confirmed_at=row["confirmed_at"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _detail_out(row: dict[str, Any]) -> StrategyDetailOut:
    current = row["current_version"]
    return StrategyDetailOut(
        **_summary_out(row).model_dump(),
        current_version=_version_detail_out(current) if current else None,
        rule_counts=row["rule_counts"],
        rules=[_rule_out(item) for item in row["rules"]],
    )


def _template_out(template: Any) -> StrategyTemplateOut:
    sha, _ = app_strategy.content_digest(template.content_md)
    return StrategyTemplateOut(
        code=template.code,
        name=template.name,
        description=template.description,
        applicable=template.applicable,
        rule_count_min=template.rule_count_min,
        rule_count_max=template.rule_count_max,
        content_sha256=sha,
        content_md=template.content_md,
        is_default=template.is_default,
    )


# ── 评估出参（API-152~157）────────────────────────────────
def _run_out(row: dict[str, Any]) -> StrategyEvalRunOut:
    return StrategyEvalRunOut(
        run_id=row["run_id"],
        strategy_id=row["strategy_id"],
        strategy_version_id=row["strategy_version_id"],
        period_start=row["period_start"],
        period_end=row["period_end"],
        status=row["status"],
        engine_version=row["engine_version"],
        features_version=row["features_version"],
        rule_catalog_version=row["rule_catalog_version"],
        rules_hash=row["rules_hash"],
        inputs_hash=row["inputs_hash"],
        force=bool(row["force"]),
        data_as_of=row["data_as_of"],
        holdings_built_through=row["holdings_built_through"],
        sector_as_of=row["sector_as_of"],
        summary=row["summary"] or {},
        error_code=row["error_code"],
        error_detail=row["error_detail"],
        job_id=row["job_id"],
        cancel_requested=bool(row.get("cancel_requested", False)),
        started_at=row["started_at"],
        finished_at=row["finished_at"],
        created_at=row["created_at"],
    )


def _accepted_out(row: dict[str, Any], *, reused: bool) -> StrategyEvalAcceptedOut:
    job_id = str(row["job_id"])
    return StrategyEvalAcceptedOut(
        run_id=row["run_id"],
        status=row["status"],
        reused=reused,
        force=bool(row["force"]),
        inputs_hash=row["inputs_hash"],
        links=JobLinks(
            self=f"{_JOBS_PREFIX}/{job_id}",
            events=f"{_JOBS_PREFIX}/{job_id}/events",
        ),
    )


def _result_out(row: dict[str, Any]) -> StrategyEvalResultOut:
    measured = None
    if row["measured_units"] is not None and row["measured_scale"] is not None:
        measured = ScaledOut(value=str(row["measured_units"]), scale=int(row["measured_scale"]))
    threshold_max = None
    if row["threshold_max_units"] is not None and row["threshold_max_scale"] is not None:
        threshold_max = ScaledOut(
            value=str(row["threshold_max_units"]), scale=int(row["threshold_max_scale"])
        )
    return StrategyEvalResultOut(
        result_id=row["result_id"],
        run_id=row["run_id"],
        rule_id=row["rule_id"],
        verdict=row["verdict"],
        measured=measured,
        threshold=ScaledOut(value=str(row["threshold_units"]), scale=int(row["threshold_scale"])),
        threshold_max=threshold_max,
        sample_n=int(row["sample_n"]),
        applicable_n=int(row["applicable_n"]),
        sample_min=int(row["sample_min"]),
        evidence_summary=row["evidence_summary"] or {},
        missing=list(row["missing"] or []),
        explanation_md=row["explanation_md"],
        computed_at=row["computed_at"],
    )


def _evidence_out(row: dict[str, Any]) -> StrategyEvalEvidenceOut:
    value = None
    if row["value_units"] is not None and row["value_scale"] is not None:
        value = ScaledOut(value=str(row["value_units"]), scale=int(row["value_scale"]))
    return StrategyEvalEvidenceOut(
        evidence_id=row["evidence_id"],
        run_id=row["run_id"],
        result_id=row["result_id"],
        rank=int(row["rank"]),
        evidence_type=row["evidence_type"],
        source_id=row["source_id"],
        evidence_date=row["evidence_date"],
        label=row["label"],
        value=value,
        unit=row["unit"],
        value_display=row["value_display"],
        status=row["status"],
        api_path=row["api_path"],
        definition_version=row["definition_version"],
        data_as_of=row["data_as_of"],
    )


# ── 画像与对比出参（API-158~161）─────────────────────────────
def _persona_tag_out(tag: dict[str, Any]) -> PersonaTagOut:
    """标签出参：旧快照无 negativity 时按目录兜底，避免历史数据丢失颜色语义。"""
    payload = dict(tag)
    if "negativity" not in payload:
        definition = TAG_CATALOG.get(payload.get("code", ""))
        payload["negativity"] = definition.negativity if definition is not None else 0.5
    return PersonaTagOut(**payload)


def _persona_summary_out(row: dict[str, Any]) -> PersonaSummaryOut:
    sample = row["sample"] or {}
    dimension_map = row["dimensions"] or {}
    dimensions = [
        PersonaDimensionOut(
            dimension=dimension_map[key]["dimension"],
            # 读路径用当前目录文案，保证旧快照也能同步维度改名。
            label=DIMENSION_LABELS.get(key, dimension_map[key]["label"]),
            status=dimension_map[key]["status"],
            sample=dimension_map[key].get("sample") or {},
            main_tag=(
                _persona_tag_out(dimension_map[key]["main_tag"])
                if dimension_map[key].get("main_tag")
                else None
            ),
            aux_tags=[_persona_tag_out(tag) for tag in dimension_map[key].get("aux_tags") or []],
            evidence=dimension_map[key].get("evidence") or {},
        )
        for key in PERSONA_DIMENSIONS
        if key in dimension_map
    ]
    known_dimensions = set(PERSONA_DIMENSIONS)
    return PersonaSummaryOut(
        persona_id=row["persona_id"],
        period_start=row["period_start"],
        period_end=row["period_end"],
        status=row["status"],
        engine_version=row["engine_version"],
        features_version=row["features_version"],
        inputs_hash=row["inputs_hash"],
        sample=PersonaSampleOut(
            # 读路径按实际起止日期归一（不信任 DB 旧值；旧月/季→custom）。
            period_kind=classify_persona_period(row["period_start"], row["period_end"]),
            days=int(sample.get("days") or 0),
            entries=int(sample.get("entries") or 0),
            exits=int(sample.get("exits") or 0),
            rounds=int(sample.get("rounds") or 0),
            flags=int(sample.get("flags") or 0),
            rule_measurable=int(sample.get("rule_M") or 0),
            rule_data_coverage=int(sample.get("rule_data_coverage") or 0),
        ),
        dimensions=dimensions,
        tags=[
            _persona_tag_out(tag)
            for tag in row["tags"] or []
            if tag.get("dimension") in known_dimensions
        ],
        missing=[
            PersonaMissingOut(code=item["code"], dimension=item.get("dimension"))
            for item in row["missing"] or []
            if item.get("dimension") is None or item.get("dimension") in known_dimensions
        ],
        computed_at=row["computed_at"],
    )


def _scaled(units: Any, scale: Any) -> ScaledOut | None:
    if units is None or scale is None:
        return None
    return ScaledOut(value=str(units), scale=int(scale))


def _comparison_side_out(side: dict[str, Any] | None) -> ComparisonSideOut:
    payload = side or {}
    return ComparisonSideOut(
        verdict=payload.get("verdict"),
        measured=_scaled(payload.get("measured_units"), payload.get("measured_scale")),
        threshold=_scaled(payload.get("threshold_units"), payload.get("threshold_scale")),
        threshold_max=_scaled(
            payload.get("threshold_max_units"), payload.get("threshold_max_scale")
        ),
        sample_n=payload.get("sample_n"),
        applicable_n=payload.get("applicable_n"),
        data_coverage=payload.get("data_coverage"),
        rule_params=payload.get("rule_params"),
        status=payload.get("status") or "insufficient",
    )


def _comparison_item_out(row: dict[str, Any]) -> ComparisonItemOut:
    return ComparisonItemOut(
        key=row["key"],
        label=row["label"],
        unit=row["unit"],
        a=_comparison_side_out(row["a"]),
        b=_comparison_side_out(row["b"]),
        delta=_scaled(row["delta_units"], row["delta_scale"]),
        status=row["status"],
        note=row["note"],
    )


# ── API-137 特征目录 ──────────────────────────────────────
@router.get("/features", response_model=FeatureCatalogOut, operation_id="listFeatures")
async def list_features_endpoint(
    ctx: Annotated[TenantContext, Depends(get_tenant)],
    scope: Annotated[str | None, Query()] = None,
    source: Annotated[str | None, Query()] = None,
    include_lookahead: Annotated[bool, Query()] = False,
) -> FeatureCatalogOut:
    """API-137：特征目录 + `rule_types[]` 元数据（只读、无用户表）。"""
    ctx.forbid_admin_trades()
    ctx.require_user()
    scope_filter: FeatureScope | None = None
    source_filter: FeatureSource | None = None
    if scope is not None:
        try:
            scope_filter = FeatureScope(scope)
        except ValueError as exc:
            raise ApiError(
                ErrorCode.VALIDATION_ERROR,
                detail=f"未知 feature scope: {scope}",
                errors=[FieldError("scope", "invalid", "scope 不在注册表内")],
            ) from exc
    if source is not None:
        try:
            source_filter = FeatureSource(source)
        except ValueError as exc:
            raise ApiError(
                ErrorCode.VALIDATION_ERROR,
                detail=f"未知 feature source: {source}",
                errors=[FieldError("source", "invalid", "source 不在注册表内")],
            ) from exc
    specs = list_features(
        include_lookahead=include_lookahead, scope=scope_filter, source=source_filter
    )
    return FeatureCatalogOut(
        feature_version=FEATURE_VERSION,
        rule_catalog_version=RULE_CATALOG_VERSION,
        features=[
            FeatureOut(
                feature_key=spec.feature_key,
                label=spec.label,
                scope=spec.scope.value,
                unit=spec.unit.value,
                scale=spec.scale,
                source=spec.source.value,
                available_at=spec.available_at.value,
                lookahead=spec.lookahead,
                version=spec.version,
            )
            for spec in specs
        ],
        rule_types=[
            RuleTypeOut(
                rule_id=spec.rule_id,
                rule_type=spec.rule_type,
                feature_key=spec.feature_key,
                operator=cast(Literal["<=", ">=", "between"], spec.operator),
                scope=spec.scope,
                unit=spec.unit,
                scale=spec.scale,
                label=spec.label,
                threshold_max_required=spec.threshold_max_required,
                requires_rule_params=spec.requires_rule_params,
            )
            for spec in RULE_TYPES
        ],
    )


# ── API-138 列表 ─────────────────────────────────────────
@router.get("/strategies", response_model=StrategyPageOut, operation_id="listStrategies")
async def list_strategies_endpoint(
    request: Request,
    ctx: Annotated[TenantContext, Depends(get_tenant)],
    status: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    cursor: Annotated[str | None, Query()] = None,
) -> StrategyPageOut:
    """API-138：本人策略文档列表（updated_at 倒序；跨账号不可见）。"""
    ctx.forbid_admin_trades()
    user_id = ctx.require_user()
    if status is not None and status not in {"draft", "active", "archived"}:
        raise ApiError(
            ErrorCode.VALIDATION_ERROR,
            detail=f"未知 status: {status}",
            errors=[FieldError("status", "invalid", "status 只能是 draft/active/archived")],
        )
    state = get_state(request)
    async with state.db.session(user_id=user_id, begin=True) as session:
        items, next_cursor = await app_strategy.list_strategies(
            session,
            user_id=user_id,
            status=status,
            limit=limit,
            cursor=_document_cursor(cursor),
        )
    return StrategyPageOut(
        items=[_summary_out(item) for item in items],
        next_cursor=_document_cursor_out(next_cursor),
    )


# ── API-139 新建（模板复制）───────────────────────────────
@router.post(
    "/strategies",
    status_code=201,
    response_model=StrategyDetailOut,
    operation_id="createStrategy",
)
async def create_strategy_endpoint(
    payload: StrategyCreateIn,
    request: Request,
    ctx: Annotated[TenantContext, Depends(get_tenant)],
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> StrategyDetailOut | JSONResponse:
    """API-139：新建策略文档（可复制模板）；幂等键必填。"""
    ctx.forbid_admin_trades()
    user_id = ctx.require_write()
    key = _require_idempotency_key(idempotency_key)
    state = get_state(request)
    request_hash = _request_hash(payload.model_dump(mode="json"))

    async with state.db.session(user_id=user_id, begin=True) as session:
        record = await state.idempotency.begin(
            session,
            user_id=user_id,
            endpoint=_IDEMPOTENCY_ENDPOINT_CREATE,
            key=key,
            request_hash=request_hash,
        )
        if record is not None:
            replayed = IdempotencyStore.payload_of(record)
            if replayed is not None:
                return JSONResponse(
                    content=replayed,
                    status_code=IdempotencyStore.status_of(record),
                    headers={"Idempotency-Replayed": "true"},
                )
        detail = await app_strategy.create_strategy(
            session,
            user_id=user_id,
            title=payload.title,
            template_code=payload.template_code,
            content_md=payload.content_md,
            now=state.clock.now(),
            request_id=ctx.request_id,
        )
        body = _detail_out(detail).model_dump(mode="json")
        await state.idempotency.complete(
            session,
            user_id=user_id,
            endpoint=_IDEMPOTENCY_ENDPOINT_CREATE,
            key=key,
            status_code=201,
            body=body,
        )
    return StrategyDetailOut(**body)


# ── API-140 详情 ─────────────────────────────────────────
@router.get(
    "/strategies/{strategy_id}",
    response_model=StrategyDetailOut,
    operation_id="getStrategy",
)
async def get_strategy_endpoint(
    strategy_id: Annotated[uuid.UUID, Path()],
    request: Request,
    ctx: Annotated[TenantContext, Depends(get_tenant)],
) -> StrategyDetailOut:
    """API-140：文档 + 当前版本 + 规则计数/`rule_params`。"""
    ctx.forbid_admin_trades()
    user_id = ctx.require_user()
    state = get_state(request)
    async with state.db.session(user_id=user_id, begin=True) as session:
        detail = await app_strategy.get_strategy(session, user_id=user_id, strategy_id=strategy_id)
    return _detail_out(detail)


# ── API-141 保存正文（新版本）─────────────────────────────
@router.put(
    "/strategies/{strategy_id}",
    response_model=StrategyDetailOut,
    operation_id="updateStrategy",
)
async def update_strategy_endpoint(
    strategy_id: Annotated[uuid.UUID, Path()],
    payload: StrategyUpdateIn,
    request: Request,
    ctx: Annotated[TenantContext, Depends(get_tenant)],
    if_match: Annotated[str | None, Header(alias="If-Match")] = None,
) -> StrategyDetailOut:
    """API-141：保存正文（`If-Match`；内容不变不建新版本）。"""
    ctx.forbid_admin_trades()
    user_id = ctx.require_write()
    expected = _require_version(if_match)
    state = get_state(request)
    async with state.db.session(user_id=user_id, begin=True) as session:
        detail = await app_strategy.update_strategy_content(
            session,
            user_id=user_id,
            strategy_id=strategy_id,
            expected_version=expected,
            content_md=payload.content_md,
            change_note=payload.change_note,
            now=state.clock.now(),
            request_id=ctx.request_id,
        )
    return _detail_out(detail)


# ── API-142 激活 ─────────────────────────────────────────
@router.post(
    "/strategies/{strategy_id}/activate",
    response_model=StrategyDetailOut,
    operation_id="activateStrategy",
)
async def activate_strategy_endpoint(
    strategy_id: Annotated[uuid.UUID, Path()],
    request: Request,
    ctx: Annotated[TenantContext, Depends(get_tenant)],
    if_match: Annotated[str | None, Header(alias="If-Match")] = None,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> StrategyDetailOut | JSONResponse:
    """API-142：激活（需 ≥1 confirmed；已 active 重放 200）。"""
    ctx.forbid_admin_trades()
    user_id = ctx.require_write()
    expected = _require_version(if_match)
    key = _require_idempotency_key(idempotency_key)
    state = get_state(request)
    request_hash = _request_hash({"strategy_id": str(strategy_id)})

    async with state.db.session(user_id=user_id, begin=True) as session:
        record = await state.idempotency.begin(
            session,
            user_id=user_id,
            endpoint=_IDEMPOTENCY_ENDPOINT_ACTIVATE,
            key=key,
            request_hash=request_hash,
        )
        if record is not None:
            replayed = IdempotencyStore.payload_of(record)
            if replayed is not None:
                return JSONResponse(
                    content=replayed,
                    status_code=IdempotencyStore.status_of(record),
                    headers={"Idempotency-Replayed": "true"},
                )
        detail = await app_strategy.activate_strategy(
            session,
            user_id=user_id,
            strategy_id=strategy_id,
            expected_version=expected,
            now=state.clock.now(),
            request_id=ctx.request_id,
        )
        body = _detail_out(detail).model_dump(mode="json")
        await state.idempotency.complete(
            session,
            user_id=user_id,
            endpoint=_IDEMPOTENCY_ENDPOINT_ACTIVATE,
            key=key,
            status_code=200,
            body=body,
        )
    return StrategyDetailOut(**body)


# ── API-143 归档 ─────────────────────────────────────────
@router.post(
    "/strategies/{strategy_id}/archive",
    response_model=StrategyDetailOut,
    operation_id="archiveStrategy",
)
async def archive_strategy_endpoint(
    strategy_id: Annotated[uuid.UUID, Path()],
    request: Request,
    ctx: Annotated[TenantContext, Depends(get_tenant)],
    if_match: Annotated[str | None, Header(alias="If-Match")] = None,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> StrategyDetailOut | JSONResponse:
    """API-143：归档（active/draft → archived；归档后只读）。"""
    ctx.forbid_admin_trades()
    user_id = ctx.require_write()
    expected = _require_version(if_match)
    key = _require_idempotency_key(idempotency_key)
    state = get_state(request)
    request_hash = _request_hash({"strategy_id": str(strategy_id)})

    async with state.db.session(user_id=user_id, begin=True) as session:
        record = await state.idempotency.begin(
            session,
            user_id=user_id,
            endpoint=_IDEMPOTENCY_ENDPOINT_ARCHIVE,
            key=key,
            request_hash=request_hash,
        )
        if record is not None:
            replayed = IdempotencyStore.payload_of(record)
            if replayed is not None:
                return JSONResponse(
                    content=replayed,
                    status_code=IdempotencyStore.status_of(record),
                    headers={"Idempotency-Replayed": "true"},
                )
        detail = await app_strategy.archive_strategy(
            session,
            user_id=user_id,
            strategy_id=strategy_id,
            expected_version=expected,
            now=state.clock.now(),
            request_id=ctx.request_id,
        )
        body = _detail_out(detail).model_dump(mode="json")
        await state.idempotency.complete(
            session,
            user_id=user_id,
            endpoint=_IDEMPOTENCY_ENDPOINT_ARCHIVE,
            key=key,
            status_code=200,
            body=body,
        )
    return StrategyDetailOut(**body)


# ── API-144 版本列表 ─────────────────────────────────────
@router.get(
    "/strategies/{strategy_id}/versions",
    response_model=StrategyVersionPageOut,
    operation_id="listStrategyVersions",
)
async def list_strategy_versions_endpoint(
    strategy_id: Annotated[uuid.UUID, Path()],
    request: Request,
    ctx: Annotated[TenantContext, Depends(get_tenant)],
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    cursor: Annotated[str | None, Query()] = None,
) -> StrategyVersionPageOut:
    """API-144：版本列表（version_no 倒序，不含正文）。"""
    ctx.forbid_admin_trades()
    user_id = ctx.require_user()
    state = get_state(request)
    async with state.db.session(user_id=user_id, begin=True) as session:
        items, next_cursor = await app_strategy.list_versions(
            session,
            user_id=user_id,
            strategy_id=strategy_id,
            limit=limit,
            cursor=_version_cursor(cursor),
        )
    return StrategyVersionPageOut(
        items=[_version_out(item) for item in items],
        next_cursor=encode_cursor({"v": str(next_cursor)}) if next_cursor else None,
    )


# ── API-145 版本正文 ─────────────────────────────────────
@router.get(
    "/strategies/{strategy_id}/versions/{version_no}",
    response_model=StrategyVersionDetailOut,
    operation_id="getStrategyVersion",
)
async def get_strategy_version_endpoint(
    strategy_id: Annotated[uuid.UUID, Path()],
    version_no: Annotated[int, Path(ge=1)],
    request: Request,
    ctx: Annotated[TenantContext, Depends(get_tenant)],
) -> StrategyVersionDetailOut:
    """API-145：单版本正文（历史版本只读）。"""
    ctx.forbid_admin_trades()
    user_id = ctx.require_user()
    state = get_state(request)
    async with state.db.session(user_id=user_id, begin=True) as session:
        version = await app_strategy.get_version(
            session,
            user_id=user_id,
            strategy_id=strategy_id,
            version_no=version_no,
        )
    return _version_detail_out(version)


# ── API-151 模板列表 ─────────────────────────────────────
@router.get(
    _STRATEGY_TEMPLATE_PREFIX,
    response_model=StrategyTemplatePageOut,
    operation_id="listStrategyTemplates",
)
async def list_strategy_templates_endpoint(
    ctx: Annotated[TenantContext, Depends(get_tenant)],
) -> StrategyTemplatePageOut:
    """API-151：3 个内置模板元数据（代码常量，只读）。"""
    ctx.forbid_admin_trades()
    ctx.require_user()
    return StrategyTemplatePageOut(items=[_template_out(item) for item in TEMPLATES])


# ── API-146 抽取（202 + job）──────────────────────────────
@router.post(
    "/strategies/{strategy_id}/extract",
    status_code=202,
    response_model=StrategyExtractAccepted,
    operation_id="extractStrategyRules",
)
async def extract_strategy_rules_endpoint(
    strategy_id: Annotated[uuid.UUID, Path()],
    payload: StrategyExtractIn,
    request: Request,
    response: Response,
    ctx: Annotated[TenantContext, Depends(get_tenant)],
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> StrategyExtractAccepted | JSONResponse:
    """API-146：入队 `strategy_extract`；归档 409、在途 409、跨账号/版本不符 404。"""
    ctx.forbid_admin_trades()
    user_id = ctx.require_write()
    key = _require_idempotency_key(idempotency_key)
    state = get_state(request)
    request_hash = _request_hash(
        {"strategy_id": str(strategy_id), "version_id": str(payload.version_id)}
    )
    scope_key = f"{user_id}:strategy_extract:{payload.version_id}"

    async with state.db.session(user_id=user_id, begin=True) as session:
        record = await state.idempotency.begin(
            session,
            user_id=user_id,
            endpoint=_IDEMPOTENCY_ENDPOINT_EXTRACT,
            key=key,
            request_hash=request_hash,
        )
        if record is not None:
            replayed = IdempotencyStore.payload_of(record)
            if replayed is not None:
                return JSONResponse(
                    content=replayed,
                    status_code=IdempotencyStore.status_of(record),
                    headers={"Idempotency-Replayed": "true"},
                )
        job_id, _reused = await state.queue.enqueue(
            session,
            kind="strategy_extract",
            user_id=user_id,
            scope_key=scope_key,
            params={
                "strategy_id": str(strategy_id),
                "version_id": str(payload.version_id),
            },
        )
        await app_rules.mark_extraction_pending(
            session,
            user_id=user_id,
            strategy_id=strategy_id,
            version_id=payload.version_id,
            job_id=job_id,
        )
        accepted = StrategyExtractAccepted(
            job_id=job_id,
            version_id=payload.version_id,
            links=JobLinks(
                self=f"{_JOBS_PREFIX}/{job_id}",
                events=f"{_JOBS_PREFIX}/{job_id}/events",
            ),
        )
        body = accepted.model_dump(mode="json")
        await state.idempotency.complete(
            session,
            user_id=user_id,
            endpoint=_IDEMPOTENCY_ENDPOINT_EXTRACT,
            key=key,
            status_code=202,
            body=body,
            job_id=job_id,
        )
    response.headers["Location"] = f"{_JOBS_PREFIX}/{job_id}"
    response.headers["Retry-After"] = "1"
    return StrategyExtractAccepted(**body)


# ── API-147 规则列表 ─────────────────────────────────────
@router.get(
    "/strategies/{strategy_id}/rules",
    response_model=StrategyRulePageOut,
    operation_id="listStrategyRules",
)
async def list_strategy_rules_endpoint(
    strategy_id: Annotated[uuid.UUID, Path()],
    request: Request,
    ctx: Annotated[TenantContext, Depends(get_tenant)],
    status: Annotated[str | None, Query()] = None,
    version_id: Annotated[uuid.UUID | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    cursor: Annotated[str | None, Query()] = None,
) -> StrategyRulePageOut:
    """API-147：规则列表（`status/version_id` 过滤；含 `rule_params`）。"""
    ctx.forbid_admin_trades()
    user_id = ctx.require_user()
    state = get_state(request)
    async with state.db.session(user_id=user_id, begin=True) as session:
        items, next_cursor = await app_rules.list_rules(
            session,
            user_id=user_id,
            strategy_id=strategy_id,
            status=status,
            version_id=version_id,
            limit=limit,
            cursor=_rule_cursor(cursor),
        )
    return StrategyRulePageOut(
        items=[_rule_out(item) for item in items],
        next_cursor=_rule_cursor_out(next_cursor),
    )


# ── API-148 编辑规则（If-Match = rule_version）────────────
@router.patch(
    "/strategies/{strategy_id}/rules/{rule_id}",
    response_model=StrategyRuleOut,
    operation_id="updateStrategyRule",
)
async def update_strategy_rule_endpoint(
    strategy_id: Annotated[uuid.UUID, Path()],
    rule_id: Annotated[uuid.UUID, Path()],
    payload: StrategyRulePatchIn,
    request: Request,
    ctx: Annotated[TenantContext, Depends(get_tenant)],
    if_match: Annotated[str | None, Header(alias="If-Match")] = None,
) -> StrategyRuleOut:
    """API-148：编辑阈值/上下限/样本/解释/`rule_params`，返回新 draft 版本。"""
    ctx.forbid_admin_trades()
    user_id = ctx.require_write()
    expected = _require_version(if_match)
    fields = payload.model_fields_set
    state = get_state(request)
    threshold = payload.threshold.model_dump() if payload.threshold is not None else None
    threshold_max: Any = app_rules.UNSET
    if "threshold_max" in fields:
        threshold_max = (
            payload.threshold_max.model_dump() if payload.threshold_max is not None else None
        )
    explanation: Any = payload.explanation if "explanation" in fields else app_rules.UNSET
    rule_params: Any = payload.rule_params if "rule_params" in fields else app_rules.UNSET
    async with state.db.session(user_id=user_id, begin=True) as session:
        rule = await app_rules.update_rule(
            session,
            user_id=user_id,
            strategy_id=strategy_id,
            rule_id=rule_id,
            expected_version=expected,
            threshold=threshold,
            threshold_max=threshold_max,
            sample_min=payload.sample_min,
            explanation=explanation,
            rule_params=rule_params,
            now=state.clock.now(),
            request_id=ctx.request_id,
        )
    return _rule_out(rule)


# ── API-149 确认规则 ─────────────────────────────────────
@router.post(
    "/strategies/{strategy_id}/rules/{rule_id}/confirm",
    response_model=StrategyRuleOut,
    operation_id="confirmStrategyRule",
)
async def confirm_strategy_rule_endpoint(
    strategy_id: Annotated[uuid.UUID, Path()],
    rule_id: Annotated[uuid.UUID, Path()],
    request: Request,
    ctx: Annotated[TenantContext, Depends(get_tenant)],
    if_match: Annotated[str | None, Header(alias="If-Match")] = None,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> StrategyRuleOut | JSONResponse:
    """API-149：确认前再跑校验；已 confirmed 重放 200。"""
    ctx.forbid_admin_trades()
    user_id = ctx.require_write()
    expected = _require_version(if_match)
    key = _require_idempotency_key(idempotency_key)
    state = get_state(request)
    request_hash = _request_hash(
        {"strategy_id": str(strategy_id), "rule_id": str(rule_id), "confirm": True}
    )
    async with state.db.session(user_id=user_id, begin=True) as session:
        record = await state.idempotency.begin(
            session,
            user_id=user_id,
            endpoint=_IDEMPOTENCY_ENDPOINT_RULE_CONFIRM,
            key=key,
            request_hash=request_hash,
        )
        if record is not None:
            replayed = IdempotencyStore.payload_of(record)
            if replayed is not None:
                return JSONResponse(
                    content=replayed,
                    status_code=IdempotencyStore.status_of(record),
                    headers={"Idempotency-Replayed": "true"},
                )
        rule = await app_rules.confirm_rule(
            session,
            user_id=user_id,
            strategy_id=strategy_id,
            rule_id=rule_id,
            expected_version=expected,
            now=state.clock.now(),
            request_id=ctx.request_id,
        )
        body = _rule_out(rule).model_dump(mode="json")
        await state.idempotency.complete(
            session,
            user_id=user_id,
            endpoint=_IDEMPOTENCY_ENDPOINT_RULE_CONFIRM,
            key=key,
            status_code=200,
            body=body,
        )
    return StrategyRuleOut(**body)


# ── API-150 拒绝规则 ─────────────────────────────────────
@router.post(
    "/strategies/{strategy_id}/rules/{rule_id}/reject",
    response_model=StrategyRuleOut,
    operation_id="rejectStrategyRule",
)
async def reject_strategy_rule_endpoint(
    strategy_id: Annotated[uuid.UUID, Path()],
    rule_id: Annotated[uuid.UUID, Path()],
    request: Request,
    ctx: Annotated[TenantContext, Depends(get_tenant)],
    if_match: Annotated[str | None, Header(alias="If-Match")] = None,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> StrategyRuleOut | JSONResponse:
    """API-150：拒绝保留 span 供审计；已 rejected 重放 200。"""
    ctx.forbid_admin_trades()
    user_id = ctx.require_write()
    expected = _require_version(if_match)
    key = _require_idempotency_key(idempotency_key)
    state = get_state(request)
    request_hash = _request_hash(
        {"strategy_id": str(strategy_id), "rule_id": str(rule_id), "reject": True}
    )
    async with state.db.session(user_id=user_id, begin=True) as session:
        record = await state.idempotency.begin(
            session,
            user_id=user_id,
            endpoint=_IDEMPOTENCY_ENDPOINT_RULE_REJECT,
            key=key,
            request_hash=request_hash,
        )
        if record is not None:
            replayed = IdempotencyStore.payload_of(record)
            if replayed is not None:
                return JSONResponse(
                    content=replayed,
                    status_code=IdempotencyStore.status_of(record),
                    headers={"Idempotency-Replayed": "true"},
                )
        rule = await app_rules.reject_rule(
            session,
            user_id=user_id,
            strategy_id=strategy_id,
            rule_id=rule_id,
            expected_version=expected,
            now=state.clock.now(),
            request_id=ctx.request_id,
        )
        body = _rule_out(rule).model_dump(mode="json")
        await state.idempotency.complete(
            session,
            user_id=user_id,
            endpoint=_IDEMPOTENCY_ENDPOINT_RULE_REJECT,
            key=key,
            status_code=200,
            body=body,
        )
    return StrategyRuleOut(**body)


# ── API-162 手工创建规则 ─────────────────────────────────
@router.post(
    "/strategies/{strategy_id}/rules",
    status_code=201,
    response_model=StrategyRuleOut,
    operation_id="createStrategyRule",
)
async def create_strategy_rule_endpoint(
    strategy_id: Annotated[uuid.UUID, Path()],
    payload: StrategyRuleCreateIn,
    request: Request,
    ctx: Annotated[TenantContext, Depends(get_tenant)],
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> StrategyRuleOut | JSONResponse:
    """API-162：手工规则（`manual-*`，当前版本同类型唯一，重复 409）。"""
    ctx.forbid_admin_trades()
    user_id = ctx.require_write()
    key = _require_idempotency_key(idempotency_key)
    state = get_state(request)
    request_hash = _request_hash(
        {"strategy_id": str(strategy_id), **payload.model_dump(mode="json")}
    )
    async with state.db.session(user_id=user_id, begin=True) as session:
        record = await state.idempotency.begin(
            session,
            user_id=user_id,
            endpoint=_IDEMPOTENCY_ENDPOINT_RULE_CREATE,
            key=key,
            request_hash=request_hash,
        )
        if record is not None:
            replayed = IdempotencyStore.payload_of(record)
            if replayed is not None:
                return JSONResponse(
                    content=replayed,
                    status_code=IdempotencyStore.status_of(record),
                    headers={"Idempotency-Replayed": "true"},
                )
        rule = await app_rules.create_manual_rule(
            session,
            user_id=user_id,
            strategy_id=strategy_id,
            rule_type=payload.rule_type,
            threshold=payload.threshold.model_dump(),
            threshold_max=(
                payload.threshold_max.model_dump() if payload.threshold_max is not None else None
            ),
            sample_min=payload.sample_min,
            explanation=payload.explanation,
            rule_params=payload.rule_params,
            request_id=ctx.request_id,
        )
        body = _rule_out(rule).model_dump(mode="json")
        await state.idempotency.complete(
            session,
            user_id=user_id,
            endpoint=_IDEMPOTENCY_ENDPOINT_RULE_CREATE,
            key=key,
            status_code=201,
            body=body,
        )
    return StrategyRuleOut(**body)


__all__ = ["router"]


# ── API-152 创建评估（202 新 run / 200 复用）────────────────
@router.post(
    "/strategy-evaluations",
    status_code=202,
    response_model=StrategyEvalAcceptedOut,
    responses={
        200: {
            "model": StrategyEvalAcceptedOut,
            "description": "同 inputs_hash 已成功且 force=false，复用旧 run",
        }
    },
    operation_id="createStrategyEvaluation",
)
async def create_strategy_evaluation_endpoint(
    payload: StrategyEvalCreateIn,
    request: Request,
    response: Response,
    ctx: Annotated[TenantContext, Depends(get_tenant)],
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> StrategyEvalAcceptedOut | JSONResponse:
    """API-152：创建评估；同 hash 命中复用 200，force=true 新建 202。"""
    ctx.forbid_admin_trades()
    user_id = ctx.require_write()
    key = _require_idempotency_key(idempotency_key)
    state = get_state(request)
    request_hash = _request_hash(payload.model_dump(mode="json"))
    scope_key = f"{user_id}:strategy_eval"

    async with state.db.session(user_id=user_id, begin=True) as session:
        record = await state.idempotency.begin(
            session,
            user_id=user_id,
            endpoint=_IDEMPOTENCY_ENDPOINT_EVAL_CREATE,
            key=key,
            request_hash=request_hash,
        )
        if record is not None:
            replayed = IdempotencyStore.payload_of(record)
            if replayed is not None:
                return JSONResponse(
                    content=replayed,
                    status_code=IdempotencyStore.status_of(record),
                    headers={"Idempotency-Replayed": "true"},
                )
        run, reused = await app_eval.create_evaluation(
            session,
            user_id=user_id,
            strategy_id=payload.strategy_id,
            period_start=payload.period_start,
            period_end=payload.period_end,
            force=payload.force,
            now=state.clock.now(),
            request_id=ctx.request_id,
        )
        status_code = 200 if reused else 202
        if not reused:
            job_id, _ = await state.queue.enqueue(
                session,
                kind="strategy_eval",
                user_id=user_id,
                scope_key=scope_key,
                params={"run_id": str(run["run_id"])},
            )
            await app_eval.attach_job(session, user_id=user_id, run_id=run["run_id"], job_id=job_id)
            run = await app_eval.get_evaluation(session, user_id=user_id, run_id=run["run_id"])
        body = _accepted_out(run, reused=reused).model_dump(mode="json")
        await state.idempotency.complete(
            session,
            user_id=user_id,
            endpoint=_IDEMPOTENCY_ENDPOINT_EVAL_CREATE,
            key=key,
            status_code=status_code,
            body=body,
            job_id=None if reused else str(run["job_id"]),
        )
    response.status_code = status_code
    if not reused:
        response.headers["Location"] = f"{_JOBS_PREFIX}/{run['job_id']}"
        response.headers["Retry-After"] = "1"
    return StrategyEvalAcceptedOut(**body)


# ── API-153 评估列表 ─────────────────────────────────────
@router.get(
    "/strategy-evaluations",
    response_model=StrategyEvalPageOut,
    operation_id="listStrategyEvaluations",
)
async def list_strategy_evaluations_endpoint(
    request: Request,
    ctx: Annotated[TenantContext, Depends(get_tenant)],
    strategy_id: Annotated[uuid.UUID | None, Query()] = None,
    status: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    cursor: Annotated[str | None, Query()] = None,
) -> StrategyEvalPageOut:
    """API-153：本人评估列表（created_at 倒序；可按策略/状态过滤）。"""
    ctx.forbid_admin_trades()
    user_id = ctx.require_user()
    state = get_state(request)
    async with state.db.session(user_id=user_id, begin=True) as session:
        items, next_cursor = await app_eval.list_evaluations(
            session,
            user_id=user_id,
            strategy_id=strategy_id,
            status=status,
            limit=limit,
            cursor=_run_cursor(cursor),
        )
    return StrategyEvalPageOut(
        items=[_run_out(item) for item in items],
        next_cursor=_run_cursor_out(next_cursor),
    )


# ── API-154 评估详情 ─────────────────────────────────────
@router.get(
    "/strategy-evaluations/{run_id}",
    response_model=StrategyEvalRunOut,
    operation_id="getStrategyEvaluation",
)
async def get_strategy_evaluation_endpoint(
    run_id: Annotated[uuid.UUID, Path()],
    request: Request,
    ctx: Annotated[TenantContext, Depends(get_tenant)],
) -> StrategyEvalRunOut:
    """API-154：run + summary（跨账号 404）。"""
    ctx.forbid_admin_trades()
    user_id = ctx.require_user()
    state = get_state(request)
    async with state.db.session(user_id=user_id, begin=True) as session:
        run = await app_eval.get_evaluation(session, user_id=user_id, run_id=run_id)
    return _run_out(run)


# ── API-155 取消评估（202 已取消 / 200 已终态）──────────────
@router.post(
    "/strategy-evaluations/{run_id}/cancel",
    status_code=202,
    response_model=StrategyEvalRunOut,
    responses={
        200: {
            "model": StrategyEvalRunOut,
            "description": "已终态（幂等重放，不重复变更）",
        }
    },
    operation_id="cancelStrategyEvaluation",
)
async def cancel_strategy_evaluation_endpoint(
    run_id: Annotated[uuid.UUID, Path()],
    request: Request,
    response: Response,
    ctx: Annotated[TenantContext, Depends(get_tenant)],
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> StrategyEvalRunOut | JSONResponse:
    """API-155：queued/running → cancelled；running 由 worker 提交前收口。"""
    ctx.forbid_admin_trades()
    user_id = ctx.require_write()
    key = _require_idempotency_key(idempotency_key)
    state = get_state(request)
    request_hash = _request_hash({"run_id": str(run_id), "action": "cancel"})

    async with state.db.session(user_id=user_id, begin=True) as session:
        record = await state.idempotency.begin(
            session,
            user_id=user_id,
            endpoint=_IDEMPOTENCY_ENDPOINT_EVAL_CANCEL,
            key=key,
            request_hash=request_hash,
        )
        if record is not None:
            replayed = IdempotencyStore.payload_of(record)
            if replayed is not None:
                return JSONResponse(
                    content=replayed,
                    status_code=IdempotencyStore.status_of(record),
                    headers={"Idempotency-Replayed": "true"},
                )
        run, changed = await app_eval.cancel_evaluation(
            session,
            user_id=user_id,
            run_id=run_id,
            queue=state.queue,
            now=state.clock.now(),
            request_id=ctx.request_id,
        )
        status_code = 202 if changed else 200
        body = _run_out(run).model_dump(mode="json")
        await state.idempotency.complete(
            session,
            user_id=user_id,
            endpoint=_IDEMPOTENCY_ENDPOINT_EVAL_CANCEL,
            key=key,
            status_code=status_code,
            body=body,
        )
    response.status_code = status_code
    return StrategyEvalRunOut(**body)


# ── API-156 结果列表 ─────────────────────────────────────
@router.get(
    "/strategy-evaluations/{run_id}/results",
    response_model=StrategyEvalResultPageOut,
    operation_id="listStrategyEvalResults",
)
async def list_strategy_eval_results_endpoint(
    run_id: Annotated[uuid.UUID, Path()],
    request: Request,
    ctx: Annotated[TenantContext, Depends(get_tenant)],
    verdict: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    cursor: Annotated[str | None, Query()] = None,
) -> StrategyEvalResultPageOut:
    """API-156：单 run 的规则结果（verdict 过滤 + 游标）。"""
    ctx.forbid_admin_trades()
    user_id = ctx.require_user()
    state = get_state(request)
    async with state.db.session(user_id=user_id, begin=True) as session:
        items, next_cursor = await app_eval.list_results(
            session,
            user_id=user_id,
            run_id=run_id,
            verdict=verdict,
            limit=limit,
            cursor=_result_cursor(cursor),
        )
    return StrategyEvalResultPageOut(
        items=[_result_out(item) for item in items],
        next_cursor=_result_cursor_out(next_cursor),
    )


# ── API-157 证据列表 ─────────────────────────────────────
@router.get(
    "/strategy-evaluations/{run_id}/evidence",
    response_model=StrategyEvalEvidencePageOut,
    operation_id="listStrategyEvalEvidence",
)
async def list_strategy_eval_evidence_endpoint(
    run_id: Annotated[uuid.UUID, Path()],
    request: Request,
    ctx: Annotated[TenantContext, Depends(get_tenant)],
    result_id: Annotated[uuid.UUID | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    cursor: Annotated[str | None, Query()] = None,
) -> StrategyEvalEvidencePageOut:
    """API-157：证据全量（按期结果 + rank 升序；日期倒序由 rank 固化）。"""
    ctx.forbid_admin_trades()
    user_id = ctx.require_user()
    state = get_state(request)
    async with state.db.session(user_id=user_id, begin=True) as session:
        items, next_cursor = await app_eval.list_evidence(
            session,
            user_id=user_id,
            run_id=run_id,
            result_id=result_id,
            limit=limit,
            cursor=_evidence_cursor(cursor),
        )
    return StrategyEvalEvidencePageOut(
        items=[_evidence_out(item) for item in items],
        next_cursor=_evidence_cursor_out(next_cursor),
    )


# ── API-158 人物画像 ─────────────────────────────────────
@router.get("/persona", response_model=PersonaOut, operation_id="getPersona")
async def get_persona_endpoint(
    request: Request,
    ctx: Annotated[TenantContext, Depends(get_tenant)],
    period_start: Annotated[date | None, Query()] = None,
    period_end: Annotated[date | None, Query()] = None,
) -> PersonaOut:
    """API-158：本人画像快照（未构建 200 空态；百分位不展示）。"""
    ctx.forbid_admin_trades()
    user_id = ctx.require_user()
    state = get_state(request)
    async with state.db.session(user_id=user_id, begin=True) as session:
        snapshot = await app_persona.get_persona(
            session,
            user_id=user_id,
            period_start=period_start,
            period_end=period_end,
        )
        if snapshot is None:
            # 空态不下笼统结论：按实际数据源缺口回缺失码（无快照≠没评估）。
            if period_start is None or period_end is None:
                codes = [MISSING_SNAPSHOT_NOT_BUILT]
            else:
                codes = await app_persona.diagnose_persona_gap(
                    session,
                    user_id=user_id,
                    period_start=period_start,
                    period_end=period_end,
                )
                ledger_codes = await app_persona.ledger_coverage_missing(
                    session,
                    user_id=user_id,
                    period_start=period_start,
                    period_end=period_end,
                )
                codes += ledger_codes
                # 下游缺口：账单没数据时先不提示旗标/上下文，否则用户会在空上游上白跑任务。
                if MISSING_NO_LEDGER_DATA not in ledger_codes:
                    codes += await app_persona.trade_flags_missing(
                        session,
                        user_id=user_id,
                        period_start=period_start,
                        period_end=period_end,
                    )
                    # 逐笔上下文还依赖资产表：资产未建时也不提示。
                    if MISSING_NO_EXPOSURE_DATA not in codes:
                        codes += await app_persona.trade_context_missing(
                            session,
                            user_id=user_id,
                            period_start=period_start,
                            period_end=period_end,
                        )
            return PersonaOut(
                snapshot=None,
                missing=[PersonaMissingOut(code=code) for code in codes],
            )
        ledger_codes = (
            await app_persona.ledger_coverage_missing(
                session,
                user_id=user_id,
                period_start=period_start,
                period_end=period_end,
            )
            if period_start is not None and period_end is not None
            else []
        )
        if (
            period_start is not None
            and period_end is not None
            and MISSING_NO_LEDGER_DATA not in ledger_codes
        ):
            ledger_codes += await app_persona.trade_flags_missing(
                session,
                user_id=user_id,
                period_start=period_start,
                period_end=period_end,
            )
            ledger_codes += await app_persona.trade_context_missing(
                session,
                user_id=user_id,
                period_start=period_start,
                period_end=period_end,
            )
    return PersonaOut(
        snapshot=_persona_summary_out(snapshot),
        comment=PersonaCommentOut(
            status=snapshot["llm_comment_status"],
            text=snapshot.get("llm_comment_text"),
            reason_code=snapshot.get("llm_comment_reason_code"),
            generated_at=snapshot.get("llm_comment_generated_at"),
        ),
        missing=[PersonaMissingOut(code=code) for code in ledger_codes],
    )


# ── API-159 画像历史 ─────────────────────────────────────
@router.get("/persona/history", response_model=PersonaPageOut, operation_id="listPersonaHistory")
async def list_persona_history_endpoint(
    request: Request,
    ctx: Annotated[TenantContext, Depends(get_tenant)],
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    cursor: Annotated[str | None, Query()] = None,
    year: Annotated[int | None, Query(ge=1970, le=2100)] = None,
    dedupe: Annotated[bool, Query()] = False,
) -> PersonaPageOut:
    """API-159：本人画像快照列表（computed_at 倒序 + 游标；可按 period_end 年份过滤/期间去重）。"""
    ctx.forbid_admin_trades()
    user_id = ctx.require_user()
    state = get_state(request)
    async with state.db.session(user_id=user_id, begin=True) as session:
        items, next_cursor = await app_persona.list_persona_history(
            session,
            user_id=user_id,
            limit=limit,
            cursor=_run_cursor(cursor),
            year=year,
            dedupe=dedupe,
        )
    return PersonaPageOut(
        items=[_persona_summary_out(item) for item in items],
        next_cursor=_run_cursor_out(next_cursor),
    )


# ── API-160 重建画像（202 + Location）─────────────────────
@router.post(
    "/persona/rebuild",
    status_code=202,
    response_model=PersonaRebuildAccepted,
    operation_id="rebuildPersona",
)
async def rebuild_persona_endpoint(
    payload: PersonaRebuildIn,
    request: Request,
    response: Response,
    ctx: Annotated[TenantContext, Depends(get_tenant)],
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> PersonaRebuildAccepted | JSONResponse:
    """API-160：期间合法即入队；同期间同输入幂等，冲突 409。"""
    ctx.forbid_admin_trades()
    user_id = ctx.require_write()
    key = _require_idempotency_key(idempotency_key)
    if payload.period_start > payload.period_end:
        raise ApiError(ErrorCode.VALIDATION_ERROR, detail="period_start 不能晚于 period_end")
    state = get_state(request)
    request_hash = _request_hash(payload.model_dump(mode="json"))

    async with state.db.session(user_id=user_id, begin=True) as session:
        record = await state.idempotency.begin(
            session,
            user_id=user_id,
            endpoint=_IDEMPOTENCY_ENDPOINT_PERSONA_REBUILD,
            key=key,
            request_hash=request_hash,
        )
        if record is not None:
            replayed = IdempotencyStore.payload_of(record)
            if replayed is not None:
                return JSONResponse(
                    content=replayed,
                    status_code=IdempotencyStore.status_of(record),
                    headers={
                        "Idempotency-Replayed": "true",
                        "Location": f"{_JOBS_PREFIX}/{replayed.get('job_id')}",
                    },
                )
        job_id, reused = await state.queue.enqueue(
            session,
            kind="persona_build",
            user_id=user_id,
            scope_key=f"{user_id}:persona",
            params={
                "period_start": payload.period_start.isoformat(),
                "period_end": payload.period_end.isoformat(),
                "use_llm": payload.use_llm,
            },
        )
        accepted = PersonaRebuildAccepted(
            job_id=job_id,
            period_start=payload.period_start,
            period_end=payload.period_end,
            links=JobLinks(
                self=f"{_JOBS_PREFIX}/{job_id}",
                events=f"{_JOBS_PREFIX}/{job_id}/events",
            ),
        )
        await state.idempotency.complete(
            session,
            user_id=user_id,
            endpoint=_IDEMPOTENCY_ENDPOINT_PERSONA_REBUILD,
            key=key,
            status_code=202,
            body=accepted.model_dump(mode="json"),
            job_id=job_id,
        )
    response.headers["Location"] = f"{_JOBS_PREFIX}/{job_id}"
    response.headers["Retry-After"] = "1"
    if reused:
        response.headers["X-Job-Reused"] = "true"
    return accepted


# ── API-161 策略对比（声明/期间/版本）───────────────────────
@router.get(
    "/strategy-comparisons",
    response_model=StrategyComparisonOut,
    operation_id="getStrategyComparison",
)
async def get_strategy_comparison_endpoint(
    request: Request,
    ctx: Annotated[TenantContext, Depends(get_tenant)],
    strategy_id: Annotated[uuid.UUID, Query()],
    mode: Annotated[Literal["declared", "period", "version"], Query()],
    run_id: Annotated[uuid.UUID | None, Query()] = None,
    period_a_start: Annotated[date | None, Query()] = None,
    period_a_end: Annotated[date | None, Query()] = None,
    period_b_start: Annotated[date | None, Query()] = None,
    period_b_end: Annotated[date | None, Query()] = None,
    period_start: Annotated[date | None, Query()] = None,
    period_end: Annotated[date | None, Query()] = None,
    version_a: Annotated[int | None, Query(ge=1)] = None,
    version_b: Annotated[int | None, Query(ge=1)] = None,
) -> StrategyComparisonOut:
    """API-161：三种对比；结论只用 hhi_equity，hhi_total 仅展示。"""
    ctx.forbid_admin_trades()
    user_id = ctx.require_user()
    state = get_state(request)
    async with state.db.session(user_id=user_id, begin=True) as session:
        result = await app_compare.compare_strategy(
            session,
            user_id=user_id,
            mode=mode,
            strategy_id=strategy_id,
            run_id=run_id,
            period_a_start=period_a_start,
            period_a_end=period_a_end,
            period_b_start=period_b_start,
            period_b_end=period_b_end,
            period_start=period_start,
            period_end=period_end,
            version_a=version_a,
            version_b=version_b,
        )
    return StrategyComparisonOut(
        mode=result["mode"],
        strategy_id=result["strategy_id"],
        caliber_diff=result["caliber_diff"],
        items=[_comparison_item_out(item) for item in result["items"]],
        conclusion=result["conclusion"],
        summary=result["summary"],
    )
