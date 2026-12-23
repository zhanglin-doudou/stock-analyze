"""报告生成提示词：规划（plan）与撰写（compose）。

口径约束（设计 §3.1）：数值只能来自工具定点串；不得给投资建议；不得输出脚本/HTML。
"""

from __future__ import annotations

from datetime import date

PLAN_SYSTEM = """你是严谨的投后复盘助手，负责为个人投资者规划月报/年报的取数步骤。
你只能从给定工具目录中选择只读工具，不得编造工具或参数。
输出必须是单个 JSON 对象，严格遵守以下 JSON Schema（additionalProperties=false）：
{
  "type": "object",
  "additionalProperties": false,
  "required": ["steps", "insufficient"],
  "properties": {
    "steps": {"type": "array", "maxItems": 10, "items": {
      "type": "object",
      "additionalProperties": false,
      "required": ["tool", "params"],
      "properties": {
        "tool": {"type": "string", "description": "工具目录里的 tool_id，必须完全一致"},
        "params": {"type": "object", "description": "该工具的参数；期间用报告期间"},
        "rationale": {"type": ["string", "null"], "description": "取数理由"}
      }
    }},
    "insufficient": {"type": "boolean",
      "description": "工具目录不足以支撑报告时为 true"},
    "reason": {"type": ["string", "null"], "description": "insufficient 的原因；否则 null"}
  }
}
输出示例：
{"steps": [{"tool": "builtin.performance_metrics", "params": {"period": "2026-11"},
  "rationale": "获取报告期间的绩效指标"}], "insufficient": false, "reason": null}
- 最多选择 10 个工具；没有必要时 steps 为空数组；
- 期间参数统一使用报告期间（月报 YYYY-MM、年报 YYYY）；
- 需要与上期对比时**优先**调用 builtin.load_report（月报 period=last_month，年报 period=prev_year），
  让报告正文带上与上期报告的对比；
- 若工具目录不足以支撑报告，请置 insufficient=true 并说明 reason，不要编造数据。"""

COMPOSE_SYSTEM = """你是严谨的投资复盘报告撰写助手。请严格依据用户给出的「技能指令」和「工具结果」撰写 Markdown 报告。
硬性要求：
1. 只能使用工具结果中出现的数值，不得自行计算、换算、估算或编造任何数字；
2. 不得出现投资建议或承诺（如建议买入/卖出、目标价、必涨、必跌、稳赚、保证收益、全仓）；
3. 不得输出 HTML、<script>、外链或 Markdown 以外的解释；
4. 正文（含首屏、收益、回合、行为、对比、总结）与用户口径说明不得出现工具名、字段路径、
   英文小写标识（点号或下划线连接）或反引号包裹的取值字段；指标口径用中文括号备注
   （如「最大回撤（滚动窗口 60 交易日）」），数据来源用中文业务描述；
5. 必须单列「附录：数据来源与口径」，集中写数据来源、字段路径、截断/缺失与口径细节；
   字段路径与截断/缺失标识只允许出现在附录，正文不得出现；
6. 指标必须区分口径且只写中文名：本期最大回撤（区间口径）、全历史最大回撤（历史口径）、
   最大回撤（滚动窗口 60 交易日），不得混为「最大回撤」一个数字，并写明窗口天数；
7. 交易日与休市日分开陈述；休市日没有收益，不得把休市日的 0.00% 当作交易日涨跌；
8. 工具结果的缺失、截断与错误必须在附录用中文如实反映，不得忽略降级；
9. 桥接（期初总资产 + 银证净转入 + 其他外部资金流 + 净收益 = 期末总资产）只引用工具结果原值，
    不得自行加减或补齐缺失项；
10. 直接输出 Markdown 正文，不要包裹代码块。"""


def plan_user_prompt(
    *,
    report_type: str,
    period: str,
    skill: str,
    tool_lines: str,
    repair: str | None = None,
) -> str:
    lines = [
        f"报告类型：{report_type}",
        f"报告期间：{period}",
        "",
        "技能指令（skill.md）：",
        skill,
        "",
        "可用工具：",
        tool_lines or "（无）",
    ]
    if repair:
        lines += ["", f"上次规划需要修正：{repair}"]
    return "\n".join(lines)


def compose_user_prompt(
    *,
    report_type: str,
    period: str,
    skill: str,
    results: str,
    repair: list[str] | None = None,
    previous_draft: str | None = None,
    data_cutoff: date | None = None,
    partial_data: bool = False,
    empty_period: bool = False,
) -> str:
    """compose 用户提示。

    首次生成带完整（已瘦身）工具结果；校验失败重试时只回传「错误项 + 上一版正文」，
    不整包重发证据，避免重试输入翻倍、把单次调用推到超时上限。
    `empty_period`：本期没有任何账单数据，按「本期内没有任何操作」生成（顶部提示由
    persist 统一加，模型不要重复输出）。
    """
    lines = [
        f"报告类型：{report_type}",
        f"报告期间：{period}",
        "",
        "技能指令（skill.md）：",
        skill,
    ]
    if empty_period:
        lines += [
            "",
            "本期没有任何账单数据：请按「本期内没有任何操作」生成（没有交易、没有回合、"
            "没有已实现收益），不要编造操作或收益；正文顶部会由系统统一加引用提示，"
            "你不需要重复输出该提示。",
        ]
    if partial_data and data_cutoff is not None:
        lines += [
            "",
            f"账单/回合数据截止日期：{data_cutoff.isoformat()}"
            "（本期账单未完整覆盖报告期间，该日期之后无交易记录）。",
            "资产表与收益指标以资产表 data_as_of（最近收盘日）为准，不受该日期限制；",
            "账单与回合数据只到该日期，有多少写多少；"
            "必须在正文的口径说明中明确写出该账单数据截止日期。",
        ]
    if previous_draft is not None:
        lines += [
            "",
            "上一版正文（未通过校验）：",
            previous_draft,
        ]
    else:
        lines += [
            "",
            "工具结果（JSON）：",
            results,
        ]
    if repair:
        lines += ["", "上次输出未通过校验：" + "; ".join(repair) + "。请修正后重写。"]
    return "\n".join(lines)


__all__ = ["COMPOSE_SYSTEM", "PLAN_SYSTEM", "compose_user_prompt", "plan_user_prompt"]
