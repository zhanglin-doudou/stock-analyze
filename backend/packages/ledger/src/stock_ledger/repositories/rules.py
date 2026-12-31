"""摘要分类规则仓储 + 一期系统默认规则静电数据。

规则存在的原因：券商摘要文本千人千面，业务分类不能硬编码在代码里。系统规则
（`user_id IS NULL`）开箱即用，用户可再叠加自己的规则或调整优先级。
`seed_system_rules` 幂等：系统规则是**代码资产**，重复调用只补缺 / 同步词表变更 /
清理废弃的系统码，不会重复写入（NULLS NOT DISTINCT 唯一约束兜底）。

词汇一致性（G3 / P1-8）：非交易资金业务的默认规则直接复用解析器 `parsers/columns.py`
的同一份词表（`TRANSFER_SUMMARY_KEYWORDS` 等），避免「解析器认识、分类器不认识」导致
真实账单误隔离。规则码（`code`）同时作为写入 `trade.summary_code` 的短码，因此系统码
一律 ≤16 字符（与 `Trade.summary_code String(16)` 对齐）。
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from typing import Any

from sqlalchemy import delete, or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from stock_contracts.errors import ApiError, ErrorCode, NotFoundError
from stock_platform.ids import rule_id as new_rule_id

from stock_ledger.models import SummaryRule
from stock_ledger.parsers.columns import TRANSFER_SUMMARY_KEYWORDS

# `trade.summary_code` 列宽（String(16)）：规则码超长时宁可不写，也不截断制造歧义。
SUMMARY_CODE_MAX_LENGTH = 16

# 一期系统默认规则：(code, name, category, side, match_type, pattern, priority)
# 顺序即同一 priority 下的兜底顺序；`sys_fee` 的 contains "费" 优先级最低（90），
# 保证「股息红利税」「银行转存」等语义明确的摘要不会被宽泛的「费」吃掉。
# 买卖类规则统一 `side="both"`：分类由摘要决定（方向另有 Trade.side 字段承载），
# 避免账单侧记录不一致（如合成夹具摘要与买卖标志随机组合）把本可分类的行误隔离。
_BASE_SYSTEM_RULES: tuple[tuple[str, str, str, str, str, str, int], ...] = (
    ("sys_buy_stock", "证券买入→买入", "buy", "both", "contains", "证券买入", 10),
    ("sys_sell_stock", "证券卖出→卖出", "sell", "both", "contains", "证券卖出", 10),
    ("sys_buy_plain", "买入→买入", "buy", "both", "exact", "买入", 20),
    ("sys_sell_plain", "卖出→卖出", "sell", "both", "exact", "卖出", 20),
    # 省心投申购确认（华泰基金投顾）：主账户资金转出到省心投投顾账户，转出动作不在
    # 账单留记录——该行视同银行转出，归资金划转（解析器已转成 CASH 资金行，设计 D14）。
    # 必须 exact 且 priority 高于基金「申购确认→买入」(15)，否则会被误分类成基金申购。
    (
        "sys_sxt_out",
        "[省心投]申购确认→资金划转",
        "transfer",
        "both",
        "exact",
        "[省心投]申购确认",
        12,
    ),
    (
        "sys_sxt_in",
        "[省心投]赎回确认→资金划转",
        "transfer",
        "both",
        "exact",
        "[省心投]赎回确认",
        12,
    ),
    # 券商行为（broker_action）：券商侧的份额锁定/登记动作，不扣款、不影响持仓、不计成本。
    # 优先级 11 必须早于「新股申购」(14) 与基金「申购确认」(15)，否则「申购中签」
    # 「申购还款」「新股入账」会被抢去 new_stock 并虚增持仓/成本。
    ("sys_brk_win", "申购中签→券商行为", "broker_action", "both", "contains", "申购中签", 11),
    ("sys_brk_repay", "申购还款→券商行为", "broker_action", "both", "contains", "申购还款", 11),
    ("sys_brk_arrive", "新股入账→券商行为", "broker_action", "both", "contains", "新股入账", 11),
    ("sys_brk_arrive_t", "新股入帐→券商行为", "broker_action", "both", "contains", "新股入帐", 11),
    ("sys_brk_cleanup", "证券清理→券商行为", "broker_action", "both", "contains", "证券清理", 11),
    # 托管划转：份额在托管账户间转移，无资金流（发生金额 0），属登记动作。
    # 摘要常带「[省心投]」前缀且折行（「[省心投]转\n托管确认」），匹配前统一归一。
    ("sys_brk_rehold", "转托管→券商行为", "broker_action", "both", "contains", "转托管", 11),
    ("sys_brk_hold_out", "托管转出→券商行为", "broker_action", "both", "contains", "托管转出", 11),
    ("sys_brk_hold_in", "托管转入→券商行为", "broker_action", "both", "contains", "托管转入", 11),
    # 不扣款的认购/上市登记：摘要只记「可转债认购」「新股上市」或裸「认购」「上市」，
    # 没有资金流、也不产生持仓变动，一律归券商行为；priority 11 保证不被新股/买入规则抢走。
    # 用具体词或精确匹配，避免把真正扣款的「新股认购」「市值认购资金扣收」也吃进来。
    (
        "sys_brk_cb_sub",
        "可转债认购→券商行为",
        "broker_action",
        "both",
        "contains",
        "可转债认购",
        11,
    ),
    ("sys_brk_new_list", "新股上市→券商行为", "broker_action", "both", "contains", "新股上市", 11),
    ("sys_brk_sub", "认购→券商行为", "broker_action", "both", "exact", "认购", 11),
    ("sys_brk_regis", "登记→券商行为", "broker_action", "both", "contains", "登记", 11),
    ("sys_brk_list", "上市→券商行为", "broker_action", "both", "exact", "上市", 11),
    # 新股/可转债申购（新口径）：只认真正扣款的缴款形态——「新股申购确认缴款」
    # 「新股申购」「新股认购」「认购清算」。「中签」「上市」等登记/行情事件不再单独归入
    # （登记类见上方 broker_action；上市后卖出统一走 sell）。
    # 优先级 14 早于基金「申购确认」(15)，保证「新股申购确认缴款」不被当成基金买入；
    # 零金额降级（classify._CATEGORY_ZERO_AMOUNT_FALLBACK）：规则表本身只负责 pattern 匹配，
    # 发生金额=0 的登记动作（如中签登记、获配登记）在分类应用层自动降级为 broker_action，
    # 避免把不扣款的登记行误判为建仓并虚增持仓成本。
    (
        "sys_new_stock",
        "新股申购确认缴款→新股申购",
        "new_stock",
        "both",
        "contains",
        "新股申购确认缴款",
        14,
    ),
    ("sys_new_apply", "新股申购→新股申购", "new_stock", "both", "contains", "新股申购", 14),
    ("sys_new_sub", "新股认购→新股申购", "new_stock", "both", "contains", "新股认购", 14),
    ("sys_new_pay", "认购清算→新股申购", "new_stock", "both", "contains", "认购清算", 14),
    # 上市后卖出统一走 sell：新股口径收窄后含「新股」的规则只认建仓，这里给「新股卖出」
    # 这类非标准卖出摘要一个明确落点（不能只靠 exact「卖出」，否则会整行隔离）。
    ("sys_new_sell", "新股卖出→卖出", "sell", "both", "contains", "新股卖出", 13),
    # 未中签/未成交/退回的资金腿：申购冻结/解冻、退款只有现金进出，没有持仓与成本，
    # 归资金划转（外部现金流，不进收益）。早于「新股申购」(14) 与基金「申购确认」(15)。
    ("sys_sub_freeze", "申购冻结→资金划转", "transfer", "both", "contains", "申购冻结", 12),
    ("sys_sub_unfreeze", "申购解冻→资金划转", "transfer", "both", "contains", "申购解冻", 12),
    ("sys_sub_refund", "申购退款→资金划转", "transfer", "both", "contains", "申购退款", 12),
    ("sys_win_refund", "中签退款→资金划转", "transfer", "both", "contains", "中签退款", 12),
    # 跨行转账：与银证/存管同属外部资金流，但不在 `TRANSFER_SUMMARY_KEYWORDS` 里
    # （解析器把跨行行归 NON_TRADE，资金腿仍需分类），单独成规则；码长须 ≤16。
    ("sys_cross_in", "跨行转入→资金划转", "transfer", "both", "contains", "跨行转入", 12),
    ("sys_cross_out", "跨行转出→资金划转", "transfer", "both", "contains", "跨行转出", 12),
    # 银证转入/转出不在这里重复定义：`TRANSFER_SUMMARY_KEYWORDS` 已逐词生成
    # `sys_syb_in` / `sys_syb_out`（priority 30），再写一条同 pattern 的规则会造成
    # 「同一摘要两条规则竞争」，也让词表同源校验失配。
    # 市值认购资金扣收：按市值认购可转债/新股的缴款腿（解析器已转成 CASH 资金行），
    # 只有资金流出、没有证券代码，属于广义资金划转而不是打新建仓。exact + priority 12
    # 必须早于「认购」(14)，否则会被 sys_new_sub 抢成 new_stock 并给 CASH 伪代码记成本。
    # 与其它规则一致：只预填建议分类，仍需用户在类型步骤整步确认。
    (
        "sys_mkt_sub_out",
        "市值认购资金扣收→资金划转",
        "transfer",
        "both",
        "exact",
        "市值认购资金扣收",
        12,
    ),
    # 基金申赎确认（基金账单通常没有「买卖标志」列，摘要只写「申购/赎回确认」）：
    # 方向由 Category 决定（申购确认→buy，赎回确认→sell），解析器不再从摘要推断方向。
    # priority 15 晚于券商行为(11)与新股申购(14)，保证「新股申购确认缴款」先归打新。
    ("sys_fund_buy", "申购确认→买入", "buy", "both", "contains", "申购确认", 15),
    ("sys_redeem", "赎回确认→卖出", "sell", "both", "contains", "赎回确认", 15),
    # 股息红利税（含「股息红利税\n补缴」）优先于通用「股息」规则：按分红口径入账，
    # 负数金额直接冲减分红收入，而不是单独计入交易费用。
    ("sys_div_tax", "股息红利税→分红", "dividend", "both", "contains", "红利税", 25),
    ("sys_dividend", "红利入账→分红", "dividend", "both", "exact", "红利入账", 30),
    ("sys_div_bonus_1", "股息→分红", "dividend", "both", "contains", "股息", 40),
    ("sys_div_bonus_2", "派息→分红", "dividend", "both", "contains", "派息", 40),
    # 基金分红发放（红利再投/现金分红）：与「红利入账」同口径，不能被宽泛「费」规则吞掉。
    ("sys_div_paid", "红利发放→分红", "dividend", "both", "contains", "红利发放", 30),
    ("sys_interest", "利息归本→利息", "interest", "both", "contains", "利息", 50),
    # 配股（含「配股缴款」）：既有股票变更也有扣费，属 rights；优先级 13 早于
    # new_stock(14)，保证「配股缴款」不会被「新股/申购」类规则抢走。
    ("sys_rights", "配股→配股", "rights", "both", "contains", "配股", 13),
    # 送股/转增/送转：送转行「数量>0 且发生金额=0」，落 category=other，review 侧
    # 据此映射成 core FIFO 的 BONUS 事件（不新增枚举值，沿用已有 other 分类）。
    # 优先级 45：晚于配股(13)/新股申购(14)、早于通用「费」(90)，且不会抢走
    # 「银行转存」(30) 等资金划转规则。
    ("sys_bonus_stock", "送股→公司行为", "rights", "both", "contains", "送股", 45),
    ("sys_bonus_cap", "转增→公司行为", "rights", "both", "contains", "转增", 45),
    ("sys_bonus_split", "送转→公司行为", "rights", "both", "contains", "送转", 45),
    ("sys_fee", "费用→手续费", "fee", "both", "contains", "费", 90),
)

# 资金划转（银证转账 / 转存管）规则：与解析器共用同一份关键词表，逐词生成、码短可落 summary_code。
_TRANSFER_RULE_CODES: tuple[str, ...] = (
    "sys_bank_in",
    "sys_bank_out",
    "sys_transfer_in",
    "sys_transfer_out",
    "sys_custody_in",
    "sys_custody_out",
    "sys_asset_in",
    "sys_syb_in",
    "sys_syb_out",
)
_TRANSFER_RULE_NAMES: tuple[str, ...] = (
    "银行转证券→资金划转",
    "证券转银行→资金划转",
    "银行转存→资金划转",
    "银行转取→资金划转",
    "转存管转入→资金划转",
    "转存管转出→资金划转",
    "资管转让资金上账→赎回",
    "银证转入→资金划转",
    "银证转出→资金划转",
)
# 「资管转让资金上账」是华泰资管转让的货基赎回资金腿（如 940018），
# 必须落 sell 才能与份额腿配对、避免现金与货基余额双计；其余仍是资金划转。
_TRANSFER_RULE_CATEGORIES: tuple[str, ...] = (
    "transfer",
    "transfer",
    "transfer",
    "transfer",
    "transfer",
    "transfer",
    "sell",
    "transfer",
    "transfer",
)

SYSTEM_RULES: tuple[tuple[str, str, str, str, str, str, int], ...] = (
    *_BASE_SYSTEM_RULES,
    *(
        (code, name, category, "both", "contains", keyword, 30)
        for code, name, category, keyword in zip(
            _TRANSFER_RULE_CODES,
            _TRANSFER_RULE_NAMES,
            _TRANSFER_RULE_CATEGORIES,
            TRANSFER_SUMMARY_KEYWORDS,
            strict=True,
        )
    ),
)

_SYSTEM_RULE_CODES: tuple[str, ...] = tuple(code for code, *_ in SYSTEM_RULES)


_MUTABLE_FIELDS: frozenset[str] = frozenset(
    {"name", "category", "side", "match_type", "pattern", "priority", "enabled"}
)


class SummaryRuleRepository:
    """用户分类规则读写（含系统默认规则）。"""

    __slots__ = ("_session",)

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def list_enabled(self, user_id: uuid.UUID) -> list[SummaryRule]:
        """按优先级升序返回生效规则：系统规则 + 用户规则（用户规则同优先级后置）。"""
        stmt = (
            select(SummaryRule)
            .where(
                SummaryRule.enabled.is_(True),
                (SummaryRule.user_id == user_id) | (SummaryRule.user_id.is_(None)),
            )
            .order_by(
                SummaryRule.priority.asc(),
                SummaryRule.is_system.asc(),
                SummaryRule.id.asc(),
            )
        )
        return list(await self._session.scalars(stmt))

    async def list_for_user(self, user_id: uuid.UUID) -> list[SummaryRule]:
        """API-022 列表用：系统规则 + 本人规则（**含 disabled**，供规则管理界面回显）。

        与 `list_enabled` 的区别：这里不筛 `enabled`，否则用户停用的规则会在
        CRUD 列表里"消失"，无法再启用。排序口径与 `list_enabled` 一致。
        """
        stmt = (
            select(SummaryRule)
            .where(
                (SummaryRule.user_id == user_id) | (SummaryRule.user_id.is_(None)),
            )
            .order_by(
                SummaryRule.priority.asc(),
                SummaryRule.is_system.asc(),
                SummaryRule.id.asc(),
            )
        )
        return list(await self._session.scalars(stmt))

    async def by_id(self, user_id: uuid.UUID, rule_id: str) -> SummaryRule | None:
        """系统规则对所有人可见；用户规则仅归属者可见。"""
        return await self._session.scalar(
            select(SummaryRule).where(
                SummaryRule.id == rule_id,
                (SummaryRule.user_id == user_id) | (SummaryRule.user_id.is_(None)),
            )
        )

    async def create(
        self,
        user_id: uuid.UUID,
        *,
        code: str,
        name: str,
        category: str,
        side: str = "both",
        match_type: str = "exact",
        pattern: str,
        priority: int = 100,
        enabled: bool = True,
    ) -> SummaryRule:
        if side not in ("buy", "sell", "both"):
            raise ApiError(ErrorCode.VALIDATION_ERROR, detail="side 非法")
        if match_type not in ("exact", "prefix", "contains", "regex"):
            raise ApiError(ErrorCode.VALIDATION_ERROR, detail="match_type 非法")
        rule = SummaryRule(
            id=new_rule_id(),
            user_id=user_id,
            code=code,
            name=name,
            category=category,
            side=side,
            match_type=match_type,
            pattern=pattern,
            priority=priority,
            enabled=enabled,
            is_system=False,
        )
        self._session.add(rule)
        await self._session.flush()
        return rule

    async def update_fields(
        self, user_id: uuid.UUID, rule_id: str, *, changes: dict[str, Any]
    ) -> SummaryRule:
        rule = await self._session.scalar(
            select(SummaryRule).where(SummaryRule.id == rule_id, SummaryRule.user_id == user_id)
        )
        if rule is None:
            raise NotFoundError(detail=f"规则 {rule_id} 不存在")
        unknown = set(changes) - _MUTABLE_FIELDS
        if unknown:
            raise ApiError(ErrorCode.VALIDATION_ERROR, detail=f"不可修改字段: {sorted(unknown)}")
        for key, value in changes.items():
            setattr(rule, key, value)
        rule.version += 1
        await self._session.flush()
        return rule

    async def delete(self, user_id: uuid.UUID, rule_id: str) -> None:
        rule = await self._session.scalar(
            select(SummaryRule).where(SummaryRule.id == rule_id, SummaryRule.user_id == user_id)
        )
        if rule is None:
            raise NotFoundError(detail=f"规则 {rule_id} 不存在")
        await self._session.delete(rule)
        await self._session.flush()


def rule_summary_code(rule: SummaryRule) -> str | None:
    """规则码 → `trade.summary_code` 的短码；超过列宽（16）返回 None，不截断失真。"""
    code = rule.code
    return code if len(code) <= SUMMARY_CODE_MAX_LENGTH else None


async def seed_system_rules(session: AsyncSession) -> int:
    """写入 / 同步系统默认规则；返回本次新写入 + 词表有变更 + 清理废弃码的条数。

    幂等语义：系统规则是代码资产（`user_id IS NULL`，用户不可编辑），所以：
      1. 缺的补写；
      2. 同名 code 的字段（pattern/priority/category…）与代码不一致 → 覆盖更新（词表升级）；
      3. 代码里已删除的废弃系统码 → 清理（避免旧词表继续命中/占位）。
    全部一致时返回 0（重复调用无副作用）。
    """
    rows: Sequence[dict[str, Any]] = [
        {
            "id": new_rule_id(),
            "user_id": None,
            "code": code,
            "name": name,
            "category": category,
            "side": side,
            "match_type": match_type,
            "pattern": pattern,
            "priority": priority,
            "enabled": True,
            "is_system": True,
            "version": 1,
        }
        for code, name, category, side, match_type, pattern, priority in SYSTEM_RULES
    ]
    insert_stmt = pg_insert(SummaryRule).values(list(rows))
    excluded = insert_stmt.excluded
    syncable = (
        "name",
        "category",
        "side",
        "match_type",
        "pattern",
        "priority",
        "enabled",
        "is_system",
    )
    stmt = insert_stmt.on_conflict_do_update(
        index_elements=["user_id", "code"],
        set_={column: getattr(excluded, column) for column in syncable}
        | {"version": SummaryRule.version + 1},
        where=or_(
            *(getattr(SummaryRule, column) != getattr(excluded, column) for column in syncable)
        ),
    ).returning(SummaryRule.code)
    written = list(await session.scalars(stmt))

    pruned_rows = await session.scalars(
        delete(SummaryRule)
        .where(
            SummaryRule.user_id.is_(None),
            SummaryRule.is_system.is_(True),
            SummaryRule.code.not_in(_SYSTEM_RULE_CODES),
        )
        .returning(SummaryRule.code)
    )
    pruned = len(list(pruned_rows))
    return len(written) + pruned


__all__ = [
    "SUMMARY_CODE_MAX_LENGTH",
    "SYSTEM_RULES",
    "SummaryRuleRepository",
    "rule_summary_code",
    "seed_system_rules",
]
