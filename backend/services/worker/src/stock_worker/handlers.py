"""任务处理器注册表（Architecture §5.2：处理器只做编排，业务在 ledger/review）。

签名统一为 `(queue, session, job, clock, services) -> dict | None`；
失败由 runner 依据抛出的 ApiError/异常决定重试或终态。

`WorkerServices` 是 worker 懒装配的共享端口（行情/板块/LLM）：只有真正用到它的
任务才触发装配（live 模式下 akshare 缺失不应在进程启动期失败）。

集成约定（Period2-02）：导入提交 / 分类复算成功后自动入队 `rebuild_rounds`
（`scope_key=f"{user_id}:full"`），让回合表跟上明细变化。入队失败（配额/单飞冲突）
只记日志、绝不改判已成功的主任务——回合会在下一次 rebuild 时追平，宁可延迟不可回滚。
撤销（API-015）是同步路径，其自动入队由 API 层负责，不在本文件重复。
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any, ClassVar

from sqlalchemy.ext.asyncio import AsyncSession
from stock_contracts.clock import Clock
from stock_contracts.enums import JobStatus
from stock_contracts.errors import ApiError, ErrorCode
from stock_delivery.chat.provider import LlmProvider, LlmProviderFactory
from stock_platform.config import Settings
from stock_platform.db import Database
from stock_platform.jobs import JobQueue
from stock_platform.obs import get_logger
from stock_platform.ports import MarketDataSource, SectorDataSource

JobPayload = dict[str, Any]


@dataclass(frozen=True, slots=True)
class WorkerServices:
    """worker 装配好的共享端口（懒构造；handler 不自行 new Database/联网）。"""

    settings: Settings
    market_data: MarketDataSource
    sector_data: SectorDataSource
    llm: LlmProvider
    llm_factory: LlmProviderFactory | None = None


JobHandler = Callable[
    [JobQueue, AsyncSession, JobPayload, Clock, WorkerServices],
    Awaitable[dict[str, Any] | None],
]

# 无状态 handler：不开启外层租户长事务，自行管理短事务边界（如 sync_asset_quotes
# 的网络补拉阶段不能持有业务数据库事务）。
StatelessJobHandler = Callable[
    [JobQueue, Database, JobPayload, Clock, WorkerServices],
    Awaitable[dict[str, Any] | None],
]

log = get_logger("stock_worker.handlers")


async def _enqueue_rebuild(
    queue: JobQueue, session: AsyncSession, job: JobPayload, *, reason: str
) -> None:
    """主任务成功后投递全量回合重建；失败只记日志（不回滚已成功的主任务）。"""
    user_id = uuid.UUID(str(job["user_id"]))
    try:
        await queue.enqueue(
            session,
            kind="rebuild_rounds",
            user_id=user_id,
            scope_key=f"{user_id}:full",
            params={"scope": "full", "reason": reason},
        )
    except ApiError as exc:
        # 配额超限 / 已有同 scope 的异参任务在跑：由那次任务或下一次 rebuild 追平。
        log.warning(
            "worker.rebuild_enqueue_skipped",
            user_id=str(user_id),
            reason=reason,
            code=exc.code.value,
        )


async def _enqueue_trade_context(queue: JobQueue, session: AsyncSession, job: JobPayload) -> None:
    """资产构建成功后投递逐笔上下文构建；失败只记日志（不阻塞资产结果）。"""
    user_id = uuid.UUID(str(job["user_id"]))
    try:
        await queue.enqueue(
            session,
            kind="build_trade_context",
            user_id=user_id,
            scope_key=f"{user_id}:trade_context",
            params={"scope": "auto"},
        )
    except ApiError as exc:
        log.warning(
            "worker.trade_context_enqueue_skipped",
            user_id=str(user_id),
            code=exc.code.value,
        )


async def _enqueue_trade_flags(queue: JobQueue, session: AsyncSession, job: JobPayload) -> None:
    """资产/期间重建成功后惰性投递旗标构建（mode=auto）；失败只记日志。

    params 与 API-097 自动更新保持同一形状（含空 months），共用 `{user_id}:trade_flags`
    单飞 key，避免与前台「更新账单旗标」并发；在途异参冲突时跳过，由那次任务或下次重建追平。
    """
    user_id = uuid.UUID(str(job["user_id"]))
    try:
        await queue.enqueue(
            session,
            kind="rebuild_trade_flags",
            user_id=user_id,
            scope_key=f"{user_id}:trade_flags",
            params={"scope": "all", "months": [], "mode": "auto"},
            priority=120,
            exclude_job_id=str(job["id"]),
        )
    except ApiError as exc:
        log.warning(
            "worker.trade_flags_enqueue_skipped",
            user_id=str(user_id),
            code=exc.code.value,
        )


async def _import_commit(
    queue: JobQueue,
    session: AsyncSession,
    job: JobPayload,
    clock: Clock,
    _services: WorkerServices,
) -> dict[str, Any] | None:
    from stock_ledger.application.imports import commit_batch

    result = await commit_batch(queue, session, job, clock)
    await _enqueue_rebuild(queue, session, job, reason="import_commit")
    return result


async def _import_revoke(
    queue: JobQueue,
    session: AsyncSession,
    job: JobPayload,
    clock: Clock,
    _services: WorkerServices,
) -> dict[str, Any] | None:
    from stock_ledger.application.imports import revoke_batch

    result = await revoke_batch(queue, session, job, clock)
    await _enqueue_rebuild(queue, session, job, reason="import_revoke")
    return result


async def _reclassify(
    queue: JobQueue,
    session: AsyncSession,
    job: JobPayload,
    clock: Clock,
    _services: WorkerServices,
) -> dict[str, Any] | None:
    from stock_ledger.application.classify import reclassify_user

    result = await reclassify_user(queue, session, job, clock)
    await _enqueue_rebuild(queue, session, job, reason="reclassify")
    return result


async def _rebuild_rounds(
    queue: JobQueue,
    session: AsyncSession,
    job: JobPayload,
    clock: Clock,
    _services: WorkerServices,
) -> dict[str, Any] | None:
    from stock_review.application.rebuild import rebuild_rounds_job

    return await rebuild_rounds_job(queue, session, job, clock)


async def _build_assets(
    queue: JobQueue,
    session: AsyncSession,
    job: JobPayload,
    clock: Clock,
    services: WorkerServices,
) -> dict[str, Any] | None:
    """Period2-16（API-082）/ T-CS-06（API-134）：构建资产或仅刷新行业列。"""
    params = dict(job.get("params") or {})
    if params.get("scope") == "sector":
        from stock_review.application.holdings import refresh_holdings_sector_job

        return await refresh_holdings_sector_job(queue, session, job, clock, services)

    from stock_review.application.assets import build_assets_job

    result = await build_assets_job(queue, session, job, clock, services.market_data)
    if not result.get("cancelled"):
        await _enqueue_trade_context(queue, session, job)
        await _enqueue_trade_flags(queue, session, job)
    return result


async def _rebuild_period(
    queue: JobQueue,
    session: AsyncSession,
    job: JobPayload,
    clock: Clock,
    services: WorkerServices,
) -> dict[str, Any] | None:
    """API-083：按月一键编排 rounds → assets → nav → metrics。"""
    from stock_review.application.rebuild_period import rebuild_period_job

    result = await rebuild_period_job(queue, session, job, clock, services.market_data)
    if not result.get("cancelled"):
        await _enqueue_trade_context(queue, session, job)
        await _enqueue_trade_flags(queue, session, job)
    return result


async def _sync_asset_quotes(
    queue: JobQueue,
    db: Database,
    job: JobPayload,
    clock: Clock,
    services: WorkerServices,
) -> dict[str, Any] | None:
    """资产行情补拉前置 job（无状态）：检测缺口 → 整批补拉 → 链式入队后续构建。"""
    from stock_review.application.assets import sync_asset_quotes_job

    return await sync_asset_quotes_job(queue, db, job, clock, services.market_data)


async def _build_trade_context(
    queue: JobQueue,
    session: AsyncSession,
    job: JobPayload,
    clock: Clock,
    services: WorkerServices,
) -> dict[str, Any] | None:
    """T-CS-09/10/11：消费 snapshot/exposure/bar/forward，增量构建逐笔上下文。"""
    from stock_review.application.trade_context import build_trade_context_job

    return await build_trade_context_job(queue, session, job, clock, services.market_data)


async def _rebuild_trade_flags(
    queue: JobQueue,
    session: AsyncSession,
    job: JobPayload,
    clock: Clock,
    services: WorkerServices,
) -> dict[str, Any] | None:
    """API-097：按用户生效阈值逐月重建账单旗标（行情端口用于取日线）。"""
    from stock_review.application.trade_flags import rebuild_trade_flags_job

    return await rebuild_trade_flags_job(queue, session, job, clock, services.market_data)


async def _refresh_round_insights(
    _queue: JobQueue,
    session: AsyncSession,
    job: JobPayload,
    clock: Clock,
    services: WorkerServices,
) -> dict[str, Any] | None:
    """API-094 异步分支：重算逐笔前瞻收益缓存（>5000 笔时入队）。"""
    from stock_review.insights.service import refresh_forwards

    user_id = uuid.UUID(str(job["user_id"]))
    params = job.get("params") or {}
    result = await refresh_forwards(
        session,
        user_id,
        market_data=services.market_data,
        clock=clock,
        period=params.get("period"),
        scope=params.get("scope", "missing"),
    )
    return {
        "computed": result.computed,
        "skipped": result.skipped,
        "pending": result.pending,
        "no_calendar": result.no_calendar,
        "no_bar": result.no_bar,
        "corporate_action": result.corporate_action,
        "divisor_missing": result.divisor_missing,
        "stale_price": result.stale_price,
        "data_as_of": result.data_as_of.isoformat() if result.data_as_of else None,
    }


async def _strategy_extract(
    queue: JobQueue,
    session: AsyncSession,
    job: JobPayload,
    clock: Clock,
    services: WorkerServices,
) -> dict[str, Any] | None:
    """T-CS-16b：读版本正文 → LLM 抽取 → core 校验 → draft/重抽取落库。"""
    from stock_contracts.enums import JobStatus
    from stock_contracts.errors import ErrorCode
    from stock_contracts.strategy import (
        EXTRACTION_ERROR_LLM_UNAVAILABLE,
        StrategyExtractionPort,
    )
    from stock_delivery.strategy.extraction import StrategyExtractionAdapter
    from stock_review.application.strategy_rules import run_extraction_job

    if not services.settings.llm_enabled:
        from stock_review.repositories.strategy import StrategyRepository

        user_id = uuid.UUID(str(job["user_id"]))
        params = dict(job.get("params") or {})
        version_id = uuid.UUID(str(params.get("version_id")))
        repo = StrategyRepository(session)
        await repo.update_version_extraction(
            user_id=user_id,
            strategy_id=uuid.UUID(str(params.get("strategy_id"))),
            version_id=version_id,
            status="failed",
            error_code=EXTRACTION_ERROR_LLM_UNAVAILABLE,
        )
        await queue.finish(
            session,
            str(job["id"]),
            status=JobStatus.FAILED,
            result={"version_id": str(version_id)},
            error_code=ErrorCode.LLM_UNAVAILABLE.value,
            error={"code": ErrorCode.LLM_UNAVAILABLE.value, "detail": "LLM 未启用"},
        )
        return {"job_id": str(job["id"]), "status": "failed"}

    user_id = uuid.UUID(str(job["user_id"]))
    llm = await _resolve_report_llm(services, session, user_id)
    adapter: StrategyExtractionPort = StrategyExtractionAdapter(llm=llm, settings=services.settings)
    return await run_extraction_job(queue, session, job, clock, extraction=adapter)


async def _resolve_report_llm(
    services: WorkerServices, session: AsyncSession, user_id: uuid.UUID
) -> LlmProvider:
    """按用户 `llm_prefs` 路由模型（与 API 聊天同口径）；无效/为空回落默认 provider。"""
    if not services.settings.llm_enabled or services.llm_factory is None:
        return services.llm
    from stock_platform.repositories.users import UserSettingRepository

    setting = await UserSettingRepository(session).get_for_read(user_id)
    prefs: dict[str, Any] = dict(setting.llm_prefs or {}) if setting is not None else {}
    return services.llm_factory.resolve(prefs) or services.llm


async def _report_fail(
    queue: JobQueue,
    session: AsyncSession,
    report_repo: Any,
    *,
    job_id: str,
    user_id: uuid.UUID,
    report_id: str,
    clock: Clock,
    error: str,
    error_code: ErrorCode,
) -> dict[str, Any]:
    """报告与 job 同步收口为失败（不走重试的任务级错误用）。"""
    await report_repo.mark_failed(user_id, report_id, error=error[:1000], finished_at=clock.now())
    await queue.finish(
        session,
        job_id,
        status=JobStatus.FAILED,
        result={"report_id": report_id},
        result_ref=report_id,
        error_code=error_code.value,
        error={"code": error_code.value, "detail": error[:500]},
    )
    return {"job_id": job_id, "report_id": report_id, "status": "failed", "error": error[:500]}


async def _strategy_eval(
    queue: JobQueue,
    session: AsyncSession,
    job: JobPayload,
    clock: Clock,
    _services: WorkerServices,
) -> dict[str, Any] | None:
    """T-CS-16c：读 P0/P1 本地表 → 判定 → 结果/证据同事务落库。"""
    from stock_review.application.strategy_eval import run_evaluation_job

    return await run_evaluation_job(queue, session, job, clock)


async def _persona_build(
    queue: JobQueue,
    session: AsyncSession,
    job: JobPayload,
    clock: Clock,
    services: WorkerServices,
) -> dict[str, Any] | None:
    """T-CS-17a：画像取数 → 中性标签 →（可选）LLM 短评 → 快照幂等落库。"""
    from stock_delivery.strategy.persona_comment import PersonaCommentGenerator
    from stock_review.application.persona import run_persona_job

    generator: Any = None
    try:
        if services.settings.persona_comment_enabled:
            # 复用报告/聊天的用户模型路由（llm_prefs → factory/默认）。
            user_id = uuid.UUID(str(job["user_id"]))
            llm = await _resolve_report_llm(services, session, user_id)
            generator = PersonaCommentGenerator(llm=llm, settings=services.settings)
        else:
            # kill switch 关：仍注入生成器，由它返回 unavailable/LLM_DISABLED（不调用 LLM）。
            generator = PersonaCommentGenerator(llm=services.llm, settings=services.settings)
    except Exception:
        generator = None
    return await run_persona_job(queue, session, job, clock, comment_generator=generator)


class _ReportJobReporter:
    """把生成器进度事件转成 `report` 类型的 job_event（独立短事务，SSE 立即可见）。

    worker 的 handler 主事务要等报告落库才提交；实时进度必须走
    `JobQueue.emit_committed` 另开连接提交，否则前端只能看到终态。
    """

    _MILESTONES: ClassVar[dict[str, int]] = {
        "report.started": 91,
        "report.plan.created": 93,
        "report.compose.started": 96,
        "report.completed": 99,
    }

    def __init__(self, queue: JobQueue, user_id: uuid.UUID, job_id: str) -> None:
        self.queue = queue
        self.user_id = user_id
        self.job_id = job_id

    async def emit_event(self, event: Mapping[str, Any]) -> None:
        kind = str(event.get("kind") or "")
        message = str(event.get("message") or "")
        await self.queue.emit_committed(
            self.user_id,
            self.job_id,
            "report",
            {
                "kind": kind,
                "phase": event.get("phase"),
                "payload": event.get("payload") or {},
                "seq": event.get("seq"),
                "message": message,
                "report_id": event.get("report_id"),
                "period": event.get("period"),
            },
            percent=self._MILESTONES.get(kind),
            stage="generate",
            message=message or None,
        )


async def _report_generate(
    queue: JobQueue,
    session: AsyncSession,
    job: JobPayload,
    clock: Clock,
    services: WorkerServices,
) -> dict[str, Any] | None:
    """API-039 / 自动调度：消费前置 `rebuild_period` 已构建的数据，调 LLM 生成报告并写 trace。"""
    from stock_contracts.prompts import compute_prompt_hash
    from stock_contracts.reports import REPORT_TYPES
    from stock_delivery.chat.tools import ToolExecutor, ToolRegistry
    from stock_delivery.reports.generator import ReportGenerator, ReportRequest
    from stock_platform.prompt_templates import (
        prompt_template_descriptor,
        prompt_templates_dir,
    )
    from stock_platform.repositories.chat import ChatRepository
    from stock_review.application.assets import market_data_cutoff
    from stock_review.application.chat.facade import ChatQueryFacade
    from stock_review.application.chat.provider import BuiltinToolProvider
    from stock_review.repositories.report import PromptTemplateRepository, ReportRepository

    user_id = uuid.UUID(str(job["user_id"]))
    job_id = str(job["id"])
    params: dict[str, Any] = dict(job.get("params") or {})
    report_id = str(params.get("report_id") or "")
    report_type = str(params.get("type") or "")
    period = str(params.get("period") or "")
    trigger = str(params.get("trigger") or "manual")
    if not report_id or report_type not in REPORT_TYPES or not period:
        raise ApiError(
            ErrorCode.INVALID_PERIOD,
            detail="report_generate 需要 report_id 与合法的 type/period",
        )

    report_repo = ReportRepository(session)
    row = await report_repo.get_for_user(user_id, report_id)
    if row is None:
        raise ApiError(ErrorCode.NOT_FOUND, detail=f"report {report_id} 不存在")
    if row["status"] == "succeeded":
        # 重投/重放：已成功的报告不重复消耗 token，直接终态成功。
        await queue.finish(
            session,
            job_id,
            status=JobStatus.SUCCEEDED,
            result={"report_id": report_id, "skipped": True},
            result_ref=report_id,
        )
        return {"job_id": job_id, "report_id": report_id, "skipped": True}

    skill_content = str(row.get("skill_content") or "")
    if not skill_content:
        snapshot = await PromptTemplateRepository(session).get(user_id, "report", report_type)
        skill_content = str((snapshot or {}).get("content") or "")
    if not skill_content:
        default = prompt_template_descriptor(
            directory=prompt_templates_dir(services.settings),
            purpose="report",
            template_key=report_type,
        )
        skill_content = default.default_content
    skill_hash = str(row.get("skill_hash") or "") or compute_prompt_hash(skill_content)

    async def checkpoint(percent: int, stage: str) -> bool:
        await queue.progress_committed(user_id, job_id, percent=percent, stage=stage)
        if await queue.is_cancel_requested(session, job_id):
            await _report_fail(
                queue,
                session,
                report_repo,
                job_id=job_id,
                user_id=user_id,
                report_id=report_id,
                clock=clock,
                error="报告生成已取消",
                error_code=ErrorCode.INTERNAL_ERROR,
            )
            return True
        return False

    # 数据已由前置 `rebuild_period` job 构建并提交（与 /nav 同口径的最新
    # rounds/assets/nav/metrics）；本 handler 只做只读工具取数 + LLM 生成。
    # 数据截止：本月/本年未结束时，封顶到最近已收盘且盘后就绪的交易日（不让报告指向未来）。
    data_cutoff = await market_data_cutoff(session, user_id=user_id, clock=clock)

    # ② 部署前提：报告依赖只读工具与 LLM；工具平台是唯一工具链（无开关），只看 LLM。
    if not services.settings.llm_enabled:
        return await _report_fail(
            queue,
            session,
            report_repo,
            job_id=job_id,
            user_id=user_id,
            report_id=report_id,
            clock=clock,
            error="智能模型未启用（LLM_PROVIDER=none），无法生成报告",
            error_code=ErrorCode.LLM_UNAVAILABLE,
        )
    if await checkpoint(90, "generate"):
        return {"job_id": job_id, "report_id": report_id, "status": "failed", "cancelled": True}

    facade = ChatQueryFacade(
        session,
        user_id=user_id,
        clock=clock,
        market_data=services.market_data,
        sector_data=services.sector_data,
        settings=services.settings,
    )
    builtin = BuiltinToolProvider(facade)
    registry = ToolRegistry()
    for spec in builtin.specs():
        registry.register(spec, builtin)
    executor = ToolExecutor(max_calls_per_turn=services.settings.report_generate_max_tool_calls)
    llm = await _resolve_report_llm(services, session, user_id)
    generator = ReportGenerator(
        chat=ChatRepository(session),
        report_store=report_repo,
        llm=llm,
        clock=clock,
        settings=services.settings,
        tool_registry=registry,
        tool_executor=executor,
        event_sink=_ReportJobReporter(queue, user_id, job_id),
    )
    result = await generator.generate(
        ReportRequest(
            user_id=user_id,
            report_id=report_id,
            report_type=report_type,
            period=period,
            trigger=trigger,
            skill_content=skill_content,
            skill_hash=skill_hash,
            data_cutoff=data_cutoff,
        )
    )
    if result.status != "succeeded":
        # 报告已由生成器落 failed；抛 ApiError 交给 runner 重试（≤3 次）。
        raise ApiError(ErrorCode.INTERNAL_ERROR, detail=result.error or "报告生成失败")

    await queue.finish(
        session,
        job_id,
        status=JobStatus.SUCCEEDED,
        result={
            "report_id": report_id,
            "turn_id": result.turn_id,
            "data_as_of": result.data_as_of.isoformat() if result.data_as_of else None,
        },
        result_ref=report_id,
    )
    return {
        "job_id": job_id,
        "report_id": report_id,
        "turn_id": result.turn_id,
        "status": "succeeded",
    }


HANDLERS: dict[str, JobHandler] = {
    "import_commit": _import_commit,
    "import_revoke": _import_revoke,
    "reclassify": _reclassify,
    "rebuild_rounds": _rebuild_rounds,
    "build_assets": _build_assets,
    "build_trade_context": _build_trade_context,
    "rebuild_period": _rebuild_period,
    "rebuild_trade_flags": _rebuild_trade_flags,
    "refresh_round_insights": _refresh_round_insights,
    "report_generate": _report_generate,
    "strategy_extract": _strategy_extract,
    "strategy_eval": _strategy_eval,
    "persona_build": _persona_build,
}

# 无状态 handler（自行管理事务边界；runner 不包外层 tenant_tx）。
STATELESS_HANDLERS: dict[str, StatelessJobHandler] = {
    "sync_asset_quotes": _sync_asset_quotes,
}
