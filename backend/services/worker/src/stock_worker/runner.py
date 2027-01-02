"""Worker 运行循环（Architecture §5.2）：轮询领取 + 心跳 + 租约回收。"""

from __future__ import annotations

import asyncio
import contextlib
import os
import signal
import uuid
from pathlib import Path
from typing import Any, Literal

from stock_contracts.clock import Clock, SystemClock
from stock_contracts.enums import JobStatus
from stock_contracts.errors import ApiError, ErrorCode
from stock_delivery.chat.provider import LlmProviderFactory, build_provider
from stock_ledger.market import create_market_source
from stock_platform import jobs as jobs_module
from stock_platform.config import Settings, get_settings
from stock_platform.db import Database
from stock_platform.jobs import JobQueue
from stock_platform.llm_registry import load_llm_registry
from stock_platform.obs import configure_logging, get_logger
from stock_platform.ports import MarketDataSource, SectorDataSource
from stock_platform.sector_source import create_sector_source

from stock_worker.handlers import HANDLERS, STATELESS_HANDLERS, WorkerServices

log = get_logger("stock_worker")

# 重计算车道内部按 kind 独立配额：`build_assets` 与 `rebuild_period` 互不占槽（默认 2+2）。
BUILD_ASSETS_JOB_KINDS: tuple[str, ...] = ("build_assets",)
REBUILD_PERIOD_JOB_KINDS: tuple[str, ...] = ("rebuild_period",)
ASSETS_JOB_KINDS: tuple[str, ...] = BUILD_ASSETS_JOB_KINDS + REBUILD_PERIOD_JOB_KINDS

# 事件循环存活心跳：`_health_heartbeat` 每 10s 触碰文件；Docker healthcheck 按 mtime 判活
# （文件过期=事件循环卡死 → unhealthy → compose watchdog 外部重启）。测试可 monkeypatch 这两个名字。
HEALTH_HEARTBEAT_FILE = Path(
    os.environ.get("WORKER_HEALTH_HEARTBEAT_FILE", "/tmp/stock-worker-heartbeat")
)
HEALTH_HEARTBEAT_INTERVAL_SECONDS = 10.0


class WorkerRunner:
    """单进程消费者：并发度受 PG 池限制，横向扩展即多进程。

    G7（platform 租户表 RLS）后角色双轨：
    - `db`（stock_app）：handler 的租户事务，受 RLS 约束（业务读写唯一入口）；
    - `queue_db`（stock_owner）：**队列控制面**（claim / reap / heartbeat）跨租户，
      必须能读写任意用户的任务行；owner 绕过 RLS，因此只用于这三个内部动作，
      绝不下发给 handler。这不是“应用运行时时用 owner”，而是控制面与数据面的分离。
    """

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        concurrency: int | None = None,
        build_assets_concurrency: int | None = None,
        rebuild_period_concurrency: int | None = None,
        general_concurrency: int | None = None,
        lane: Literal["all", "assets", "general"] | None = None,
        job_timeout_seconds: float | None = None,
        clock: Clock | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.db = Database(self.settings, role="app")
        self.queue_db = Database(self.settings, role="owner")
        self.clock = clock or SystemClock()
        # 行情端口**懒装配**（D11）：replay 只读夹具、无网络；live 分支需要 akshare，
        # 不应在 worker 进程启动时就因缺依赖失败——只有真的执行行情相关任务才装配。
        self._market_data: MarketDataSource | None = None
        # 板块端口同口径懒装配（报告生成需要 sector_exposure）。
        self._sector_data: SectorDataSource | None = None
        self._services: WorkerServices | None = None
        self.queue = JobQueue(self.db, self.clock)
        self.lane: Literal["all", "assets", "general"] = lane or self.settings.worker_lane
        # 旧 `concurrency` 参数映射 general（兼容测试）；重计算车道内部按 kind 独立配额
        # （build_assets / rebuild_period，默认各 2 协程）。
        self.build_assets_concurrency = (
            build_assets_concurrency
            if build_assets_concurrency is not None
            else self.settings.worker_build_assets_concurrency
        )
        self.rebuild_period_concurrency = (
            rebuild_period_concurrency
            if rebuild_period_concurrency is not None
            else self.settings.worker_rebuild_period_concurrency
        )
        if general_concurrency is not None:
            self.general_concurrency = general_concurrency
        elif concurrency is not None:
            self.general_concurrency = concurrency
        else:
            self.general_concurrency = self.settings.worker_general_concurrency
        self.concurrency = self.general_concurrency
        self.job_timeout_seconds = (
            job_timeout_seconds
            if job_timeout_seconds is not None
            else self.settings.worker_job_timeout_seconds
        )
        self._stopping = False
        # `stop()` 立即唤醒所有等待中的循环（等 15s/900s 的 sleep 不再阻塞退出）。
        self._stop_event = asyncio.Event()
        self.worker_id = f"w{os.getpid()}"

    @property
    def market_data(self) -> MarketDataSource:
        """行情源（懒装配；`session_factory` 必须是无租户的数据面会话工厂）。"""
        if self._market_data is None:
            self._market_data = create_market_source(
                self.settings,
                session_factory=self.db.session,
                clock=self.clock,
            )
        return self._market_data

    @property
    def sector_data(self) -> SectorDataSource:
        """板块源（懒装配；报告 `sector_exposure` 用）。"""
        if self._sector_data is None:
            self._sector_data = create_sector_source(
                self.settings,
                session_factory=self.db.session,
                clock=self.clock,
            )
        return self._sector_data

    @property
    def services(self) -> WorkerServices:
        """handler 共享端口（懒装配一次；LLM 目录启动期不联网）。"""
        if self._services is None:
            registry = load_llm_registry(self.settings)
            self._services = WorkerServices(
                settings=self.settings,
                market_data=self.market_data,
                sector_data=self.sector_data,
                llm=build_provider(self.settings, registry),
                llm_factory=LlmProviderFactory(self.settings, registry),
            )
        return self._services

    async def stop(self) -> None:
        self._stopping = True
        self._stop_event.set()

    async def _sleep(self, seconds: float) -> None:
        """可被 `stop()` 立即唤醒的等待（Ctrl+C 后进程秒退，不等 tick 睡满）。"""
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._stop_event.wait(), timeout=seconds)

    async def close(self) -> None:
        """释放两套连接池（测试/短生命周期入口用）。"""
        await self.queue_db.dispose()
        await self.db.dispose()

    async def run(self) -> None:  # pragma: no cover - 长驻进程
        configure_logging(self.settings.log_level, json_output=self.settings.env == "prod")
        log.info(
            "worker.start",
            worker=self.worker_id,
            lane=self.lane,
            general_concurrency=self.general_concurrency,
            build_assets_concurrency=self.build_assets_concurrency,
            rebuild_period_concurrency=self.rebuild_period_concurrency,
        )
        tasks: list[asyncio.Task[None]] = []
        if self.lane in {"all", "general"}:
            # 通用协程车道（消费除重计算外的所有 kind，含 sync_asset_quotes）。
            tasks.extend(
                asyncio.create_task(self._loop(exclude_kinds=ASSETS_JOB_KINDS))
                for _ in range(self.general_concurrency)
            )
            tasks.append(asyncio.create_task(self._reaper()))
            if self.settings.auto_report_scheduler_enabled:
                tasks.append(asyncio.create_task(self._scheduler()))
        if self.lane in {"all", "assets"}:
            # 重计算车道内部按 kind 独立配额（2+2）：build_assets 与 rebuild_period 互不占槽。
            tasks.extend(
                asyncio.create_task(self._loop(kinds=BUILD_ASSETS_JOB_KINDS))
                for _ in range(self.build_assets_concurrency)
            )
            tasks.extend(
                asyncio.create_task(self._loop(kinds=REBUILD_PERIOD_JOB_KINDS))
                for _ in range(self.rebuild_period_concurrency)
            )
        # 所有 lane 都写存活心跳：worker 进程/事件循环卡死时 healthcheck 能发现，供外部 watchdog 重启。
        tasks.append(asyncio.create_task(self._health_heartbeat()))
        try:
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.gather(*tasks)
        finally:
            await self.close()
        log.info("worker.stop")

    async def _health_heartbeat(self) -> None:
        """事件循环存活心跳：每 10s 触碰心跳文件（卡死时 mtime 停止推进 → healthcheck unhealthy）。"""
        while not self._stopping:
            try:
                HEALTH_HEARTBEAT_FILE.touch()
            except OSError as exc:  # pragma: no cover - 磁盘/权限异常
                log.warning("worker.health_heartbeat_failed", error=str(exc))
            await self._sleep(HEALTH_HEARTBEAT_INTERVAL_SECONDS)

    async def _reaper(self) -> None:
        """租约回收：崩溃/被杀的任务不悬挂（§5.1）。队列控制面走 owner。"""
        while not self._stopping:
            await self._sleep(15)
            async with self.queue_db.session(begin=True) as session:
                reaped = await self.queue.reap_expired_leases(session)
            if reaped:
                log.warning("worker.lease_reaped", count=reaped)

    async def scheduler_once(self) -> dict[str, int]:
        """单次自动报告评估（独立协程/测试入口；owner 会话跨租户）。"""
        from stock_review.application.report_scheduler import run_auto_reports

        async with self.queue_db.session(begin=True) as session:
            return await run_auto_reports(
                session=session,
                clock=self.clock,
                market_data=self.market_data,
                queue=self.queue,
                settings=self.settings,
            )

    async def _scheduler(self) -> None:
        """自动报告调度循环：独立协程，绝不阻塞主消费循环（Task 11）。"""
        while not self._stopping:
            try:
                counts = await self.scheduler_once()
                if counts.get("enqueued") or counts.get("missed"):
                    log.info("worker.scheduler_tick", **counts)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # pragma: no cover - 调度失败不影响消费
                log.error("worker.scheduler_failed", error=str(exc))
            await self._sleep(max(1, self.settings.auto_report_tick_seconds))

    async def _loop(
        self,
        *,
        kinds: tuple[str, ...] | None = None,
        exclude_kinds: tuple[str, ...] | None = None,
    ) -> None:
        while not self._stopping:
            try:
                if kinds is None and exclude_kinds is None:
                    claimed = await self._claim_one()
                else:
                    claimed = await self._claim_one(kinds=kinds, exclude_kinds=exclude_kinds)
            except Exception as exc:  # pragma: no cover - 池故障
                log.error("worker.claim_failed", error=str(exc))
                await self._sleep(2)
                continue
            if not claimed:
                await self._sleep(0.4)
                continue
            try:
                await self._execute(claimed)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # pragma: no cover - _execute 自身已兜底，防御性
                # 消费循环绝不能因单个任务的异常退出（否则并发度永久-1）。
                log.error("worker.execute_crashed", job=claimed.get("id"), error=str(exc))

    async def _claim_one(
        self,
        *,
        kinds: tuple[str, ...] | None = None,
        exclude_kinds: tuple[str, ...] | None = None,
    ) -> dict[str, Any] | None:
        # 跨租户认领：任何用户的 pending 任务都要能被本 worker 领走 → owner 控制面。
        async with self.queue_db.session(begin=True) as session:
            job = await self.queue.claim(session, kinds=kinds, exclude_kinds=exclude_kinds)
            if job is None:
                return None
            return {
                "id": job.id,
                "kind": job.kind,
                "user_id": str(job.user_id),
                "params": dict(job.params),
                "attempt": job.attempt,
            }

    async def _heartbeat_loop(self, job_id: str) -> None:
        """执行期间独立事务续租（`LEASE_SECONDS` 内必有 `HEARTBEAT_SECONDS` 一次心跳）。

        每次心跳用**独立 owner session**：job 行受 RLS 约束，心跳是跨租户控制面动作；
        handler 的事务可能长期不提交，心跳不能被它绑架；
        任务结束/异常时由 `_execute` 的 finally 取消本协程。
        """
        while True:
            await asyncio.sleep(max(0.01, float(jobs_module.HEARTBEAT_SECONDS)))
            try:
                async with self.queue_db.session(begin=True) as session:
                    await self.queue.heartbeat(session, job_id)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # pragma: no cover - 池/网络抖动
                log.warning("worker.heartbeat_failed", job=job_id, error=str(exc))

    async def _mark_failed(
        self,
        job: dict[str, Any],
        *,
        error_code: str,
        error: dict[str, Any],
        retryable: bool,
    ) -> None:
        """异常收口：独立事务里登记失败/重试；已是终态则跳过（防重复 finish 覆盖）。"""
        job_id = str(job["id"])
        try:
            async with self.db.tenant_tx(uuid.UUID(str(job["user_id"]))) as session:
                current = await self.queue.get(session, job_id)
                if current is None or JobStatus(current.status).is_terminal:
                    return
                if retryable:
                    outcome = await self.queue.fail_or_retry(
                        session, job_id, error_code=error_code, error=error
                    )
                else:
                    await self.queue.finish(
                        session,
                        job_id,
                        status=JobStatus.FAILED,
                        error_code=error_code,
                        error=error,
                    )
                    outcome = JobStatus.FAILED
                if outcome is JobStatus.FAILED:
                    await self._finalize_report_failure(session, job, error)
        except Exception as exc:  # pragma: no cover - 数据库不可用时仅记录
            log.error("worker.failure_record_failed", job=job_id, error=str(exc))

    async def _finalize_report_failure(
        self, session: Any, job: dict[str, Any], error: dict[str, Any]
    ) -> None:
        """报告任务终态失败时同步收口 `review.report`（handler 事务已回滚）。

        报告 handler 在事务内先写 failed 再抛错触发重试；重试耗尽后这些写入会随
        事务回滚，若不补写，列表会永远停在 pending。这里在独立的收口事务里补一次。
        """
        if str(job.get("kind") or "") != "report_generate":
            return
        params = job.get("params") or {}
        report_id = str(params.get("report_id") or "")
        if not report_id:
            return
        from stock_review.repositories.report import ReportRepository

        user_id = uuid.UUID(str(job["user_id"]))
        repo = ReportRepository(session)
        row = await repo.get_for_user(user_id, report_id)
        if row is None or row["status"] in {"succeeded", "failed"}:
            return
        detail = str(error.get("detail") or error.get("code") or "报告生成失败")
        await repo.mark_failed(
            user_id, report_id, error=detail[:1000], finished_at=self.clock.now()
        )

    async def _execute(self, job: dict[str, Any]) -> None:  # pragma: no cover - 集成测试覆盖
        job_id = str(job["id"])
        handler = HANDLERS.get(job["kind"])
        stateless = STATELESS_HANDLERS.get(job["kind"])
        if handler is None and stateless is None:
            # job 行受 RLS 约束：收口必须在该任务所属租户的会话里做。
            async with self.db.tenant_tx(uuid.UUID(str(job["user_id"]))) as session:
                await self.queue.finish(
                    session,
                    job_id,
                    status=JobStatus.FAILED,
                    error_code="UNSUPPORTED_JOB_KIND",
                    error={"kind": job["kind"]},
                )
            log.error("worker.unsupported_kind", kind=job["kind"], job=job_id)
            return
        heartbeat = asyncio.create_task(self._heartbeat_loop(job_id))
        try:
            # 统一最大执行时长：超时 → 退出 tenant_tx 自动回滚、终态 failed + JOB_TIMEOUT，不重试。
            async with asyncio.timeout(self.job_timeout_seconds):
                if stateless is not None:
                    # 无状态 handler 自行管理短事务（网络阶段不持有业务长事务）。
                    await stateless(self.queue, self.db, job, self.clock, self.services)
                else:
                    assert handler is not None
                    # 必须带租户上下文：ledger 业务表都启用了 RLS，会话未 SET LOCAL app.user_id
                    # 时仓储查询会看不到任何行（表现为 IMPORT_PREVIEW_NOT_FOUND 之类的假 404）。
                    async with self.db.tenant_tx(uuid.UUID(str(job["user_id"]))) as session:
                        await handler(self.queue, session, job, self.clock, self.services)
        except TimeoutError:
            await self._mark_failed(
                job,
                error_code=ErrorCode.JOB_TIMEOUT.value,
                error={
                    "code": ErrorCode.JOB_TIMEOUT.value,
                    "detail": f"任务执行超过 {self.job_timeout_seconds:g}s 上限",
                },
                retryable=False,
            )
            log.warning("worker.job_timeout", job=job_id, timeout=self.job_timeout_seconds)
        except asyncio.CancelledError:
            raise
        except ApiError as exc:
            # handler 未自行收口（如 reclassify）：按业务错误码走 fail/retry。
            await self._mark_failed(
                job,
                error_code=exc.code.value,
                error={"code": exc.code.value, "detail": exc.detail},
                retryable=True,
            )
            log.warning("worker.job_api_error", job=job_id, code=exc.code.value)
        except Exception as exc:
            # 未知异常：终态 failed + INTERNAL_ERROR，绝不让消费循环退出。
            await self._mark_failed(
                job,
                error_code=ErrorCode.INTERNAL_ERROR.value,
                error={"code": ErrorCode.INTERNAL_ERROR.value, "detail": str(exc)},
                retryable=False,
            )
            log.exception("worker.job_crashed", job=job_id, error=str(exc))
        finally:
            heartbeat.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await heartbeat


def main() -> None:  # pragma: no cover - 进程入口
    runner = WorkerRunner()
    loop = asyncio.new_event_loop()
    _tasks: set[asyncio.Task[None]] = set()

    def _handle(signum: int, _frame: Any) -> None:
        _tasks.add(loop.create_task(runner.stop()))

    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, _handle, sig, None)
    try:
        loop.run_until_complete(runner.run())
    finally:
        loop.close()


if __name__ == "__main__":  # pragma: no cover
    main()
