"""自动月报/年报调度（2026-12-13 报告设计 §3.4 / Task 11）。

设计要点：
- 纯函数 `evaluate_auto_reports` 只做时间窗判定（注入 now/calendar/阈值），便于
  用 FrozenClock + 假日历单测；不做 I/O。
- `run_auto_reports` 负责跨租户编排（worker 以 owner 会话调用）：
  `insert ... on conflict do nothing` 先占位（部分唯一索引硬去重）→ 入队
  `sync_asset_quotes`（→ `rebuild_period` → `report_generate` 前置链）→ 记 `enqueued`；
  超窗未生成则记 `missed`（不补跑）。
- 触发窗口：上一 period 的最后交易日 T 的 `trigger_time`（Asia/Shanghai）起，
  宽限 `grace_days` 个自然日内；bars 未同步则窗口内只重试不入队。
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from stock_contracts.clock import Clock
from stock_contracts.errors import ApiError, ErrorCode
from stock_core.trading_calendar import last_trading_day_of_month, last_trading_day_of_year
from stock_platform.config import Settings
from stock_platform.ids import new_id
from stock_platform.jobs import JobQueue
from stock_platform.models import UserSetting
from stock_platform.obs import get_logger
from stock_platform.ports import MarketDataSource
from stock_platform.prompt_templates import (
    prompt_template_descriptor,
    prompt_templates_dir,
)
from stock_platform.repositories.chat import ChatRepository

from stock_review.metrics.datasets import DEFAULT_BENCHMARK, benchmark_fetch_symbol
from stock_review.repositories.report import (
    PromptTemplateRepository,
    ReportRepository,
    ReportScheduleEventRepository,
)

log = get_logger("stock_review.report_scheduler")

SHANGHAI = ZoneInfo("Asia/Shanghai")
REPORT_TYPES: tuple[str, str] = ("monthly", "annual")
DEFAULT_TRIGGER = time(16, 30)

ACTION_ENQUEUE = "enqueued"
ACTION_MISSED = "missed"


@dataclass(frozen=True, slots=True)
class PeriodWindow:
    report_type: str
    period: str
    period_end: date


@dataclass(frozen=True, slots=True)
class AutoReportPlan:
    report_type: str
    period: str
    action: str
    trigger_at: datetime
    deadline: datetime
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class UpcomingTrigger:
    report_type: str
    period: str
    trigger_at: datetime | None


def parse_trigger_time(raw: str) -> time:
    """`"HH:MM"` → time；非法值回落 16:30（配置错误不阻断调度）。"""
    try:
        hour_text, minute_text = raw.strip().split(":", 1)
        hour, minute = int(hour_text), int(minute_text)
        if 0 <= hour <= 23 and 0 <= minute <= 59:
            return time(hour, minute)
    except (AttributeError, ValueError):
        pass
    return DEFAULT_TRIGGER


def previous_period(report_type: str, today: date) -> PeriodWindow:
    """上一个已结束 period：monthly = 上个月，annual = 上一年。"""
    if report_type == "monthly":
        first_of_month = today.replace(day=1)
        prev_end = first_of_month - timedelta(days=1)
        return PeriodWindow("monthly", f"{prev_end.year:04d}-{prev_end.month:02d}", prev_end)
    year = today.year - 1
    return PeriodWindow("annual", f"{year:04d}", date(year, 12, 31))


def current_period(report_type: str, today: date) -> PeriodWindow:
    """当前尚未结束 period（用于“下次预计触发”）。"""
    if report_type == "monthly":
        return PeriodWindow("monthly", f"{today.year:04d}-{today.month:02d}", today)
    return PeriodWindow("annual", f"{today.year:04d}", today)


def _last_trading_day(window: PeriodWindow, calendar: Sequence[date]) -> date | None:
    if window.report_type == "monthly":
        year, month = (int(part) for part in window.period.split("-"))
        return last_trading_day_of_month(calendar, year, month)
    return last_trading_day_of_year(calendar, int(window.period))


def evaluate_auto_reports(
    *,
    now: datetime,
    calendar: Sequence[date],
    grace_days: int = 3,
    trigger_time: time = DEFAULT_TRIGGER,
) -> list[AutoReportPlan]:
    """纯函数：返回当前 tick 应处理的 plan（enqueue 或 missed）。"""
    now_sh = now.astimezone(SHANGHAI)
    today = now_sh.date()
    grace = timedelta(days=max(0, grace_days))
    plans: list[AutoReportPlan] = []
    for report_type in REPORT_TYPES:
        window = previous_period(report_type, today)
        last_day = _last_trading_day(window, calendar)
        bars_synced = last_day is not None
        anchor = last_day or window.period_end
        trigger_at = datetime.combine(anchor, trigger_time, tzinfo=SHANGHAI)
        deadline = trigger_at + grace
        if now_sh < trigger_at:
            continue
        if now_sh <= deadline:
            if bars_synced:
                plans.append(
                    AutoReportPlan(
                        report_type=report_type,
                        period=window.period,
                        action=ACTION_ENQUEUE,
                        trigger_at=trigger_at,
                        deadline=deadline,
                    )
                )
            continue
        plans.append(
            AutoReportPlan(
                report_type=report_type,
                period=window.period,
                action=ACTION_MISSED,
                trigger_at=trigger_at,
                deadline=deadline,
                reason=None if bars_synced else "bars_not_synced",
            )
        )
    return plans


def upcoming_triggers(
    *,
    now: datetime,
    calendar: Sequence[date],
    grace_days: int = 3,
    trigger_time: time = DEFAULT_TRIGGER,
) -> list[UpcomingTrigger]:
    """API-128 “下次预计触发”：窗口未过 → 本期；已过 → 当前 period（T 未知则空）。"""
    now_sh = now.astimezone(SHANGHAI)
    today = now_sh.date()
    grace = timedelta(days=max(0, grace_days))
    result: list[UpcomingTrigger] = []
    for report_type in REPORT_TYPES:
        window = previous_period(report_type, today)
        last_day = _last_trading_day(window, calendar)
        anchor = last_day or window.period_end
        trigger_at = datetime.combine(anchor, trigger_time, tzinfo=SHANGHAI)
        if now_sh <= trigger_at + grace:
            result.append(UpcomingTrigger(report_type, window.period, trigger_at))
            continue
        upcoming = current_period(report_type, today)
        next_day = _last_trading_day(upcoming, calendar)
        result.append(
            UpcomingTrigger(
                report_type,
                upcoming.period,
                datetime.combine(next_day, trigger_time, tzinfo=SHANGHAI)
                if next_day is not None
                else None,
            )
        )
    return result


async def load_calendar(market_data: MarketDataSource, today: date) -> tuple[date, ...]:
    """基准 `hs300_tr` 日线日期集合；取数失败降级空日历（不阻断其它用户）。"""
    symbol = benchmark_fetch_symbol(DEFAULT_BENCHMARK, market_data)
    start = date(today.year - 2, 1, 1)
    try:
        bars = await market_data.get_daily_bars([symbol], start, today)
    except ApiError:
        return ()
    return tuple(sorted({bar.trade_date for bar in bars}))


async def _enabled_users(session: AsyncSession, report_type: str) -> list[uuid.UUID]:
    key = "monthly_enabled" if report_type == "monthly" else "annual_enabled"
    stmt = select(UserSetting.user_id).where(UserSetting.report_auto_prefs[key].astext == "true")
    return list(await session.scalars(stmt))


async def _skill_snapshot(
    session: AsyncSession, user_id: uuid.UUID, report_type: str, settings: Settings
) -> tuple[str, str]:
    row = await PromptTemplateRepository(session).get(user_id, "report", report_type)
    if row is not None:
        return str(row["content"]), str(row["content_hash"])
    default = prompt_template_descriptor(
        directory=prompt_templates_dir(settings),
        purpose="report",
        template_key=report_type,
    )
    return default.default_content, default.content_hash


async def run_auto_reports(
    *,
    session: AsyncSession,
    clock: Clock,
    market_data: MarketDataSource,
    queue: JobQueue,
    settings: Settings,
) -> dict[str, int]:
    """执行一次调度 tick（owner 会话；跨租户）。返回 enqueued/missed 计数。"""
    now = clock.now()
    calendar = await load_calendar(market_data, now.astimezone(SHANGHAI).date())
    trigger_time = parse_trigger_time(settings.auto_report_trigger_time)
    plans = evaluate_auto_reports(
        now=now,
        calendar=calendar,
        grace_days=settings.auto_report_grace_days,
        trigger_time=trigger_time,
    )
    if not plans:
        return {"enqueued": 0, "missed": 0}

    report_repo = ReportRepository(session)
    event_repo = ReportScheduleEventRepository(session)
    chat = ChatRepository(session)
    enabled: dict[str, list[uuid.UUID]] = {}
    enqueued = 0
    missed = 0
    for plan in plans:
        if plan.report_type not in enabled:
            enabled[plan.report_type] = await _enabled_users(session, plan.report_type)
        for user_id in enabled[plan.report_type]:
            if await report_repo.has_auto_report(user_id, plan.report_type, plan.period):
                continue
            if plan.action == ACTION_MISSED:
                if await event_repo.has_event(
                    user_id, plan.report_type, plan.period, ACTION_MISSED
                ):
                    continue
                await event_repo.record(
                    user_id=user_id,
                    report_type=plan.report_type,
                    period=plan.period,
                    event=ACTION_MISSED,
                    reason=plan.reason,
                )
                missed += 1
                continue

            conversation, _ = await chat.get_or_create_conversation(user_id, kind="report")
            skill_content, skill_hash = await _skill_snapshot(
                session, user_id, plan.report_type, settings
            )
            report_id = new_id("rpt")
            created = await report_repo.create_auto_if_absent(
                user_id=user_id,
                report_id=report_id,
                conversation_id=str(conversation["id"]),
                report_type=plan.report_type,
                period=plan.period,
                skill_hash=skill_hash,
                skill_content=skill_content,
            )
            if created is None:
                continue
            try:
                if (
                    await queue.find_active(
                        session,
                        kind="rebuild_period",
                        scope_key=f"{user_id}:period:{plan.period}",
                    )
                    is not None
                ):
                    raise ApiError(
                        ErrorCode.JOB_ALREADY_RUNNING,
                        detail="该时间区间的重建任务正在执行，请稍后重试",
                    )
                await queue.enqueue(
                    session,
                    kind="sync_asset_quotes",
                    user_id=user_id,
                    scope_key=f"{user_id}:assets",
                    params={
                        "mode": "auto",
                        "follow_up": "rebuild_period",
                        "period": plan.period,
                        "include_exploratory": False,
                        "rf_annual": "0.015",
                        "report_id": report_id,
                        "report_type": plan.report_type,
                        "trigger": "auto",
                    },
                )
            except ApiError as exc:
                # 占位已落库；置 failed 让下一次 tick 可重新占位（部分唯一索引放行 failed）。
                await report_repo.mark_failed(
                    user_id,
                    report_id,
                    error=f"enqueue failed: {exc.code.value}",
                    finished_at=clock.now(),
                )
                log.warning(
                    "scheduler.enqueue_skipped",
                    user_id=str(user_id),
                    period=plan.period,
                    code=exc.code.value,
                )
                continue
            await event_repo.record(
                user_id=user_id,
                report_type=plan.report_type,
                period=plan.period,
                event=ACTION_ENQUEUE,
            )
            enqueued += 1
    return {"enqueued": enqueued, "missed": missed}


__all__ = [
    "ACTION_ENQUEUE",
    "ACTION_MISSED",
    "REPORT_TYPES",
    "SHANGHAI",
    "AutoReportPlan",
    "PeriodWindow",
    "UpcomingTrigger",
    "current_period",
    "evaluate_auto_reports",
    "load_calendar",
    "parse_trigger_time",
    "previous_period",
    "run_auto_reports",
    "upcoming_triggers",
]
