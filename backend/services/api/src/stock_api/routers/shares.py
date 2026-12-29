"""报告分享（API-043/044/045 + API-130，2026-12-18）。

- API-043 `POST /reports/{report_id}/shares`：报告必须 `succeeded` 且有正文；
  已有活跃链接 → 200 返回现有 share（不新建），否则 201 新建（一报告一活跃链接）。
- API-130 `GET /reports/{report_id}/share`：当前活跃链接（含完整 url，刷新回显）。
- API-045 `DELETE /shares/{share_id}`：撤销（重复 204，立即生效）。
- API-044 `GET /shares/{token}`：匿名只读分享快照（Markdown，无 trace/账号信息）。

安全边界：匿名路径只按 sha256 精确查 `token_hash`（能力表无 RLS，见
`docs/architecture/2026-12-18-report-share.md`）；`Cache-Control: no-store` +
`X-Robots-Tag: noindex`；双桶限流；访问计数节流更新，不写审计。
"""

from __future__ import annotations

import uuid
from datetime import date
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Path, Query, Request, Response
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from stock_contracts.errors import ApiError, ErrorCode
from stock_platform import audit
from stock_platform.ids import PREFIX_SHARE, new_id
from stock_platform.obs import get_logger
from stock_platform.repositories.chat import ChatRepository
from stock_platform.security import generate_share_token, sha256_hex
from stock_platform.tenant import TenantContext
from stock_review.application import persona_share as app_persona_share
from stock_review.repositories.persona_share import PersonaShareRepository
from stock_review.repositories.report import ReportRepository
from stock_review.repositories.report_share import ReportShareRepository

from stock_api.deps import get_state, get_tenant
from stock_api.persona_out import persona_summary_out
from stock_api.request_ip import client_ip_hash
from stock_api.routing import StrictQueryRoute
from stock_api.schemas import (
    PersonaCommentOut,
    PersonaShareCreatedOut,
    PersonaShareCreateIn,
    PersonaShareMetaOut,
    PersonaShareOut,
    ReportShareCreatedOut,
    ReportShareMetaOut,
    ReportShareOut,
    SharedPersonaOut,
    SharedReportMetaOut,
    SharedReportOut,
    ShareScreenshotIn,
)
from stock_api.share_screenshot import ScreenshotCancelledError, canonical_share_screenshot_url

router = APIRouter(tags=["shares"], route_class=StrictQueryRoute)

log = get_logger("stock_api.shares")

_NO_STORE_HEADERS = {
    "Cache-Control": "private, no-store",
    "X-Robots-Tag": "noindex, nofollow, noarchive",
}
_TOKEN_MIN_LENGTH = len("shr_") + 8
_TOKEN_MAX_LENGTH = 64
_REPORT_NOT_READY_DETAIL = "报告还在生成中或没有正文，暂不能分享"


def _share_url(settings_base: str, token: str) -> str:
    return f"{settings_base.rstrip('/')}/s/{token}"


def _persona_share_url(settings_base: str, token: str) -> str:
    return f"{settings_base.rstrip('/')}/s?token={token}&type=persona"


def _persona_share_out(settings_base: str, row: dict[str, Any]) -> PersonaShareOut:
    return PersonaShareOut(
        share_id=str(row["share_id"]),
        url=_persona_share_url(settings_base, str(row["token_plain"])),
        token_prefix=str(row["token_prefix"]),
        period_start=row["period_start"],
        period_end=row["period_end"],
        created_at=row["created_at"],
        expires_at=row["expires_at"],
    )


async def _check_share_rate_limit(
    state: Any, session: AsyncSession, request: Request, share_token: str
) -> tuple[bool, int]:
    """匿名分享双桶限流（与报告分享复用同一配置与桶前缀）。"""
    settings = state.settings
    allowed = True
    retry_after = 0
    if settings.report_share_rate_limit > 0:
        ok, retry_after = await state.limiter.hit(
            session,
            f"share:{sha256_hex(share_token)[:16]}",
            limit=settings.report_share_rate_limit,
            window_seconds=settings.report_share_rate_window_seconds,
        )
        allowed = allowed and ok
    if settings.report_share_ip_rate_limit > 0:
        ok_ip, retry_ip = await state.limiter.hit(
            session,
            f"share_ip:{client_ip_hash(request, settings)}",
            limit=settings.report_share_ip_rate_limit,
            window_seconds=settings.report_share_rate_window_seconds,
        )
        allowed = allowed and ok_ip
        retry_after = max(retry_after, retry_ip)
    return allowed, retry_after


def _share_out(settings_base: str, row: dict[str, Any]) -> ReportShareOut:
    return ReportShareOut(
        share_id=str(row["share_id"]),
        url=_share_url(settings_base, str(row["token_plain"])),
        token_prefix=str(row["token_prefix"]),
        created_at=row["created_at"],
        expires_at=row["expires_at"],
    )


async def _report_content(
    session: AsyncSession, user_id: uuid.UUID, report: dict[str, Any]
) -> str | None:
    """报告正文（assistant `chat_message`）；无 turn 或无消息 → None。"""
    turn_id = report.get("turn_id")
    if not turn_id:
        return None
    message = await ChatRepository(session).assistant_message_for_turn(user_id, str(turn_id))
    if message is None:
        return None
    content = message.get("content")
    return None if content is None else str(content)


@router.post(
    "/reports/{report_id}/shares",
    status_code=201,
    response_model=ReportShareCreatedOut,
    responses={
        200: {"model": ReportShareCreatedOut, "description": "已存在活跃分享链接，返回现有链接"}
    },
    operation_id="createReportShare",
)
async def create_report_share(
    report_id: Annotated[str, Path(min_length=1, max_length=40)],
    request: Request,
    response: Response,
    ctx: Annotated[TenantContext, Depends(get_tenant)],
) -> ReportShareCreatedOut:
    """API-043：创建（或返回已有）报告分享链接。"""
    ctx.forbid_admin_trades()
    user_id = ctx.require_write()
    state = get_state(request)
    now = state.clock.now()
    base = state.settings.public_web_base_url

    async with state.db.session(user_id=user_id, begin=True) as session:
        report = await ReportRepository(session).get_for_user(user_id, report_id)
        if report is None:
            raise ApiError(ErrorCode.NOT_FOUND, detail=f"report {report_id} 不存在")
        if report["status"] != "succeeded":
            raise ApiError(ErrorCode.REPORT_NOT_READY, detail=_REPORT_NOT_READY_DETAIL)
        content = await _report_content(session, user_id, report)
        if content is None:
            raise ApiError(ErrorCode.REPORT_NOT_READY, detail=_REPORT_NOT_READY_DETAIL)

        repo = ReportShareRepository(session)
        existing = await repo.get_active(user_id, report_id, now=now)
        if existing is not None:
            response.status_code = 200
            return ReportShareCreatedOut(share=_share_out(base, existing))

        raw, prefix, digest = generate_share_token()
        share_id = new_id(PREFIX_SHARE)
        try:
            # 并发双击：部分唯一索引兜底，冲突后回读已有活跃链接。
            async with session.begin_nested():
                share = await repo.create(
                    share_id=share_id,
                    user_id=user_id,
                    report_id=report_id,
                    token_hash=digest,
                    token_plain=raw,
                    token_prefix=prefix,
                    content_snapshot=content,
                    report_type=str(report["type"]),
                    period=str(report["period"]),
                    data_as_of=report["data_as_of"],
                    generated_at=report["created_at"],
                )
        except IntegrityError:
            existing = await repo.get_active(user_id, report_id, now=now)
            if existing is None:  # pragma: no cover - 唯一索引只可能是活跃链接冲突
                raise ApiError(ErrorCode.INTERNAL_ERROR, detail="分享链接创建失败") from None
            response.status_code = 200
            return ReportShareCreatedOut(share=_share_out(base, existing))

        await audit.record(
            session,
            action="report.share.create",
            actor_id=user_id,
            target_type="report_share",
            target_id=str(share["share_id"]),
            meta={
                "report_id": report_id,
                "prefix": prefix,
                "expires_at": None,
            },
            request_id=request.headers.get("x-request-id"),
            source="api",
        )
    return ReportShareCreatedOut(share=_share_out(base, share))


@router.get(
    "/reports/{report_id}/share",
    response_model=ReportShareMetaOut,
    operation_id="getReportShare",
)
async def get_report_share(
    report_id: Annotated[str, Path(min_length=1, max_length=40)],
    request: Request,
    ctx: Annotated[TenantContext, Depends(get_tenant)],
) -> ReportShareMetaOut:
    """API-130：当前活跃分享链接（`share=null` 表示未分享）。"""
    ctx.forbid_admin_trades()
    user_id = ctx.require_user()
    state = get_state(request)
    now = state.clock.now()
    base = state.settings.public_web_base_url
    async with state.db.session(user_id=user_id, begin=True) as session:
        report = await ReportRepository(session).get_for_user(user_id, report_id)
        if report is None:
            raise ApiError(ErrorCode.NOT_FOUND, detail=f"report {report_id} 不存在")
        active = await ReportShareRepository(session).get_active(user_id, report_id, now=now)
    return ReportShareMetaOut(share=None if active is None else _share_out(base, active))


@router.delete("/shares/{share_id}", status_code=204, operation_id="revokeReportShare")
async def revoke_report_share(
    share_id: Annotated[str, Path(min_length=1, max_length=40)],
    request: Request,
    ctx: Annotated[TenantContext, Depends(get_tenant)],
) -> Response:
    """API-045：撤销分享（幂等：重复撤销仍 204，立即生效）。"""
    ctx.forbid_admin_trades()
    user_id = ctx.require_write()
    state = get_state(request)
    now = state.clock.now()
    async with state.db.session(user_id=user_id, begin=True) as session:
        row, changed = await ReportShareRepository(session).revoke(user_id, share_id, now=now)
        if row is None:
            raise ApiError(ErrorCode.NOT_FOUND, detail=f"share {share_id} 不存在")
        if changed:
            await audit.record(
                session,
                action="report.share.revoke",
                actor_id=user_id,
                target_type="report_share",
                target_id=share_id,
                meta={"report_id": str(row["report_id"]), "prefix": str(row["token_prefix"])},
                request_id=request.headers.get("x-request-id"),
                source="api",
            )
    return Response(status_code=204)


@router.get("/shares/{share_token}", response_model=SharedReportOut, operation_id="getSharedReport")
async def get_shared_report(
    share_token: Annotated[str, Path(min_length=_TOKEN_MIN_LENGTH, max_length=_TOKEN_MAX_LENGTH)],
    request: Request,
    response: Response,
) -> SharedReportOut:
    """API-044：匿名只读分享快照（无认证、`no-store`、`noindex`、限流）。"""
    state = get_state(request)
    settings = state.settings
    now = state.clock.now()
    well_formed = share_token.startswith("shr_")
    rate_limited = False
    retry_after = 0
    row: dict[str, Any] | None = None

    async with state.db.session(begin=True) as session:
        limiter = state.limiter
        allowed = True
        if settings.report_share_rate_limit > 0:
            ok, retry_after = await limiter.hit(
                session,
                f"share:{sha256_hex(share_token)[:16]}",
                limit=settings.report_share_rate_limit,
                window_seconds=settings.report_share_rate_window_seconds,
            )
            allowed = allowed and ok
        if settings.report_share_ip_rate_limit > 0:
            ok_ip, retry_ip = await limiter.hit(
                session,
                f"share_ip:{client_ip_hash(request, settings)}",
                limit=settings.report_share_ip_rate_limit,
                window_seconds=settings.report_share_rate_window_seconds,
            )
            allowed = allowed and ok_ip
            retry_after = max(retry_after, retry_ip)
        rate_limited = not allowed
        if well_formed and allowed:
            repo = ReportShareRepository(session)
            row = await repo.get_by_token_hash(sha256_hex(share_token))
            if row is not None and row["revoked_at"] is None:
                await repo.touch_access(str(row["share_id"]), now=now)

    if rate_limited:
        raise ApiError(
            ErrorCode.RATE_LIMITED,
            detail="分享链接访问过于频繁",
            headers={**_NO_STORE_HEADERS, "Retry-After": str(max(retry_after, 1))},
        )
    if row is None:
        raise ApiError(
            ErrorCode.NOT_FOUND, detail="分享链接不存在", headers=dict(_NO_STORE_HEADERS)
        )
    if row["revoked_at"] is not None or (
        row["expires_at"] is not None and row["expires_at"] <= now
    ):
        raise ApiError(ErrorCode.SHARE_EXPIRED, headers=dict(_NO_STORE_HEADERS))

    response.headers.update(_NO_STORE_HEADERS)
    return SharedReportOut(
        report=SharedReportMetaOut(
            type=row["type"],
            period=str(row["period"]),
            data_as_of=row["data_as_of"],
            generated_at=row["generated_at"],
        ),
        content=str(row["content_snapshot"]),
        expires_at=row["expires_at"],
    )


# ── 人物画像分享（API-168~171，2026-12-28）────────────────────
@router.post(
    "/persona/shares",
    status_code=201,
    response_model=PersonaShareCreatedOut,
    responses={
        200: {
            "model": PersonaShareCreatedOut,
            "description": "该区间已有活跃分享链接，返回现有链接",
        }
    },
    operation_id="createPersonaShare",
)
async def create_persona_share_endpoint(
    payload: PersonaShareCreateIn,
    request: Request,
    response: Response,
    ctx: Annotated[TenantContext, Depends(get_tenant)],
) -> PersonaShareCreatedOut:
    """API-168：按区间创建（或返回已有）人物画像分享链接。"""
    ctx.forbid_admin_trades()
    user_id = ctx.require_write()
    state = get_state(request)
    now = state.clock.now()
    base = state.settings.public_web_base_url
    async with state.db.session(user_id=user_id, begin=True) as session:
        row, created = await app_persona_share.create_persona_share(
            session,
            user_id=user_id,
            period_start=payload.period_start,
            period_end=payload.period_end,
            now=now,
        )
        if created:
            await audit.record(
                session,
                action="persona.share.create",
                actor_id=user_id,
                target_type="persona_share",
                target_id=str(row["share_id"]),
                meta={
                    "period_start": str(row["period_start"]),
                    "period_end": str(row["period_end"]),
                    "prefix": str(row["token_prefix"]),
                },
                request_id=request.headers.get("x-request-id"),
                source="api",
            )
        else:
            response.status_code = 200
    return PersonaShareCreatedOut(share=_persona_share_out(base, row))


@router.get("/persona/share", response_model=PersonaShareMetaOut, operation_id="getPersonaShare")
async def get_persona_share_endpoint(
    request: Request,
    ctx: Annotated[TenantContext, Depends(get_tenant)],
    period_start: Annotated[date, Query()],
    period_end: Annotated[date, Query()],
) -> PersonaShareMetaOut:
    """API-169：指定区间当前活跃分享链接（`share=null` 表示未开启）。"""
    ctx.forbid_admin_trades()
    user_id = ctx.require_user()
    state = get_state(request)
    now = state.clock.now()
    base = state.settings.public_web_base_url
    async with state.db.session(user_id=user_id, begin=True) as session:
        active = await app_persona_share.get_active_persona_share(
            session,
            user_id=user_id,
            period_start=period_start,
            period_end=period_end,
            now=now,
        )
    return PersonaShareMetaOut(share=None if active is None else _persona_share_out(base, active))


@router.delete(
    "/persona/shares/{share_id}",
    status_code=204,
    operation_id="revokePersonaShare",
)
async def revoke_persona_share_endpoint(
    share_id: Annotated[str, Path(min_length=1, max_length=40)],
    request: Request,
    ctx: Annotated[TenantContext, Depends(get_tenant)],
) -> Response:
    """API-170：撤销人物画像分享（幂等：重复撤销仍 204，立即生效）。"""
    ctx.forbid_admin_trades()
    user_id = ctx.require_write()
    state = get_state(request)
    now = state.clock.now()
    async with state.db.session(user_id=user_id, begin=True) as session:
        row, changed = await app_persona_share.revoke_persona_share(
            session, user_id=user_id, share_id=share_id, now=now
        )
        if changed:
            await audit.record(
                session,
                action="persona.share.revoke",
                actor_id=user_id,
                target_type="persona_share",
                target_id=share_id,
                meta={
                    "period_start": str(row["period_start"]),
                    "period_end": str(row["period_end"]),
                    "prefix": str(row["token_prefix"]),
                },
                request_id=request.headers.get("x-request-id"),
                source="api",
            )
    return Response(status_code=204)


@router.get(
    "/persona-shares/{token}",
    response_model=SharedPersonaOut,
    operation_id="getSharedPersona",
)
async def get_shared_persona_endpoint(
    token: Annotated[str, Path(min_length=1, max_length=128)],
    request: Request,
    response: Response,
) -> SharedPersonaOut:
    """API-171：匿名只读人物画像分享（该区间最新快照 + 短评；无认证）。"""
    state = get_state(request)
    now = state.clock.now()
    well_formed = token.startswith("shr_")
    row: dict[str, Any] | None = None
    async with state.db.session(begin=True) as session:
        allowed, retry_after = await _check_share_rate_limit(state, session, request, token)
        if well_formed and allowed:
            row = await PersonaShareRepository(session).get_by_token_hash(sha256_hex(token))

    if not allowed:
        raise ApiError(
            ErrorCode.RATE_LIMITED,
            detail="分享链接访问过于频繁",
            headers={**_NO_STORE_HEADERS, "Retry-After": str(max(retry_after, 1))},
        )
    if row is None:
        raise ApiError(
            ErrorCode.NOT_FOUND,
            detail="分享链接不存在",
            headers=dict(_NO_STORE_HEADERS),
        )
    if row["revoked_at"] is not None or (
        row["expires_at"] is not None and row["expires_at"] <= now
    ):
        raise ApiError(ErrorCode.SHARE_EXPIRED, headers=dict(_NO_STORE_HEADERS))

    token_hash = sha256_hex(token)
    owner_id: uuid.UUID = row["user_id"]
    # persona_snapshot 有 RLS：以 token 命中的归属 user_id 开租户会话读取；
    # 该 user_id 只来自分享行，不接受请求参数伪造。
    async with state.db.session(user_id=owner_id, begin=True) as session:
        repo = PersonaShareRepository(session)
        current = await repo.get_by_token_hash(token_hash)
        if current is None:
            raise ApiError(
                ErrorCode.NOT_FOUND,
                detail="分享链接不存在",
                headers=dict(_NO_STORE_HEADERS),
            )
        if current["revoked_at"] is not None or (
            current["expires_at"] is not None and current["expires_at"] <= now
        ):
            raise ApiError(ErrorCode.SHARE_EXPIRED, headers=dict(_NO_STORE_HEADERS))
        await repo.touch_access(str(current["share_id"]), now=now)
        snapshot = await app_persona_share.latest_persona_for_share(
            session,
            user_id=owner_id,
            period_start=current["period_start"],
            period_end=current["period_end"],
        )

    if snapshot is None:
        raise ApiError(
            ErrorCode.NOT_FOUND,
            detail="分享区间暂无人物画像",
            headers=dict(_NO_STORE_HEADERS),
        )

    response.headers.update(_NO_STORE_HEADERS)
    return SharedPersonaOut(
        snapshot=persona_summary_out(snapshot),
        comment=PersonaCommentOut(
            status=snapshot["llm_comment_status"],
            text=snapshot.get("llm_comment_text"),
            reason_code=snapshot.get("llm_comment_reason_code"),
            generated_at=snapshot.get("llm_comment_generated_at"),
        ),
    )


@router.post(
    "/shares/screenshot",
    operation_id="createShareScreenshot",
    responses={
        200: {
            "description": "分享页 PNG 截图（整页）",
            "content": {
                "image/png": {
                    "schema": {"type": "string", "format": "binary"},
                }
            },
        }
    },
)
async def create_share_screenshot(
    payload: ShareScreenshotIn,
    request: Request,
    ctx: Annotated[TenantContext, Depends(get_tenant)],
) -> Response:
    """API-172：登录用户将本站分享页用 Playwright 截成 PNG（防 SSRF 白名单校验）。"""
    ctx.forbid_admin_trades()
    user_id = ctx.require_write()
    state = get_state(request)
    settings = state.settings
    target = canonical_share_screenshot_url(payload.url, settings.public_web_base_url)
    if await request.is_disconnected():
        return Response(status_code=499)
    if settings.share_screenshot_user_rate_limit > 0:
        async with state.db.session(user_id=user_id, begin=True) as session:
            allowed, retry_after = await state.limiter.hit(
                session,
                f"share_screenshot:{user_id}",
                limit=settings.share_screenshot_user_rate_limit,
                window_seconds=settings.share_screenshot_rate_window_seconds,
            )
        if not allowed:
            raise ApiError(
                ErrorCode.RATE_LIMITED,
                detail="截图请求过于频繁",
                headers={
                    "Retry-After": str(max(retry_after, 1)),
                    "Cache-Control": "private, no-store",
                },
            )
    service = state.share_screenshot
    if service is None:  # pragma: no cover - build_state 始终注入
        raise ApiError(ErrorCode.SCREENSHOT_FAILED, detail="截图服务未初始化")

    async def _is_cancelled() -> bool:
        return await request.is_disconnected()

    try:
        png = await service.capture(target, device=payload.device, is_cancelled=_is_cancelled)
    except ScreenshotCancelledError:
        return Response(status_code=499)
    except ApiError:
        raise
    except Exception as exc:  # pragma: no cover - 真实服务已映射，这里兜底第三方实现
        log.warning("share_screenshot.unexpected_error", error=str(exc))
        raise ApiError(ErrorCode.SCREENSHOT_FAILED) from None
    if not png:
        raise ApiError(ErrorCode.SCREENSHOT_FAILED)
    # `X-Content-Type-Options: nosniff` 由全局中间件统一加，这里只补分享页 no-store。
    return Response(
        content=png,
        media_type="image/png",
        headers={"Cache-Control": "private, no-store"},
    )


__all__ = ["router"]
