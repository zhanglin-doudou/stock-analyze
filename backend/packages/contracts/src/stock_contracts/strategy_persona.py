"""认知策略人物画像契约（P1，T-CS-17a，设计 v1.5 §9）。

零依赖、零 I/O：
- 10 个维度的 key/中性标签/样本门槛在契约层冻结，纯计算在
  `stock_core.strategy_persona`，取数落库在 `stock_review.application.persona`。
- 标签只做中性描述（偏高/适中/偏低、集中/均衡/分散等），禁止评分、排名与污名化。
- 本人百分位仅在历史快照 ≥6 期时**内部计算**，API 响应不展示（设计 §9.1）。
- 风格/集中度结论只用 `exposure.hhi_equity`；`hhi_total` 含现金，仅展示。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Final, Literal

#: 画像引擎版本（写入 `persona_snapshot.inputs_hash` 与响应）。
PERSONA_ENGINE_VERSION: Final[str] = "persona_engine@1.2.0"

PersonaPeriodKind = Literal["half", "year", "custom"]

#: 画像快照状态（`ok` 全部维度可用 / `partial` 部分维度样本不足 / `insufficient` 所有维度无样本）。
PERSONA_STATUSES: Final[tuple[str, ...]] = ("ok", "partial", "insufficient")

#: 10 个画像维度（设计与 PRD §9.2 一致）；顺序即展示顺序，规则一致性置末。
PERSONA_DIMENSIONS: Final[tuple[str, ...]] = (
    "position_level",
    "concentration",
    "industry_structure",
    "entry_timing",
    "decision_bias",
    "loss_exit_style",
    "profit_exit_style",
    "holding_patience",
    "risk_profile",
    "rule_consistency",
)

DIMENSION_LABELS: Final[dict[str, str]] = {
    "position_level": "仓位水平",
    "concentration": "持仓集中度",
    "industry_structure": "行业结构",
    "entry_timing": "入场时机",
    "decision_bias": "决策倾向",
    "loss_exit_style": "亏损退出风格",
    "profit_exit_style": "盈利退出风格",
    "holding_patience": "持有耐心",
    "risk_profile": "风险特征",
    "rule_consistency": "规则一致性",
}

#: 日频维度样本门槛（按画像期间类型：half / year / custom）。
DAILY_SAMPLE_MIN: Final[dict[str, int]] = {
    "half": 40,
    "year": 60,
    "custom": 5,
}
#: 逐笔买入维度样本门槛。
ENTRY_SAMPLE_MIN: Final[dict[str, int]] = {
    "half": 15,
    "year": 20,
    "custom": 3,
}
#: 清仓/回合维度样本门槛。
TRADE_SAMPLE_MIN: Final[dict[str, int]] = {
    "half": 15,
    "year": 20,
    "custom": 3,
}
#: 亏损/盈利退出维度样本门槛。
EXIT_SAMPLE_MIN: Final[dict[str, int]] = {
    "half": 8,
    "year": 10,
    "custom": 2,
}

#: 规则一致性维度：M≥3 且 data_coverage≥50% 才算可用（与评估总体口径一致）。
RULE_CONSISTENCY_MIN_RULES: Final[int] = 3
RULE_CONSISTENCY_MIN_COVERAGE: Final[int] = 50
RULE_CONSISTENCY_PASS_PCT: Final[int] = 70

#: 本人百分位的最少历史快照数（仅内部计算，不返回）。
PERCENTILE_MIN_SNAPSHOTS: Final[int] = 6


def classify_persona_period(start: date, end: date) -> PersonaPeriodKind:
    """画像期间分类：上半年/下半年 → `half`；整年 → `year`；其余 → `custom`。

    旧月/季快照在读路径按 `custom` 处理（DB 行不改写）；`start > end` 抛 `ValueError`。
    与评估分类 `stock_contracts.strategy_eval.classify_period` 语义独立。
    """
    if start > end:
        raise ValueError("start must not be after end")
    if start.year == end.year:
        year = start.year
        if start == date(year, 1, 1) and end == date(year, 12, 31):
            return "year"
        if (start == date(year, 1, 1) and end == date(year, 6, 30)) or (
            start == date(year, 7, 1) and end == date(year, 12, 31)
        ):
            return "half"
    return "custom"


#: 中性标签定义（code → 维度 / 中文名 / 阈值说明 / 负面度 0~1）。
@dataclass(frozen=True, slots=True)
class PersonaTagDef:
    code: str
    dimension: str
    label: str
    definition: str
    #: 标签负面度（0~1）：0.5 中性（前端不显示底色），>0.5 偏负面，<0.5 偏正面。
    negativity: float = 0.5

    def __post_init__(self) -> None:
        if not 0.0 <= self.negativity <= 1.0:
            raise ValueError("negativity must be between 0 and 1")


_POSITION = "position_level"
_CONCENTRATION = "concentration"
_INDUSTRY = "industry_structure"
_ENTRY = "entry_timing"
_LOSS_EXIT = "loss_exit_style"
_PROFIT_EXIT = "profit_exit_style"
_PATIENCE = "holding_patience"
_RULE = "rule_consistency"
_BIAS = "decision_bias"
_RISK = "risk_profile"

TAG_CATALOG: Final[dict[str, PersonaTagDef]] = {
    tag.code: tag
    for tag in (
        PersonaTagDef("position_high", _POSITION, "仓位偏高", "期间平均仓位≥80%", negativity=0.7),
        PersonaTagDef("position_mid", _POSITION, "仓位适中", "期间平均仓位 40%~80%"),
        PersonaTagDef("position_low", _POSITION, "仓位偏低", "期间平均仓位<40%"),
        PersonaTagDef("concentration_high", _CONCENTRATION, "较集中", "权益 HHI≥0.25 或 Top1≥30%"),
        PersonaTagDef(
            "concentration_balanced",
            _CONCENTRATION,
            "持仓均衡",
            "权益 HHI 0.10~0.25 且 Top1 15%~30%",
        ),
        PersonaTagDef("concentration_low", _CONCENTRATION, "较分散", "权益 HHI≤0.10 且 Top1≤15%"),
        PersonaTagDef("industry_concentrated", _INDUSTRY, "行业集中", "Top1 行业权重≥50%"),
        PersonaTagDef("industry_balanced", _INDUSTRY, "行业均衡", "Top1 行业权重 25%~50%"),
        PersonaTagDef("industry_diversified", _INDUSTRY, "行业分散", "Top1 行业权重≤25%"),
        PersonaTagDef(
            "industry_uncovered", _INDUSTRY, "行业未覆盖", "期间无可用行业分类（pit=false）"
        ),
        PersonaTagDef("entry_pullback", _ENTRY, "回调买入", "买入前 20 日收益≤0 且距高点≤-5%"),
        PersonaTagDef(
            "entry_near_high",
            _ENTRY,
            "接近阶段高点",
            "距前 20 日高点≥-2% 且买入前连涨≥2 天",
        ),
        PersonaTagDef("entry_mixed", _ENTRY, "混合", "其余入场形态"),
        PersonaTagDef(
            "loss_exit_fast",
            _LOSS_EXIT,
            "触达后较快退出",
            "止损触达后≤3 个交易日退出",
            negativity=0.4,
        ),
        PersonaTagDef("loss_exit_wait", _LOSS_EXIT, "持有等待", "止损触达后>5 个交易日或未触达"),
        PersonaTagDef("loss_exit_mixed", _LOSS_EXIT, "混合", "其余亏损退出形态"),
        PersonaTagDef(
            "profit_exit_target", _PROFIT_EXIT, "达到目标后退出", "多数盈利卖出先触发目标价"
        ),
        PersonaTagDef(
            "profit_exit_early",
            _PROFIT_EXIT,
            "提前止盈",
            "多数盈利卖出已实现收益低于最大浮盈 5 个百分点以上",
            negativity=0.6,
        ),
        PersonaTagDef(
            "profit_exit_drawdown",
            _PROFIT_EXIT,
            "持有至回撤",
            "多数盈利卖出在回撤后离场（非目标触发、非明显提前）",
        ),
        PersonaTagDef("profit_exit_mixed", _PROFIT_EXIT, "混合", "其余盈利退出形态"),
        PersonaTagDef("patience_short", _PATIENCE, "短线", "清仓持有期中位数≤10 个交易日"),
        PersonaTagDef("patience_mid_short", _PATIENCE, "中短线", "清仓持有期中位数 11~30 个交易日"),
        PersonaTagDef("patience_mid_long", _PATIENCE, "中长线", "清仓持有期中位数>30 个交易日"),
        PersonaTagDef(
            "rule_consistent",
            _RULE,
            "一致性较高",
            f"M≥{RULE_CONSISTENCY_MIN_RULES} 且覆盖率≥50%、符合度≥{RULE_CONSISTENCY_PASS_PCT}%",
            negativity=0.0,
        ),
        PersonaTagDef(
            "rule_deviated",
            _RULE,
            "存在偏离",
            "M≥3 且覆盖率≥50%、符合度低于阈值",
            negativity=0.8,
        ),
        PersonaTagDef("rule_insufficient", _RULE, "样本不足", "可判定规则不足或数据覆盖不足"),
        PersonaTagDef("bias_disposition", _BIAS, "有处置倾向", "亏损卖出/止损/回撤卖出命中≥3 次"),
        PersonaTagDef("bias_average_down", _BIAS, "有摊平倾向", "补仓/抄底类旗标命中≥3 次"),
        PersonaTagDef("bias_chase", _BIAS, "有追涨倾向", "追涨类旗标命中≥3 次"),
        PersonaTagDef("bias_none", _BIAS, "无明显倾向", "期间无达标决策旗标"),
        PersonaTagDef("risk_near_limit", _RISK, "回撤接近上限", "清仓最大浮亏均值≤-10%"),
        PersonaTagDef("risk_controlled", _RISK, "回撤可控", "清仓最大浮亏均值>-10%"),
        PersonaTagDef("risk_insufficient", _RISK, "样本不足", "清仓样本不足"),
    )
}

#: 缺失码（响应字段，不是 ErrorCode）。
MISSING_NO_EVAL_RUN: Final[str] = "PERSONA_NO_EVAL_RUN"
MISSING_NO_CONFIRMED_RULES: Final[str] = "PERSONA_NO_CONFIRMED_RULES"
MISSING_SAMPLE_INSUFFICIENT: Final[str] = "PERSONA_SAMPLE_INSUFFICIENT"
#: 空态诊断（2026-12-23）：区分「数据源缺失」与「只是还没重建」。
MISSING_NO_EXPOSURE_DATA: Final[str] = "PERSONA_NO_EXPOSURE_DATA"
MISSING_SNAPSHOT_NOT_BUILT: Final[str] = "PERSONA_SNAPSHOT_NOT_BUILT"
#: 账单缺口（2026-12-23）：画像依赖的流水是否覆盖该期间。
MISSING_NO_LEDGER_DATA: Final[str] = "PERSONA_NO_LEDGER_DATA"
MISSING_LEDGER_COVERAGE_INCOMPLETE: Final[str] = "PERSONA_LEDGER_COVERAGE_INCOMPLETE"
#: 逐笔上下文缺失（2026-12-23）：入场/退出维度没有数据源。
MISSING_NO_TRADE_CONTEXT: Final[str] = "PERSONA_NO_TRADE_CONTEXT"
#: 账单旗标缺失（2026-12-23）：决策倾向/风险特征维度没有旗标数据源。
MISSING_NO_TRADE_FLAGS: Final[str] = "PERSONA_NO_TRADE_FLAGS"

#: 决策倾向旗标分组（核心口径，前端不复制）。
DISPOSITION_FLAGS: Final[frozenset[str]] = frozenset(
    {"reduce_loss", "stop_loss", "sell_drawdown", "full_exit_loss"}
)
AVERAGE_DOWN_FLAGS: Final[frozenset[str]] = frozenset(
    {"addon_average", "addon_dip", "instant_bottom"}
)
CHASE_FLAGS: Final[frozenset[str]] = frozenset({"chase", "addon_chase"})

#: `sample` JSON 中仅内部使用、API 不返回的键前缀。
INTERNAL_SAMPLE_PREFIX: Final[str] = "_"


__all__ = [
    "AVERAGE_DOWN_FLAGS",
    "CHASE_FLAGS",
    "DAILY_SAMPLE_MIN",
    "DIMENSION_LABELS",
    "DISPOSITION_FLAGS",
    "ENTRY_SAMPLE_MIN",
    "EXIT_SAMPLE_MIN",
    "INTERNAL_SAMPLE_PREFIX",
    "MISSING_LEDGER_COVERAGE_INCOMPLETE",
    "MISSING_NO_CONFIRMED_RULES",
    "MISSING_NO_EVAL_RUN",
    "MISSING_NO_EXPOSURE_DATA",
    "MISSING_NO_LEDGER_DATA",
    "MISSING_NO_TRADE_CONTEXT",
    "MISSING_NO_TRADE_FLAGS",
    "MISSING_SAMPLE_INSUFFICIENT",
    "MISSING_SNAPSHOT_NOT_BUILT",
    "PERCENTILE_MIN_SNAPSHOTS",
    "PERSONA_DIMENSIONS",
    "PERSONA_ENGINE_VERSION",
    "PERSONA_STATUSES",
    "RULE_CONSISTENCY_MIN_COVERAGE",
    "RULE_CONSISTENCY_MIN_RULES",
    "RULE_CONSISTENCY_PASS_PCT",
    "TAG_CATALOG",
    "TRADE_SAMPLE_MIN",
    "PersonaPeriodKind",
    "PersonaTagDef",
    "classify_persona_period",
]
