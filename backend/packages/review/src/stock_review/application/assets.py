"""每日资产快照应用层（Period2-16）：构建 / 增量 / 列表 / worker 编排。

权威口径：`docs/architecture/2026-10-25-asset-daily-table.md` §5（计算口径）与
§6（增量更新算法）。本模块只做内存推演 + 落库编排，行情取数与估值原语复用
`application.valuation`（与 nav 同源，避免口径漂移）。

关键规则（§6.3）：
1. **变更指纹** `(COUNT(*), SUM(version), MAX(updated_at))`（含软删）决定是否需要脏查询；
   脏查询下界取水位线 − `WATERMARK_OVERLAP`（1h），覆盖长事务晚提交竞态；指纹变了但
   查不到脏行 → 全量兜底。
2. **version>1 → 全量**（修正/软删/恢复/改日期更晚，无法用当前日期定位脏窗口）。
3. `start` 双向变化（前移/后移）、`end < last_built_through`、`definition_version` 升级、
   FIFO 异常集合（`last_fifo_error`）变化 → 全量。
4. 45 天安全窗；行情 `as_of` 变化（即使 end 未前进）也重算安全窗，跨度 >45 天 → 全量。
5. 回填早于首个余额行 → 全量（back_solved 锚点变化，窗口外行不会被重写）；
   增量窗口前一日缺行 → 全量。
6. no-op 只写 `last_mode/last_built_at/last_rows_written=0/last_rebuild_from=NULL`；
   数据/水位线/指纹不变。
7. 失败原子性：delete/insert/state 同属调用方事务，异常回滚即旧表与旧水位线完好。
8. 状态 CAS：`WHERE user_id AND version`；0 行 → `VERSION_CONFLICT`（job 可重试）。

本模块不读系统时钟（业务日与构建时刻均取注入的 `Clock`），不自行 commit / rollback。
"""

from __future__ import annotations

import asyncio
import bisect
import hashlib
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from stock_contracts.benchmark import CALENDAR_BENCHMARK_ID, bar_symbol_for
from stock_contracts.clock import SHANGHAI, Clock
from stock_contracts.constants import CURSOR_MAX_LIMIT
from stock_contracts.enums import JobStatus
from stock_contracts.errors import ApiError, ErrorCode
from stock_contracts.preferences import DEFAULT_MARKET_SESSIONS
from stock_core.fifo import build_rounds
from stock_ledger.models import Trade
from stock_platform.db import Database
from stock_platform.jobs import JobQueue
from stock_platform.market_models import DailyBar
from stock_platform.obs import get_logger
from stock_platform.ports import MarketDataSource, SyncableMarketSource
from stock_platform.repositories.users import UserSettingRepository
from stock_platform.symbols import classify_symbol, needs_quote

from stock_review.application.benchmark import resolve_benchmark
from stock_review.application.bond_alias import build_bond_alias, canonical_code
from stock_review.application.bridge import _initial_cash
from stock_review.application.holdings import (
    IndustryContext,
    holding_definition_version,
    load_industry_context,
    project_day,
)
from stock_review.application.money_fund import (
    money_fund_balances,
    money_fund_codes,
    money_fund_identity,
    money_fund_oversells,
    money_fund_value_units,
)
from stock_review.application.rebuild import rights_resolution, trades_to_events
from stock_review.application.replay import PositionReplay, stable_order
from stock_review.application.rights import RightsResolution
from stock_review.application.valuation import (
    CASHFLOW_CATEGORIES,
    PRICE_LOOKBACK,
    blocked_price_reason,
    holding_delta,
    is_cash_anchor,
    is_cash_balance,
    load_prices,
    new_stock_pending_codes,
    position_values,
)
from stock_review.models import AssetBuildState as AssetBuildStateRow
from stock_review.models import AssetDaily
from stock_review.repositories.assets import AssetRepository
from stock_review.repositories.holdings import (
    HoldingDailyRepository,
    PortfolioExposureRepository,
    TradePositionSnapshotRepository,
)
from stock_review.repositories.trade_context import TradeContextRepository

log = get_logger("stock_review.assets")

# 资产表口径版本：bump 后旧 state 触发全量重建。
# 1.2：可转债发债代码归并上市代码（持仓/行情按 canonical），可转债市值固定 1 手=10 张。
# 1.4：新股中签/入帐通知行（金额 0）不再计持仓；待上市新股缺行情按认购成本兜底 degraded。
# 1.6：新股按认购成本兜底 / 可转债按买入价兜底 → 不再 degraded（视为正常估值），
#      新增 remark 列标注「当日资产含可转债」；仅非可转债按成本兜底仍 degraded。
# 1.7：周六/周日不写资产行（A 股无交易，去除周末噪声行）；周末资金划转并入下一交易日
#      现金流，prev_total 取上一已写工作日。
# 1.8：`new_stock` 语义收窄为「新股/可转债中签」——只有中签缴款（金额非 0）建仓，申购冻结/
#      解冻/还款/退款归资金划转（不建仓、不进打新收益）；上市后卖出归 `sell`。分类口径变化
#      影响持仓/成本/回合，bump 触发按新分类全量重建。
# 1.9：`new_stock` 进一步收窄为「新股/认购/申购」真正扣款行；新增 `broker_action`（券商行为：
#      申购中签/申购还款/新股入账/证券清理/托管等登记动作），不影响持仓与成本，金额非 0 时
#      按外部现金流处理。分类口径再次变化，bump 触发重建。
# 2.0：资产口径 = 现金 + 持仓市值（移除货币基金余额列）：货基按普通持仓计成本与市值；
#      超卖部分视同资金划转，不再标 degraded/data_error。口径变化，bump 触发全量重建。
# 2.1：只有 A 股/场内基金（`needs_quote`）读取行情；债券与伪代码（A40006/970172/119924 等）
#      不再请求行情、不阻断、不降级，统一按含费成本（买入价）估值并在 remark 留痕。
#      资产表/净值/指标/归因共用同一口径，bump 触发全量重建。
# 2.2：当日存在超卖（卖出数量超过可用持仓）时该日标 degraded，资产表页提供人工修订入口；
#      修订后该日重算恢复 ok。口径变化，bump 触发全量重建。
# 2.3：货币基金（现金等价物）不进 FIFO/回合/持仓/市值，余额并入现金列（总资产不变）；
#      识别见 `application.money_fund`。口径变化，bump 触发全量重建。
# 2.4：配股前置校验——零金额且该证券此前无持仓的 `rights` 流水按 `broker_action` 处理
#      （不计持仓/成本/FIFO/回合）；有持仓的配股与金额非 0 的配股不变。口径变化，bump 触发全量重建。
# 2.5：货基超卖（赎回份额超过余额）按「券商补记份额」计入当日收益，不再反推进期初；
#      期初反推只吸收此前无任何增持的赎回缺口。口径变化，bump 触发全量重建。
# 2.6：共享持有逻辑增强——所有货基的赎回缺口（无论自身有没有增持）都先从其它货基的
#      running 盈余份额里 1:1 覆盖，耗尽后再按 increased 状态进入 oversell 或期初反推。
#      避免"有过增持的基金 running 耗尽后直接全进 oversell，而 peers 的盈余闲置"。
#      口径变化，bump 触发全量重建。
# 2.7：货基按证券名称兜底归并——代码不同但名称相同视为同一只产品，份额/超卖/余额
#      按归并身份键统一推演（身份键优先取 6 位数字真实代码），避免同一只货基因
#      场内代码与登记账号代码并存而被拆成两份、互相误判超卖。口径变化，bump 触发全量重建。
# 2.8：行情覆盖日（data_as_of）当天，持仓股缺当日行情但更早有收盘（同步失败/晚发布）
#      → 该日 degraded，原因透出「代码+名称 行情不是最新」；口径变化，bump 触发全量重建。
# 2.9：同一情形下构建内对陈旧标的定向补拉一次（最近收盘次日 ~ 当日）；补拉后仍陈旧时
#      构建整体状态为 stale（而非 current），state 原因带代码+名称，便于前端提示重试。
# 2.10：货基 `transfer` 行（如 `[省心投]赎回确认` 这类申购/赎回不成对、跨账户划转）
#      按外部现金流处理，不再计入主账户货基余额与份额正推。口径变化，bump 触发全量重建。
ASSET_DEFINITION_VERSION = "2.10"
# 安全窗：每次有新数据/脏流水/行情 as_of 变化时重算最近 45 天。
SAFETY_DAYS = 45
# 水位线重叠窗：PG `now()` = 事务开始时间，覆盖「长事务晚提交」竞态。
WATERMARK_OVERLAP = timedelta(hours=1)
# 交易日历参考标的（与日历基准同源；`market.daily_bar` 只存真实交易日）。
QUOTE_CALENDAR_SYMBOL = bar_symbol_for(CALENDAR_BENCHMARK_ID)
# 补拉阶段内部预算（< 300s 总超时；超时按「attempted、补拉失败」继续链式交付）。
PULL_TIMEOUT_SECONDS = 240
# 链式后续 job 的 result_ref：`/api/v1/jobs/{job_id}`（前端据此续订）。
JOB_RESULT_REF_PREFIX = "/api/v1/jobs/"

# 行状态（asset_daily.status）
ROW_STATUS_OK = "ok"
ROW_STATUS_BLOCKED = "blocked"
ROW_STATUS_DEGRADED = "degraded"
# 构建整体状态（asset_build_state.last_status / build.last_status）
BUILD_STATUS_OK = "ok"
BUILD_STATUS_DEGRADED = "degraded"
BUILD_STATUS_BLOCKED = "blocked"
# 构建模式（build.last_mode）
BUILD_MODE_FULL = "full"
BUILD_MODE_INCREMENTAL = "incremental"
BUILD_MODE_NOOP = "noop"
# build.state 判定值
STATE_MISSING = "missing"
STATE_CURRENT = "current"
STATE_STALE = "stale"
STATE_BLOCKED = "blocked"

# 统一原因文案（行级 / 全局 / 测试断言共用，避免漂移）。
NO_ANCHOR_REASON = "无现金余额锚点（无 cash_balance 行）"
FIFO_ERROR_REASON = "FIFO 数据异常（配股/送转等无可用持仓）"
OVERSELL_REASON = "超卖（卖出数量超过可用持仓），需人工补录成本"
MARKET_UNCOVERED_REASON = "行情未覆盖，按最近收盘估值"
STALE_QUOTE_REASON_PREFIX = "行情不是最新"
MISSING_PRICE_PREFIX = "缺行情数据"
# 缺行情补拉一次后仍未取到：给用户的最终提示（构建整体原因 + 行级原因后缀）。
MISSING_QUOTE_FINAL_REASON = "缺少行情数据，请联系技术支持解决"
MISSING_QUOTE_HINT = "，请联系技术支持解决"
# blocked 行原因列上限（String(256)）
_REASON_MAX = 256


@dataclass(slots=True)
class AssetPoint:
    """一行资产快照（标度整数；blocked 行为 DB 数值 0，API 层转 null）。"""

    id: str
    trade_date: date
    cash_units: int
    market_value_units: int
    total_assets_units: int
    holding_cost_units: int
    unrealized_pnl_units: int
    holding_count: int
    cashflow_units: int
    prev_total_assets_units: int | None
    daily_pnl_units: int | None
    daily_return_units: int | None
    status: str
    status_reason: str | None
    remark: str | None
    definition_version: str


@dataclass(slots=True)
class QuoteGapPlan:
    """`sync_asset_quotes` 检测结果：按标的的行情缺口区间（闭区间）。

    只由账单/持仓/`asset_build_state` 与 `market.daily_bar` 缓存覆盖求得，
    不做估值推演；`by_symbol` 只包含有缺口的标的，`benchmark_*` 是用户设置里的
    收益基准（基准行情键允许 `idx:` 前缀，单独走基准同步链路）。
    """

    mode: str
    window_from: date | None
    window_to: date | None
    by_symbol: dict[str, list[tuple[date, date]]] = field(default_factory=dict)
    benchmark_symbol: str | None = None
    benchmark_gaps: list[tuple[date, date]] = field(default_factory=list)

    @property
    def has_gaps(self) -> bool:
        return bool(self.by_symbol) or bool(self.benchmark_gaps)

    def summary(self) -> dict[str, list[list[str]]]:
        """JSON 友好摘要（job.result / 日志用）。"""
        return {
            symbol: [[start.isoformat(), end.isoformat()] for start, end in gaps]
            for symbol, gaps in sorted(self.by_symbol.items())
        }

    def benchmark_summary(self) -> dict[str, object] | None:
        if not self.benchmark_symbol:
            return None
        return {
            "symbol": self.benchmark_symbol,
            "gaps": [[start.isoformat(), end.isoformat()] for start, end in self.benchmark_gaps],
        }


@dataclass(slots=True)
class AssetBuildSummary:
    """一次构建/检查的结果摘要（worker job.result 出口）。"""

    mode: str
    rebuild_from: date | None
    built_through: date | None
    rows_written: int
    rows_total: int
    status: str
    assumption: str | None
    data_as_of: date | None
    # 认知策略 P0：同日持仓/暴露/快照摘要（job.result 透出，不扩 GET /jobs body）。
    holding_rows_written: int = 0
    exposure_rows_written: int = 0
    snapshot_rows_written: int = 0
    holdings_status: str | None = None
    sector_as_of: date | None = None


@dataclass(slots=True)
class AssetBuildState:
    """`GET /assets` 的 build 摘要块（state 判定 + 最近构建信息）。

    注意与 ORM `models.AssetBuildState` 同名：本类是**只读视图**（API 出口），
    持久化模型在应用层内以 `AssetBuildStateRow` 别名使用。
    """

    state: str
    last_status: str | None
    last_built_at: datetime | None
    last_built_through: date | None
    last_mode: str | None
    last_rebuild_from: date | None
    last_rows_written: int
    rows_count: int
    assumption: str | None
    status_reason: str | None
    has_new_market_data: bool
    definition_version: str
    # 本次构建读取的 market_data.as_of（页面顶层 data_as_of 血缘）；未构建为 None。
    data_as_of: date | None = None
    # 当日交易时段提示（`market_open` 未收盘 / `sync_pending` 已收盘但行情未同步）；
    # 非工作日或无需提示时为 None。只读展示，不参与 stale 判定。
    session_notice: str | None = None


@dataclass(slots=True)
class _DailyValuations:
    """逐日推演结果：窗口内待写行 + 全局阻断信息 + 缺行情标的的受影响区间。"""

    rows: list[dict[str, object]]
    global_blocked: bool
    global_reason: str | None
    # 缺行情（`blocked` 行）的标的 → (首个受影响日期, 最后一个受影响日期)。
    # 只有当日持仓非零且「当日及之前无任何收盘价」的标的才计入；空表示没有 blocked 行。
    missing_quotes: dict[str, tuple[date, date]]
    # 行情覆盖日当天「行情不是最新」的持仓标的 → 最近一根收盘日期；补拉区间为
    # 「最近收盘次日 ~ 构建 as_of」（as_of 由调用方传入，构建内定向补拉一次）。
    stale_quotes: dict[str, date] = field(default_factory=dict)
    # 上述标的的行级原因文案（代码 + 名称），用于构建后把 state 标 stale 并透出原因。
    stale_quote_reason: str | None = None
    # 认知策略 P0（T-CS-03/04）：同一次资产重放的副产物，与 asset_daily 同事务落库。
    holding_rows: list[dict[str, object]] = field(default_factory=list)
    exposure_rows: list[dict[str, object]] = field(default_factory=list)
    snapshot_rows: list[dict[str, object]] = field(default_factory=list)


def _asset_id(user_id: uuid.UUID, trade_date: date) -> str:
    """确定性主键：`ast_` + sha256(user_id|trade_date)[:32]。"""
    digest = hashlib.sha256(f"{user_id}|{trade_date.isoformat()}".encode()).hexdigest()
    return f"ast_{digest[:32]}"


def _ratio_units(pnl_units: int, prev_total_units: int) -> int:
    """日收益率（scale=8）：`pnl / prev_total`，Decimal + ROUND_HALF_UP（与 core nav 一致）。"""
    value = (Decimal(pnl_units) / Decimal(prev_total_units)).scaleb(8)
    return int(value.to_integral_value(rounding=ROUND_HALF_UP))


def _group_trades_by_date(trades: list[Trade]) -> dict[date, list[Trade]]:
    """按 trade_date 分组；trades 已按稳定序升序，组内顺序保持稳定序。"""
    grouped: dict[date, list[Trade]] = {}
    for trade in trades:
        grouped.setdefault(trade.trade_date, []).append(trade)
    return grouped


def _fingerprint(trades: list[Trade]) -> tuple[int, int, datetime | None]:
    """变更指纹 `(COUNT(*), SUM(version), MAX(updated_at))`，**含软删**。"""
    count = len(trades)
    version_sum = sum(trade.version for trade in trades)
    max_updated = max((trade.updated_at for trade in trades), default=None)
    return count, version_sum, max_updated


def _state_reason(last_status: str, *, fifo_error: bool, oversell: bool = False) -> str | None:
    """全局状态原因：全局 blocked 必有；FIFO 异常 / 超卖导致的整体 degraded 记录原因。"""
    if last_status == BUILD_STATUS_BLOCKED:
        return NO_ANCHOR_REASON
    if last_status != BUILD_STATUS_DEGRADED:
        return None
    reasons: list[str] = []
    if fifo_error:
        reasons.append(FIFO_ERROR_REASON)
    if oversell:
        reasons.append(OVERSELL_REASON)
    return "；".join(reasons) if reasons else None


def _row_status_reason(
    *,
    fifo_error: bool,
    uncovered: bool,
    oversell: bool = False,
    stale_quotes: str | None = None,
) -> str | None:
    """行级 degraded 原因（FIFO 异常 / 超卖 / 行情未覆盖 / 当日行情不是最新）。

    按成本估值的非行情持仓（债券、伪代码）与新股/可转债的认购成本兜底都视为正常估值，
    不产生 degraded，只在 remark 留痕。都不命中返回 NULL。
    """
    reasons: list[str] = []
    if fifo_error:
        reasons.append(FIFO_ERROR_REASON)
    if oversell:
        reasons.append(OVERSELL_REASON)
    if uncovered:
        reasons.append(MARKET_UNCOVERED_REASON)
    if stale_quotes:
        reasons.append(stale_quotes)
    return "；".join(reasons)[:_REASON_MAX] if reasons else None


def _stale_quote_symbols(
    holdings: dict[str, int],
    ladder: dict[str, list[tuple[date, int]]],
    trade_date: date,
) -> dict[str, date]:
    """覆盖日当天「最新行情不是当日」的持仓标的 → 最近一根收盘日期。

    仅对需行情的品种（A 股/场内基金）生效：有更早收盘说明可以估值（不阻断），
    但当日行情缺失（同步失败/上游晚发布），必须显式降级并尝试补拉。
    """
    stale: dict[str, date] = {}
    for symbol, qty in holdings.items():
        if qty == 0 or not needs_quote(symbol):
            continue
        entries = ladder.get(symbol) or []
        if entries and entries[-1][0] < trade_date:
            stale[symbol] = entries[-1][0]
    return stale


def _stale_quote_reason(
    stale: dict[str, date],
    names: dict[str, str],
) -> str | None:
    """行级原因文案：代码 + 名称（按代码排序）；无陈旧标的返回 None。"""
    if not stale:
        return None
    items = [
        f"{symbol} {names[symbol]}" if names.get(symbol) else symbol for symbol in sorted(stale)
    ]
    return f"{STALE_QUOTE_REASON_PREFIX}：{','.join(items)}"


def _with_missing_quote_hint(reason: str) -> str:
    """行级缺行情原因后追加最终提示（列宽 256 内；过长时截断标的清单而非提示本身）。"""
    return reason[: _REASON_MAX - len(MISSING_QUOTE_HINT)] + MISSING_QUOTE_HINT


def _cost_fallback_remark(symbols: list[str]) -> str | None:
    """按买入价估值的持仓（债券/伪代码）留痕；只写 remark，不改 status。"""
    if not symbols:
        return None
    return f"按买入价估值：{','.join(sorted(symbols))}"


def compute_daily_valuations(
    trades: list[Trade],
    *,
    user_id: uuid.UUID,
    start: date,
    end: date,
    rebuild_from: date,
    ladder: dict[str, list[tuple[date, int]]],
    market_causes: dict[str, str],
    as_of: date,
    prev_row: AssetDaily | None,
    fifo_error_codes: set[str],
    rebuilt_at: datetime,
    bond_alias: dict[str, str] | None = None,
    oversell_proceeds: dict[str, int] | None = None,
    quotes_pull_attempted: bool = False,
    rights: RightsResolution | None = None,
    industry: IndustryContext | None = None,
) -> _DailyValuations:
    """内存重放 `[start, end]`，为 `[rebuild_from, end]` 生成资产日行（纯计算，无 I/O）。

    逐日推演口径见设计 §5.3：现金（余额行覆盖优先）/ 持仓数量 / 含费成本 / 外部现金流 /
    逐标的 floor 市值；缺行情 → 该日 blocked（数值 0、prev/pnl/return NULL）；FIFO 异常、
    当日存在超卖或 `date > as_of` 且仍有持仓 → degraded（按最近收盘估值）。**周六/周日不写行**
    （A 股无交易），周末的外部现金流/超卖降级标记并入下一交易日；`prev_total` 取上一**已写
    工作日**的非 blocked 总资产，全量首行取期初现金锚点，增量首行用落库的 `prev_row`。
    持仓/成本键按 `bond_alias` 归一为上市代码（发债代码不请求行情，设计 D3）。
    货币基金（现金等价物，2.3）：不进持仓/成本/市值/行情，余额并入写库的 `cash_units`，
    `total_assets = 现金(含货基) + 持仓市值` 不变；申赎是现金内部转换，红利/再投计收益。

    `quotes_pull_attempted=True` 表示调用方已为缺行情标的补拉过行情（设计 §6.5）：仍
    blocked 的行在原因后追加「请联系技术支持解决」；受影响标的与日期区间由
    `missing_quotes` 返回，供调用方做**一次**定向补拉。
    """
    alias = bond_alias or {}
    # 行级原因要透出「代码 + 名称」：按规范化代码取最近一次非空证券名称。
    quote_names: dict[str, str] = {}
    # holdings/成本域统一稳定序（与仓储 SQL 同序；重复排序幂等）。
    trades = stable_order(trades)
    for trade in trades:
        name = (trade.security_name or "").strip()
        if trade.security_code and name:
            quote_names[canonical_code(alias, trade.security_code)] = name
    # 配股前置校验：零金额且无前置持仓的配股按 broker_action 处理（与 FIFO 同源）。
    rights = rights or RightsResolution(frozenset())
    # 新股待上市（认购缴款已入库、尚无行情）：按认购成本兜底估值，不阻断（设计 D11）。
    pending_codes = {canonical_code(alias, code) for code in new_stock_pending_codes(trades)}
    initial = _initial_cash(trades, start)
    if initial is None:
        return _DailyValuations(
            rows=[], global_blocked=True, global_reason=NO_ANCHOR_REASON, missing_quotes={}
        )
    initial_cash, _assumption = initial
    # 超卖部分的净卖款已随卖出流水进入现金余额；这里只把它从「收益」里剔除，
    # 不再并入期初（并入期初会让期初资产虚高，且超卖当日仍会虚增当日收益）。
    # 剔除只在日收益口径生效：`cashflow_units` 仍只记真实外部现金流，不把它标成资金划转。
    oversell_proceeds_by_trade = oversell_proceeds or {}
    # 货币基金 = 现金等价物：不进持仓/成本/市值/行情，余额并入现金列（2.3 口径）。
    fund_codes = money_fund_codes(trades)
    # 持仓/成本唯一重放（T-CS-02）：资产循环只消费逐笔 before/after，不再另写一套公式。
    replay_steps = {
        step.trade_id: step
        for step in PositionReplay(alias=alias, rights=rights, fund_codes=fund_codes).run(trades)
    }
    industry_resolver = industry.resolver if industry is not None else None
    sector_as_of = industry.sector_as_of if industry is not None else None
    classification_version = industry.classification_version if industry is not None else None
    holding_def_version = holding_definition_version(ASSET_DEFINITION_VERSION)
    # `weight_before` 取上一已写日的 exposure/holding 权重；blocked 日置空。
    prev_weights: dict[str, dict[str, int | None]] | None = None
    prev_exposure_status: str | None = None
    # 同名不同代码的货基合并成同一身份键共享持仓（与余额/超卖口径一致）。
    fund_identity = money_fund_identity(trades)
    fund_balances: dict[str, int] = dict(money_fund_balances(trades, before=start))
    initial_total = initial_cash + sum(fund_balances.values())

    by_date = _group_trades_by_date(trades)
    cash_units = initial_cash
    holdings: dict[str, int] = {}
    cost_basis: dict[str, int] = {}
    # 上一**已写入行**（跳过周末后即上一交易日）的非 blocked 总资产；
    # None 表示首日之前或上一行 blocked。
    prior_total: int | None = None
    rows: list[dict[str, object]] = []
    holding_rows: list[dict[str, object]] = []
    exposure_rows: list[dict[str, object]] = []
    snapshot_rows: list[dict[str, object]] = []
    missing_quotes: dict[str, tuple[date, date]] = {}
    stale_quote_map: dict[str, date] = {}
    stale_reason: str | None = None
    window_started = False
    # 周末不写行，但周末发生的资金划转仍需计入下一交易日的当日现金流。
    pending_cashflow = 0
    # 待剔除的超卖净卖款（周末顺延到下一交易日；只影响日收益，不进 cashflow 展示）。
    pending_oversell = 0
    # 周末/节假日顺延：未写行日期上的超卖合并到下一已写工作日的降级标记。
    pending_oversell_day = False

    cursor_date = start
    while cursor_date <= end:
        day_trades = by_date.get(cursor_date, [])
        cashflow_units = 0
        oversell_adjust = 0
        day_oversell = False
        day_cash_delta = 0
        balance_override: int | None = None

        for trade in day_trades:
            trade_category = rights.category(trade)
            code = trade.security_code
            if code and code in fund_codes:
                # 申赎金额照常进出券商现金，货基余额单独累计；两者之和即「现金余额」。
                # 红利发放/再投行金额为 0、以份额增加余额 → 计入收益（不进外部现金流）。
                # 余额按归并身份键累计：同名不同代码视为同一只货基共享持仓。
                fund_key = fund_identity.get(code, code)
                fund_balances[fund_key] = max(
                    0, fund_balances.get(fund_key, 0) + money_fund_value_units(trade)
                )
                day_cash_delta += trade.amount_units
                # 不成对/跨账户划转（如 [省心投]赎回确认）按外部现金流处理，
                # 只动券商现金、不动货基余额，避免与资金腿重复计入或虚增收益。
                if trade_category in CASHFLOW_CATEGORIES:
                    cashflow_units += trade.amount_units
                if is_cash_anchor(trade):
                    balance_override = int(trade.cash_balance_units or 0)
                continue
            if code:
                code = canonical_code(alias, code)  # 发债代码归并上市代码（设计 D3）
                # 持仓/成本唯一事实源：`PositionReplay` 已按 stable_order 推演完
                # before/after；此处只取当日成交后的数量与剩余成本（含超卖截断 0）。
                step = replay_steps.get(trade.id)
                if step is not None:
                    holdings[code] = step.quantity_after_units
                    cost_basis[code] = step.cost_after_units
            day_cash_delta += trade.amount_units
            if trade_category in CASHFLOW_CATEGORIES:
                cashflow_units += trade.amount_units
            # 超卖净卖款：卖款已在现金里，只从当日收益中剔除，不算外部现金流。
            if trade.id in oversell_proceeds_by_trade:
                day_oversell = True
                oversell_adjust += oversell_proceeds_by_trade[trade.id]
            if is_cash_anchor(trade):
                balance_override = int(trade.cash_balance_units or 0)

        if balance_override is not None:
            cash_units = balance_override
        else:
            cash_units += day_cash_delta
        pending_cashflow += cashflow_units
        pending_oversell += oversell_adjust
        pending_oversell_day = pending_oversell_day or day_oversell

        # 周六/周日不写资产行（A 股无交易，避免周末噪声行）；周末流水并入下一交易日。
        if cursor_date.weekday() >= 5:
            cursor_date += timedelta(days=1)
            continue

        # 逐标的估值（共享原语）：同时给出市值、收盘价与估值来源，供 holding/snapshot 复用。
        values, missing = position_values(
            holdings,
            ladder,
            cursor_date,
            cost_basis=cost_basis,
            new_stock_codes=pending_codes,
        )
        market_value_units = sum(item.market_value_units for item in values.values())
        cost_fallback = [symbol for symbol, item in values.items() if item.source == "cost"]
        # 债券/伪代码按买入价估值（含费成本）：不读行情、不阻断、不降级，只在 remark 留痕。
        nonzero_holdings = sum(1 for qty in holdings.values() if qty != 0)

        # blocked 判定优先：缺行情 → 该日硬阻断（数值 0，prev/pnl/return NULL）。
        if missing:
            reason = blocked_price_reason(MISSING_PRICE_PREFIX, missing, market_causes)[
                :_REASON_MAX
            ]
            if quotes_pull_attempted:
                # 已按标的集合补拉过一次仍缺：行级原因给出最终提示（构建级见 state reason）。
                reason = _with_missing_quote_hint(reason)
            for symbol in missing:
                first, last = missing_quotes.get(symbol, (cursor_date, cursor_date))
                missing_quotes[symbol] = (min(first, cursor_date), max(last, cursor_date))
            blocked_row = _blocked_row(
                user_id=user_id,
                trade_date=cursor_date,
                reason=reason,
                rebuilt_at=rebuilt_at,
            )
            if cursor_date >= rebuild_from:
                rows.append(blocked_row)
                # 窗口首行即 blocked：后续行 prev_total 必须为 NULL（链路在此断开）。
                window_started = True
            # exposure 镜像资产日期（含 blocked）；holding 不写行；snapshot 权重 null。
            projection = project_day(
                user_id=user_id,
                trade_date=cursor_date,
                rebuilt_at=rebuilt_at,
                status=ROW_STATUS_BLOCKED,
                status_reason=reason,
                asset_row=blocked_row,
                holdings=holdings,
                cost_basis=cost_basis,
                values={},
                day_trades=day_trades,
                steps=replay_steps,
                ladder=ladder,
                industry=industry_resolver,
                security_names=quote_names,
                sector_as_of=sector_as_of,
                classification_version=classification_version,
                data_as_of=as_of,
                holdings_built_through=end,
                asset_definition_version=ASSET_DEFINITION_VERSION,
                holding_def_version=holding_def_version,
                total_assets=0,
                equity_market_value=0,
                equity_cost=0,
                mapped_market_value=0,
                prev_weights=prev_weights,
                prev_exposure_status=prev_exposure_status,
            )
            if cursor_date >= rebuild_from:
                if projection.exposure_row is not None:
                    exposure_rows.append(projection.exposure_row)
                snapshot_rows.extend(projection.snapshot_rows)
            prev_weights = projection.weights_by_code
            prev_exposure_status = projection.exposure_status
            prior_total = None
            pending_cashflow = 0
            pending_oversell = 0
            pending_oversell_day = False
            cursor_date += timedelta(days=1)
            continue

        # 现金列 = 券商现金 + 货基余额（现金等价物），总资产恒等式不变。
        cash_total_units = cash_units + sum(fund_balances.values())
        total_assets_units = cash_total_units + market_value_units
        holding_cost_units = sum(
            cost for code, cost in cost_basis.items() if holdings.get(code, 0) != 0
        )
        unrealized_pnl_units = market_value_units - holding_cost_units
        uncovered = cursor_date > as_of and nonzero_holdings > 0
        # 估值末日（end）当天：个别标的当日 bar 缺失（同步失败/晚发布）时，虽可用更早
        # 收盘估值，但必须显式降级并尝试补拉，避免「最后一个估值日」静默按旧价。判据用
        # 估值末日而非行情覆盖日 as_of——当整个缓存落后于 end（as_of < end）时，只有以
        # end 为目标才能触发补拉，把行情补到最后一个需要写行的交易日。
        stale_today = (
            _stale_quote_symbols(holdings, ladder, cursor_date) if cursor_date == end else {}
        )
        stale_quotes = _stale_quote_reason(stale_today, quote_names) if not uncovered else None
        if stale_today:
            stale_quote_map.update(stale_today)
            # 未覆盖日已由「行情未覆盖」表达；逐标的陈旧文案只在已覆盖的末日展示，
            # 但陈旧标的一律进补拉集合（补拉成功可推进 as_of 覆盖该日）。
            if stale_quotes:
                stale_reason = stale_quotes
        # FIFO 异常只影响持有问题代码的那些天；对无 FIFO 问题代码持仓的其他天不降级。
        fifo_error_today = any(code in fifo_error_codes for code in holdings)
        # 超卖：当日有卖出数量超过可用持仓 → 该日降级并提示人工补录成本（修订后重算恢复）。
        oversell_today = pending_oversell_day
        status = (
            ROW_STATUS_DEGRADED
            if (fifo_error_today or oversell_today or uncovered or stale_quotes)
            else ROW_STATUS_OK
        )
        status_reason = (
            _row_status_reason(
                fifo_error=fifo_error_today,
                uncovered=uncovered,
                oversell=oversell_today,
                stale_quotes=stale_quotes,
            )
            if status == ROW_STATUS_DEGRADED
            else None
        )

        # prev_total：首行取期初锚点；否则取上一**已写入行**（周末已跳过；上一行 blocked → NULL）。
        # 增量窗口首行用落库的 prev_row（窗口外行不重写，但必须与旧行衔接）。
        effective_prev: int | None = None
        daily_pnl_units: int | None = None
        daily_return_units: int | None = None
        if cursor_date >= rebuild_from:
            if not window_started:
                effective_prev = prev_row_total(
                    prev_row, cursor_date, start, rebuild_from, initial_total
                )
                window_started = True
            else:
                effective_prev = prior_total
            daily_pnl_units = (
                None
                if effective_prev is None
                else total_assets_units - pending_cashflow - pending_oversell - effective_prev
            )
            daily_return_units = (
                None
                if effective_prev is None or effective_prev <= 0 or daily_pnl_units is None
                else _ratio_units(daily_pnl_units, effective_prev)
            )
        asset_row: dict[str, object] = {
            "id": _asset_id(user_id, cursor_date),
            "user_id": user_id,
            "trade_date": cursor_date,
            "cash_units": cash_total_units,
            "market_value_units": market_value_units,
            "total_assets_units": total_assets_units,
            "holding_cost_units": holding_cost_units,
            "unrealized_pnl_units": unrealized_pnl_units,
            "holding_count": nonzero_holdings,
            "cashflow_units": pending_cashflow,
            "prev_total_assets_units": effective_prev,
            "daily_pnl_units": daily_pnl_units,
            "daily_return_units": daily_return_units,
            "status": status,
            "status_reason": status_reason,
            "remark": _cost_fallback_remark(cost_fallback),
            "definition_version": ASSET_DEFINITION_VERSION,
            "rebuilt_at": rebuilt_at,
        }
        if cursor_date >= rebuild_from:
            rows.append(asset_row)

        # 同一次重放产出 holding / exposure / snapshot（权重分母复用当日 exposure）。
        equity_market_value = sum(
            item.market_value_units
            for code, item in values.items()
            if classify_symbol(code) == "stock"
        )
        equity_cost = sum(
            int(cost_basis.get(code, 0)) for code in values if classify_symbol(code) == "stock"
        )
        projection = project_day(
            user_id=user_id,
            trade_date=cursor_date,
            rebuilt_at=rebuilt_at,
            status=status,
            status_reason=status_reason,
            asset_row=asset_row,
            holdings=holdings,
            cost_basis=cost_basis,
            values=values,
            day_trades=day_trades,
            steps=replay_steps,
            ladder=ladder,
            industry=industry_resolver,
            security_names=quote_names,
            sector_as_of=sector_as_of,
            classification_version=classification_version,
            data_as_of=as_of,
            holdings_built_through=end,
            asset_definition_version=ASSET_DEFINITION_VERSION,
            holding_def_version=holding_def_version,
            total_assets=total_assets_units,
            equity_market_value=equity_market_value,
            equity_cost=equity_cost,
            mapped_market_value=0,
            prev_weights=prev_weights,
            prev_exposure_status=prev_exposure_status,
        )
        if cursor_date >= rebuild_from:
            holding_rows.extend(projection.holding_rows)
            if projection.exposure_row is not None:
                exposure_rows.append(projection.exposure_row)
            snapshot_rows.extend(projection.snapshot_rows)
        prev_weights = projection.weights_by_code
        prev_exposure_status = projection.exposure_status

        prior_total = total_assets_units
        pending_cashflow = 0
        pending_oversell = 0
        pending_oversell_day = False
        cursor_date += timedelta(days=1)

    return _DailyValuations(
        rows=rows,
        global_blocked=False,
        global_reason=None,
        missing_quotes=missing_quotes,
        stale_quotes=stale_quote_map,
        stale_quote_reason=stale_reason,
        holding_rows=holding_rows,
        exposure_rows=exposure_rows,
        snapshot_rows=snapshot_rows,
    )


def prev_row_total(
    prev_row: AssetDaily | None,
    trade_date: date,
    start: date,
    rebuild_from: date,
    initial_total: int,
) -> int | None:
    """窗口首行的 `prev_total`：全量取期初锚点，增量衔接窗口外上一已写行。

    周末不写行，因此窗口首行可能是 `rebuild_from` 之后的第一个工作日；
    全量（`rebuild_from <= start`）一律取期初锚点，增量取落库的 `prev_row`
    （上一行 blocked → NULL，链路断开）。
    """
    if rebuild_from <= start:
        return initial_total
    if trade_date >= rebuild_from:
        if prev_row is None or prev_row.status == ROW_STATUS_BLOCKED:
            return None
        return prev_row.total_assets_units
    return None


def _blocked_row(
    *, user_id: uuid.UUID, trade_date: date, reason: str, rebuilt_at: datetime
) -> dict[str, object]:
    """blocked 行：数值列全 0、prev/daily_pnl/daily_return NULL、reason 非空。"""
    return {
        "id": _asset_id(user_id, trade_date),
        "user_id": user_id,
        "trade_date": trade_date,
        "cash_units": 0,
        "market_value_units": 0,
        "total_assets_units": 0,
        "holding_cost_units": 0,
        "unrealized_pnl_units": 0,
        "holding_count": 0,
        "cashflow_units": 0,
        "prev_total_assets_units": None,
        "daily_pnl_units": None,
        "daily_return_units": None,
        "status": ROW_STATUS_BLOCKED,
        "status_reason": reason,
        "remark": None,
        "definition_version": ASSET_DEFINITION_VERSION,
        "rebuilt_at": rebuilt_at,
    }


async def _persist_state(
    repo: AssetRepository,
    user_id: uuid.UUID,
    *,
    existing: AssetBuildStateRow | None,
    fields: dict[str, object],
) -> None:
    """写入构建状态：无 state 插入（version=1），有 state 走 CAS（version+1）。"""
    if existing is None:
        await repo.insert_state(user_id=user_id, version=1, **fields)
    else:
        await repo.update_state_cas(user_id, expected_version=existing.version, **fields)


async def _reset_state(
    repo: AssetRepository,
    user_id: uuid.UUID,
    *,
    clock: Clock,
    count_all: int,
    version_sum: int,
    max_updated: datetime | None,
    last_status: str,
    start_date: date | None,
    status_reason: str | None,
) -> None:
    """reset_state 统一语义（设计 §5.2）：清空水位线/血缘/摘要，只保留当前指纹快照。"""
    existing = await repo.get_state(user_id)
    fields: dict[str, object] = {
        "start_date": start_date,
        "last_built_through": None,
        "last_built_at": clock.now(),
        "last_trade_updated_at": max_updated,
        "last_trade_count": count_all,
        "last_trade_version_sum": version_sum,
        "data_as_of": None,
        "assumption": None,
        "last_status": last_status,
        "last_fifo_error": False,
        "status_reason": status_reason,
        "last_mode": BUILD_MODE_FULL,
        "last_rebuild_from": None,
        "last_rows_written": 0,
        "definition_version": ASSET_DEFINITION_VERSION,
        "rows_count": 0,
        # 持仓/暴露/快照第二水位线（认知策略 P0）：重置时一并清空，避免旧行被误读。
        "holdings_definition_version": holding_definition_version(ASSET_DEFINITION_VERSION),
        "holdings_built_through": None,
        "holdings_status": ("blocked" if last_status == BUILD_STATUS_BLOCKED else "missing"),
        "holdings_status_reason": status_reason,
        "sector_as_of": None,
        "holding_rows_count": 0,
        "exposure_rows_count": 0,
        "snapshot_rows_count": 0,
    }
    await _persist_state(repo, user_id, existing=existing, fields=fields)


def _symbols(
    live: list[Trade],
    bond_alias: dict[str, str] | None = None,
    rights: RightsResolution | None = None,
) -> list[str]:
    """需要请求行情的持仓标的（`needs_quote`：A 股/场内基金）。

    债券与伪代码（A40006 等）不读行情、按买入价估值，因此不发起行情请求。发债代码
    归并为上市代码：行情请求只发 canonical 代码（申购代码无行情，设计 D3）。
    `rights` 提供配股有效分类：降级的零金额配股不产生持仓，也就不请求行情。
    """
    alias = bond_alias or {}
    rights = rights or RightsResolution(frozenset())
    fund_codes = money_fund_codes(live)
    return sorted(
        {
            canonical_code(alias, trade.security_code)
            for trade in live
            if trade.security_code
            and trade.security_code not in fund_codes
            and needs_quote(trade.security_code)
            and holding_delta(
                rights.category(trade), trade.quantity_units, amount_units=trade.amount_units
            )
            != 0
        }
    )


def latest_workday(day: date) -> date:
    """最近工作日（周六/周日回退到周五）；资产表周末不写行。

    构建终点、状态判定（本模块与 metrics 门禁）共用，保证「周末不判 stale」口径一致。
    """
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    return day


# A 股默认关闭时刻（Asia/Shanghai）和盘后数据就绪时刻。
# 生产值可被用户偏好 `market_session_prefs` 覆盖——调用方从 user model 读出后注入。
DEFAULT_DATA_READY_AFTER = DEFAULT_MARKET_SESSIONS["data_ready_after"]  # "16:30"


def _parse_hour_min(clock_str: str) -> tuple[int, int]:
    """`"16:30"` → (16, 30)；非法回退默认 (16, 30)。"""
    try:
        h, m = clock_str.split(":")
        hh, mm = int(h), int(m)
        if 0 <= hh <= 23 and 0 <= mm <= 59:
            return hh, mm
    except (AttributeError, ValueError):
        pass
    return 16, 30


DEFAULT_CLOSE_HOUR, _ = _parse_hour_min(DEFAULT_MARKET_SESSIONS["sessions"][-1]["close"])


async def _load_market_prefs(session: AsyncSession, user_id: uuid.UUID) -> tuple[int, str, bool]:
    """加载用户行情偏好并规整为 (close_hour, data_ready_after, session_notice_enabled)。

    优先读 user_setting.market_session_prefs；缺省回退 `DEFAULT_MARKET_SESSIONS`。
    被 `list_assets` / `get_asset_build_state` / 构建入口共用，避免每个调用方各自散查。
    """
    effective = await UserSettingRepository(session).get_effective(user_id)
    ms = effective.market_sessions
    # 从 sessions 末段 close 解析关闭时刻
    sessions = ms.get("sessions") if isinstance(ms, dict) else None
    close_hour = DEFAULT_CLOSE_HOUR
    if isinstance(sessions, list) and sessions:
        last = sessions[-1]
        if isinstance(last, dict):
            close, _ = _parse_hour_min(str(last.get("close", "15:00")))
            close_hour = close
    data_ready_after = (
        str(ms.get("data_ready_after", DEFAULT_DATA_READY_AFTER))
        if isinstance(ms, dict)
        else DEFAULT_DATA_READY_AFTER
    )
    enabled = ms.get("session_notice_enabled", True) if isinstance(ms, dict) else True
    return close_hour, data_ready_after, bool(enabled)


def valuation_end(
    clock: Clock,
    *,
    data_ready_after: str = DEFAULT_DATA_READY_AFTER,
) -> date:
    """资产表可估值的最近盘后就绪日。

    - 周末/节假日沿用「最近工作日」；
    - 工作日当前时间 < `data_ready_after`（默认 16:30）→ 前一工作日（当日盘后数据未就绪）；
    - ≥ `data_ready_after` → 当日。

    构建终点与 stale 判定（本模块与 metrics 门禁）共用本口径。
    """
    today = clock.today()
    end = latest_workday(today)
    close_h, close_m = _parse_hour_min(data_ready_after)
    now_sh = clock.now().astimezone(SHANGHAI)
    if end == today and (now_sh.hour, now_sh.minute) < (close_h, close_m):
        end = latest_workday(end - timedelta(days=1))
    return end


def _session_notice(
    clock: Clock,
    market_as_of: date | None,
    *,
    close_hour: int = DEFAULT_CLOSE_HOUR,
    data_ready_after: str = DEFAULT_DATA_READY_AFTER,
) -> str | None:
    """当日交易时段/数据就绪提示（只读展示，不参与判定）：

    - `market_open`：当日为工作日且未收盘——资产表不含当日数据；
    - `sync_pending`：当日为工作日、已收盘，但盘后数据未就绪（< data_ready_after）
      或行情未同步到当日——提示盘后稍等。
    """
    today = clock.today()
    if latest_workday(today) != today:
        return None
    now_sh = clock.now().astimezone(SHANGHAI)
    if now_sh.hour < close_hour:
        return "market_open"
    ready_h, ready_m = _parse_hour_min(data_ready_after)
    if (now_sh.hour, now_sh.minute) < (ready_h, ready_m):
        return "sync_pending"
    if market_as_of is None or market_as_of < today:
        return "sync_pending"
    return None


def align_to_trading_day(day: date, latest_bar_date: date | None) -> date:
    """把自然日对齐到 ≤ day 的最后一个交易日（纯函数，便于确定性单测）。

    `latest_bar_date` 为行情缓存（`market.daily_bar`）中 ≤ day 的最大交易日；
    空库/replay 无行情时回退 `latest_workday`（只剔除周末，不含法定节假日）。
    """
    return latest_bar_date if latest_bar_date is not None else latest_workday(day)


async def last_trading_day(session: AsyncSession, day: date) -> date:
    """≤ day 的最后一个交易日；判定源复用行情缓存的最大交易日，不新建日历。

    取 `market.daily_bar` 中 `trade_date <= day` 的最大值：该表只含真实交易日的
    收盘行，故最大值即交易日。数据尚未同步到 `day` 时返回更早的可用交易日
    （归因的板块时点取「可用」口径，偏保守）；表内无任何行时回退工作日判定。
    """
    latest = await session.scalar(
        select(func.max(DailyBar.trade_date)).where(DailyBar.trade_date <= day)
    )
    return align_to_trading_day(day, latest)


async def market_data_cutoff(session: AsyncSession, *, user_id: uuid.UUID, clock: Clock) -> date:
    """「最近已收盘且盘后数据就绪」的交易日（报告/期中口径共用）。

    先用 `valuation_end` 按用户行情偏好（`data_ready_after`，默认 16:30）把今天折到
    已收盘工作日（周末回退、盘前/盘中回退前一日），再用行情表最后收盘行对齐
    （节假日或未同步 → 更早的真实交易日）。
    """
    _, data_ready_after, _ = await _load_market_prefs(session, user_id)
    return await last_trading_day(session, valuation_end(clock, data_ready_after=data_ready_after))


async def _market_as_of(session: AsyncSession, market_data: MarketDataSource, clock: Clock) -> date:
    """行情覆盖日（构建与状态判定必须同口径，跨进程一致）。

    live+缓存模式（`CachedMarketDataSource`）的端口 `as_of` 是**进程内近似值**
    （未读过 bar 时退化为业务今天），API 与 worker 会得到不同结果；权威覆盖在
    `market.daily_bar` 的最大交易日。replay / 纯透传 live 没有本地缓存，直接用端口值。
    """
    if getattr(market_data, "get_cached_bars", None) is not None:
        latest = await session.scalar(
            select(func.max(DailyBar.trade_date)).where(DailyBar.trade_date <= clock.today())
        )
        if latest is not None:
            return latest
    return market_data.as_of


# 构建前置：行情缓存完全没有覆盖资产表窗口时，API-082 直接返回 200-失败（不入队）。
@dataclass(frozen=True)
class MarketDataMissing:
    """缺行情提示（reason / what_to_do 由 API 边界原样透出，前端零口径）。"""

    reason: str
    what_to_do: str


async def precheck_market_data(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    clock: Clock,
    market_data: MarketDataSource,
    data_ready_after: str | None = None,
) -> MarketDataMissing | None:
    """构建前置检查：行情缓存没有任何覆盖资产表窗口的交易日 → 返回缺行情提示。

    与 `build_assets` 的 `_market_as_of` 同源判定（`market.daily_bar` 最大交易日）：
    - 仅对 live+本地缓存端口生效；replay / 纯透传端口没有本地缓存，缺个别标的属于
      既有 blocked/degraded 行语义（设计 §4.1 AT-08），不在前置拦截；
    - 缓存全空/整段未覆盖时也不再拦：可补拉的行情源由前置独立 job `sync_asset_quotes`
      补拉一次（2026-12-30 设计），补拉后仍缺才以 blocked 行 + 最终提示表达；只有
      「有本地缓存却无法补拉」的端口保留前置拦截；
    - 无有效流水（构建=清空 + reset）或构建窗口为空（时钟回拨）→ 不算缺行情；
    - 缓存最新交易日 ≥ 窗口起点 → 可建（个别日期/标的缺行情仍走既有降级语义）。

    `data_ready_after` 从用户偏好读取后注入；缺省用 `DEFAULT_DATA_READY_AFTER`。
    """
    if getattr(market_data, "get_cached_bars", None) is None:
        return None
    if isinstance(market_data, SyncableMarketSource):
        # 前置 `sync_asset_quotes` 会按账单涉及的证券/日期区间补齐缺口，不再判成 doomed job。
        return None
    repo = AssetRepository(session)
    trades_all = await repo.load_trades_including_deleted(user_id)
    live = [trade for trade in trades_all if trade.deleted_at is None]
    if not live:
        return None
    start = min(trade.trade_date for trade in live)
    if data_ready_after is None:
        _, data_ready_after, _ = await _load_market_prefs(session, user_id)
    end = valuation_end(clock, data_ready_after=data_ready_after)
    if end < start:
        return None
    latest = await session.scalar(
        select(func.max(DailyBar.trade_date)).where(DailyBar.trade_date <= clock.today())
    )
    if latest is not None and latest >= start:
        return None
    coverage = (
        f"最新交易日 {latest.isoformat()}" if latest is not None else "没有任何已同步的交易日"
    )
    return MarketDataMissing(
        reason=(
            f"缺少行情数据：本地行情缓存{coverage}，未覆盖资产表窗口 "
            f"{start.isoformat()}~{end.isoformat()}，本次构建未执行。"
        ),
        what_to_do=MISSING_QUOTE_FINAL_REASON,
    )


def _merge_gap_intervals(gaps: list[tuple[date, date]]) -> list[tuple[date, date]]:
    """合并重叠/相邻的缺口区间（闭区间）。"""
    if not gaps:
        return []
    ordered = sorted(gaps)
    merged: list[tuple[date, date]] = [ordered[0]]
    for start, end in ordered[1:]:
        prev_start, prev_end = merged[-1]
        if start <= prev_end + timedelta(days=1):
            merged[-1] = (prev_start, max(prev_end, end))
        else:
            merged.append((start, end))
    return merged


def _missing_calendar_intervals(
    calendar: list[date],
    cached: set[date],
    *,
    pull_from: date,
    end: date,
) -> list[tuple[date, date]]:
    """按交易日历求 `[pull_from, end]` 内缺失的连续交易日段。"""
    intervals: list[tuple[date, date]] = []
    run_start: date | None = None
    run_last: date | None = None
    for day in calendar:
        if day < pull_from or day > end:
            continue
        if day in cached:
            if run_start is not None and run_last is not None:
                intervals.append((run_start, run_last))
            run_start = None
            run_last = None
            continue
        if run_start is None:
            run_start = day
        run_last = day
    if run_start is not None and run_last is not None:
        intervals.append((run_start, run_last))
    return intervals


def _weekday_span(start: date, end: date) -> tuple[date, date] | None:
    """把持仓区间收敛到资产表实际写行的周一~周五；无工作日返回 None。"""
    while start.weekday() >= 5:
        start += timedelta(days=1)
    while end.weekday() >= 5:
        end -= timedelta(days=1)
    return (start, end) if start <= end else None


def _quote_holding_intervals(
    live: list[Trade],
    *,
    window_from: date,
    end: date,
    bond_alias: dict[str, str],
    fund_codes: frozenset[str],
    rights: RightsResolution,
) -> dict[str, list[tuple[date, date]]]:
    """按买卖数量推演每只证券需要行情的持仓区间（纯计算，不估值/不读行情）。

    口径与 `build_assets` 持仓重放同源（`PositionReplay`）：买入/送转/配股/新股中签
    加数量，卖出减数量，超卖截断到 0；清仓（买后数量归 0）当日资产表按 qty=0 跳过
    估值，需求区间止于清仓前最后一个工作日，清仓之后不再计入补拉区间；再次买入则
    另起一段持仓区间。区间按目标窗口 `[window_from, end]` 裁剪（auto 增量窗口起点
    已持仓的标的自动从 `window_from` 起算）。
    """
    open_from: dict[str, date] = {}
    raw: dict[str, list[tuple[date, date]]] = {}
    for step in PositionReplay(alias=bond_alias, rights=rights, fund_codes=fund_codes).run(live):
        symbol = step.security_code
        if not symbol or not needs_quote(symbol):
            continue
        if step.quantity_after_units > 0:
            open_from.setdefault(symbol, step.trade_date)
            continue
        started = open_from.pop(symbol, None)
        if started is not None:
            raw.setdefault(symbol, []).append((started, step.trade_date - timedelta(days=1)))
    for symbol, started in open_from.items():
        raw.setdefault(symbol, []).append((started, end))

    intervals: dict[str, list[tuple[date, date]]] = {}
    for symbol, segments in raw.items():
        clipped: list[tuple[date, date]] = []
        for segment_start, segment_end in segments:
            span = _weekday_span(max(segment_start, window_from), min(segment_end, end))
            if span is not None:
                clipped.append(span)
        if clipped:
            intervals[symbol] = clipped
    return intervals


def _symbol_quote_gaps(
    *,
    calendar: list[date],
    calendar_set: set[date],
    cached_sorted: list[date],
    cached: set[date],
    intervals: list[tuple[date, date]],
) -> list[tuple[date, date]]:
    """按持仓区间求单只证券的行情缺口（区间外尤其是清仓后不再要求覆盖）。"""
    gaps: list[tuple[date, date]] = []
    for first_needed, last_needed in intervals:
        pull_from = first_needed - PRICE_LOOKBACK
        prior_index = bisect.bisect_right(cached_sorted, first_needed)
        prior_last = cached_sorted[prior_index - 1] if prior_index > 0 else None
        if prior_last is None or prior_last < pull_from:
            # 需求起点之前（含回溯窗）没有任何收盘价 → 该持有区间整段补拉。
            gaps.append((pull_from, last_needed))
            continue
        gaps.extend(
            _missing_calendar_intervals(calendar, cached, pull_from=first_needed, end=last_needed)
        )
        last_index = bisect.bisect_right(cached_sorted, last_needed)
        last_before_end = cached_sorted[last_index - 1] if last_index > 0 else None
        if (
            last_needed not in cached
            and (last_before_end is None or last_before_end < last_needed)
            and (not calendar or last_needed in calendar_set or calendar[-1] < last_needed)
        ):
            gap_start = (
                max(pull_from, last_before_end + timedelta(days=1))
                if last_before_end is not None
                else pull_from
            )
            gaps.append((gap_start, last_needed))
    return gaps


async def _detect_benchmark_quote_gaps(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    clock: Clock,
    start: date,
    end: date,
    watch_symbols: list[str],
) -> tuple[str | None, list[tuple[date, date]]]:
    """检测用户设置里的收益基准在 `[start, end]` 的行情缺口（只读缓存）。

    基准行情键可能是 `idx:000300` 这类指数键，不能混进 `by_symbol`（个股同步走
    `validate_symbols`），因此单独返回并交给 `sync_benchmark_bars`。
    """
    ref = await resolve_benchmark(session, user_id, clock=clock)
    if ref.status == "not_found":
        return None, []
    symbol = ref.bar_symbol
    query_from = start - PRICE_LOOKBACK
    cached = set(
        await session.scalars(
            select(DailyBar.trade_date).where(
                DailyBar.adjust == "",
                DailyBar.symbol == symbol,
                DailyBar.trade_date >= query_from,
                DailyBar.trade_date <= end,
            )
        )
    )
    calendar_symbols = list({QUOTE_CALENDAR_SYMBOL, *watch_symbols})
    calendar_values = await session.scalars(
        select(DailyBar.trade_date)
        .where(
            DailyBar.adjust == "",
            DailyBar.symbol.in_(calendar_symbols),
            DailyBar.trade_date >= query_from,
            DailyBar.trade_date <= end,
        )
        .distinct()
    )
    calendar = sorted(set(calendar_values) | cached)
    gaps = _symbol_quote_gaps(
        calendar=calendar,
        calendar_set=set(calendar),
        cached_sorted=sorted(cached),
        cached=cached,
        intervals=[(start, end)],
    )
    merged = _merge_gap_intervals(
        [(gap_start, gap_end) for gap_start, gap_end in gaps if gap_start <= gap_end]
    )
    return symbol, merged


async def detect_asset_quote_gaps(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    clock: Clock,
    mode: str,
) -> QuoteGapPlan:
    """`sync_asset_quotes` 检测阶段：目标日期区间 → 持仓区间 → 缓存覆盖求缺口。

    持仓区间由账单买卖数量经 `PositionReplay` 推演（与估值同源，不调用
    `compute_daily_valuations` / `load_prices`，不读行情）；清仓后不再计入需求区间，
    只按实际持仓区间求缺口。
    """
    if mode not in {"auto", "full"}:
        raise ApiError(ErrorCode.VALIDATION_ERROR, detail=f"未知构建模式: {mode}")
    repo = AssetRepository(session)
    _, data_ready_after, _ = await _load_market_prefs(session, user_id)
    trades_all = await repo.load_trades_including_deleted(user_id)
    live = [trade for trade in trades_all if trade.deleted_at is None]
    end = valuation_end(clock, data_ready_after=data_ready_after)
    if not live:
        return QuoteGapPlan(mode=mode, window_from=None, window_to=None)
    start = min(trade.trade_date for trade in live)
    if end < start:
        return QuoteGapPlan(mode=mode, window_from=None, window_to=None)

    count_all, version_sum, max_updated = _fingerprint(trades_all)
    state = await repo.get_state(user_id)

    # ── 1) 目标日期区间（与 build_assets 增量判定同源；不涉及估值计算）──
    full = (
        mode == "full"
        or state is None
        or state.definition_version != ASSET_DEFINITION_VERSION
        or state.last_built_through is None
        or start != state.start_date
        or end < state.last_built_through
    )
    if not full and state is not None and await repo.has_blocked_rows(user_id):
        full = True
    if not full and state is not None:
        latest_bar = await session.scalar(
            select(func.max(DailyBar.trade_date)).where(DailyBar.trade_date <= clock.today())
        )
        market_changed = state.data_as_of != latest_bar
        if market_changed and (
            state.data_as_of is None or (end - state.data_as_of).days > SAFETY_DAYS - 1
        ):
            full = True
    dirty_date: date | None = None
    if not full and state is not None:
        fingerprint_changed = (count_all, version_sum, max_updated) != (
            state.last_trade_count,
            state.last_trade_version_sum,
            state.last_trade_updated_at,
        )
        if fingerprint_changed:
            watermark = state.last_trade_updated_at
            if watermark is None:
                full = True
            else:
                dirty_rows = await repo.dirty_trades(
                    user_id, since_updated_at=watermark - WATERMARK_OVERLAP
                )
                if any(trade.version > 1 for trade in dirty_rows) or not dirty_rows:
                    full = True
                else:
                    dirty_date = min(trade.trade_date for trade in dirty_rows)
    rebuild_from = start
    if not full and state is not None:
        last = state.last_built_through
        assert last is not None
        rebuild_from = max(
            start, min(last + timedelta(days=1), end - timedelta(days=SAFETY_DAYS - 1))
        )
        if dirty_date is not None:
            rebuild_from = min(rebuild_from, dirty_date)
        first_balance_date = min(
            (trade.trade_date for trade in live if is_cash_balance(trade)), default=None
        )
        if (
            first_balance_date is not None
            and start < first_balance_date
            and rebuild_from <= first_balance_date
        ):
            full = True
        elif rebuild_from > start:
            prev_row = await repo.latest(
                user_id,
                definition_version=ASSET_DEFINITION_VERSION,
                on_or_before=rebuild_from - timedelta(days=1),
            )
            if prev_row is None:
                full = True
    window_from = start if full else rebuild_from

    # ── 2) 按买卖数量推演各证券需行情的持仓区间（清仓后不再计入）──
    bond_alias, _ = build_bond_alias((trade.security_code, trade.security_name) for trade in live)
    fund_codes = money_fund_codes(live)
    rights = rights_resolution(live, bond_alias=bond_alias)
    hold_intervals = _quote_holding_intervals(
        live,
        window_from=window_from,
        end=end,
        bond_alias=bond_alias,
        fund_codes=fund_codes,
        rights=rights,
    )
    benchmark_symbol, benchmark_gaps = await _detect_benchmark_quote_gaps(
        session,
        user_id=user_id,
        clock=clock,
        start=start,
        end=end,
        watch_symbols=sorted(hold_intervals),
    )
    if not hold_intervals:
        return QuoteGapPlan(
            mode=mode,
            window_from=window_from,
            window_to=end,
            benchmark_symbol=benchmark_symbol,
            benchmark_gaps=benchmark_gaps,
        )

    # ── 3) 查缓存覆盖并求补拉区间 ────────────────────────────────
    query_from = (
        min(segment[0] for segments in hold_intervals.values() for segment in segments)
        - PRICE_LOOKBACK
    )
    cached: dict[str, set[date]] = {symbol: set() for symbol in hold_intervals}
    rows = await session.execute(
        select(DailyBar.symbol, DailyBar.trade_date).where(
            DailyBar.adjust == "",
            DailyBar.symbol.in_(list(hold_intervals)),
            DailyBar.trade_date >= query_from,
            DailyBar.trade_date <= end,
        )
    )
    for symbol, trade_date in rows:
        if symbol in cached:
            cached[symbol].add(trade_date)
    calendar_values = await session.scalars(
        select(DailyBar.trade_date)
        .where(
            DailyBar.adjust == "",
            DailyBar.symbol == QUOTE_CALENDAR_SYMBOL,
            DailyBar.trade_date >= query_from,
            DailyBar.trade_date <= end,
        )
        .distinct()
    )
    calendar = sorted(
        set(calendar_values) | {trade_date for dates in cached.values() for trade_date in dates}
    )
    calendar_set = set(calendar)

    by_symbol: dict[str, list[tuple[date, date]]] = {}
    for symbol, intervals in sorted(hold_intervals.items()):
        gaps = _symbol_quote_gaps(
            calendar=calendar,
            calendar_set=calendar_set,
            cached_sorted=sorted(cached[symbol]),
            cached=cached[symbol],
            intervals=intervals,
        )
        merged = _merge_gap_intervals([(s, e) for s, e in gaps if s <= e])
        if merged:
            by_symbol[symbol] = merged
    return QuoteGapPlan(
        mode=mode,
        window_from=window_from,
        window_to=end,
        by_symbol=by_symbol,
        benchmark_symbol=benchmark_symbol,
        benchmark_gaps=benchmark_gaps,
    )


async def pull_quote_gaps(
    market_data: SyncableMarketSource,
    plan: QuoteGapPlan,
) -> tuple[tuple[str, ...], tuple[str, ...], bool]:
    """按缺口计划整批补拉一次，返回 (尝试标的, 失败标的, 是否阶段超时)。

    证券走 `sync_daily_bars`；用户设置里的基准（可能带 `idx:` 前缀）走
    `sync_benchmark_bars`。整批/单标的失败/阶段超时只记录日志，不抛错。
    """
    targets = sorted(plan.by_symbol)
    bench_symbols = [plan.benchmark_symbol] if plan.benchmark_symbol and plan.benchmark_gaps else []
    sync_benchmark = getattr(market_data, "sync_benchmark_bars", None)
    if not callable(sync_benchmark):
        bench_symbols = []
    if not targets and not bench_symbols:
        return (), (), False

    def _span(gaps: list[tuple[date, date]]) -> tuple[date, date]:
        return min(start for start, _ in gaps), max(end for _, end in gaps)

    failed: list[str] = []
    try:
        async with asyncio.timeout(PULL_TIMEOUT_SECONDS):
            if targets:
                pull_start, pull_end = _span(
                    [gap for gaps in plan.by_symbol.values() for gap in gaps]
                )
                try:
                    _bars, symbol_failed = await market_data.sync_daily_bars(
                        targets, pull_start, pull_end
                    )
                except Exception as exc:
                    log.warning(
                        "assets.quotes_pull_failed",
                        symbols=len(targets),
                        start=pull_start.isoformat(),
                        end=pull_end.isoformat(),
                        error=f"{type(exc).__name__}: {exc}",
                    )
                    symbol_failed = tuple(targets)
                log.info(
                    "assets.quotes_pull",
                    symbols=len(targets),
                    failed=list(symbol_failed),
                    start=pull_start.isoformat(),
                    end=pull_end.isoformat(),
                )
                failed.extend(symbol_failed)
            if bench_symbols:
                assert callable(sync_benchmark)
                bench_start, bench_end = _span(plan.benchmark_gaps)
                try:
                    _bars, bench_failed = await sync_benchmark(
                        bench_symbols, bench_start, bench_end
                    )
                except Exception as exc:
                    log.warning(
                        "assets.benchmark_pull_failed",
                        symbols=len(bench_symbols),
                        start=bench_start.isoformat(),
                        end=bench_end.isoformat(),
                        error=f"{type(exc).__name__}: {exc}",
                    )
                    bench_failed = tuple(bench_symbols)
                log.info(
                    "assets.benchmark_pull",
                    symbols=len(bench_symbols),
                    failed=list(bench_failed),
                    start=bench_start.isoformat(),
                    end=bench_end.isoformat(),
                )
                failed.extend(bench_failed)
    except TimeoutError:
        log.warning(
            "assets.quotes_pull_timeout",
            symbols=len(targets) + len(bench_symbols),
        )
        attempted = tuple(targets) + tuple(bench_symbols)
        pending = [symbol for symbol in attempted if symbol not in failed]
        pulled_list = list(attempted)
        failed_list = [*failed, *pending]
        return tuple(pulled_list), tuple(failed_list), True

    pulled = tuple(targets) + tuple(bench_symbols)
    return pulled, tuple(failed), False


async def _enqueue_asset_follow_up(
    queue: JobQueue,
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    follow_up: str,
    params: dict[str, Any],
    quotes_pull_attempted: bool,
    exclude_job_id: str,
) -> str:
    """链式入队后续构建 job（并发配额排除当前补拉 job 自身）。"""
    if follow_up == "build_assets":
        mode = str(params.get("mode") or "auto")
        job_id, _reused = await queue.enqueue(
            session,
            kind="build_assets",
            user_id=user_id,
            scope_key=f"{user_id}:assets",
            params={"mode": mode, "quotes_pull_attempted": quotes_pull_attempted},
            exclude_job_id=exclude_job_id,
        )
        return job_id
    if follow_up == "rebuild_period":
        period = str(params.get("period") or "")
        if not period:
            raise ApiError(
                ErrorCode.INVALID_PERIOD,
                detail="rebuild_period 需要 period(YYYY-MM / YYYY / YYYY-MM-DD..YYYY-MM-DD)",
            )
        follow_params: dict[str, Any] = {
            "period": period,
            "include_exploratory": bool(params.get("include_exploratory", False)),
            "rf_annual": str(params.get("rf_annual") or "0.015"),
            "quotes_pull_attempted": quotes_pull_attempted,
        }
        report_id = str(params.get("report_id") or "")
        report_type = str(params.get("report_type") or "")
        if report_id or report_type:
            if not report_id or report_type not in {"monthly", "annual"}:
                raise ApiError(
                    ErrorCode.VALIDATION_ERROR,
                    detail="报告前置链需要 report_id 与合法的 report_type",
                )
            # 报告链：补拉 → rebuild_period → report_generate，透传报告元数据。
            follow_params["follow_up"] = "report_generate"
            follow_params["report_id"] = report_id
            follow_params["report_type"] = report_type
            follow_params["trigger"] = str(params.get("trigger") or "manual")
        job_id, _reused = await queue.enqueue(
            session,
            kind="rebuild_period",
            user_id=user_id,
            scope_key=f"{user_id}:period:{period}",
            params=follow_params,
            exclude_job_id=exclude_job_id,
        )
        return job_id
    raise ApiError(ErrorCode.VALIDATION_ERROR, detail=f"未知后续任务: {follow_up or '(空)'}")


async def sync_asset_quotes_job(
    queue: JobQueue,
    db: Database,
    job: dict[str, Any],
    clock: Clock,
    market_data: MarketDataSource,
) -> dict[str, Any]:
    """无状态 handler：detecting → 取消检查 → pulling → 取消检查 → chaining。

    三段事务边界：短读事务检测 → 无事务网络补拉 → 短事务入队后续 job + finish 本 job。
    """
    user_id = uuid.UUID(str(job["user_id"]))
    job_id = str(job["id"])
    params: dict[str, Any] = dict(job.get("params") or {})
    mode = str(params.get("mode") or "auto")
    follow_up = str(params.get("follow_up") or "")
    if follow_up not in {"build_assets", "rebuild_period"}:
        raise ApiError(ErrorCode.VALIDATION_ERROR, detail=f"未知后续任务: {follow_up or '(空)'}")

    await queue.progress_committed(user_id, job_id, percent=10, stage="detecting")
    async with db.tenant_tx(user_id) as session:
        plan = await detect_asset_quote_gaps(session, user_id=user_id, clock=clock, mode=mode)

    # 取消检查点（detecting 后）：取消 → finish CANCELLED，不补拉、不投递后续。
    async with db.tenant_tx(user_id) as session:
        if await queue.is_cancel_requested(session, job_id):
            await queue.finish(
                session,
                job_id,
                status=JobStatus.CANCELLED,
                result={"cancelled": True, "gaps": plan.summary()},
            )
            return {"job_id": job_id, "cancelled": True}

    pulled: tuple[str, ...] = ()
    failed: tuple[str, ...] = ()
    timed_out = False
    pull_attempted = plan.has_gaps and isinstance(market_data, SyncableMarketSource)
    if pull_attempted:
        assert isinstance(market_data, SyncableMarketSource)
        await queue.progress_committed(user_id, job_id, percent=40, stage="pulling")
        pulled, failed, timed_out = await pull_quote_gaps(market_data, plan)

    await queue.progress_committed(user_id, job_id, percent=80, stage="chaining")
    async with db.tenant_tx(user_id) as session:
        if await queue.is_cancel_requested(session, job_id):
            await queue.finish(
                session,
                job_id,
                status=JobStatus.CANCELLED,
                result={
                    "cancelled": True,
                    "quotes_pull_attempted": pull_attempted,
                    "pulled": list(pulled),
                    "failed": list(failed),
                    "gaps": plan.summary(),
                },
            )
            return {"job_id": job_id, "cancelled": True}
        next_job_id = await _enqueue_asset_follow_up(
            queue,
            session,
            user_id=user_id,
            follow_up=follow_up,
            params=params,
            quotes_pull_attempted=pull_attempted,
            exclude_job_id=job_id,
        )
        payload: dict[str, Any] = {
            "mode": mode,
            "follow_up": follow_up,
            "next_job_id": next_job_id,
            "window_from": _jsonable(plan.window_from),
            "window_to": _jsonable(plan.window_to),
            "quotes_pull_attempted": pull_attempted,
            "pulled": list(pulled),
            "failed": list(failed),
            "timed_out": timed_out,
            "gaps": plan.summary(),
            "benchmark": plan.benchmark_summary(),
        }
        await queue.finish(
            session,
            job_id,
            status=JobStatus.SUCCEEDED,
            result=payload,
            result_ref=f"{JOB_RESULT_REF_PREFIX}{next_job_id}",
        )
    return {"job_id": job_id, **payload}


async def acquire_assets_lock(session: AsyncSession, user_id: uuid.UUID) -> bool:
    """事务级 advisory lock `{user}:assets`（API-082/083 assets 阶段/API-134 共用）。

    返回 False 表示同一用户已有资产构建在跑：worker handler 抛出
    `JOB_ALREADY_RUNNING` 后按可重试任务失败处理，不伪装 HTTP 409。
    """
    return bool(
        await session.scalar(
            text("select pg_try_advisory_xact_lock(hashtextextended(:key, 0))"),
            {"key": f"{user_id}:assets"},
        )
    )


async def _clear_derived(session: AsyncSession, user_id: uuid.UUID) -> None:
    """资产整体清空（无流水/时钟回拨/全局 blocked）时同步清空持仓派生表。"""
    await HoldingDailyRepository(session).delete_all(user_id)
    await PortfolioExposureRepository(session).delete_all(user_id)
    await TradePositionSnapshotRepository(session).delete_all(user_id)


async def build_assets(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    clock: Clock,
    market_data: MarketDataSource,
    mode: str = "auto",
    quotes_pull_attempted: bool = False,
) -> AssetBuildSummary:
    """构建/增量更新该用户资产表；事务由调用方持有（不 commit / rollback）。

    `mode="full"` 强制全量；`"auto"` 按指纹 + 水位线 + 安全窗增量（无变化 → no-op）。
    行情补拉由前置独立 job `sync_asset_quotes` 完成，本函数**不检测/不补拉行情**；
    `quotes_pull_attempted` 仅用于缺行情的最终提示文案。
    """
    if mode not in {"auto", "full"}:
        raise ApiError(ErrorCode.VALIDATION_ERROR, detail=f"未知构建模式: {mode}")
    # 唯一写入者单飞：事务级 advisory lock（跨 kind 运行期冲突 → 可重试任务失败）。
    if not await acquire_assets_lock(session, user_id):
        raise ApiError(
            ErrorCode.JOB_ALREADY_RUNNING,
            detail="该用户的资产构建正在执行，请稍后重试",
        )
    repo = AssetRepository(session)
    state = await repo.get_state(user_id)
    # 偏好只查一次：data_ready_after 控制 valuation_end 口径，close_hour / notice_enabled
    # 构建内不直接用（那是展示层），但加载成本极低也一并取，便于后续扩展。
    _, data_ready_after, _ = await _load_market_prefs(session, user_id)
    trades_all = await repo.load_trades_including_deleted(user_id)
    live = [trade for trade in trades_all if trade.deleted_at is None]
    count_all, version_sum, max_updated = _fingerprint(trades_all)

    # 1) 无有效流水：清空行 + reset state（无数据也是 ok）。
    if not live:
        await repo.delete_all(user_id)
        await _clear_derived(session, user_id)
        await _reset_state(
            repo,
            user_id,
            clock=clock,
            count_all=count_all,
            version_sum=version_sum,
            max_updated=max_updated,
            last_status=BUILD_STATUS_OK,
            start_date=None,
            status_reason=None,
        )
        return AssetBuildSummary(
            mode=BUILD_MODE_FULL,
            rebuild_from=None,
            built_through=None,
            rows_written=0,
            rows_total=0,
            status=BUILD_STATUS_OK,
            assumption=None,
            data_as_of=None,
            holdings_status="missing",
        )

    start = min(trade.trade_date for trade in live)
    # 资产表只在已收盘的工作日写行（设计 §5.3 + 收盘口径）：末行日期对齐到最近
    # 已收盘工作日——周末/未收盘当日不写行，避免水位线停在没有收盘行情的日期。
    end = valuation_end(clock, data_ready_after=data_ready_after)

    # 可转债发债→上市代码别名（设计 D3）：回合/持仓/行情请求统一用 canonical 代码。
    bond_alias, bond_alias_unresolved = build_bond_alias(
        (trade.security_code, trade.security_name) for trade in live
    )
    if bond_alias_unresolved:
        log.warning(
            "assets.bond_alias_unresolved",
            user_id=str(user_id),
            codes=bond_alias_unresolved,
        )

    # 行业 PIT：一次预加载目录 + SCD2 区间 + sector_sync_state.as_of（逐日不查库）。
    industry_symbols = sorted(
        {
            canonical_code(bond_alias, trade.security_code)
            for trade in live
            if trade.security_code
            and classify_symbol(canonical_code(bond_alias, trade.security_code)) == "stock"
        }
    )
    industry = await load_industry_context(session, symbols=industry_symbols)

    # 2) 未来流水 / 时钟回拨：清空并 reset（不出现负 rows_count）。
    if end < start:
        await repo.delete_all(user_id)
        await _clear_derived(session, user_id)
        await _reset_state(
            repo,
            user_id,
            clock=clock,
            count_all=count_all,
            version_sum=version_sum,
            max_updated=max_updated,
            last_status=BUILD_STATUS_OK,
            start_date=None,
            status_reason=None,
        )
        return AssetBuildSummary(
            mode=BUILD_MODE_FULL,
            rebuild_from=None,
            built_through=None,
            rows_written=0,
            rows_total=0,
            status=BUILD_STATUS_OK,
            assumption=None,
            data_as_of=None,
            holdings_status="missing",
        )

    # 配股前置校验（2.4）：零金额且此前无持仓的配股按 broker_action 处理。
    # FIFO/回合、资产表、净值、归因共用同一判定结果，避免各层各自过滤。
    rights = rights_resolution(live, bond_alias=bond_alias)
    fifo_result = build_rounds(trades_to_events(live, bond_alias=bond_alias))
    # 超卖：卖款视同资金划转（计现金、不计收益），行级标 degraded 提供人工修订入口；
    # 它不再算「FIFO 异常」——其它 FIFO 数据异常（配股/送转无持仓等）语义不变。
    fifo_error_codes: set[str] = {
        e.security_code for e in fifo_result.data_errors if e.kind != "oversell"
    }
    fifo_error_now = bool(fifo_error_codes)
    oversell_now = any(e.kind == "oversell" for e in fifo_result.data_errors)
    market_as_of = await _market_as_of(session, market_data, clock)
    market_changed = state is not None and state.data_as_of != market_as_of
    # blocked 行是「缺行情占位行」，非终态：其分布可能覆盖历史任意日期，增量 45 天
    # 窗口无法保证全部重算；且行情补齐可能只补到已被全局 market_as_of 覆盖的日期
    # （market_as_of 不变 → 看起来无变化）。因此只要表里还有 blocked 行，就必须全量重建。
    had_blocked = state is not None and await repo.has_blocked_rows(user_id)
    # 上一次构建在 data_as_of 当天留下「行情不是最新」的降级行：不能走 no-op，
    # 必须再进入一次增量以重试补拉（同步失败/上游晚发布时每次构建都尝试一次）。
    stale_quotes_pending = bool(
        state is not None
        and state.status_reason
        and STALE_QUOTE_REASON_PREFIX in state.status_reason
    )

    # 3) 全量判定（§6.2）：任何无法安全定位的变更都收敛到全量。
    full = (
        mode == "full"
        or state is None
        or state.definition_version != ASSET_DEFINITION_VERSION
        or state.last_built_through is None
        or state.last_fifo_error != fifo_error_now
        or start != state.start_date
        or end < state.last_built_through
        or had_blocked
    )
    if not full and state is not None and market_changed:
        old_as_of = state.data_as_of
        # 行情覆盖跨度超过安全窗 → 旧窗口不足以重算到当前 as_of。
        if old_as_of is None or (end - old_as_of).days > SAFETY_DAYS - 1:
            full = True

    dirty_rows: list[Trade] = []
    rebuild_from = start
    if not full and state is not None:
        last = state.last_built_through
        assert last is not None  # 上一步已排除 None
        fingerprint_changed = (count_all, version_sum, max_updated) != (
            state.last_trade_count,
            state.last_trade_version_sum,
            state.last_trade_updated_at,
        )
        if fingerprint_changed:
            watermark = state.last_trade_updated_at
            if watermark is None:
                # 指纹不一致但无时间戳可定位（并发长事务竞态）→ 全量兜底。
                full = True
            else:
                dirty_rows = await repo.dirty_trades(
                    user_id, since_updated_at=watermark - WATERMARK_OVERLAP
                )
                if any(trade.version > 1 for trade in dirty_rows):
                    full = True  # D10：修正/软删/恢复/改日期 → 无法按当前日期定位
                elif not dirty_rows:
                    full = True  # 指纹变了但查不到脏行 → 全量兜底
        if full:
            rebuild_from = start
        else:
            dirty_date = min((trade.trade_date for trade in dirty_rows), default=None)
            if (
                end == last
                and not market_changed
                and market_as_of >= end
                and dirty_date is None
                and not stale_quotes_pending
            ):
                # no-op：只记录“本次检查”，不动数据/水位线/指纹。
                # 条件含 `market_as_of >= end`：整个行情缓存落后于估值末日时，即使
                # data_as_of 与上次相同也不能 no-op，否则增量模式永远不会尝试补拉末日。
                await repo.update_state_cas(
                    user_id,
                    expected_version=state.version,
                    last_mode=BUILD_MODE_NOOP,
                    last_built_at=clock.now(),
                    last_rebuild_from=None,
                    last_rows_written=0,
                )
                return AssetBuildSummary(
                    mode=BUILD_MODE_NOOP,
                    rebuild_from=None,
                    built_through=last,
                    rows_written=0,
                    rows_total=state.rows_count,
                    status=state.last_status,
                    assumption=state.assumption,
                    data_as_of=state.data_as_of,
                    holding_rows_written=0,
                    exposure_rows_written=0,
                    snapshot_rows_written=0,
                    holdings_status=state.holdings_status,
                    sector_as_of=state.sector_as_of,
                )
            rebuild_from = max(
                start, min(last + timedelta(days=1), end - timedelta(days=SAFETY_DAYS - 1))
            )
            if dirty_date is not None:
                rebuild_from = min(rebuild_from, dirty_date)
    else:
        rebuild_from = start

    # 4) 回填/补差落在首个余额行之前会改变 back_solved 锚点 → 全量（窗口外行不会重写）。
    first_balance_date = min(
        (trade.trade_date for trade in live if is_cash_balance(trade)), default=None
    )
    if (
        not full
        and first_balance_date is not None
        and start < first_balance_date
        and rebuild_from <= first_balance_date
    ):
        full = True
    if full:
        rebuild_from = start

    # 5) 增量窗口前一日必须有落库行（提供 prev_total）；缺失 → 全量兜底。
    #    周末不写行，窗口边界可能落在周六/周日，因此取「rebuild_from 之前最近的已写行」。
    prev_row: AssetDaily | None = None
    if not full and rebuild_from > start:
        prev_row = await repo.latest(
            user_id,
            definition_version=ASSET_DEFINITION_VERSION,
            on_or_before=rebuild_from - timedelta(days=1),
        )
        if prev_row is None:
            full = True
            rebuild_from = start

    # 6) 行情：全量拉 [start-45, end]；增量只拉窗口 [rebuild_from-45, end]。
    price_from = (start if full else rebuild_from) - PRICE_LOOKBACK
    symbols = _symbols(live, bond_alias, rights)
    ladder, market_causes = await load_prices(market_data, symbols, price_from, end)
    oversell_proceeds = {
        e.trade_id: e.proceeds_units for e in fifo_result.data_errors if e.kind == "oversell"
    }

    def _valuate() -> _DailyValuations:
        """用当前行情视图（`ladder` / `market_causes` / `market_as_of`）做一次纯内存推演。"""
        return compute_daily_valuations(
            live,
            user_id=user_id,
            start=start,
            end=end,
            rebuild_from=rebuild_from,
            ladder=ladder,
            market_causes=market_causes,
            as_of=market_as_of,
            prev_row=prev_row,
            fifo_error_codes=fifo_error_codes,
            rebuilt_at=clock.now(),
            bond_alias=bond_alias,
            oversell_proceeds=oversell_proceeds,
            quotes_pull_attempted=quotes_pull_attempted,
            rights=rights,
            industry=industry,
        )

    # 7) 内存逐日推演（无 I/O）；仅窗口行待写。
    valuations = _valuate()

    # 7a) 货基超卖留痕：份额正推发现赎回超过余额（券商补记份额，计入当日收益）。
    fund_oversells = money_fund_oversells(live)
    if fund_oversells:
        fund_names = {
            trade.security_code: trade.security_name
            for trade in live
            if trade.security_code and trade.security_name
        }
        for item in fund_oversells:
            whole, frac = divmod(item.quantity_units, 10_000)
            log.info(
                "货基超卖（券商补记份额，计入当日收益）：日期=%s 代码=%s 名称=%s 超卖份额=%d.%04d",
                item.trade_date.isoformat(),
                item.security_code,
                fund_names.get(item.security_code) or "",
                whole,
                frac,
            )

    # 行情补拉已前置到独立 job `sync_asset_quotes`：本函数只做纯计算与落库。
    pull_attempted = quotes_pull_attempted

    build_mode = BUILD_MODE_FULL if full else BUILD_MODE_INCREMENTAL

    # 配股降级留痕：页面不展示，仅在构建日志里给一条 warning（笔数 + 涉及代码），
    # 便于运维判断是「券商登记行」还是账单分类需要修。
    if rights.demoted:
        demoted_codes = sorted(
            {
                canonical_code(bond_alias or {}, trade.security_code)
                for trade in live
                if trade.id in rights.demoted
            }
        )
        log.warning(
            "assets.rights_demoted",
            user_id=str(user_id),
            count=len(rights.demoted),
            codes=demoted_codes,
        )

    # 8) 全局无锚点：不写日行，state 标 blocked。
    if valuations.global_blocked:
        await repo.delete_all(user_id)
        await _clear_derived(session, user_id)
        await _reset_state(
            repo,
            user_id,
            clock=clock,
            count_all=count_all,
            version_sum=version_sum,
            max_updated=max_updated,
            last_status=BUILD_STATUS_BLOCKED,
            start_date=None,
            status_reason=valuations.global_reason,
        )
        # 监控点：整表被阻断（如无现金余额锚点），人工需立即关注。
        log.warning(
            "assets.build_blocked",
            user_id=str(user_id),
            reason=valuations.global_reason,
        )
        return AssetBuildSummary(
            mode=build_mode,
            rebuild_from=None,
            built_through=None,
            rows_written=0,
            rows_total=0,
            status=BUILD_STATUS_BLOCKED,
            assumption=None,
            data_as_of=market_as_of,
            holdings_status="blocked",
        )

    # 9) 落库：资产 → holding → exposure → snapshot → state，同一事务（失败整体回滚）。
    # 软删流水不参与重放：保留窗口内既有 orphan 行，重放后按 dedupe_key 统一置 orphan；
    # 恢复的流水会以 live 行重新插入并翻转状态（M-B）。
    holding_repo = HoldingDailyRepository(session)
    exposure_repo = PortfolioExposureRepository(session)
    snapshot_repo = TradePositionSnapshotRepository(session)
    context_repo = TradeContextRepository(session)
    window_from = start if full else rebuild_from
    window_to = end
    live_dedupe_keys = {trade.dedupe_key for trade in live if trade.dedupe_key}
    soft_deleted_keys = {
        trade.dedupe_key
        for trade in trades_all
        if trade.deleted_at is not None and trade.dedupe_key
    }
    # 整表重导入会让软删行与新行共享 dedupe_key：只有「不存在 live 行」的键才算孤儿，
    # 否则会把本轮刚写入的 live 快照/上下文重新置 orphan（构建后 0 行、上下文一直 missing）。
    window_soft_keys = {
        trade.dedupe_key
        for trade in trades_all
        if trade.deleted_at is not None
        and trade.dedupe_key
        and trade.dedupe_key not in live_dedupe_keys
        and window_from <= trade.trade_date <= window_to
    }
    orphan_snapshot_rows = await snapshot_repo.load_orphans(
        user_id,
        date_from=None if full else window_from,
        date_to=None if full else window_to,
    )
    soft_snapshot_rows = await snapshot_repo.load_by_dedupe_keys(
        user_id,
        dedupe_keys=tuple(soft_deleted_keys),
        date_from=None if full else window_from,
        date_to=None if full else window_to,
    )
    if full:
        await repo.delete_all(user_id)
        await holding_repo.delete_all(user_id)
        await exposure_repo.delete_all(user_id)
        await snapshot_repo.delete_all(user_id)
    else:
        await repo.delete_range(user_id, rebuild_from, end)
        await holding_repo.delete_range(user_id, rebuild_from, end)
        await exposure_repo.delete_range(user_id, rebuild_from, end)
        await snapshot_repo.delete_range(user_id, rebuild_from, end)
    await repo.insert_rows(valuations.rows)
    if not full:
        await repo.delete_after(user_id, end)
    await holding_repo.insert_rows(valuations.holding_rows)
    await exposure_repo.insert_rows(valuations.exposure_rows)
    await snapshot_repo.insert_rows(valuations.snapshot_rows)

    preserved: dict[str, dict[str, object]] = {}
    for row in [*orphan_snapshot_rows, *soft_snapshot_rows]:
        dedupe_key = str(row.get("trade_dedupe_key") or "")
        if dedupe_key in live_dedupe_keys:
            continue  # 恢复的流水：旧 orphan 行丢弃，由本轮 live 行翻转
        preserved_row = dict(row)
        if dedupe_key in soft_deleted_keys:
            preserved_row["status"] = "orphan"
        preserved[str(preserved_row["id"])] = preserved_row
    if preserved:
        await snapshot_repo.insert_rows(list(preserved.values()))

    if window_soft_keys:
        await snapshot_repo.mark_orphans(
            user_id,
            dedupe_keys=tuple(window_soft_keys),
            date_from=window_from,
            date_to=window_to,
        )
        # 上下文由独立任务构建（T-CS-11）；此处只维护 orphan 状态，恢复时重算翻转。
        await context_repo.mark_orphans(
            user_id,
            dedupe_keys=tuple(window_soft_keys),
            date_from=window_from,
            date_to=window_to,
        )

    rows_count = await repo.count(user_id)
    holding_rows_count = await holding_repo.count(user_id)
    exposure_rows_count = await exposure_repo.count(user_id)
    snapshot_rows_count = await snapshot_repo.count(user_id)
    overall_status = await repo.overall_status(user_id)
    if any(row["status"] == ROW_STATUS_BLOCKED for row in valuations.rows):
        holdings_status = BUILD_STATUS_BLOCKED
    elif overall_status != BUILD_STATUS_OK:
        holdings_status = BUILD_STATUS_DEGRADED
    else:
        holdings_status = BUILD_STATUS_OK
    state_reason = _state_reason(overall_status, fifo_error=fifo_error_now, oversell=oversell_now)
    blocked_rows = sum(1 for row in valuations.rows if row["status"] == ROW_STATUS_BLOCKED)
    if blocked_rows and pull_attempted:
        # 补拉一次后仍缺行情：state 原因给用户最终提示（前端直接渲染后端文案，不做判断）。
        state_reason = (
            f"{state_reason}；{MISSING_QUOTE_FINAL_REASON}"
            if state_reason
            else MISSING_QUOTE_FINAL_REASON
        )
    if valuations.stale_quote_reason:
        # data_as_of 当天仍有持仓标的行情不是最新（补拉失败/上游未发布）：state 原因透出
        # 代码+名称；`_build_state_view` 据此把整体状态判为 stale 而不是 current。
        state_reason = (
            f"{state_reason}；{valuations.stale_quote_reason}"
            if state_reason
            else valuations.stale_quote_reason
        )[:_REASON_MAX]

    # 监控点：每次构建都打 INFO 摘要；出现阻断/降级行再打 WARNING，附原因聚合与
    # 行情失败类别，无需复现即可从日志/告警直接定位（如退市标的缺口拉取失败）。
    degraded_rows = sum(1 for row in valuations.rows if row["status"] == ROW_STATUS_DEGRADED)
    log.info(
        "assets.build",
        user_id=str(user_id),
        mode=build_mode,
        status=overall_status,
        start=start.isoformat(),
        end=end.isoformat(),
        rows_written=len(valuations.rows),
        rows_total=rows_count,
        blocked_rows=blocked_rows,
        degraded_rows=degraded_rows,
        data_as_of=market_as_of.isoformat(),
    )
    if blocked_rows or degraded_rows:
        blocked_reasons: dict[str, int] = {}
        degraded_reasons: dict[str, int] = {}
        for row in valuations.rows:
            status = row["status"]
            reason = str(row["status_reason"] or "unknown")
            if status == ROW_STATUS_BLOCKED:
                blocked_reasons[reason] = blocked_reasons.get(reason, 0) + 1
                continue
            if status != ROW_STATUS_DEGRADED:
                continue
            for part in reason.split("；"):
                degraded_reasons[part] = degraded_reasons.get(part, 0) + 1
        log.warning(
            "assets.build_degraded",
            user_id=str(user_id),
            mode=build_mode,
            start=start.isoformat(),
            end=end.isoformat(),
            blocked_rows=blocked_rows,
            degraded_rows=degraded_rows,
            blocked_reasons=blocked_reasons,
            degraded_reasons=degraded_reasons,
            market_causes=market_causes,
            fifo_error=fifo_error_now,
        )

    await _persist_state(
        repo,
        user_id,
        existing=state,
        fields={
            "start_date": start,
            "last_built_through": end,
            "last_built_at": clock.now(),
            "last_trade_updated_at": max_updated,
            "last_trade_count": count_all,
            "last_trade_version_sum": version_sum,
            "data_as_of": market_as_of,
            "assumption": "back_solved",
            "last_status": overall_status,
            "last_fifo_error": fifo_error_now,
            "status_reason": state_reason,
            "last_mode": build_mode,
            "last_rebuild_from": rebuild_from,
            "last_rows_written": len(valuations.rows),
            "definition_version": ASSET_DEFINITION_VERSION,
            "rows_count": rows_count,
            # 认知策略 P0：持仓/暴露/快照水位线与摘要（同一事务）。
            "holdings_definition_version": holding_definition_version(ASSET_DEFINITION_VERSION),
            "holdings_built_through": end,
            "holdings_status": holdings_status,
            "holdings_status_reason": state_reason,
            "sector_as_of": industry.sector_as_of,
            "holding_rows_count": holding_rows_count,
            "exposure_rows_count": exposure_rows_count,
            "snapshot_rows_count": snapshot_rows_count,
        },
    )
    return AssetBuildSummary(
        mode=build_mode,
        rebuild_from=rebuild_from,
        built_through=end,
        rows_written=len(valuations.rows),
        rows_total=rows_count,
        status=overall_status,
        assumption="back_solved",
        data_as_of=market_as_of,
        holding_rows_written=len(valuations.holding_rows),
        exposure_rows_written=len(valuations.exposure_rows),
        snapshot_rows_written=len(valuations.snapshot_rows),
        holdings_status=holdings_status,
        sector_as_of=industry.sector_as_of,
    )


def _to_point(row: AssetDaily) -> AssetPoint:
    return AssetPoint(
        id=row.id,
        trade_date=row.trade_date,
        cash_units=row.cash_units,
        market_value_units=row.market_value_units,
        total_assets_units=row.total_assets_units,
        holding_cost_units=row.holding_cost_units,
        unrealized_pnl_units=row.unrealized_pnl_units,
        holding_count=row.holding_count,
        cashflow_units=row.cashflow_units,
        prev_total_assets_units=row.prev_total_assets_units,
        daily_pnl_units=row.daily_pnl_units,
        daily_return_units=row.daily_return_units,
        status=row.status,
        status_reason=row.status_reason,
        remark=row.remark,
        definition_version=row.definition_version,
    )


def _missing_state(definition_version: str, session_notice: str | None = None) -> AssetBuildState:
    """missing 可空性（设计 §7.1）：除 state/rows_count/last_mode/has_new_market_data/
    definition_version 外，last_* / assumption / status_reason / data_as_of 全部 null。

    两种 entry 共用：① 无 state（从未构建）；② state 存在但 `last_built_through IS NULL`
    （无流水 / 全部软删 / `end < start` 的清空构建）——后者的 DB 行仍带 last_mode=full、
    last_built_at 等值，但 API 必须按“尚未构建”展示，不得透出。
    """
    return AssetBuildState(
        state=STATE_MISSING,
        last_status=None,
        last_built_at=None,
        last_built_through=None,
        last_mode=None,
        last_rebuild_from=None,
        last_rows_written=0,
        rows_count=0,
        assumption=None,
        status_reason=None,
        has_new_market_data=False,
        definition_version=definition_version,
        data_as_of=None,
        session_notice=session_notice,
    )


async def _build_state_view(
    repo: AssetRepository,
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    clock: Clock,
    market_data: MarketDataSource,
    state: AssetBuildStateRow | None,
    close_hour: int = DEFAULT_CLOSE_HOUR,
    data_ready_after: str = DEFAULT_DATA_READY_AFTER,
    session_notice_enabled: bool = True,
) -> AssetBuildState:
    """`build.state` 判定链（设计 §7.1，按序 P1 修正版）。

    `close_hour` / `data_ready_after` 从用户偏好 `market_session_prefs` 解析后注入；
    未注入时用默认值（15:00 / 16:30），与 `effective_market_sessions` 一致。
    """
    # 当日时段提示（未收盘 / 已收盘但行情未同步）：所有分支都透出，与 state 判定正交。
    market_as_of = await _market_as_of(session, market_data, clock)
    notice = (
        _session_notice(
            clock,
            market_as_of,
            close_hour=close_hour,
            data_ready_after=data_ready_after,
        )
        if session_notice_enabled
        else None
    )
    if state is None:
        return _missing_state(ASSET_DEFINITION_VERSION, notice)
    base = AssetBuildState(
        state=STATE_CURRENT,
        last_status=state.last_status,
        last_built_at=state.last_built_at,
        last_built_through=state.last_built_through,
        last_mode=state.last_mode,
        last_rebuild_from=state.last_rebuild_from,
        last_rows_written=state.last_rows_written,
        rows_count=state.rows_count,
        assumption=state.assumption,
        status_reason=state.status_reason,
        has_new_market_data=False,
        definition_version=state.definition_version or ASSET_DEFINITION_VERSION,
        data_as_of=state.data_as_of,
        session_notice=notice,
    )
    # 2) 全局 blocked（last_status=blocked 且无构建终点）。
    if state.last_status == BUILD_STATUS_BLOCKED and state.last_built_through is None:
        base.state = STATE_BLOCKED
        base.last_built_at = None
        base.last_mode = None
        base.last_rebuild_from = None
        base.last_rows_written = 0
        base.rows_count = 0
        base.assumption = None
        return base
    # 3) 无流水/全部软删：尚未构建（同样按 missing 可空性，不透出 DB 里的 last_*）。
    if state.last_built_through is None:
        return _missing_state(state.definition_version or ASSET_DEFINITION_VERSION, notice)
    # 4) 口径版本升级 → 旧行混排，必须重建。
    if state.definition_version != ASSET_DEFINITION_VERSION:
        base.state = STATE_STALE
        return base
    # 5) 流水指纹（含软删）不一致 → 有新流水/修正。
    fingerprint = await repo.trade_fingerprint(user_id)
    if fingerprint != (
        state.last_trade_count,
        state.last_trade_version_sum,
        state.last_trade_updated_at,
    ):
        base.state = STATE_STALE
        return base
    # 6) 行情前进 + 盘后数据已就绪 → stale（并标记 has_new_market_data）。
    #    data_ready_after 前即使 market_as_of 前进也不判 stale（行情 bar 可能仍会更新）。
    now_sh = clock.now().astimezone(SHANGHAI)
    ready_h, ready_m = _parse_hour_min(data_ready_after)
    data_ready = (now_sh.hour, now_sh.minute) >= (ready_h, ready_m)
    if data_ready and (state.data_as_of is None or market_as_of > state.data_as_of):
        base.state = STATE_STALE
        base.has_new_market_data = True
        return base
    # 7) 有新的已收盘工作日（按 data_ready_after 口径）；周末/未就绪当日不判 stale。
    if valuation_end(clock, data_ready_after=data_ready_after) > state.last_built_through:
        base.state = STATE_STALE
    # 8) data_as_of 当天持仓行情不是最新（补拉失败/上游晚发布）：行情未收敛到当日，
    #    整体状态为 stale 而不是 current（行级已 degraded 且原因带代码+名称）。
    if state.status_reason and STALE_QUOTE_REASON_PREFIX in state.status_reason:
        base.state = STATE_STALE
    return base


async def list_assets(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    clock: Clock,
    market_data: MarketDataSource,
    limit: int,
    cursor: str | None,
    date_from: date | None,
    date_to: date | None,
    status: str | None,
    sort: str = "-trade_date",
    fetch_all: bool = False,
) -> tuple[list[AssetPoint], str | None, AssetBuildState]:
    """纯读资产表（不落库、不触发构建）；返回（行, 下一页游标, build 摘要）。

    `fetch_all=True` 时按游标翻页取满 `limit` 行（工具侧不再暴露 limit，
    用于避免少读数据导致分析口径不全）；构建摘要只计算一次。
    """
    repo = AssetRepository(session)
    state = await repo.get_state(user_id)
    definition_version = state.definition_version if state is not None else ASSET_DEFINITION_VERSION
    page_cursor = cursor
    if fetch_all:
        rows: list[Any] = []
        while len(rows) < limit:
            batch, page_cursor = await repo.page(
                user_id,
                definition_version=definition_version,
                limit=min(CURSOR_MAX_LIMIT, limit - len(rows)),
                cursor=page_cursor,
                date_from=date_from,
                date_to=date_to,
                status=status,
                sort=sort,
            )
            rows.extend(batch)
            if not page_cursor:
                break
        next_cursor = None
    else:
        rows, next_cursor = await repo.page(
            user_id,
            definition_version=definition_version,
            limit=limit,
            cursor=page_cursor,
            date_from=date_from,
            date_to=date_to,
            status=status,
            sort=sort,
        )
    close_hour, data_ready_after, notice_enabled = await _load_market_prefs(session, user_id)
    build = await _build_state_view(
        repo,
        session,
        user_id=user_id,
        clock=clock,
        market_data=market_data,
        state=state,
        close_hour=close_hour,
        data_ready_after=data_ready_after,
        session_notice_enabled=notice_enabled,
    )
    return [_to_point(row) for row in rows], next_cursor, build


async def get_asset_build_state(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    clock: Clock,
    market_data: MarketDataSource,
) -> tuple[AssetBuildState, str]:
    """只读构建摘要 + 当前口径版本（Dashboard 复用，避免复制 state 判定链）。"""
    repo = AssetRepository(session)
    state = await repo.get_state(user_id)
    definition_version = state.definition_version if state is not None else ASSET_DEFINITION_VERSION
    close_hour, data_ready_after, notice_enabled = await _load_market_prefs(session, user_id)
    build = await _build_state_view(
        repo,
        session,
        user_id=user_id,
        clock=clock,
        market_data=market_data,
        state=state,
        close_hour=close_hour,
        data_ready_after=data_ready_after,
        session_notice_enabled=notice_enabled,
    )
    return build, definition_version


def _jsonable(value: date | datetime | None) -> str | None:
    return None if value is None else value.isoformat()


async def build_assets_job(
    queue: JobQueue,
    session: AsyncSession,
    job: dict[str, Any],
    clock: Clock,
    market_data: MarketDataSource,
) -> dict[str, Any]:
    """worker handler：recomputing(10) → 取消检查 → writing(80) → finalizing(100) → finish。

    job.result 键固定为 `{mode, rebuild_from, rows_written, rows_total, built_through,
    status, assumption, data_as_of}`（不扩 GET /jobs 响应）。
    """
    user_id = uuid.UUID(str(job["user_id"]))
    job_id = str(job["id"])
    params: dict[str, Any] = dict(job.get("params") or {})
    mode = str(params.get("mode") or "auto")
    quotes_pull_attempted = bool(params.get("quotes_pull_attempted", False))

    await queue.progress_committed(user_id, job_id, percent=10, stage="recomputing", message=None)
    if await queue.is_cancel_requested(session, job_id):
        await queue.finish(session, job_id, status=JobStatus.CANCELLED, result={"cancelled": True})
        return {"job_id": job_id, "cancelled": True}

    await queue.progress_committed(user_id, job_id, percent=80, stage="writing", message=None)
    summary = await build_assets(
        session,
        user_id=user_id,
        clock=clock,
        market_data=market_data,
        mode=mode,
        quotes_pull_attempted=quotes_pull_attempted,
    )
    await queue.progress_committed(user_id, job_id, percent=100, stage="finalizing", message=None)

    payload: dict[str, Any] = {
        "mode": summary.mode,
        "rebuild_from": _jsonable(summary.rebuild_from),
        "rows_written": summary.rows_written,
        "rows_total": summary.rows_total,
        "built_through": _jsonable(summary.built_through),
        "status": summary.status,
        "assumption": summary.assumption,
        "data_as_of": _jsonable(summary.data_as_of),
        "holdings": {
            "rows_written": summary.holding_rows_written,
            "status": summary.holdings_status,
        },
        "exposure": {
            "rows_written": summary.exposure_rows_written,
            "status": summary.holdings_status,
        },
        "snapshot": {
            "rows_written": summary.snapshot_rows_written,
            "status": summary.holdings_status,
        },
        "sector_as_of": _jsonable(summary.sector_as_of),
    }
    await queue.finish(session, job_id, status=JobStatus.SUCCEEDED, result=payload)
    return {"job_id": job_id, **payload}


__all__ = [
    "ASSET_DEFINITION_VERSION",
    "DEFAULT_CLOSE_HOUR",
    "DEFAULT_DATA_READY_AFTER",
    "FIFO_ERROR_REASON",
    "MARKET_UNCOVERED_REASON",
    "MISSING_PRICE_PREFIX",
    "MISSING_QUOTE_FINAL_REASON",
    "NO_ANCHOR_REASON",
    "OVERSELL_REASON",
    "PULL_TIMEOUT_SECONDS",
    "SAFETY_DAYS",
    "WATERMARK_OVERLAP",
    "AssetBuildState",
    "AssetBuildSummary",
    "AssetPoint",
    "MarketDataMissing",
    "QuoteGapPlan",
    "align_to_trading_day",
    "build_assets",
    "build_assets_job",
    "compute_daily_valuations",
    "detect_asset_quote_gaps",
    "last_trading_day",
    "list_assets",
    "market_data_cutoff",
    "precheck_market_data",
    "pull_quote_gaps",
    "sync_asset_quotes_job",
    "valuation_end",
]
