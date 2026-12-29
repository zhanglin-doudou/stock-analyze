"""认知策略文档应用层（P1，设计 §5）：CRUD、版本、模板复制、激活/归档。

边界：
- 正文是不可信输入：只存不改写，超 64 KiB → 413；不解析 Markdown 内的指令。
- 所有写操作在同事务内落审计（`strategy.*`），不含正文/金额明细。
- `If-Match` 由 API 层解析为 `expected_version`；本层用 `WHERE version=:expected`
  兜住并发（0 行 → 409 VERSION_CONFLICT）。
- 归档后只读：编辑/激活一律 409 STRATEGY_DOC_ARCHIVED；v1 不提供硬删除。
"""

from __future__ import annotations

import hashlib
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from stock_contracts.errors import ApiError, ErrorCode, FieldError
from stock_contracts.strategy_templates import get_template
from stock_platform.audit import record

from stock_review.application.strategy_rules import carry_rules_to_version
from stock_review.repositories.strategy import StrategyRepository

#: 正文上限 64 KiB（设计 §10.6：413 STRATEGY_DOC_TOO_LARGE）。
MAX_CONTENT_BYTES = 64 * 1024
TITLE_MAX_CHARS = 120


def content_digest(content_md: str) -> tuple[str, int]:
    """返回 (sha256 hex, utf-8 字节数)；标度整数域之外只做哈希，不做数值计算。"""
    raw = content_md.encode("utf-8")
    return hashlib.sha256(raw).hexdigest(), len(raw)


def _validate_content(content_md: str) -> tuple[str, int]:
    sha, size = content_digest(content_md)
    if size > MAX_CONTENT_BYTES:
        raise ApiError(
            ErrorCode.STRATEGY_DOC_TOO_LARGE,
            detail=f"正文 {size} 字节，超过上限 {MAX_CONTENT_BYTES}",
            errors=[FieldError("content_md", "too_large", "正文不得超过 64 KiB")],
        )
    return sha, size


def _validate_title(title: str) -> str:
    cleaned = title.strip()
    if not cleaned or len(cleaned) > TITLE_MAX_CHARS:
        raise ApiError(
            ErrorCode.VALIDATION_ERROR,
            detail="title 必须为 1~120 个字符",
            errors=[FieldError("title", "invalid", "标题不能为空且不超过 120 字")],
        )
    return cleaned


def _resolve_content(template_code: str | None, content_md: str | None) -> str:
    """模板复制：`template_code` 提供默认正文，显式 `content_md` 覆盖。"""
    if template_code is not None:
        try:
            template = get_template(template_code)
        except KeyError as exc:
            raise ApiError(
                ErrorCode.VALIDATION_ERROR,
                detail=f"未知策略模板: {template_code}",
                errors=[FieldError("template_code", "unknown", "模板不在目录内")],
            ) from exc
        if content_md is None:
            return template.content_md
    if content_md is None or not content_md.strip():
        raise ApiError(
            ErrorCode.VALIDATION_ERROR,
            detail="content_md 与 template_code 至少提供一个",
            errors=[FieldError("content_md", "required", "正文不能为空")],
        )
    return content_md


def _not_found(strategy_id: uuid.UUID) -> ApiError:
    return ApiError(ErrorCode.NOT_FOUND, detail=f"策略文档 {strategy_id} 不存在")


def _conflict(strategy_id: uuid.UUID, current: int, expected: int) -> ApiError:
    return ApiError(
        ErrorCode.VERSION_CONFLICT,
        detail=f"策略文档 {strategy_id} 版本冲突：当前 {current}，提交 {expected}",
    )


def _active_conflict(existing: dict[str, Any] | None) -> ApiError:
    if existing is not None:
        detail = (
            f"策略《{existing['title']}》已处于激活状态；"
            "同一用户只能激活一个策略，请先归档当前激活策略"
        )
    else:
        detail = "同一用户只能激活一个策略，请先归档当前激活策略"
    return ApiError(ErrorCode.STRATEGY_ACTIVE_CONFLICT, detail=detail)


async def get_strategy(
    session: AsyncSession, *, user_id: uuid.UUID, strategy_id: uuid.UUID
) -> dict[str, Any]:
    """文档详情：当前版本正文 + 规则计数/列表（跨账号 404）。"""
    repo = StrategyRepository(session)
    document = await repo.get_document(user_id, strategy_id)
    if document is None:
        raise _not_found(strategy_id)
    current = None
    if document["current_version_no"] > 0:
        current = await repo.version_by_no(
            user_id, strategy_id, int(document["current_version_no"])
        )
    return {
        **document,
        "current_version": current,
        "rule_counts": await repo.rule_counts(user_id, strategy_id),
        "rules": await repo.rules(user_id, strategy_id),
    }


async def create_strategy(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    title: str,
    template_code: str | None,
    content_md: str | None,
    now: datetime,
    request_id: str | None = None,
) -> dict[str, Any]:
    """新建文档 + v1；模板复制不自动确认任何规则。"""
    cleaned_title = _validate_title(title)
    content = _resolve_content(template_code, content_md)
    sha, size = _validate_content(content)
    repo = StrategyRepository(session)
    document = await repo.create_document(
        user_id=user_id, title=cleaned_title, template_code=template_code, now=now
    )
    version = await repo.add_version(
        user_id=user_id,
        strategy_id=document["strategy_id"],
        version_no=1,
        content_md=content,
        content_sha256=sha,
        content_bytes=size,
        change_note=None,
    )
    published = await repo.set_initial_version(
        user_id=user_id,
        strategy_id=document["strategy_id"],
        version_id=version["version_id"],
        version_no=1,
        content_sha256=sha,
        now=now,
    )
    if not published:  # pragma: no cover - 新行不可能冲突
        raise ApiError(ErrorCode.INTERNAL_ERROR, detail="策略文档初始化失败")
    await record(
        session,
        action="strategy.create",
        actor_id=user_id,
        target_type="strategy_document",
        target_id=str(document["strategy_id"]),
        meta={"template_code": template_code, "version_no": 1},
        request_id=request_id,
    )
    return await get_strategy(session, user_id=user_id, strategy_id=document["strategy_id"])


async def update_strategy_content(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    strategy_id: uuid.UUID,
    expected_version: int,
    content_md: str,
    change_note: str | None,
    rule_action: str = "keep",
    now: datetime,
    request_id: str | None = None,
) -> dict[str, Any]:
    """保存正文：内容哈希不变不建新版本；归档只读。

    `rule_action` 决定内容变化生成新版本时如何处理旧当前版本规则：
    `keep`（默认）把有效规则复制到新版本；`clear` 新版本不携带规则。
    """
    if rule_action not in {"keep", "clear"}:
        raise ApiError(
            ErrorCode.VALIDATION_ERROR,
            detail="rule_action 只能是 keep 或 clear",
            errors=[FieldError("rule_action", "invalid", "只能是 keep 或 clear")],
        )
    repo = StrategyRepository(session)
    document = await repo.get_document(user_id, strategy_id)
    if document is None:
        raise _not_found(strategy_id)
    if document["status"] == "archived":
        raise ApiError(ErrorCode.STRATEGY_DOC_ARCHIVED, detail="已归档的策略不能编辑")
    if int(document["version"]) != expected_version:
        raise _conflict(strategy_id, int(document["version"]), expected_version)

    sha, size = _validate_content(content_md)
    if document["content_sha256"] == sha:
        current = await repo.version_by_no(
            user_id, strategy_id, int(document["current_version_no"])
        )
        return {
            **document,
            "current_version": current,
            "rule_counts": await repo.rule_counts(user_id, strategy_id),
            "rules": await repo.rules(user_id, strategy_id),
        }

    next_no = int(document["current_version_no"]) + 1
    version = await repo.add_version(
        user_id=user_id,
        strategy_id=strategy_id,
        version_no=next_no,
        content_md=content_md,
        content_sha256=sha,
        content_bytes=size,
        change_note=change_note,
    )
    published = await repo.publish_version(
        user_id=user_id,
        strategy_id=strategy_id,
        expected_version=expected_version,
        version_id=version["version_id"],
        version_no=next_no,
        content_sha256=sha,
        now=now,
    )
    if not published:
        raise _conflict(strategy_id, int(document["version"]), expected_version)
    rules_kept = 0
    old_version_id = document["current_version_id"]
    if rule_action == "keep" and old_version_id is not None:
        rules_kept = await carry_rules_to_version(
            session,
            user_id=user_id,
            strategy_id=strategy_id,
            from_version_id=uuid.UUID(str(old_version_id)),
            to_version_id=version["version_id"],
        )
    await record(
        session,
        action="strategy.version.create",
        actor_id=user_id,
        target_type="strategy_document",
        target_id=str(strategy_id),
        meta={
            "version_no": next_no,
            "rule_action": rule_action,
            "rules_kept": rules_kept,
        },
        request_id=request_id,
    )
    return await get_strategy(session, user_id=user_id, strategy_id=strategy_id)


async def activate_strategy(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    strategy_id: uuid.UUID,
    expected_version: int,
    now: datetime,
    request_id: str | None = None,
) -> dict[str, Any]:
    """激活：需当前版本 + ≥1 条 confirmed；已 active 重放 200（幂等）。"""
    repo = StrategyRepository(session)
    document = await repo.get_document(user_id, strategy_id)
    if document is None:
        raise _not_found(strategy_id)
    if document["status"] == "archived":
        raise ApiError(ErrorCode.STRATEGY_DOC_ARCHIVED, detail="已归档的策略不能激活")
    if document["status"] == "active":
        return await get_strategy(session, user_id=user_id, strategy_id=strategy_id)
    if int(document["version"]) != expected_version:
        raise _conflict(strategy_id, int(document["version"]), expected_version)
    if document["current_version_id"] is None:
        raise ApiError(
            ErrorCode.VALIDATION_ERROR,
            detail="策略还没有任何正文版本，无法激活",
            errors=[FieldError("current_version", "required", "先保存正文")],
        )
    confirmed = await repo.confirmed_rule_count(user_id, strategy_id)
    if confirmed < 1:
        raise ApiError(
            ErrorCode.VALIDATION_ERROR,
            detail="至少需要一条已确认规则才能激活",
            errors=[FieldError("rules", "no_confirmed", "先确认规则")],
        )
    existing_active = await repo.other_active_document(user_id, strategy_id)
    if existing_active is not None:
        raise _active_conflict(existing_active)
    changed = False
    try:
        async with session.begin_nested():
            changed = await repo.set_status(
                user_id=user_id,
                strategy_id=strategy_id,
                expected_version=expected_version,
                expected_status="draft",
                new_status="active",
                now=now,
            )
    except IntegrityError as exc:
        # 迁移 0042 部分唯一索引兜住并发激活：另一个策略刚被激活。
        raise _active_conflict(await repo.other_active_document(user_id, strategy_id)) from exc
    if not changed:
        raise _conflict(strategy_id, int(document["version"]), expected_version)
    await record(
        session,
        action="strategy.activate",
        actor_id=user_id,
        target_type="strategy_document",
        target_id=str(strategy_id),
        meta={"confirmed_rules": confirmed},
        request_id=request_id,
    )
    return await get_strategy(session, user_id=user_id, strategy_id=strategy_id)


async def archive_strategy(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    strategy_id: uuid.UUID,
    expected_version: int,
    now: datetime,
    request_id: str | None = None,
) -> dict[str, Any]:
    """归档：active/draft → archived；归档后只读，v1 不可取消。"""
    repo = StrategyRepository(session)
    document = await repo.get_document(user_id, strategy_id)
    if document is None:
        raise _not_found(strategy_id)
    if document["status"] == "archived":
        raise _conflict(strategy_id, int(document["version"]), expected_version)
    if int(document["version"]) != expected_version:
        raise _conflict(strategy_id, int(document["version"]), expected_version)
    changed = await repo.set_status(
        user_id=user_id,
        strategy_id=strategy_id,
        expected_version=expected_version,
        expected_status=str(document["status"]),
        new_status="archived",
        now=now,
    )
    if not changed:
        raise _conflict(strategy_id, int(document["version"]), expected_version)
    await record(
        session,
        action="strategy.archive",
        actor_id=user_id,
        target_type="strategy_document",
        target_id=str(strategy_id),
        meta={"from_status": document["status"]},
        request_id=request_id,
    )
    return await get_strategy(session, user_id=user_id, strategy_id=strategy_id)


async def list_strategies(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    status: str | None,
    limit: int,
    cursor: tuple[datetime, uuid.UUID] | None,
) -> tuple[list[dict[str, Any]], tuple[datetime, uuid.UUID] | None]:
    """文档列表（updated_at desc, id desc）；返回 (items, next_cursor)。"""
    repo = StrategyRepository(session)
    rows = await repo.list_documents(user_id, status=status, limit=limit, cursor=cursor)
    has_more = len(rows) > limit
    items = rows[:limit]
    next_cursor = None
    if has_more and items:
        last = items[-1]
        next_cursor = (last["updated_at"], last["strategy_id"])
    return items, next_cursor


async def list_versions(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    strategy_id: uuid.UUID,
    limit: int,
    cursor: int | None,
) -> tuple[list[dict[str, Any]], int | None]:
    """版本列表（version_no desc，不含正文）；跨账号 404。"""
    repo = StrategyRepository(session)
    document = await repo.get_document(user_id, strategy_id)
    if document is None:
        raise _not_found(strategy_id)
    rows = await repo.versions(user_id, strategy_id, limit=limit, cursor=cursor)
    has_more = len(rows) > limit
    items = rows[:limit]
    next_cursor = int(items[-1]["version_no"]) if has_more and items else None
    return items, next_cursor


async def get_version(
    session: AsyncSession, *, user_id: uuid.UUID, strategy_id: uuid.UUID, version_no: int
) -> dict[str, Any]:
    """单版本正文；跨账号/不存在 404。"""
    repo = StrategyRepository(session)
    document = await repo.get_document(user_id, strategy_id)
    if document is None:
        raise _not_found(strategy_id)
    version = await repo.version_by_no(user_id, strategy_id, version_no)
    if version is None:
        raise ApiError(
            ErrorCode.NOT_FOUND, detail=f"策略文档 {strategy_id} 的版本 {version_no} 不存在"
        )
    return version


__all__ = [
    "MAX_CONTENT_BYTES",
    "TITLE_MAX_CHARS",
    "activate_strategy",
    "archive_strategy",
    "content_digest",
    "create_strategy",
    "get_strategy",
    "get_version",
    "list_strategies",
    "list_versions",
    "update_strategy_content",
]
