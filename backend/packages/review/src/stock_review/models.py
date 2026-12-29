"""review schema 的 ORM 模型（Architecture §9.2 / DEV-PLAN Period2-02）。

回合（round）是 FIFO 配对的落库结果：一次卖出 + 其消耗的买入 lot 构成一个回合，
`review.round_fill` 保存回合内逐 chunk 的配对明细（谁买的、谁卖的、分摊了多少成本/现金/股息）。
`review.round_build_state` 记录每个用户最近一次 rebuild 的水位线，供脏窗口增量重算使用。

硬约束：
- 金额/数量/比率一律 BigInteger 标度整数（金额 2 位、数量 4 位、价格 6 位、比率 1e-8），
  列名以 `_units` 结尾；禁止 float 或 Numeric。
- 三张表都带 `user_id`，迁移 `0003_review_rounds` 同批启用 RLS tenant 策略
  （`scripts/ci/gate_rls_coverage.py` 强制覆盖 review: 3/3）。
- 回合 ID 为确定性值：`rnd_` + sha256(user_id|security_code|key)[:32]，
  重复 rebuild 的 ID/值不变（幂等）。枚举（status）用 text 存储 + 应用层校验。
"""

from __future__ import annotations

import uuid
from datetime import date, datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column
from stock_platform.db import Base

SCHEMA = "review"
USER_FK = "platform.user.id"

# 回合状态：closed（已平仓） / open（期末仍持有） / oversell（超卖，待人工修订） /
# data_error（其它 FIFO 异常，按 closed 落库）
ROUND_STATUSES: tuple[str, ...] = ("closed", "open", "oversell", "data_error")

# 净值状态：ok（正常） / blocked（阻断，无资产值） / degraded（降级，有数据但不可靠）
NAV_STATUSES: tuple[str, ...] = ("ok", "blocked", "degraded")


class Round(Base):
    """FIFO 回合（一次卖出与被其消耗的买入 lot 的配对结果）。

    存在的原因：回合是收益归因的最小实体——没有它，“这笔卖出赚了多少”只能靠临时
    重算，无法分页、无法口径留痕、也无法让 API 稳定返回。主键确定性取值，
    保证同一用户同一交易结构重复 rebuild 时 ID 不变。
    """

    __tablename__ = "round"
    __table_args__ = (
        # 游标分页排序键：close_date DESC NULLS LAST, id DESC（open 回合排最后）。
        Index(
            "ix_round_user_close_id",
            "user_id",
            text("close_date DESC NULLS LAST"),
            text("id DESC"),
        ),
        Index("ix_round_user_security_close", "user_id", "security_code", "close_date"),
        Index("ix_round_user_status", "user_id", "status"),
        {"schema": SCHEMA},
    )

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey(USER_FK, ondelete="CASCADE"), nullable=False
    )
    security_code: Mapped[str] = mapped_column(String(16), nullable=False)
    security_name: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    open_trade_id: Mapped[str] = mapped_column(String(40), nullable=False)
    close_trade_id: Mapped[str | None] = mapped_column(String(40))
    open_date: Mapped[date] = mapped_column(Date, nullable=False)
    close_date: Mapped[date | None] = mapped_column(Date)
    quantity_units: Mapped[int] = mapped_column(BigInteger, nullable=False)
    cost_units: Mapped[int] = mapped_column(BigInteger, nullable=False)
    proceeds_units: Mapped[int] = mapped_column(BigInteger, nullable=False)
    dividend_units: Mapped[int] = mapped_column(BigInteger, nullable=False)
    pnl_units: Mapped[int] = mapped_column(BigInteger, nullable=False)
    return_rate_units: Mapped[int] = mapped_column(BigInteger, nullable=False)
    holding_days: Mapped[int] = mapped_column(Integer, nullable=False)
    data_error: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    oversell_units: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    fills_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    rebuilt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class RoundFill(Base):
    """回合内逐 chunk 的 FIFO 配对明细（一个回合可消耗多个买入 lot）。

    存在的原因：回合级 pnl 无法自证——必须能下钻到“卖了哪几笔、每笔分摊多少成本/现金/股息”，
    才能核对 FIFO 配对是否正确、股息是否按持股数归属。
    """

    __tablename__ = "round_fill"
    __table_args__ = (
        UniqueConstraint("round_id", "sequence", name="uq_round_fill_round_sequence"),
        Index("ix_round_fill_user_round", "user_id", "round_id"),
        {"schema": SCHEMA},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[uuid.UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    round_id: Mapped[str] = mapped_column(
        String(40), ForeignKey(f"{SCHEMA}.round.id", ondelete="CASCADE"), nullable=False
    )
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    buy_trade_id: Mapped[str] = mapped_column(String(40), nullable=False)
    sell_trade_id: Mapped[str] = mapped_column(String(40), nullable=False)
    quantity_units: Mapped[int] = mapped_column(BigInteger, nullable=False)
    buy_cost_units: Mapped[int] = mapped_column(BigInteger, nullable=False)
    sell_proceeds_units: Mapped[int] = mapped_column(BigInteger, nullable=False)
    dividend_units: Mapped[int] = mapped_column(BigInteger, nullable=False)
    pnl_units: Mapped[int] = mapped_column(BigInteger, nullable=False)
    open_date: Mapped[date] = mapped_column(Date, nullable=False)
    close_date: Mapped[date] = mapped_column(Date, nullable=False)
    holding_days: Mapped[int] = mapped_column(Integer, nullable=False)


class RoundBuildState(Base):
    """每个用户的回合重建水位线（脏窗口增量重算的输入）。

    存在的原因：全量重建在大账单上不可接受；增量重建必须知道“上次重建时已看到哪些
    数据”，才能把窗口外被修改/撤销的流水所在证券也纳入重算，避免 FIFO 路径依赖导致
    的错误回合残留。
    """

    __tablename__ = "round_build_state"
    __table_args__ = ({"schema": SCHEMA},)

    user_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey(USER_FK, ondelete="CASCADE"),
        primary_key=True,
    )
    last_rebuilt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_trade_updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_scope: Mapped[str] = mapped_column(String(16), nullable=False)
    last_period_start: Mapped[date | None] = mapped_column(Date)
    last_period_end: Mapped[date | None] = mapped_column(Date)
    rounds_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)


class NavDaily(Base):
    """每日单位净值（Period2-03）：份额法 TWR 的落库结果。

    存在的原因：NAV 序列需要分页查询、口径留痕、与回合/指标联动；每次 GET /nav
    实时全量计算在大账单上不可接受。rebuild-rounds 时一并写入，stale 时重算。

    主键确定性：`nav_` + sha256(user_id|trade_date)[:32]，重复 rebuild 幂等。
    `blocked` 行的 nav/return/total_value 字段为 0（不输出资产值，API 层过滤）。
    """

    __tablename__ = "nav_daily"
    # 与迁移 0004 完全一致：唯一性由 UniqueConstraint 保证，另有一条普通索引
    # （此前模型写成 unique Index 导致 `alembic check` 报漂移，属历史债）。
    __table_args__ = (
        UniqueConstraint("user_id", "trade_date", name="uq_nav_daily_user_date"),
        Index("ix_nav_daily_user_date", "user_id", "trade_date"),
        {"schema": SCHEMA},
    )

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey(USER_FK, ondelete="CASCADE"), nullable=False
    )
    trade_date: Mapped[date] = mapped_column(Date, nullable=False)
    nav_units: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    return_units: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    total_value_units: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    cashflow_units: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    shares_units: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="ok")
    blocked_reason: Mapped[str | None] = mapped_column(String(256))
    rebuilt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


# 资产表行状态：ok（正常） / blocked（阻断：该日缺行情或全局无现金锚点） /
# degraded（降级：FIFO 数据异常、超卖负持仓、行情未覆盖按最近收盘估值）。
ASSET_STATUSES: tuple[str, ...] = ("ok", "blocked", "degraded")
# 构建整体状态（asset_build_state.last_status）：逐日 blocked 使整体为 degraded。
ASSET_BUILD_STATUSES: tuple[str, ...] = ("ok", "degraded", "blocked")
# 构建模式：full（全量）/ incremental（增量）/ noop（无变化只记录检查）。
ASSET_BUILD_MODES: tuple[str, ...] = ("full", "incremental", "noop")


class AssetDaily(Base):
    """每日资产快照（Period2-16）：一行 = 某用户某自然日收盘后的现金 + 持仓估值。

    存在的原因：资产变化与后续回撤族指标需要**全历史、逐自然日、可增量维护**的资产序列；
    `nav_daily` 按月稀疏且由 GET /nav 隐式写入，不适合做该数据源。

    硬约束（应用层断言 + DB CHECK）：
    - `total_assets_units = cash_units + market_value_units`；
    - `holding_count >= 0`；不设 `market_value >= 0`（超卖部分视同资金划转，持仓按 0 截断）；
    - blocked 行数值列全 0、`prev_total/daily_pnl/daily_return` 为 NULL、`status_reason` 非空
      （API 层把 blocked 数值列输出为 null）。
    主键确定性：`ast_` + sha256(user_id|trade_date)[:32]，重复构建幂等。
    """

    __tablename__ = "asset_daily"
    __table_args__ = (
        UniqueConstraint("user_id", "trade_date", name="uq_asset_daily_user_date"),
        CheckConstraint(
            "total_assets_units = cash_units + market_value_units",
            name="ck_asset_daily_total",
        ),
        CheckConstraint("holding_count >= 0", name="ck_asset_daily_holding_count"),
        {"schema": SCHEMA},
    )

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey(USER_FK, ondelete="CASCADE"), nullable=False
    )
    trade_date: Mapped[date] = mapped_column(Date, nullable=False)
    cash_units: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    market_value_units: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    total_assets_units: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    holding_cost_units: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    unrealized_pnl_units: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    holding_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    cashflow_units: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    prev_total_assets_units: Mapped[int | None] = mapped_column(BigInteger)
    daily_pnl_units: Mapped[int | None] = mapped_column(BigInteger)
    daily_return_units: Mapped[int | None] = mapped_column(BigInteger)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="ok")
    status_reason: Mapped[str | None] = mapped_column(String(256))
    remark: Mapped[str | None] = mapped_column(String(256))
    definition_version: Mapped[str] = mapped_column(String(16), nullable=False)
    rebuilt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class AssetBuildState(Base):
    """每个用户的资产表构建水位线 + 摘要（增量更新与 build 摘要的输入）。

    存在的原因：增量必须知道“上次构建看到了哪些流水/哪个行情 as_of”，no-op 也要能区分
    “本次是检查还是重建”，否则前端无法展示「已是最新」；同时用 `version` 做状态 CAS，
    避免并发构建把水位线写乱。
    """

    __tablename__ = "asset_build_state"
    __table_args__ = ({"schema": SCHEMA},)

    user_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey(USER_FK, ondelete="CASCADE"),
        primary_key=True,
    )
    start_date: Mapped[date | None] = mapped_column(Date)
    last_built_through: Mapped[date | None] = mapped_column(Date)
    last_built_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_trade_updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_trade_count: Mapped[int | None] = mapped_column(BigInteger)
    last_trade_version_sum: Mapped[int | None] = mapped_column(BigInteger)
    data_as_of: Mapped[date | None] = mapped_column(Date)
    assumption: Mapped[str | None] = mapped_column(String(16))
    last_status: Mapped[str] = mapped_column(String(16), nullable=False, default="ok")
    last_fifo_error: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    status_reason: Mapped[str | None] = mapped_column(String(256))
    last_mode: Mapped[str] = mapped_column(String(16), nullable=False, default="full")
    last_rebuild_from: Mapped[date | None] = mapped_column(Date)
    last_rows_written: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    definition_version: Mapped[str] = mapped_column(String(16), nullable=False)
    rows_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # H7：持仓/暴露/快照第二套水位线，全部并入本表（不另建 state 表）。
    # `holdings_definition_version` = `holding 公式版本|资产会计版本`（如 `1.0|2.9`）；
    # 资产会计版本复用上面的 `definition_version`，不新增 `asset_definition_version` 列。
    holdings_definition_version: Mapped[str | None] = mapped_column(String(32))
    holdings_built_through: Mapped[date | None] = mapped_column(Date)
    holdings_status: Mapped[str | None] = mapped_column(String(16))
    holdings_status_reason: Mapped[str | None] = mapped_column(String(256))
    sector_as_of: Mapped[date | None] = mapped_column(Date)
    holding_rows_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    exposure_rows_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    snapshot_rows_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


# 指标状态（MetricStatus）与样本状态（SampleStatus）取值，供 DB CHECK + 门禁引用。
METRIC_STATUSES: tuple[str, ...] = ("ok", "stale", "blocked", "unreliable")
SAMPLE_STATUSES: tuple[str, ...] = ("ok", "insufficient", "pending_window", "blocked")
METRIC_UNITS: tuple[str, ...] = ("CNY", "ratio", "days", "count", "z")


class MetricResult(Base):
    """指标物化结果（Period2-05）：一行 = 某用户某指标在某 period/口径版本下的最近一次成功计算。

    存在的原因：GET /metrics 需要「读即命中」而不是每次全量重算；report/trends 也需要
    历史可读的指标行。主键确定性（`mtr_` + sha256(user|metric|period|version)[:32]），
    重复计算按唯一键 UPSERT 幂等；口径 bump 后新版本插入、旧版本保留（趋势断点可读历史段）。

    硬约束（应用层 + DB CHECK）：
    - 数值一律 BigInteger 标度整数（scale = 10**precision）；
    - `status != 'ok'` 时 `value_units` 必须为 NULL（非 ok 不出数字）；
    - `ci_low_units` 与 `ci_high_units` 必须成对出现。
    """

    __tablename__ = "metric_result"
    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "metric_id",
            "period",
            "definition_version",
            "params_hash",
            name="uq_metric_result_user_metric_period_version_params",
        ),
        CheckConstraint(
            "status IN ('ok','stale','blocked','unreliable')",
            name="ck_metric_result_status",
        ),
        CheckConstraint(
            "sample_status IN ('ok','insufficient','pending_window','blocked')",
            name="ck_metric_result_sample_status",
        ),
        CheckConstraint(
            "definition_version ~ '^[0-9]+[.][0-9]+$'",
            name="ck_metric_result_definition_version",
        ),
        CheckConstraint(
            r"period ~ '^([0-9]{4}|[0-9]{4}-(0[1-9]|1[0-2])"
            r"|[0-9]{4}-(0[1-9]|1[0-2])-[0-9]{2}\.\.[0-9]{4}-(0[1-9]|1[0-2])-[0-9]{2})$'",
            name="ck_metric_result_period",
        ),
        CheckConstraint("unit IN ('CNY','ratio','days','count','z')", name="ck_metric_result_unit"),
        CheckConstraint("precision BETWEEN 0 AND 8", name="ck_metric_result_precision"),
        CheckConstraint("n >= 0 AND n_pending >= 0", name="ck_metric_result_n_nonneg"),
        CheckConstraint(
            "value_units IS NULL OR (status = 'ok' AND sample_status IN ('ok','insufficient'))",
            name="ck_metric_result_value_gate",
        ),
        CheckConstraint(
            "(ci_low_units IS NULL) = (ci_high_units IS NULL) "
            "AND (ci_low_units IS NULL OR (status = 'ok' AND sample_status = 'ok'))",
            name="ck_metric_result_ci_gate",
        ),
        CheckConstraint(
            "NOT (status = 'ok' AND sample_status = 'blocked') AND (status = 'ok' OR reason IS NOT NULL)",
            name="ck_metric_result_status_gate",
        ),
        Index("ix_metric_result_user_period", "user_id", "period"),
        Index("ix_metric_result_user_domain", "user_id", "domain"),
        Index("ix_metric_result_user_metric_period", "user_id", "metric_id", "period"),
        {"schema": SCHEMA},
    )

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey(USER_FK, ondelete="CASCADE"), nullable=False
    )
    metric_id: Mapped[str] = mapped_column(String(64), nullable=False)
    definition_version: Mapped[str] = mapped_column(String(16), nullable=False)
    params_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    params: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False, default=dict)
    domain: Mapped[str] = mapped_column(String(16), nullable=False)
    period: Mapped[str] = mapped_column(String(32), nullable=False)
    scope: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    sample_status: Mapped[str] = mapped_column(String(16), nullable=False)
    value_units: Mapped[int | None] = mapped_column(BigInteger)
    unit: Mapped[str] = mapped_column(String(8), nullable=False)
    precision: Mapped[int] = mapped_column(Integer, nullable=False)
    n: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    n_pending: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    ci_low_units: Mapped[int | None] = mapped_column(BigInteger)
    ci_high_units: Mapped[int | None] = mapped_column(BigInteger)
    decomposition: Mapped[dict[str, object] | None] = mapped_column(JSONB)
    assumptions: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False, default=dict)
    reason: Mapped[str | None] = mapped_column(String(128))
    inputs_hash: Mapped[str] = mapped_column(String(80), nullable=False)
    data_as_of: Mapped[date] = mapped_column(Date, nullable=False)
    computed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class MetricDependency(Base):
    """指标血缘（Period2-05）：一次物化实际消费的上游指标 / 数据集 + 各自的指纹。

    存在的原因：缓存命中/失效必须能解释「为什么这次重算」；lineage 审计需要知道
    某指标依赖了哪些数据集与上游指标。失效判定本身走运行时 DAG（注册表是静态代码），
    本表只做记录，不参与判定。
    """

    __tablename__ = "metric_dependency"
    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "metric_id",
            "period",
            "definition_version",
            "dep_kind",
            "dep_id",
            name="uq_metric_dependency_key",
        ),
        CheckConstraint("dep_kind IN ('metric','dataset')", name="ck_metric_dependency_kind"),
        Index("ix_metric_dependency_user_metric", "user_id", "metric_id", "period"),
        Index("ix_metric_dependency_user_dep", "user_id", "dep_kind", "dep_id"),
        {"schema": SCHEMA},
    )

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey(USER_FK, ondelete="CASCADE"), nullable=False
    )
    metric_id: Mapped[str] = mapped_column(String(64), nullable=False)
    period: Mapped[str] = mapped_column(String(32), nullable=False)
    definition_version: Mapped[str] = mapped_column(String(16), nullable=False)
    dep_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    dep_id: Mapped[str] = mapped_column(String(64), nullable=False)
    dep_hash: Mapped[str] = mapped_column(String(80), nullable=False)
    metric_result_id: Mapped[str] = mapped_column(
        String(40),
        ForeignKey(f"{SCHEMA}.metric_result.id", ondelete="CASCADE"),
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class TradeReason(Base):
    """逐笔交易理由（设计 2026-11-04 §3.1）。

    逻辑键是 `(user_id, trade_dedupe_key)`：重导入换 trade_id 但 dedupe_key 稳定，
    理由不丢；有效行部分唯一（软删后可重新标注）。`version` 只用于乐观锁，
    **不**写回 `ledger.trade.version`。
    """

    __tablename__ = "trade_reason"
    __table_args__ = (
        Index(
            "uq_trade_reason_user_dedupe_active",
            "user_id",
            "trade_dedupe_key",
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
        ),
        Index("ix_trade_reason_user_dedupe", "user_id", "trade_dedupe_key"),
        {"schema": SCHEMA},
    )

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey(USER_FK, ondelete="CASCADE"), nullable=False
    )
    trade_dedupe_key: Mapped[str] = mapped_column(String(128), nullable=False)
    trade_id: Mapped[str] = mapped_column(String(40), nullable=False)
    side: Mapped[str] = mapped_column(String(8), nullable=False)
    reason_code: Mapped[str] = mapped_column(String(24), nullable=False)
    reason_text: Mapped[str | None] = mapped_column(String(500))
    emotion_code: Mapped[str | None] = mapped_column(String(16))
    tags: Mapped[list[str] | None] = mapped_column(JSONB)
    annotated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    late_annotated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class TradeForwardReturn(Base):
    """前瞻收益缓存（设计 2026-11-04 §4.2）：一行 = 交易 × horizon。

    唯一键含 `definition_version`；读取只取当前版本。所有收益/价格均为标度整数。
    """

    __tablename__ = "trade_forward_return"
    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "trade_dedupe_key",
            "horizon",
            "definition_version",
            name="uq_trade_forward_return_key",
        ),
        Index(
            "ix_trade_forward_return_user_dedupe",
            "user_id",
            "trade_dedupe_key",
            "definition_version",
        ),
        {"schema": SCHEMA},
    )

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey(USER_FK, ondelete="CASCADE"), nullable=False
    )
    trade_dedupe_key: Mapped[str] = mapped_column(String(128), nullable=False)
    trade_id: Mapped[str] = mapped_column(String(40), nullable=False)
    side: Mapped[str] = mapped_column(String(8), nullable=False)
    d0: Mapped[date] = mapped_column(Date, nullable=False)
    horizon: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    base_shifted: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    data_as_of: Mapped[date | None] = mapped_column(Date)
    calendar_basis: Mapped[str] = mapped_column(String(16), nullable=False)
    benchmark_id: Mapped[str] = mapped_column(String(32), nullable=False)
    definition_version: Mapped[str] = mapped_column(String(8), nullable=False)
    trade_version: Mapped[int] = mapped_column(Integer, nullable=False)
    price_gross_units: Mapped[int | None] = mapped_column(BigInteger)
    price_net_units: Mapped[int | None] = mapped_column(BigInteger)
    c0_units: Mapped[int | None] = mapped_column(BigInteger)
    cn_units: Mapped[int | None] = mapped_column(BigInteger)
    ret_b0_units: Mapped[int | None] = mapped_column(BigInteger)
    ret_b0_net_units: Mapped[int | None] = mapped_column(BigInteger)
    ret_b1_units: Mapped[int | None] = mapped_column(BigInteger)
    ret_b2_units: Mapped[int | None] = mapped_column(BigInteger)
    ret_b3_units: Mapped[int | None] = mapped_column(BigInteger)
    bench_ret_n_units: Mapped[int | None] = mapped_column(BigInteger)
    max_close_units: Mapped[int | None] = mapped_column(BigInteger)
    min_close_units: Mapped[int | None] = mapped_column(BigInteger)
    price_jump_review: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    bars_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    computed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class TradeFlag(Base):
    """账单级旗标（独立于回合旗标；设计 2026-11-09）。

    行粒度 = (账单, 检查项)，`status` 记录命中/未命中/待算/无行情等原因，非 hit 也落库，
    避免把数据边界静默当成「未命中」。唯一键含 `definition_version`，重跑幂等；
    `(user_id, flag_code, status)` 索引为后续按旗标 groupBy 铺路。
    """

    __tablename__ = "trade_flag"
    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "trade_dedupe_key",
            "flag_code",
            "definition_version",
            name="uq_trade_flag_key",
        ),
        Index("ix_trade_flag_user_date", "user_id", "trade_date"),
        Index("ix_trade_flag_user_code", "user_id", "flag_code", "status"),
        Index("ix_trade_flag_user_hash", "user_id", "flags_hash", "definition_version"),
        {"schema": SCHEMA},
    )

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey(USER_FK, ondelete="CASCADE"), nullable=False
    )
    trade_dedupe_key: Mapped[str] = mapped_column(String(128), nullable=False)
    trade_id: Mapped[str] = mapped_column(String(40), nullable=False)
    security_code: Mapped[str] = mapped_column(String(16), nullable=False)
    side: Mapped[str] = mapped_column(String(8), nullable=False)
    trade_date: Mapped[date] = mapped_column(Date, nullable=False)
    flag_code: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    reason: Mapped[str | None] = mapped_column(String(64))
    lookahead: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    definition_version: Mapped[str] = mapped_column(String(8), nullable=False)
    # 阈值 + 窗口的规范指纹（16 hex）：读路径按「当前 version + 当前 hash」过滤（迁移 0014）。
    flags_hash: Mapped[str] = mapped_column(String(16), nullable=False)
    computed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


# 报告枚举（text 存储 + 应用层校验；不建 Enum 列）。
REPORT_TYPES: tuple[str, ...] = ("monthly", "annual")
REPORT_TRIGGERS: tuple[str, ...] = ("manual", "auto")
REPORT_STATUSES: tuple[str, ...] = ("pending", "running", "succeeded", "failed")
REPORT_EVENTS: tuple[str, ...] = ("enqueued", "missed")


class Report(Base):
    """报告薄元数据（2026-12-13）：一行 = 一次月报/年报生成。

    正文 Markdown 不在此表——存在该 turn 的 assistant `chat_message`；执行 trace 存
    `chat_tool_call`/`chat_llm_call`/`chat_turn_event`（复用 chat 表，不新建内容表）。
    本表只承载列表/详情/去重需要的元数据，`skill_content` 是生成时的模板快照。

    去重：`uq_report_auto` 部分唯一 `(user_id, type, period)`（trigger='auto' 且
    非 failed），`uq_report_turn` 部分唯一 `(user_id, turn_id)`（turn_id 非空）。
    """

    __tablename__ = "report"
    __table_args__ = (
        Index(
            "ix_report_user_type_period_at",
            "user_id",
            "type",
            "period",
            text("created_at DESC"),
        ),
        Index(
            "uq_report_turn",
            "user_id",
            "turn_id",
            unique=True,
            postgresql_where=text("turn_id IS NOT NULL"),
        ),
        Index(
            "uq_report_auto",
            "user_id",
            "type",
            "period",
            unique=True,
            postgresql_where=text("trigger = 'auto' AND status <> 'failed'"),
        ),
        CheckConstraint("type in ('monthly','annual')", name="ck_report_type"),
        CheckConstraint("trigger in ('manual','auto')", name="ck_report_trigger"),
        CheckConstraint(
            "status in ('pending','running','succeeded','failed')", name="ck_report_status"
        ),
        {"schema": SCHEMA},
    )

    report_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey(USER_FK, ondelete="CASCADE"), nullable=False
    )
    conversation_id: Mapped[str] = mapped_column(
        String(40),
        ForeignKey("platform.chat_conversation.id", ondelete="RESTRICT"),
        nullable=False,
    )
    turn_id: Mapped[str | None] = mapped_column(
        String(40), ForeignKey("platform.chat_turn.id", ondelete="RESTRICT")
    )
    type: Mapped[str] = mapped_column(String(16), nullable=False)
    period: Mapped[str] = mapped_column(String(32), nullable=False)
    trigger: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    skill_hash: Mapped[str | None] = mapped_column(String(80))
    skill_content: Mapped[str | None] = mapped_column(Text)
    data_as_of: Mapped[date | None] = mapped_column(Date)
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class PromptTemplate(Base):
    """用户通用提示词模板副本（2026-12-28 迁移 0040，原 report_template）。

    主键 `(user_id, purpose, template_key)`；无行即用默认模板（不再有 `is_default` 列）。
    `purpose`：`report`（monthly/annual）| `persona`（comment）。
    `content_hash` 供提示词模板 API 的 `If-Match` 乐观锁使用。
    """

    __tablename__ = "prompt_template"
    __table_args__ = (
        CheckConstraint("purpose in ('report','persona')", name="ck_prompt_template_purpose"),
        CheckConstraint(
            "(purpose = 'report' AND template_key IN ('monthly','annual')) OR "
            "(purpose = 'persona' AND template_key = 'comment')",
            name="ck_prompt_template_key",
        ),
        {"schema": SCHEMA},
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey(USER_FK, ondelete="CASCADE"),
        primary_key=True,
    )
    purpose: Mapped[str] = mapped_column(String(16), primary_key=True)
    template_key: Mapped[str] = mapped_column(String(32), primary_key=True)
    content_hash: Mapped[str] = mapped_column(String(80), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class ReportScheduleEvent(Base):
    """自动报告调度事件（FR-4.6）：记录 enqueued / missed，供状态接口展示 missed。"""

    __tablename__ = "report_schedule_event"
    __table_args__ = (
        CheckConstraint("event in ('enqueued','missed')", name="ck_report_event_event"),
        Index("ix_report_schedule_event_user_at", "user_id", "created_at"),
        {"schema": SCHEMA},
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey(USER_FK, ondelete="CASCADE"), nullable=False
    )
    type: Mapped[str] = mapped_column(String(16), nullable=False)
    period: Mapped[str] = mapped_column(String(32), nullable=False)
    event: Mapped[str] = mapped_column(String(16), nullable=False)
    reason: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class ReportShare(Base):
    """报告分享链接（2026-12-18）：一报告一活跃链接，撤销后可再生成。

    **RLS 例外（能力表）**：匿名访问没有 `app.user_id`，本表按 `platform.api_token`
    先例不开 RLS——token 是 bearer 能力凭证，唯一匿名入口是 `token_hash` 精确查询；
    仓储对 owner 侧操作（创建/查询/撤销）仍显式收 `user_id` 过滤。文档见
    `docs/architecture/2026-12-18-report-share.md`。

    - `token_hash` 用于查找（sha256），`token_plain` 仅用于刷新回显完整 URL
      （明文入库，等价于链接本身的泄露面：DB 泄露 == 链接泄露，需同等级保护）。
    - `content_snapshot` 是创建时的完整 Markdown 快照（含附录），不存 trace/工具
      调用/LLM 原文/用户信息；报告重生成不影响已分享内容。
    - 一活跃链接：部分唯一索引 `uq_report_share_active`（`revoked_at IS NULL`）。
    """

    __tablename__ = "report_share"
    __table_args__ = (
        Index(
            "uq_report_share_active",
            "report_id",
            unique=True,
            postgresql_where=text("revoked_at IS NULL"),
        ),
        Index("ix_report_share_user_at", "user_id", text("created_at DESC")),
        {"schema": SCHEMA},
    )

    share_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    report_id: Mapped[str] = mapped_column(
        String(40),
        ForeignKey("review.report.report_id", ondelete="CASCADE"),
        nullable=False,
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey(USER_FK, ondelete="CASCADE"), nullable=False
    )
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    token_plain: Mapped[str] = mapped_column(String(64), nullable=False)
    token_prefix: Mapped[str] = mapped_column(String(16), nullable=False)
    content_snapshot: Mapped[str] = mapped_column(Text, nullable=False)
    type: Mapped[str] = mapped_column(String(16), nullable=False)
    period: Mapped[str] = mapped_column(String(32), nullable=False)
    data_as_of: Mapped[date | None] = mapped_column(Date)
    generated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # 永久到撤销：默认 NULL；列保留以便未来引入有效期而不改表结构。
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    access_count: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    last_accessed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


# 认知策略 P0 状态枚举（设计 2026-12-18 §3.9/§5.1）：
# - holding_daily 只在非 blocked 日写行，故不含 blocked；
# - exposure 落库 ok/degraded/blocked（stale 只在读路径派生，不落库）；
# - snapshot/context 的 orphan 表示软删/撤销；
# - holdings_status 为 asset_build_state 的构建状态（missing 表示从未构建）。
HOLDING_STATUSES: tuple[str, ...] = ("ok", "degraded")
EXPOSURE_STATUSES: tuple[str, ...] = ("ok", "degraded", "blocked")
SNAPSHOT_STATUSES: tuple[str, ...] = ("ok", "blocked", "orphan")
HOLDINGS_BUILD_STATUSES: tuple[str, ...] = ("missing", "ok", "degraded", "blocked")
TRADE_CONTEXT_STATUSES: tuple[str, ...] = ("ok", "degraded", "insufficient", "blocked", "orphan")
INDUSTRY_STATUSES: tuple[str, ...] = ("pit", "not_covered", "missing", "not_applicable")
VALUATION_BASES: tuple[str, ...] = ("market", "cost", "new_stock_cost")


class HoldingDaily(Base):
    """逐日持仓（设计附录 A.1）：一行 = 用户 × 交易日 × 非零持仓。

    日期集合只覆盖 `asset_daily.status != 'blocked'` 的日期；blocked 日不写行（A5），
    避免用 0 冒充缺行情。金额/数量/比率全部标度整数。
    """

    __tablename__ = "holding_daily"
    __table_args__ = (
        UniqueConstraint(
            "user_id", "trade_date", "security_code", name="uq_holding_daily_user_date_code"
        ),
        Index("ix_holding_daily_user_security_date", "user_id", "security_code", "trade_date"),
        CheckConstraint("quantity_units > 0", name="ck_holding_daily_quantity"),
        CheckConstraint("cost_units >= 0", name="ck_holding_daily_cost"),
        CheckConstraint("avg_cost_units >= 0", name="ck_holding_daily_avg_cost"),
        CheckConstraint("market_value_units >= 0", name="ck_holding_daily_market_value"),
        CheckConstraint("status in ('ok','degraded')", name="ck_holding_daily_status"),
        CheckConstraint(
            "industry_status in ('pit','not_covered','missing','not_applicable')",
            name="ck_holding_daily_industry_status",
        ),
        CheckConstraint(
            "valuation_basis in ('market','cost','new_stock_cost')",
            name="ck_holding_daily_valuation_basis",
        ),
        {"schema": SCHEMA},
    )

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey(USER_FK, ondelete="CASCADE"), nullable=False
    )
    trade_date: Mapped[date] = mapped_column(Date, nullable=False)
    security_code: Mapped[str] = mapped_column(String(16), nullable=False)
    security_name: Mapped[str] = mapped_column(String(64), nullable=False)
    asset_class: Mapped[str] = mapped_column(String(16), nullable=False)
    quantity_units: Mapped[int] = mapped_column(BigInteger, nullable=False)
    cost_units: Mapped[int] = mapped_column(BigInteger, nullable=False)
    avg_cost_units: Mapped[int] = mapped_column(BigInteger, nullable=False)
    close_price_units: Mapped[int | None] = mapped_column(BigInteger)
    market_value_units: Mapped[int] = mapped_column(BigInteger, nullable=False)
    unrealized_pnl_units: Mapped[int] = mapped_column(BigInteger, nullable=False)
    weight_mv_total_units: Mapped[int | None] = mapped_column(BigInteger)
    weight_cost_total_units: Mapped[int | None] = mapped_column(BigInteger)
    weight_mv_equity_units: Mapped[int | None] = mapped_column(BigInteger)
    weight_cost_equity_units: Mapped[int | None] = mapped_column(BigInteger)
    weight_industry_units: Mapped[int | None] = mapped_column(BigInteger)
    industry_code: Mapped[str | None] = mapped_column(String(32))
    industry_name: Mapped[str | None] = mapped_column(String(64))
    industry_status: Mapped[str] = mapped_column(String(16), nullable=False)
    industry_effective_from: Mapped[date | None] = mapped_column(Date)
    classification_version: Mapped[str | None] = mapped_column(String(16))
    sector_as_of: Mapped[date | None] = mapped_column(Date)
    valuation_basis: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="ok")
    status_reason: Mapped[str | None] = mapped_column(String(256))
    definition_version: Mapped[str] = mapped_column(String(16), nullable=False)
    rebuilt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class PortfolioExposureDaily(Base):
    """逐日组合暴露（设计附录 A.2）：一行 = 用户 × 交易日，日期集合镜像 asset_daily。

    `asset_daily` 是金额主数据；本表 5 个金额列是同事务副本并写 `asset_daily_id`。
    blocked 日仍写行，DB 数值列全 0 + `status='blocked'`（API 转 null）。
    """

    __tablename__ = "portfolio_exposure_daily"
    __table_args__ = (
        UniqueConstraint("user_id", "trade_date", name="uq_exposure_daily_user_date"),
        CheckConstraint(
            "total_assets_units = cash_units + holding_market_value_units",
            name="ck_exposure_daily_total",
        ),
        CheckConstraint("holding_count >= 0", name="ck_exposure_daily_holding_count"),
        CheckConstraint("equity_holding_count >= 0", name="ck_exposure_daily_equity_count"),
        CheckConstraint("classified_holding_count >= 0", name="ck_exposure_daily_classified_count"),
        CheckConstraint("status in ('ok','degraded','blocked')", name="ck_exposure_daily_status"),
        {"schema": SCHEMA},
    )

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey(USER_FK, ondelete="CASCADE"), nullable=False
    )
    trade_date: Mapped[date] = mapped_column(Date, nullable=False)
    asset_daily_id: Mapped[str] = mapped_column(
        String(40),
        ForeignKey(f"{SCHEMA}.asset_daily.id", ondelete="CASCADE"),
        nullable=False,
    )
    cash_units: Mapped[int] = mapped_column(BigInteger, nullable=False)
    holding_market_value_units: Mapped[int] = mapped_column(BigInteger, nullable=False)
    total_assets_units: Mapped[int] = mapped_column(BigInteger, nullable=False)
    holding_cost_units: Mapped[int] = mapped_column(BigInteger, nullable=False)
    unrealized_pnl_units: Mapped[int] = mapped_column(BigInteger, nullable=False)
    equity_market_value_units: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    equity_cost_units: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    non_stock_market_value_units: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    mapped_market_value_units: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    unclassified_market_value_units: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0
    )
    coverage_units: Mapped[int | None] = mapped_column(BigInteger)
    equity_ratio_units: Mapped[int | None] = mapped_column(BigInteger)
    position_ratio_units: Mapped[int | None] = mapped_column(BigInteger)
    cash_ratio_units: Mapped[int | None] = mapped_column(BigInteger)
    holding_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    equity_holding_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    classified_holding_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    top1_mv_total_units: Mapped[int | None] = mapped_column(BigInteger)
    top3_mv_total_units: Mapped[int | None] = mapped_column(BigInteger)
    top1_mv_equity_units: Mapped[int | None] = mapped_column(BigInteger)
    top3_mv_equity_units: Mapped[int | None] = mapped_column(BigInteger)
    hhi_total_units: Mapped[int | None] = mapped_column(BigInteger)
    hhi_equity_units: Mapped[int | None] = mapped_column(BigInteger)
    industry_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    industry_top1_units: Mapped[int | None] = mapped_column(BigInteger)
    industry_hhi_units: Mapped[int | None] = mapped_column(BigInteger)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="ok")
    status_reason: Mapped[str | None] = mapped_column(String(256))
    missing: Mapped[list[dict[str, object]]] = mapped_column(JSONB, nullable=False, default=list)
    data_as_of: Mapped[date | None] = mapped_column(Date)
    sector_as_of: Mapped[date | None] = mapped_column(Date)
    definition_version: Mapped[str] = mapped_column(String(16), nullable=False)
    rebuilt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class TradePositionSnapshot(Base):
    """逐笔持仓快照（设计附录 A.3）：资产重放副产物，供上下文只读消费。

    行域写死：`side in (buy,sell)`、数量>0、非公司行动、`classify_symbol in (stock,fund)`；
    bond/other 不生成。blocked 日保留 qty/cost，权重为 null。
    """

    __tablename__ = "trade_position_snapshot"
    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "trade_dedupe_key",
            "holding_definition_version",
            name="uq_tps_user_dedupe_version",
        ),
        Index("ix_tps_user_date", "user_id", "trade_date"),
        Index("ix_tps_user_trade", "user_id", "trade_id"),
        CheckConstraint("side in ('buy','sell')", name="ck_tps_side"),
        CheckConstraint("quantity_before_units >= 0", name="ck_tps_qty_before"),
        CheckConstraint("quantity_after_units >= 0", name="ck_tps_qty_after"),
        CheckConstraint("status in ('ok','blocked','orphan')", name="ck_tps_status"),
        {"schema": SCHEMA},
    )

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey(USER_FK, ondelete="CASCADE"), nullable=False
    )
    trade_dedupe_key: Mapped[str] = mapped_column(String(128), nullable=False)
    trade_id: Mapped[str] = mapped_column(String(40), nullable=False)
    trade_version: Mapped[int] = mapped_column(Integer, nullable=False)
    trade_date: Mapped[date] = mapped_column(Date, nullable=False)
    side: Mapped[str] = mapped_column(String(8), nullable=False)
    security_code: Mapped[str] = mapped_column(String(16), nullable=False)
    quantity_before_units: Mapped[int] = mapped_column(BigInteger, nullable=False)
    quantity_after_units: Mapped[int] = mapped_column(BigInteger, nullable=False)
    cost_before_units: Mapped[int] = mapped_column(BigInteger, nullable=False)
    cost_after_units: Mapped[int] = mapped_column(BigInteger, nullable=False)
    avg_cost_before_units: Mapped[int | None] = mapped_column(BigInteger)
    avg_cost_after_units: Mapped[int | None] = mapped_column(BigInteger)
    weight_mv_total_before_units: Mapped[int | None] = mapped_column(BigInteger)
    weight_mv_total_after_units: Mapped[int | None] = mapped_column(BigInteger)
    weight_cost_total_before_units: Mapped[int | None] = mapped_column(BigInteger)
    weight_cost_total_after_units: Mapped[int | None] = mapped_column(BigInteger)
    weight_mv_equity_before_units: Mapped[int | None] = mapped_column(BigInteger)
    weight_mv_equity_after_units: Mapped[int | None] = mapped_column(BigInteger)
    weight_cost_equity_before_units: Mapped[int | None] = mapped_column(BigInteger)
    weight_cost_equity_after_units: Mapped[int | None] = mapped_column(BigInteger)
    industry_weight_before_units: Mapped[int | None] = mapped_column(BigInteger)
    industry_weight_after_units: Mapped[int | None] = mapped_column(BigInteger)
    industry_status_before: Mapped[str] = mapped_column(String(16), nullable=False)
    industry_status_after: Mapped[str] = mapped_column(String(16), nullable=False)
    streak_start_date: Mapped[date | None] = mapped_column(Date)
    streak_first_buy_net_units: Mapped[int | None] = mapped_column(BigInteger)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="ok")
    missing: Mapped[list[dict[str, object]]] = mapped_column(JSONB, nullable=False, default=list)
    holding_definition_version: Mapped[str] = mapped_column(String(32), nullable=False)
    asset_definition_version: Mapped[str] = mapped_column(String(16), nullable=False)
    holdings_built_through: Mapped[date] = mapped_column(Date, nullable=False)
    data_as_of: Mapped[date | None] = mapped_column(Date)
    sector_as_of: Mapped[date | None] = mapped_column(Date)
    rebuilt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class TradeContext(Base):
    """逐笔入场/退出上下文（设计附录 A.4）：一行 = 交易 × 口径版本 × 场景。

    只对 snapshot 的 stock/fund 行生成；bond/other 读取时特征全 null 且不产生证据。
    `missing`/`feature_status`/`forward_status` 为 JSONB，逐特征留状态。
    """

    __tablename__ = "trade_context"
    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "trade_dedupe_key",
            "definition_version",
            "scenario_hash",
            name="uq_trade_context_user_dedupe_scenario",
        ),
        Index("ix_trade_context_user_date", "user_id", "trade_date", "id"),
        Index("ix_trade_context_user_trade", "user_id", "trade_id"),
        Index("ix_trade_context_user_scenario", "user_id", "scenario_hash"),
        CheckConstraint("side in ('buy','sell')", name="ck_trade_context_side"),
        CheckConstraint(
            "status in ('ok','degraded','insufficient','blocked','orphan')",
            name="ck_trade_context_status",
        ),
        CheckConstraint(
            "scenario_source in ('default','user')", name="ck_trade_context_scenario_source"
        ),
        {"schema": SCHEMA},
    )

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey(USER_FK, ondelete="CASCADE"), nullable=False
    )
    trade_dedupe_key: Mapped[str] = mapped_column(String(128), nullable=False)
    trade_id: Mapped[str] = mapped_column(String(40), nullable=False)
    trade_version: Mapped[int] = mapped_column(Integer, nullable=False)
    side: Mapped[str] = mapped_column(String(8), nullable=False)
    trade_date: Mapped[date] = mapped_column(Date, nullable=False)
    security_code: Mapped[str] = mapped_column(String(16), nullable=False)
    security_name: Mapped[str] = mapped_column(String(64), nullable=False)
    definition_version: Mapped[str] = mapped_column(String(16), nullable=False)
    asset_definition_version: Mapped[str] = mapped_column(String(16), nullable=False)
    scenario_code: Mapped[str] = mapped_column(String(32), nullable=False)
    scenario_source: Mapped[str] = mapped_column(String(16), nullable=False)
    scenario_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    stop_pct_bps: Mapped[int] = mapped_column(Integer, nullable=False)
    target_pct_bps: Mapped[int] = mapped_column(Integer, nullable=False)
    horizon_bars: Mapped[int] = mapped_column(Integer, nullable=False)
    measure_start_date: Mapped[date | None] = mapped_column(Date)
    measure_end_date: Mapped[date | None] = mapped_column(Date)
    entry_net_price_units: Mapped[int | None] = mapped_column(BigInteger)
    avg_cost_before_units: Mapped[int | None] = mapped_column(BigInteger)
    position_before_units: Mapped[int | None] = mapped_column(BigInteger)
    position_after_units: Mapped[int | None] = mapped_column(BigInteger)
    weight_mv_total_before_units: Mapped[int | None] = mapped_column(BigInteger)
    weight_mv_total_after_units: Mapped[int | None] = mapped_column(BigInteger)
    weight_cost_total_before_units: Mapped[int | None] = mapped_column(BigInteger)
    weight_cost_total_after_units: Mapped[int | None] = mapped_column(BigInteger)
    weight_mv_equity_before_units: Mapped[int | None] = mapped_column(BigInteger)
    weight_mv_equity_after_units: Mapped[int | None] = mapped_column(BigInteger)
    weight_cost_equity_before_units: Mapped[int | None] = mapped_column(BigInteger)
    weight_cost_equity_after_units: Mapped[int | None] = mapped_column(BigInteger)
    industry_weight_before_units: Mapped[int | None] = mapped_column(BigInteger)
    industry_weight_after_units: Mapped[int | None] = mapped_column(BigInteger)
    industry_status_before: Mapped[str] = mapped_column(String(16), nullable=False)
    industry_status_after: Mapped[str] = mapped_column(String(16), nullable=False)
    ret_5d_pre_units: Mapped[int | None] = mapped_column(BigInteger)
    ret_20d_pre_units: Mapped[int | None] = mapped_column(BigInteger)
    up_streak_pre: Mapped[int | None] = mapped_column(Integer)
    dist_high_20_units: Mapped[int | None] = mapped_column(BigInteger)
    dist_high_60_units: Mapped[int | None] = mapped_column(BigInteger)
    fee_bps_units: Mapped[int | None] = mapped_column(BigInteger)
    ret_vs_cost_units: Mapped[int | None] = mapped_column(BigInteger)
    holding_trading_days: Mapped[int | None] = mapped_column(Integer)
    mfe_pct_units: Mapped[int | None] = mapped_column(BigInteger)
    mae_pct_units: Mapped[int | None] = mapped_column(BigInteger)
    mfe_day_index: Mapped[int | None] = mapped_column(Integer)
    mae_day_index: Mapped[int | None] = mapped_column(Integer)
    days_to_stop: Mapped[int | None] = mapped_column(Integer)
    days_to_target: Mapped[int | None] = mapped_column(Integer)
    first_hit: Mapped[str | None] = mapped_column(String(16))
    post_buy_5_units: Mapped[int | None] = mapped_column(BigInteger)
    post_buy_10_units: Mapped[int | None] = mapped_column(BigInteger)
    post_buy_20_units: Mapped[int | None] = mapped_column(BigInteger)
    post_sell_5_units: Mapped[int | None] = mapped_column(BigInteger)
    post_sell_10_units: Mapped[int | None] = mapped_column(BigInteger)
    post_sell_20_units: Mapped[int | None] = mapped_column(BigInteger)
    max_close_20_units: Mapped[int | None] = mapped_column(BigInteger)
    forward_status: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False, default=dict)
    feature_status: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False, default=dict)
    missing: Mapped[list[dict[str, object]]] = mapped_column(JSONB, nullable=False, default=list)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="ok")
    bars_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    holding_definition_version: Mapped[str] = mapped_column(String(32), nullable=False)
    holdings_built_through: Mapped[date] = mapped_column(Date, nullable=False)
    data_as_of: Mapped[date | None] = mapped_column(Date)
    sector_as_of: Mapped[date | None] = mapped_column(Date)
    computed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class StrategyDocument(Base):
    """认知策略文档（P1，迁移 0035）：正文不原地改，版本行独立不可变。"""

    __tablename__ = "strategy_document"
    __table_args__ = (
        Index(
            "ix_strategy_document_user_status",
            "user_id",
            "status",
            text("updated_at DESC"),
        ),
        # 迁移 0042：同一用户任意时刻只允许一个 active 策略（画像取数不漂移）。
        Index(
            "uq_strategy_document_one_active",
            "user_id",
            unique=True,
            postgresql_where=text("status = 'active'"),
        ),
        CheckConstraint("char_length(title) between 1 and 120", name="ck_strategy_document_title"),
        CheckConstraint(
            "status in ('draft','active','archived')", name="ck_strategy_document_status"
        ),
        # 与迁移 0035 的 fk_strategy_current_version 对齐：循环依赖 + 同事务回填，
        # 必须 deferrable initially deferred；use_alter 让建表顺序不互相卡死。
        ForeignKeyConstraint(
            ["current_version_id"],
            [f"{SCHEMA}.strategy_document_version.id"],
            name="fk_strategy_current_version",
            deferrable=True,
            initially="DEFERRED",
            use_alter=True,
        ),
        {"schema": SCHEMA},
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey(USER_FK, ondelete="CASCADE"), nullable=False
    )
    title: Mapped[str] = mapped_column(String(120), nullable=False)
    template_code: Mapped[str | None] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="draft")
    current_version_no: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 指向同文档的版本行；迁移里是 deferrable initially deferred FK（见 0035）。
    current_version_id: Mapped[uuid.UUID | None] = mapped_column(PGUUID(as_uuid=True))
    content_sha256: Mapped[str | None] = mapped_column(String(64))
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class StrategyDocumentVersion(Base):
    """策略文档版本（P1）：正文 Markdown + 哈希；历史版本只读。"""

    __tablename__ = "strategy_document_version"
    __table_args__ = (
        UniqueConstraint("strategy_id", "version_no", name="uq_strategy_version_strategy_no"),
        Index("ix_strategy_version_strategy", "strategy_id", text("version_no DESC")),
        CheckConstraint(
            "extraction_status in ('none','pending','succeeded','failed')",
            name="ck_strategy_version_extraction_status",
        ),
        {"schema": SCHEMA},
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey(USER_FK, ondelete="CASCADE"), nullable=False
    )
    strategy_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey(f"{SCHEMA}.strategy_document.id", ondelete="CASCADE"),
        nullable=False,
    )
    version_no: Mapped[int] = mapped_column(Integer, nullable=False)
    content_md: Mapped[str] = mapped_column(Text, nullable=False)
    content_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    content_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    change_note: Mapped[str | None] = mapped_column(Text)
    extraction_status: Mapped[str] = mapped_column(String(16), nullable=False, default="none")
    extraction_job_id: Mapped[str | None] = mapped_column(String(40))
    extraction_summary: Mapped[dict[str, object]] = mapped_column(
        JSONB, nullable=False, default=dict
    )
    extraction_meta: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False, default=dict)
    extraction_error_code: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class StrategyRule(Base):
    """策略规则（P1，不可变版本）：身份 `(source_version_id, clause_key)`。"""

    __tablename__ = "strategy_rule"
    __table_args__ = (
        UniqueConstraint(
            "source_version_id",
            "clause_key",
            "rule_version",
            name="uq_strategy_rule_source_clause_version",
        ),
        Index("ix_strategy_rule_strategy_status", "strategy_id", "status"),
        Index(
            "ix_strategy_rule_source_clause",
            "source_version_id",
            "clause_key",
            text("rule_version DESC"),
        ),
        # 迁移 0036：API-162 手工规则并发兜底（仅 draft/confirmed 占用唯一位）。
        Index(
            "uq_strategy_rule_manual_type_active",
            "strategy_id",
            "source_version_id",
            "rule_type",
            unique=True,
            postgresql_where=text("clause_key LIKE 'manual-%' AND status IN ('draft','confirmed')"),
        ),
        CheckConstraint("threshold_scale between 0 and 8", name="ck_strategy_rule_scale"),
        CheckConstraint(
            "threshold_max_scale is null or threshold_max_scale between 0 and 8",
            name="ck_strategy_rule_max_scale",
        ),
        CheckConstraint(
            "confidence_ppm is null or confidence_ppm between 0 and 1000000",
            name="ck_strategy_rule_confidence",
        ),
        CheckConstraint(
            "status in ('draft','confirmed','rejected','superseded')",
            name="ck_strategy_rule_status",
        ),
        {"schema": SCHEMA},
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey(USER_FK, ondelete="CASCADE"), nullable=False
    )
    strategy_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey(f"{SCHEMA}.strategy_document.id", ondelete="CASCADE"),
        nullable=False,
    )
    source_version_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey(f"{SCHEMA}.strategy_document_version.id"),
        nullable=False,
    )
    clause_key: Mapped[str] = mapped_column(String(64), nullable=False)
    rule_key: Mapped[str] = mapped_column(String(64), nullable=False)
    rule_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    rule_type: Mapped[str] = mapped_column(String(64), nullable=False)
    threshold_units: Mapped[int] = mapped_column(BigInteger, nullable=False)
    threshold_scale: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    threshold_max_units: Mapped[int | None] = mapped_column(BigInteger)
    threshold_max_scale: Mapped[int | None] = mapped_column(SmallInteger)
    unit: Mapped[str] = mapped_column(String(16), nullable=False)
    sample_min: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="draft")
    confidence_ppm: Mapped[int | None] = mapped_column(Integer)
    source_span: Mapped[dict[str, object] | None] = mapped_column(JSONB)
    source_quote: Mapped[str | None] = mapped_column(Text)
    source_quote_sha256: Mapped[str | None] = mapped_column(String(64))
    explanation_md: Mapped[str | None] = mapped_column(Text)
    manual_edited: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    reconfirm_required: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    rule_params_hash: Mapped[str | None] = mapped_column(String(64))
    rule_params: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False, default=dict)
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class StrategyEvalRun(Base):
    """策略评估运行（P1，迁移 0036）：一次不可变评估的输入指纹与终态摘要。"""

    __tablename__ = "strategy_eval_run"
    __table_args__ = (
        Index("ix_strategy_eval_run_inputs", "user_id", "inputs_hash"),
        Index("ix_strategy_eval_run_user_created", "user_id", text("created_at DESC")),
        Index("ix_strategy_eval_run_status", "user_id", "status"),
        CheckConstraint(
            "status in ('queued','running','succeeded','failed','cancelled')",
            name="ck_strategy_eval_run_status",
        ),
        CheckConstraint("period_start <= period_end", name="ck_strategy_eval_run_period"),
        {"schema": SCHEMA},
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey(USER_FK, ondelete="CASCADE"), nullable=False
    )
    strategy_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey(f"{SCHEMA}.strategy_document.id", ondelete="CASCADE"),
        nullable=False,
    )
    strategy_version_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey(f"{SCHEMA}.strategy_document_version.id"),
        nullable=False,
    )
    period_start: Mapped[date] = mapped_column(Date, nullable=False)
    period_end: Mapped[date] = mapped_column(Date, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="queued")
    engine_version: Mapped[str] = mapped_column(String(32), nullable=False)
    features_version: Mapped[str] = mapped_column(String(32), nullable=False)
    rule_catalog_version: Mapped[str] = mapped_column(String(32), nullable=False)
    rules_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    inputs_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    force: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    data_as_of: Mapped[date | None] = mapped_column(Date)
    holdings_built_through: Mapped[date | None] = mapped_column(Date)
    sector_as_of: Mapped[date | None] = mapped_column(Date)
    summary: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False, default=dict)
    error_code: Mapped[str | None] = mapped_column(String(64))
    error_detail: Mapped[str | None] = mapped_column(Text)
    job_id: Mapped[str | None] = mapped_column(String(40))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class StrategyEvalResult(Base):
    """单条规则评估结果（P1，迁移 0036）：四态 + 样本/覆盖 + 证据摘要。"""

    __tablename__ = "strategy_eval_result"
    __table_args__ = (
        UniqueConstraint("run_id", "rule_id", name="uq_strategy_eval_result_run_rule"),
        Index("ix_strategy_eval_result_run", "run_id", "verdict"),
        CheckConstraint(
            "verdict in ('pass','violation','insufficient','not_applicable')",
            name="ck_strategy_eval_result_verdict",
        ),
        CheckConstraint(
            "measured_scale is null or measured_scale between 0 and 8",
            name="ck_strategy_eval_result_measured_scale",
        ),
        CheckConstraint(
            "threshold_scale between 0 and 8", name="ck_strategy_eval_result_threshold_scale"
        ),
        CheckConstraint(
            "threshold_max_scale is null or threshold_max_scale between 0 and 8",
            name="ck_strategy_eval_result_threshold_max_scale",
        ),
        {"schema": SCHEMA},
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey(USER_FK, ondelete="CASCADE"), nullable=False
    )
    run_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey(f"{SCHEMA}.strategy_eval_run.id", ondelete="CASCADE"),
        nullable=False,
    )
    rule_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey(f"{SCHEMA}.strategy_rule.id"),
        nullable=False,
    )
    verdict: Mapped[str] = mapped_column(String(16), nullable=False)
    measured_units: Mapped[int | None] = mapped_column(BigInteger)
    measured_scale: Mapped[int | None] = mapped_column(SmallInteger)
    threshold_units: Mapped[int] = mapped_column(BigInteger, nullable=False)
    threshold_scale: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    threshold_max_units: Mapped[int | None] = mapped_column(BigInteger)
    threshold_max_scale: Mapped[int | None] = mapped_column(SmallInteger)
    sample_n: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    applicable_n: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    sample_min: Mapped[int] = mapped_column(Integer, nullable=False)
    evidence_summary: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False, default=dict)
    missing: Mapped[list[dict[str, object]]] = mapped_column(JSONB, nullable=False, default=list)
    explanation_md: Mapped[str | None] = mapped_column(Text)
    computed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class StrategyEvalEvidence(Base):
    """规则证据（P1，迁移 0036）：每条结果最多 20 条，日期倒序 + id 升序。"""

    __tablename__ = "strategy_eval_evidence"
    __table_args__ = (
        UniqueConstraint("result_id", "rank", name="uq_strategy_eval_evidence_result_rank"),
        Index("ix_strategy_eval_evidence_result", "result_id", "rank"),
        CheckConstraint(
            "evidence_type in "
            "('holding','exposure','trade_context','trade_position_snapshot',"
            "'trade','round','metric')",
            name="ck_strategy_eval_evidence_type",
        ),
        CheckConstraint(
            "value_scale is null or value_scale between 0 and 8",
            name="ck_strategy_eval_evidence_value_scale",
        ),
        {"schema": SCHEMA},
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey(USER_FK, ondelete="CASCADE"), nullable=False
    )
    run_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey(f"{SCHEMA}.strategy_eval_run.id", ondelete="CASCADE"),
        nullable=False,
    )
    result_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey(f"{SCHEMA}.strategy_eval_result.id", ondelete="CASCADE"),
        nullable=False,
    )
    rank: Mapped[int] = mapped_column(Integer, nullable=False)
    evidence_type: Mapped[str] = mapped_column(String(32), nullable=False)
    evidence_id: Mapped[str] = mapped_column(String(64), nullable=False)
    evidence_date: Mapped[date | None] = mapped_column(Date)
    label: Mapped[str] = mapped_column(Text, nullable=False)
    value_units: Mapped[int | None] = mapped_column(BigInteger)
    value_scale: Mapped[int | None] = mapped_column(SmallInteger)
    unit: Mapped[str | None] = mapped_column(String(16))
    value_display: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    api_path: Mapped[str] = mapped_column(Text, nullable=False)
    definition_version: Mapped[str] = mapped_column(String(32), nullable=False)
    data_as_of: Mapped[date | None] = mapped_column(Date)


class PersonaSnapshot(Base):
    """人物画像快照（P1，迁移 0037）：一行 = 用户 × 期间 × 引擎 × 输入指纹。

    `dimensions`/`tags` 为中性标签与证据；`sample` 内的下划线键（历史标量与百分位）
    仅内部使用，API 响应按白名单裁剪不展示。风格/集中度只用 `hhi_equity`。
    """

    __tablename__ = "persona_snapshot"
    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "period_start",
            "period_end",
            "engine_version",
            "inputs_hash",
            name="uq_persona_user_period_engine_inputs",
        ),
        Index("ix_persona_user_period", "user_id", text("period_end DESC")),
        CheckConstraint("status in ('ok','partial','insufficient')", name="ck_persona_status"),
        CheckConstraint("period_start <= period_end", name="ck_persona_period"),
        CheckConstraint(
            "llm_comment_status in ('ok','disabled','not_generated','unavailable')",
            name="ck_persona_llm_comment_status",
        ),
        CheckConstraint(
            "(llm_comment_status = 'ok' AND llm_comment_text IS NOT NULL "
            "AND char_length(llm_comment_text) BETWEEN 1 AND 300) OR "
            "(llm_comment_status <> 'ok' AND llm_comment_text IS NULL)",
            name="ck_persona_llm_comment_text",
        ),
        CheckConstraint(
            "(llm_comment_status = 'unavailable' AND llm_comment_reason_code IS NOT NULL) OR "
            "(llm_comment_status <> 'unavailable' AND llm_comment_reason_code IS NULL)",
            name="ck_persona_llm_comment_reason",
        ),
        CheckConstraint(
            "(llm_comment_status = 'ok') = (llm_comment_generated_at IS NOT NULL)",
            name="ck_persona_llm_comment_generated",
        ),
        {"schema": SCHEMA},
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey(USER_FK, ondelete="CASCADE"), nullable=False
    )
    period_start: Mapped[date] = mapped_column(Date, nullable=False)
    period_end: Mapped[date] = mapped_column(Date, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    engine_version: Mapped[str] = mapped_column(String(32), nullable=False)
    features_version: Mapped[str] = mapped_column(String(32), nullable=False)
    inputs_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    sample: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False, default=dict)
    dimensions: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False, default=dict)
    tags: Mapped[list[dict[str, object]]] = mapped_column(JSONB, nullable=False, default=list)
    comparison: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False, default=dict)
    missing: Mapped[list[dict[str, object]]] = mapped_column(JSONB, nullable=False, default=list)
    computed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    # LLM 短评（迁移 0040）：与快照行 1:1，随 `persona_snapshot.id` 唯一
    llm_comment_status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="not_generated", server_default="not_generated"
    )
    llm_comment_text: Mapped[str | None] = mapped_column(Text)
    llm_comment_reason_code: Mapped[str | None] = mapped_column(String(64))
    llm_comment_prompt_hash: Mapped[str | None] = mapped_column(String(64))
    llm_comment_prompt_version: Mapped[str | None] = mapped_column(String(32))
    llm_comment_provider: Mapped[str | None] = mapped_column(String(64))
    llm_comment_model: Mapped[str | None] = mapped_column(String(128))
    llm_comment_generated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class PersonaShare(Base):
    """人物画像分享链接（2026-12-28）：一用户一区间一活跃链接，撤销后可再生成。

    **RLS 例外（能力表）**：匿名访问没有 `app.user_id`，本表按 `platform.api_token`
    / `review.report_share` 先例不开 RLS——token 是 bearer 能力凭证，唯一匿名入口是
    `token_hash` 精确查询；仓储对 owner 侧操作（创建/回显/撤销）仍显式收 `user_id`
    过滤。文档见 `docs/architecture/2026-12-28-persona-share-design.md`。

    - 分享内容不落快照：匿名读按 `(user_id, period_start, period_end)` 读取该区间
      最新 `persona_snapshot`，重建画像后链接内容自动更新。
    - `token_plain` 仅用于刷新回显完整 URL（明文入库，等价于链接本身的泄露面）。
    """

    __tablename__ = "persona_share"
    __table_args__ = (
        Index(
            "uq_persona_share_active",
            "user_id",
            "period_start",
            "period_end",
            unique=True,
            postgresql_where=text("revoked_at IS NULL"),
        ),
        Index("ix_persona_share_user_at", "user_id", text("created_at DESC")),
        CheckConstraint("period_start <= period_end", name="ck_persona_share_period"),
        {"schema": SCHEMA},
    )

    share_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey(USER_FK, ondelete="CASCADE"), nullable=False
    )
    period_start: Mapped[date] = mapped_column(Date, nullable=False)
    period_end: Mapped[date] = mapped_column(Date, nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    token_plain: Mapped[str] = mapped_column(String(64), nullable=False)
    token_prefix: Mapped[str] = mapped_column(String(16), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    access_count: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    last_accessed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


# 供迁移/RLS 门禁/测试 TRUNCATE 引用的表名清单（避免手写遗漏）
# 注：`report_share` / `persona_share` 是能力表（无 RLS），不在本清单内，见类 docstring。
REVIEW_TABLES: tuple[str, ...] = (
    Round.__tablename__,
    RoundFill.__tablename__,
    RoundBuildState.__tablename__,
    NavDaily.__tablename__,
    AssetDaily.__tablename__,
    AssetBuildState.__tablename__,
    MetricResult.__tablename__,
    MetricDependency.__tablename__,
    TradeReason.__tablename__,
    TradeForwardReturn.__tablename__,
    TradeFlag.__tablename__,
    Report.__tablename__,
    PromptTemplate.__tablename__,
    ReportScheduleEvent.__tablename__,
    HoldingDaily.__tablename__,
    PortfolioExposureDaily.__tablename__,
    TradePositionSnapshot.__tablename__,
    TradeContext.__tablename__,
    # 2026-12-18 认知策略 P1（迁移 0035）
    StrategyDocument.__tablename__,
    StrategyDocumentVersion.__tablename__,
    StrategyRule.__tablename__,
    # 2026-12-19 认知策略 P1（迁移 0036）
    StrategyEvalRun.__tablename__,
    StrategyEvalResult.__tablename__,
    StrategyEvalEvidence.__tablename__,
    # 2026-12-19 认知策略 P1（迁移 0037）
    PersonaSnapshot.__tablename__,
)

# 能力表（无 RLS，不进 REVIEW_TABLES）：`report_share` / `persona_share`；
# 各自类 docstring 说明匿名入口与归属过滤约束。

__all__ = [
    "ASSET_BUILD_MODES",
    "ASSET_BUILD_STATUSES",
    "ASSET_STATUSES",
    "EXPOSURE_STATUSES",
    "HOLDINGS_BUILD_STATUSES",
    "HOLDING_STATUSES",
    "INDUSTRY_STATUSES",
    "METRIC_STATUSES",
    "METRIC_UNITS",
    "NAV_STATUSES",
    "REPORT_EVENTS",
    "REPORT_STATUSES",
    "REPORT_TRIGGERS",
    "REPORT_TYPES",
    "REVIEW_TABLES",
    "ROUND_STATUSES",
    "SAMPLE_STATUSES",
    "SNAPSHOT_STATUSES",
    "TRADE_CONTEXT_STATUSES",
    "VALUATION_BASES",
    "AssetBuildState",
    "AssetDaily",
    "HoldingDaily",
    "MetricDependency",
    "MetricResult",
    "NavDaily",
    "PersonaShare",
    "PersonaSnapshot",
    "PortfolioExposureDaily",
    "PromptTemplate",
    "Report",
    "ReportScheduleEvent",
    "ReportShare",
    "Round",
    "RoundBuildState",
    "RoundFill",
    "StrategyDocument",
    "StrategyDocumentVersion",
    "StrategyEvalEvidence",
    "StrategyEvalResult",
    "StrategyEvalRun",
    "StrategyRule",
    "TradeContext",
    "TradeFlag",
    "TradeForwardReturn",
    "TradePositionSnapshot",
    "TradeReason",
]
