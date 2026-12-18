"""认知策略默认模板（P1，设计 §5.3；正文以 PRD §10 冻结）。

模板是**代码常量**、只读、不入用户表：`GET /strategy-templates` 只列元数据；
`POST /strategies` 带 `template_code` 时把正文复制为用户文档的 v1（规则仍为 0 条，
须经 16b 抽取 + 用户逐条确认）。正文保留「示例/可调、不是投资建议」声明。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

TEMPLATE_CODES: Final[tuple[str, ...]] = (
    "balanced_v1",
    "trend_following_v1",
    "low_frequency_v1",
)

#: 模板正文复制上限（与策略正文 64 KiB 一致）。
MAX_TEMPLATE_BYTES: Final[int] = 64 * 1024


@dataclass(frozen=True, slots=True)
class StrategyTemplate:
    """一个只读模板：元数据 + Markdown 正文。"""

    code: str
    name: str
    description: str
    applicable: str
    rule_count_min: int
    rule_count_max: int
    content_md: str
    is_default: bool = False


_BALANCED = """\
# 均衡配置（示例模板，不是投资建议）

> 模板 code：balanced_v1
> 适用：希望控制单票/行业集中度、保持现金缓冲的月度复盘。
> 说明：以下阈值均为示例/可调；使用前请逐条确认，确认后才参与评估。

## 1. 组合暴露

- 单票权重（占总资产）≤ 15%（示例/可调）
- 行业权重（占 E_map 已映射权益市值）≤ 35%（示例/可调）
- 现金比例 ≥ 10%（示例/可调）
- 仓位比例 50%~80%（示例/可调）
- 单票最大权重按逐日 + 期末同时检查（系统固定）

## 2. 入场

- 买入前 20 日涨幅 ≤ 10%（示例/可调）
- 买入前连涨天数 ≤ 3 日（示例/可调）
- 买入净价相对前 20 日最高收盘 ≤ +5%，即不高于前高 5% 以上（示例/可调）
- 买入理由完整度 ≥ 80%（示例/可调）

## 3. 退出

- 止损 -8%、目标 +20%、观察窗口 60 个交易日（示例/可调；确认后写入 `rule_params`）
- 止损触达后 ≤ 1 个交易日退出（示例/可调）
- 最大 MAE ≥ -10%（收盘口径，示例/可调）
- 最短持有 5 个交易日（示例/可调）
- 卖出后 5/10/20 日表现只观察，不计入符合度（系统固定）

## 4. 过程

- 每月买入 ≤ 10 笔（示例/可调）
- 每月至少复盘一次：看 N/M、覆盖率、样本不足项（示例/可调）

## 5. 声明

- 本模板只描述我自己的复盘规则，不构成买卖建议。
- 所有阈值使用前由我逐条确认；未确认规则不参与评估。
- 行业权重按 E_map 口径，不与单票权重相加。
"""

_TREND = """\
# 趋势跟随（示例模板，不是投资建议）

> 模板 code：trend_following_v1
> 适用：接受较高仓位与回撤，强调不追高、止损执行的季度复盘。
> 说明：以下阈值均为示例/可调；使用前请逐条确认。

## 1. 组合暴露

- 单票权重（占总资产）≤ 20%（示例/可调）
- 行业权重（占 E_map 已映射权益市值）≤ 40%（示例/可调）
- 现金比例 ≥ 5%（示例/可调）
- 仓位比例 60%~90%（示例/可调）

## 2. 入场

- 买入前 20 日涨幅 ≤ 12%（示例/可调）
- 买入前连涨天数 ≤ 4 日（示例/可调）
- 买入净价相对前 20 日最高收盘 ≤ +8%（示例/可调）
- 买入理由完整度 ≥ 80%（示例/可调）

## 3. 退出

- 止损 -8%、目标 +20%、观察窗口 60 个交易日（示例/可调；确认后写入 `rule_params`）
- 止损触达后 ≤ 1 个交易日退出（示例/可调）
- 最大 MAE ≥ -12%（收盘口径，示例/可调）
- 最短持有 5 个交易日（示例/可调）
- 卖出后表现只观察，不计入符合度（系统固定）

## 4. 过程

- 每月买入 ≤ 10 笔（示例/可调）
- 每月检查一次“追高/连涨”违背证据（示例/可调）

## 5. 声明

- 本模板只描述我自己的复盘规则，不构成买卖建议。
- 止损/目标必须使用我确认的场景；默认场景不作为我的规则证据。
"""

_LOW_FREQUENCY = """\
# 低频持有（示例模板，不是投资建议）

> 模板 code：low_frequency_v1
> 适用：交易少、持有周期长、重视买入理由和持有耐心的年度/季度复盘。
> 说明：以下阈值均为示例/可调；使用前请逐条确认。

## 1. 组合暴露

- 单票权重（占总资产）≤ 25%（示例/可调）
- 行业权重（占 E_map 已映射权益市值）≤ 50%（示例/可调）
- 现金比例 ≥ 5%（示例/可调）
- 仓位比例 40%~80%（示例/可调）

## 2. 入场

- 买入前 20 日涨幅 ≤ 15%（示例/可调）
- 买入前连涨天数 ≤ 5 日（示例/可调）
- 买入净价相对前 20 日最高收盘 ≤ +10%（示例/可调）
- 买入理由完整度 ≥ 90%（示例/可调）

## 3. 退出

- 止损 -10%、目标 +30%、观察窗口 120 个交易日（示例/可调；确认后写入 `rule_params`）
- 止损触达后 ≤ 2 个交易日退出（示例/可调）
- 最大 MAE ≥ -15%（收盘口径，示例/可调）
- 最短持有 20 个交易日（示例/可调）
- 卖出后表现只观察，不计入符合度（系统固定）

## 4. 过程

- 每月买入 ≤ 3 笔（示例/可调）
- 每季度复盘一次：看持有周期、理由完整度、样本不足项（示例/可调）

## 5. 声明

- 本模板只描述我自己的复盘规则，不构成买卖建议。
- 低频不等于正确；标签只描述行为，不评价风格好坏。
"""

TEMPLATES: Final[tuple[StrategyTemplate, ...]] = (
    StrategyTemplate(
        code="balanced_v1",
        name="均衡配置",
        description="控制单票/行业集中度、保持现金缓冲；阈值偏稳健",
        applicable="希望控制单票/行业集中度、保持现金缓冲的月度复盘",
        rule_count_min=10,
        rule_count_max=12,
        content_md=_BALANCED,
        is_default=True,
    ),
    StrategyTemplate(
        code="trend_following_v1",
        name="趋势跟随",
        description="接受较高仓位与回撤，强调不追高、止损执行",
        applicable="接受较高仓位与回撤、强调不追高与止损执行的季度复盘",
        rule_count_min=10,
        rule_count_max=12,
        content_md=_TREND,
    ),
    StrategyTemplate(
        code="low_frequency_v1",
        name="低频持有",
        description="交易少、持有周期长、重视理由完整度",
        applicable="交易少、持有周期长、重视买入理由完整度的低频持有",
        rule_count_min=8,
        rule_count_max=10,
        content_md=_LOW_FREQUENCY,
    ),
)

TEMPLATE_BY_CODE: Final[dict[str, StrategyTemplate]] = {t.code: t for t in TEMPLATES}
DEFAULT_TEMPLATE_CODE: Final[str] = "balanced_v1"


def get_template(code: str) -> StrategyTemplate:
    """按 code 取模板；未知 code → KeyError（调用方转 422）。"""
    try:
        return TEMPLATE_BY_CODE[code]
    except KeyError as exc:
        raise KeyError(f"未知策略模板: {code}") from exc


__all__ = [
    "DEFAULT_TEMPLATE_CODE",
    "MAX_TEMPLATE_BYTES",
    "TEMPLATES",
    "TEMPLATE_BY_CODE",
    "TEMPLATE_CODES",
    "StrategyTemplate",
    "get_template",
]
