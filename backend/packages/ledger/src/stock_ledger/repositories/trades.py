"""交易明细仓储：游标分页、乐观锁更新、软删/恢复、对账余额链、导出。

游标用 `base64url(json({"d": trade_date, "l": line_no, "i": id}))`：把“上一页最后一行”
的排序键编码进 token，比 offset 分页更稳（新写入不会导致翻页错位）。同一天内必须按
文件行号排序——ULID 在同一毫秒内不再保证写入顺序，只按 id 排会把同日流水打乱。
非法游标一律抛 INVALID_CURSOR。
"""

from __future__ import annotations

import base64
import binascii
import json
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from stock_contracts.constants import CURSOR_MAX_LIMIT
from stock_contracts.enums import Side, expand_bill_categories, expand_bill_category
from stock_contracts.errors import ApiError, ErrorCode, NotFoundError
from stock_platform.ids import trade_id as new_trade_id

from stock_ledger.models import Trade, TradeHistory

# 允许通过 update_fields 修改的列（其余为系统维护，禁止篡改）
_MUTABLE_FIELDS: frozenset[str] = frozenset(
    {
        "trade_date",
        "security_code",
        "security_name",
        "summary",
        "summary_code",
        "side",
        "quantity_units",
        "price_units",
        "amount_units",
        "commission_units",
        "stamp_tax_units",
        "other_fee_units",
        "cash_balance_units",
        "cash_balance_available",
        "category",
        "account_masked",
        "note",
    }
)


def encode_cursor(payload: dict[str, str]) -> str:
    """排序键 → 不透明游标（URL 安全、无填充）。"""
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def decode_cursor(cursor: str) -> dict[str, str]:
    """不透明游标 → 排序键；任何损坏都按 INVALID_CURSOR 处理。"""
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        raw = base64.urlsafe_b64decode(padded.encode("ascii"))
        data = json.loads(raw.decode("utf-8"))
    except (binascii.Error, ValueError, UnicodeDecodeError) as exc:
        raise ApiError(ErrorCode.INVALID_CURSOR, detail="游标格式错误") from exc
    if not isinstance(data, dict) or not all(isinstance(v, str) for v in data.values()):
        raise ApiError(ErrorCode.INVALID_CURSOR, detail="游标内容非法")
    return data


@dataclass(slots=True)
class TradeRow:
    """insert_many 的输入行：除 user_id 外的持久化字段（标度整数）。"""

    trade_date: date
    security_code: str
    security_name: str
    side: str
    quantity_units: int
    price_units: int
    amount_units: int
    dedupe_key: str
    batch_id: str | None = None
    summary: str | None = None
    summary_code: str | None = None
    commission_units: int = 0
    stamp_tax_units: int = 0
    other_fee_units: int = 0
    cash_balance_units: int | None = None
    cash_balance_available: bool = False
    category: str | None = None
    occurrence_idx: int = 0
    account_masked: str | None = None
    note: str | None = None
    source: str = "import"
    line_no: int | None = None
    # 人工修订注入行标记：非空表示本行是该卖出流水的人工修订补录（非真实账单）。
    revision_of: str | None = None


@dataclass(frozen=True, slots=True)
class TradeAggregate:
    """全区间流水汇总（不受明细分页 limit 影响）。金额为标度整数，buy 取绝对值。"""

    count: int
    buy_count: int
    sell_count: int
    buy_amount_units: int
    sell_amount_units: int
    net_amount_units: int


def _trade_to_row(trade: Trade) -> TradeRow:
    """ORM 行 → 输入行（供回填/测试复用）。"""
    return TradeRow(
        trade_date=trade.trade_date,
        security_code=trade.security_code,
        security_name=trade.security_name,
        side=trade.side,
        quantity_units=trade.quantity_units,
        price_units=trade.price_units,
        amount_units=trade.amount_units,
        dedupe_key=trade.dedupe_key,
        batch_id=trade.batch_id,
    )


# 只读重计算路径的轻量列集：覆盖 nav/dashboard/attribution/sectors/bridge 的全部属性访问，
# 不取 user_id/note/account_masked 等冗余列（50k 笔时列宽直接决定网络解码耗时）。
_READ_COLUMNS = (
    Trade.id,
    Trade.trade_date,
    Trade.security_code,
    Trade.security_name,
    Trade.summary,
    Trade.summary_code,
    Trade.side,
    Trade.quantity_units,
    Trade.price_units,
    Trade.amount_units,
    Trade.commission_units,
    Trade.stamp_tax_units,
    Trade.other_fee_units,
    Trade.cash_balance_units,
    Trade.category,
    Trade.dedupe_key,
    Trade.revision_of,
    Trade.version,
    Trade.line_no,
    Trade.deleted_at,
    Trade.updated_at,
    Trade.source,
)


def _balances_stmt(
    columns: Any,
    user_id: uuid.UUID,
    *,
    period_start: date | None,
    period_end: date | None,
) -> Any:
    """`balances_ordered` 的同序查询（`columns` 为 Trade 模型或显式列元组）。"""
    stmt = select(*columns) if isinstance(columns, tuple) else select(columns)
    stmt = stmt.where(Trade.user_id == user_id, Trade.deleted_at.is_(None))
    if period_start is not None:
        stmt = stmt.where(Trade.trade_date >= period_start)
    if period_end is not None:
        stmt = stmt.where(Trade.trade_date <= period_end)
    return stmt.order_by(
        Trade.trade_date.asc(),
        Trade.line_no.asc().nulls_first(),
        case((Trade.side == Side.MISSING.value, 0), else_=1).asc(),
        case(
            (Trade.category.in_(["buy", "bonus", "rights", "new_stock"]), 0),
            (Trade.category == "sell", 1),
            else_=2,
        ).asc(),
        Trade.id.asc(),
    )


class TradeRepository:
    """明细仓储；构造只注入 session，所有查询强制带 user_id。"""

    __slots__ = ("_session",)

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    # ── 写入 ────────────────────────────────────────────────
    @staticmethod
    def _to_model(user_id: uuid.UUID, row: TradeRow) -> Trade:
        """TradeRow（标度整数）→ ORM 行；id/version 由系统生成。"""
        return Trade(
            id=new_trade_id(),
            user_id=user_id,
            batch_id=row.batch_id,
            trade_date=row.trade_date,
            security_code=row.security_code,
            security_name=row.security_name,
            summary=row.summary,
            summary_code=row.summary_code,
            side=row.side,
            quantity_units=row.quantity_units,
            price_units=row.price_units,
            amount_units=row.amount_units,
            commission_units=row.commission_units,
            stamp_tax_units=row.stamp_tax_units,
            other_fee_units=row.other_fee_units,
            cash_balance_units=row.cash_balance_units,
            cash_balance_available=row.cash_balance_available,
            category=row.category,
            dedupe_key=row.dedupe_key,
            occurrence_idx=row.occurrence_idx,
            account_masked=row.account_masked,
            note=row.note,
            source=row.source,
            version=1,
            line_no=row.line_no,
            revision_of=row.revision_of,
        )

    async def insert_many(self, user_id: uuid.UUID, rows: Sequence[TradeRow]) -> int:
        """批量插入（调用方需保证 dedupe_key 在同一 user 内不冲突）。"""
        if not rows:
            return 0
        models = [self._to_model(user_id, row) for row in rows]
        self._session.add_all(models)
        await self._session.flush()
        return len(models)

    async def insert_one(self, user_id: uuid.UUID, row: TradeRow) -> Trade:
        """插入单行并返回 ORM 行（对账补差需要回传 trade_id）。"""
        model = self._to_model(user_id, row)
        self._session.add(model)
        await self._session.flush()
        return model

    async def insert_one_or_existing(self, user_id: uuid.UUID, row: TradeRow) -> tuple[Trade, bool]:
        """插入单行；若同一去重键已有有效行则返回既有行（并发自愈用保存点兜住唯一冲突）。

        返回 `(行, 是否本次新插入)`：两个对账请求同时发现同一断链时，后到者复用先到者的
        补差行，而不是抛唯一键异常或重复补差。
        """
        savepoint = await self._session.begin_nested()
        try:
            model = await self.insert_one(user_id, row)
        except IntegrityError:
            await savepoint.rollback()
            existing = await self._session.scalar(
                select(Trade).where(
                    Trade.user_id == user_id,
                    Trade.dedupe_key == row.dedupe_key,
                    Trade.occurrence_idx == row.occurrence_idx,
                    Trade.deleted_at.is_(None),
                )
            )
            if existing is None:  # pragma: no cover - 非去重键冲突
                raise
            return existing, False
        await savepoint.commit()
        return model, True

    async def add_history(
        self,
        user_id: uuid.UUID,
        trade_id: str,
        *,
        version: int,
        op: str,
        snapshot: dict[str, Any],
        changed_fields: dict[str, Any],
        actor_id: uuid.UUID | None = None,
        at: datetime | None = None,
    ) -> None:
        """追加一条变更留痕；`at` 缺省用 DB 时间，调用方通常注入 clock。"""
        self._session.add(
            TradeHistory(
                trade_id=trade_id,
                user_id=user_id,
                version=version,
                op=op,
                snapshot=snapshot,
                changed_fields=changed_fields,
                actor_id=actor_id,
                **({"at": at} if at is not None else {}),
            )
        )
        await self._session.flush()

    async def update_fields(
        self,
        user_id: uuid.UUID,
        trade_id: str,
        *,
        expected_version: int,
        changes: dict[str, Any],
    ) -> Trade:
        """乐观锁更新：version 不匹配即 VERSION_CONFLICT（并发人工修正必争）。"""
        trade = await self.by_id(user_id, trade_id)
        if trade is None:
            raise NotFoundError(detail=f"交易 {trade_id} 不存在")
        if trade.version != expected_version:
            raise ApiError(ErrorCode.VERSION_CONFLICT, detail="版本已变化")
        unknown = set(changes) - _MUTABLE_FIELDS
        if unknown:
            raise ApiError(ErrorCode.VALIDATION_ERROR, detail=f"不可修改字段: {sorted(unknown)}")
        for key, value in changes.items():
            setattr(trade, key, value)
        trade.version += 1
        await self._session.flush()
        return trade

    async def soft_delete(self, user_id: uuid.UUID, trade_id: str, *, at: datetime) -> Trade:
        trade = await self.by_id(user_id, trade_id, include_deleted=True)
        if trade is None:
            raise NotFoundError(detail=f"交易 {trade_id} 不存在")
        trade.deleted_at = at
        trade.version += 1
        await self._session.flush()
        return trade

    async def restore(self, user_id: uuid.UUID, trade_id: str) -> Trade:
        trade = await self.by_id(user_id, trade_id, include_deleted=True)
        if trade is None:
            raise NotFoundError(detail=f"交易 {trade_id} 不存在")
        # 去重键只在有效行上唯一：若同键有效行已存在（例如撤销后又重新导入），
        # 直接恢复旧行会撞唯一索引；这里显式转 422，而不是把 DB 异常暴露成 500。
        live_conflict = await self._session.scalar(
            select(Trade.id).where(
                Trade.user_id == user_id,
                Trade.dedupe_key == trade.dedupe_key,
                Trade.occurrence_idx == trade.occurrence_idx,
                Trade.deleted_at.is_(None),
                Trade.id != trade.id,
            )
        )
        if live_conflict is not None:
            raise ApiError(
                ErrorCode.VALIDATION_ERROR,
                detail="同去重键的有效流水已存在（可能已重新导入），无法恢复该行",
            )
        trade.deleted_at = None
        trade.version += 1
        await self._session.flush()
        return trade

    async def soft_delete_by_batch(
        self,
        user_id: uuid.UUID,
        batch_id: str,
        *,
        at: datetime,
        only_version_1: bool = True,
    ) -> int:
        """撤销导入：只软删该批次写入、且未被人工改过（version=1）的行。

        返回值只计入直接被本批次写入的行，不包括后续额外软删的人工修订注入行（见
        `soft_delete_revisions_for_batch`），以便调用方把两类脏数据分开计数和报告。
        """
        trades = await self._session.scalars(
            select(Trade).where(
                Trade.user_id == user_id,
                Trade.batch_id == batch_id,
                Trade.deleted_at.is_(None),
            )
        )
        count = 0
        for trade in trades:
            if only_version_1 and trade.version != 1:
                continue
            trade.deleted_at = at
            trade.version += 1
            count += 1
        await self._session.flush()
        return count

    async def soft_delete_revisions_for_batch(
        self, user_id: uuid.UUID, batch_id: str, *, at: datetime
    ) -> int:
        """撤销导入时顺带清理脏数据：revision_of 指向本批次交易的人工修订注入行。

        修订注入行 `batch_id=NULL`（不参与批次归属），但一旦被修订的导入行撤销，
        注入行就失去存在前提——如果不清理，后续任何资产/收益重算都会以"手工买入"
        的形式凭空计入这两条现金腿。

        覆盖范围：本批次所有导入行的 trade_id 都纳入（包括已被人工改过 v>1 或
        已软删的），避免漏掉任何 revision_of 关联。
        """
        all_batch_ids = set(
            await self._session.scalars(
                select(Trade.id).where(Trade.user_id == user_id, Trade.batch_id == batch_id)
            )
        )
        if not all_batch_ids:
            return 0
        revision_rows = await self._session.scalars(
            select(Trade).where(
                Trade.user_id == user_id,
                Trade.revision_of.in_(all_batch_ids),
                Trade.deleted_at.is_(None),
            )
        )
        count = 0
        for trade in revision_rows:
            trade.deleted_at = at
            trade.version += 1
            count += 1
        await self._session.flush()
        return count

    async def soft_delete_range(
        self,
        user_id: uuid.UUID,
        *,
        date_from: date,
        date_to: date,
        at: datetime,
        account: str | None = None,
    ) -> int:
        """replace_range：软删区间内旧行，避免新账单与旧数据重复计入。

        `account` 非空时只删该资金子账户的旧行（多子账户账单各自覆盖自己的区段）。

        人工修订注入行（`revision_of IS NOT NULL`）不参与区间覆盖：它们不对应账单原文，
        只由修订接口自身覆盖/撤回；否则重新导入同一区段会静默删掉用户的成本补录。
        """
        stmt = select(Trade).where(
            Trade.user_id == user_id,
            Trade.trade_date >= date_from,
            Trade.trade_date <= date_to,
            Trade.deleted_at.is_(None),
            Trade.revision_of.is_(None),
        )
        if account is not None:
            stmt = stmt.where(Trade.account_masked == account)
        trades = await self._session.scalars(stmt)
        count = 0
        for trade in trades:
            trade.deleted_at = at
            trade.version += 1
            count += 1
        await self._session.flush()
        return count

    # ── 读取 ────────────────────────────────────────────────
    async def by_id(
        self, user_id: uuid.UUID, trade_id: str, *, include_deleted: bool = False
    ) -> Trade | None:
        stmt = select(Trade).where(Trade.user_id == user_id, Trade.id == trade_id)
        if not include_deleted:
            stmt = stmt.where(Trade.deleted_at.is_(None))
        return await self._session.scalar(stmt)

    async def page(
        self,
        user_id: uuid.UUID,
        *,
        cursor: str | None = None,
        limit: int,
        security_code: str | None = None,
        side: str | None = None,
        date_from: date | None = None,
        date_to: date | None = None,
        category: str | None = None,
        categories: Sequence[str] | None = None,
        include_deleted: bool = False,
        dedupe_keys: Sequence[str] | None = None,
        exclude_dedupe_keys: Sequence[str] | None = None,
        sort: str = "-trade_date",
    ) -> tuple[list[Trade], str | None]:
        """按 (trade_date, line_no, id) 游标翻页；`sort=trade_date` 升序，其余保持降序。"""
        ascending = sort == "trade_date"
        capped = max(1, min(limit, CURSOR_MAX_LIMIT))
        stmt = select(Trade).where(Trade.user_id == user_id)
        if not include_deleted:
            stmt = stmt.where(Trade.deleted_at.is_(None))
        if dedupe_keys is not None:
            stmt = stmt.where(Trade.dedupe_key.in_(list(dedupe_keys)))
        if exclude_dedupe_keys is not None:
            stmt = stmt.where(Trade.dedupe_key.not_in(list(exclude_dedupe_keys)))
        if security_code is not None:
            stmt = stmt.where(Trade.security_code == security_code)
        if side is not None:
            stmt = stmt.where(Trade.side == side)
        if categories:
            # 多选：逐个展开语义分组（buy 含打新中签 new_stock）后并集过滤。
            stmt = stmt.where(Trade.category.in_(expand_bill_categories(categories)))
        elif category is not None:
            # 语义分组：category=buy 同时命中打新中签 new_stock。
            stmt = stmt.where(Trade.category.in_(expand_bill_category(category)))
        if date_from is not None:
            stmt = stmt.where(Trade.trade_date >= date_from)
        if date_to is not None:
            stmt = stmt.where(Trade.trade_date <= date_to)
        if cursor is not None:
            payload = decode_cursor(cursor)
            try:
                cursor_date = date.fromisoformat(payload["d"])
                raw_line = payload["l"]
                cursor_line = int(raw_line) if raw_line else None
                cursor_id = payload["i"]
            except (KeyError, ValueError) as exc:
                raise ApiError(ErrorCode.INVALID_CURSOR, detail="游标字段缺失") from exc
            if cursor_line is None:
                # 行号为空的行排在同日最后，下一页只能是同为空的更小 id。
                stmt = stmt.where(
                    or_(
                        Trade.trade_date > cursor_date
                        if ascending
                        else Trade.trade_date < cursor_date,
                        and_(
                            Trade.trade_date == cursor_date,
                            Trade.line_no.is_(None),
                            Trade.id > cursor_id if ascending else Trade.id < cursor_id,
                        ),
                    )
                )
            else:
                stmt = stmt.where(
                    or_(
                        Trade.trade_date > cursor_date
                        if ascending
                        else Trade.trade_date < cursor_date,
                        and_(
                            Trade.trade_date == cursor_date,
                            or_(
                                Trade.line_no.is_(None),
                                Trade.line_no > cursor_line
                                if ascending
                                else Trade.line_no < cursor_line,
                                and_(
                                    Trade.line_no == cursor_line,
                                    Trade.id > cursor_id if ascending else Trade.id < cursor_id,
                                ),
                            ),
                        ),
                    )
                )
        if ascending:
            stmt = stmt.order_by(
                Trade.trade_date.asc(), Trade.line_no.asc().nulls_last(), Trade.id.asc()
            )
        else:
            stmt = stmt.order_by(
                Trade.trade_date.desc(), Trade.line_no.desc().nulls_last(), Trade.id.desc()
            )
        stmt = stmt.limit(capped + 1)
        rows = list(await self._session.scalars(stmt))
        has_more = len(rows) > capped
        rows = rows[:capped]
        next_cursor = None
        if has_more and rows:
            last = rows[-1]
            next_cursor = encode_cursor(
                {
                    "d": last.trade_date.isoformat(),
                    "l": "" if last.line_no is None else str(last.line_no),
                    "i": last.id,
                }
            )
        return rows, next_cursor

    async def aggregate(
        self,
        user_id: uuid.UUID,
        *,
        security_code: str | None = None,
        side: str | None = None,
        date_from: date | None = None,
        date_to: date | None = None,
        category: str | None = None,
        categories: Sequence[str] | None = None,
        include_deleted: bool = False,
        dedupe_keys: Sequence[str] | None = None,
    ) -> TradeAggregate:
        """与 page 同过滤条件、按 side 汇总全区间笔数与金额（buy 金额取绝对值）。"""
        stmt = (
            select(Trade.side, func.count(), func.coalesce(func.sum(Trade.amount_units), 0))
            .where(Trade.user_id == user_id)
            .group_by(Trade.side)
        )
        if not include_deleted:
            stmt = stmt.where(Trade.deleted_at.is_(None))
        if dedupe_keys is not None:
            stmt = stmt.where(Trade.dedupe_key.in_(list(dedupe_keys)))
        if security_code is not None:
            stmt = stmt.where(Trade.security_code == security_code)
        if side is not None:
            stmt = stmt.where(Trade.side == side)
        if categories:
            stmt = stmt.where(Trade.category.in_(expand_bill_categories(categories)))
        elif category is not None:
            stmt = stmt.where(Trade.category.in_(expand_bill_category(category)))
        if date_from is not None:
            stmt = stmt.where(Trade.trade_date >= date_from)
        if date_to is not None:
            stmt = stmt.where(Trade.trade_date <= date_to)
        total = 0
        buy_count = 0
        sell_count = 0
        buy_units = 0
        sell_units = 0
        net_units = 0
        for row_side, row_count, row_amount in (await self._session.execute(stmt)).all():
            count = int(row_count or 0)
            amount = int(row_amount or 0)
            total += count
            net_units += amount
            if row_side == Side.BUY.value:
                buy_count += count
                buy_units += amount
            elif row_side == Side.SELL.value:
                sell_count += count
                sell_units += amount
        return TradeAggregate(
            count=total,
            buy_count=buy_count,
            sell_count=sell_count,
            buy_amount_units=abs(buy_units),
            sell_amount_units=abs(sell_units),
            net_amount_units=net_units,
        )

    async def category_counts(
        self,
        user_id: uuid.UUID,
        *,
        security_code: str | None = None,
        side: str | None = None,
        date_from: date | None = None,
        date_to: date | None = None,
        category: str | None = None,
        categories: Sequence[str] | None = None,
        include_deleted: bool = False,
        dedupe_keys: Sequence[str] | None = None,
    ) -> dict[str, int]:
        """与 page/aggregate 同过滤条件，按账单分类聚合全部命中行（不受明细分页上限影响）。

        返回 `{category_code: count}`；`category` 为 NULL 的行走空字符串键，由调用方映射
        「未分类」。SQL 侧 group by 保证计数覆盖全区间，而不是从截断后的 items 反推。
        """
        stmt = (
            select(Trade.category, func.count())
            .where(Trade.user_id == user_id)
            .group_by(Trade.category)
        )
        if not include_deleted:
            stmt = stmt.where(Trade.deleted_at.is_(None))
        if dedupe_keys is not None:
            stmt = stmt.where(Trade.dedupe_key.in_(list(dedupe_keys)))
        if security_code is not None:
            stmt = stmt.where(Trade.security_code == security_code)
        if side is not None:
            stmt = stmt.where(Trade.side == side)
        if categories:
            stmt = stmt.where(Trade.category.in_(expand_bill_categories(categories)))
        elif category is not None:
            stmt = stmt.where(Trade.category.in_(expand_bill_category(category)))
        if date_from is not None:
            stmt = stmt.where(Trade.trade_date >= date_from)
        if date_to is not None:
            stmt = stmt.where(Trade.trade_date <= date_to)
        rows = (await self._session.execute(stmt)).all()
        return {str(code or ""): int(count or 0) for code, count in rows}

    async def history(self, user_id: uuid.UUID, trade_id: str) -> list[TradeHistory]:
        rows = await self._session.scalars(
            select(TradeHistory)
            .where(TradeHistory.user_id == user_id, TradeHistory.trade_id == trade_id)
            .order_by(TradeHistory.version, TradeHistory.id)
        )
        return list(rows)

    async def balances_ordered(
        self,
        user_id: uuid.UUID,
        *,
        period_start: date | None = None,
        period_end: date | None = None,
    ) -> list[Trade]:
        """对账用的余额链：按业务发生顺序升序（日期 → 行号 → 补差行优先 → id）。

        对账补差行（side=missing）与断链行共用 line_no，必须排在断链行之前，
        这样 `上一行余额 + 补差金额 == 补差行余额` 与 `补差行余额 + 断链行金额 == 断链行余额`
        两条链式断言都能成立。
        """
        stmt = _balances_stmt(Trade, user_id, period_start=period_start, period_end=period_end)
        return list(await self._session.scalars(stmt))

    async def balances_ordered_rows(
        self,
        user_id: uuid.UUID,
        *,
        period_start: date | None = None,
        period_end: date | None = None,
    ) -> list[Any]:
        """与 `balances_ordered` 同过滤/同排序的只读轻量行（Core 列查询，不构造 ORM 实体）。

        行对象属性名与 Trade 列名一致（`row.security_code` ...）；只读列集不含
        user_id/note/account_masked 等未在重计算路径使用的列。仅供不写库的重计算读路径
        （nav/dashboard/attribution/sectors/bridge）使用；需要 ORM 身份或写回的路径
        必须继续用 `balances_ordered`。
        """
        stmt = _balances_stmt(
            _READ_COLUMNS, user_id, period_start=period_start, period_end=period_end
        )
        return list((await self._session.execute(stmt)).all())

    async def first_bill(self, user_id: uuid.UUID, *, account: str | None = None) -> Trade | None:
        """库内首条账单（未删除），顺序与 `balances_ordered` 一致。"""
        stmt = select(Trade).where(Trade.user_id == user_id, Trade.deleted_at.is_(None))
        if account is not None:
            stmt = stmt.where(Trade.account_masked == account)
        stmt = stmt.order_by(
            Trade.trade_date.asc(),
            Trade.line_no.asc().nulls_first(),
            case((Trade.side == Side.MISSING.value, 0), else_=1).asc(),
            case(
                (Trade.category.in_(["buy", "bonus", "rights", "new_stock"]), 0),
                (Trade.category == "sell", 1),
                else_=2,
            ).asc(),
            Trade.id.asc(),
        ).limit(1)
        return await self._session.scalar(stmt)

    async def last_bill(self, user_id: uuid.UUID, *, account: str | None = None) -> Trade | None:
        """库内最后一条账单（未删除），与 `first_bill` 严格逆序。"""
        stmt = select(Trade).where(Trade.user_id == user_id, Trade.deleted_at.is_(None))
        if account is not None:
            stmt = stmt.where(Trade.account_masked == account)
        stmt = stmt.order_by(
            Trade.trade_date.desc(),
            Trade.line_no.desc().nulls_last(),
            case((Trade.side == Side.MISSING.value, 0), else_=1).desc(),
            case(
                (Trade.category.in_(["buy", "bonus", "rights", "new_stock"]), 0),
                (Trade.category == "sell", 1),
                else_=2,
            ).desc(),
            Trade.id.desc(),
        ).limit(1)
        return await self._session.scalar(stmt)

    async def bill_on_date(
        self, user_id: uuid.UUID, day: date, *, account: str | None = None
    ) -> Trade | None:
        """库内该日期是否已有账单（用于判断文件首日是否已被覆盖）。"""
        stmt = select(Trade).where(
            Trade.user_id == user_id,
            Trade.deleted_at.is_(None),
            Trade.trade_date == day,
        )
        if account is not None:
            stmt = stmt.where(Trade.account_masked == account)
        stmt = stmt.order_by(
            Trade.line_no.asc().nulls_first(),
            case((Trade.side == Side.MISSING.value, 0), else_=1).asc(),
            case(
                (Trade.category.in_(["buy", "bonus", "rights", "new_stock"]), 0),
                (Trade.category == "sell", 1),
                else_=2,
            ).asc(),
            Trade.id.asc(),
        ).limit(1)
        return await self._session.scalar(stmt)

    async def bill_before(
        self, user_id: uuid.UUID, day: date, *, account: str | None = None
    ) -> Trade | None:
        """库内早于 `day` 的最后一条账单（覆盖区段前接缝）。"""
        stmt = select(Trade).where(
            Trade.user_id == user_id,
            Trade.deleted_at.is_(None),
            Trade.trade_date < day,
        )
        if account is not None:
            stmt = stmt.where(Trade.account_masked == account)
        stmt = stmt.order_by(
            Trade.trade_date.desc(),
            Trade.line_no.desc().nulls_last(),
            case((Trade.side == Side.MISSING.value, 0), else_=1).desc(),
            case(
                (Trade.category.in_(["buy", "bonus", "rights", "new_stock"]), 0),
                (Trade.category == "sell", 1),
                else_=2,
            ).desc(),
            Trade.id.desc(),
        ).limit(1)
        return await self._session.scalar(stmt)

    async def bill_after(
        self, user_id: uuid.UUID, day: date, *, account: str | None = None
    ) -> Trade | None:
        """库内晚于 `day` 的第一条账单（覆盖区段后接缝）。"""
        stmt = select(Trade).where(
            Trade.user_id == user_id,
            Trade.deleted_at.is_(None),
            Trade.trade_date > day,
        )
        if account is not None:
            stmt = stmt.where(Trade.account_masked == account)
        stmt = stmt.order_by(
            Trade.trade_date.asc(),
            Trade.line_no.asc().nulls_first(),
            case((Trade.side == Side.MISSING.value, 0), else_=1).asc(),
            case(
                (Trade.category.in_(["buy", "bonus", "rights", "new_stock"]), 0),
                (Trade.category == "sell", 1),
                else_=2,
            ).asc(),
            Trade.id.asc(),
        ).limit(1)
        return await self._session.scalar(stmt)

    async def list_by_batch(
        self,
        user_id: uuid.UUID,
        batch_id: str,
        *,
        side: str | None = None,
        include_deleted: bool = False,
        limit: int = 500,
    ) -> list[Trade]:
        """按批次列流水（补差行详情/审计用）；默认只看未删除行。"""
        stmt = select(Trade).where(Trade.user_id == user_id, Trade.batch_id == batch_id)
        if not include_deleted:
            stmt = stmt.where(Trade.deleted_at.is_(None))
        if side is not None:
            stmt = stmt.where(Trade.side == side)
        stmt = stmt.order_by(
            Trade.trade_date.asc(), Trade.line_no.asc().nulls_first(), Trade.id.asc()
        )
        stmt = stmt.limit(max(1, min(limit, 1000)))
        return list(await self._session.scalars(stmt))

    async def count_fills_by_batches(
        self, user_id: uuid.UUID, batch_ids: Sequence[str]
    ) -> dict[str, int]:
        """批量统计每个批次的系统补差行数（批次列表/详情的 filled_count）。"""
        ids = [batch_id for batch_id in batch_ids if batch_id]
        if not ids:
            return {}
        rows = await self._session.execute(
            select(Trade.batch_id, func.count())
            .where(
                Trade.user_id == user_id,
                Trade.batch_id.in_(ids),
                Trade.side == Side.MISSING.value,
                Trade.deleted_at.is_(None),
            )
            .group_by(Trade.batch_id)
        )
        return {str(batch_id): int(count) for batch_id, count in rows}

    async def latest_trade_date(self, user_id: uuid.UUID) -> date | None:
        """用户最近一条有效流水的业务日（页面 data_as_of 血缘）。"""
        stmt = select(func.max(Trade.trade_date)).where(
            Trade.user_id == user_id, Trade.deleted_at.is_(None)
        )
        return await self._session.scalar(stmt)

    async def count_by_filters(
        self,
        user_id: uuid.UUID,
        *,
        security_code: str | None = None,
        side: str | None = None,
        date_from: date | None = None,
        date_to: date | None = None,
        category: str | None = None,
        include_deleted: bool = False,
    ) -> int:
        stmt = select(func.count()).select_from(Trade).where(Trade.user_id == user_id)
        if not include_deleted:
            stmt = stmt.where(Trade.deleted_at.is_(None))
        if security_code is not None:
            stmt = stmt.where(Trade.security_code == security_code)
        if side is not None:
            stmt = stmt.where(Trade.side == side)
        if category is not None:
            stmt = stmt.where(Trade.category.in_(expand_bill_category(category)))
        if date_from is not None:
            stmt = stmt.where(Trade.trade_date >= date_from)
        if date_to is not None:
            stmt = stmt.where(Trade.trade_date <= date_to)
        return int(await self._session.scalar(stmt) or 0)

    async def all_for_export(
        self,
        user_id: uuid.UUID,
        *,
        date_from: date | None = None,
        date_to: date | None = None,
        include_deleted: bool = False,
    ) -> list[Trade]:
        stmt = select(Trade).where(Trade.user_id == user_id)
        if not include_deleted:
            stmt = stmt.where(Trade.deleted_at.is_(None))
        if date_from is not None:
            stmt = stmt.where(Trade.trade_date >= date_from)
        if date_to is not None:
            stmt = stmt.where(Trade.trade_date <= date_to)
        stmt = stmt.order_by(
            Trade.trade_date.asc(), Trade.line_no.asc().nulls_first(), Trade.id.asc()
        )
        return list(await self._session.scalars(stmt))

    async def existing_dedupe_keys(self, user_id: uuid.UUID, keys: Sequence[str]) -> set[str]:
        """批量查仍有效的去重键，供导入跳过重复行。

        只统计未软删的行：已撤销/被区间替换软删的行不能继续占着去重键，否则
        re-import 会把整批行静默 skip 掉（表现为“导入成功但流水为空”）。
        """
        if not keys:
            return set()
        rows = await self._session.scalars(
            select(Trade.dedupe_key).where(
                Trade.user_id == user_id,
                Trade.deleted_at.is_(None),
                Trade.dedupe_key.in_(keys),
            )
        )
        return set(rows)

    async def list_all(self, user_id: uuid.UUID) -> list[Trade]:
        """分类复算用：遍历用户全部未删除明细。"""
        return list(
            await self._session.scalars(
                select(Trade).where(Trade.user_id == user_id, Trade.deleted_at.is_(None))
            )
        )


def _utcnow() -> datetime:
    """兜底时钟（tz-aware UTC）；业务调用应优先注入 Clock。"""
    return datetime.now(tz=UTC)


__all__ = [
    "TradeRepository",
    "TradeRow",
    "decode_cursor",
    "encode_cursor",
]
