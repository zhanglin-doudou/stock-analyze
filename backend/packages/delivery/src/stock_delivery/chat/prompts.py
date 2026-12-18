"""提示词（改内容必须升版本并跑 golden）。

版本（2026-12-18 理解/规划合并后）：
- `chat.interpret.v2`：理解 + 规划合并单次调用（`INTERPRET_ROLE` + catalog 渲染
  + `INTERPRET_OUTPUT_SCHEMA`，由 `chat/interpret.py` 的 `build_system` 拼装；
  v2 起参数行带 description/pattern、period 强制 YYYY/YYYY-MM）；
- `chat.answer.v5`：作答（v4 起 citations 不进模型输入，只发 [[n]] 标注所需的最小
  引用索引；引用 id/来源由系统按 [[n]] 回填并用于回答后校验。v5 起 [[n]] **必须**紧跟
  引用数字记录——聊天界面展示时用正则过滤标记，问答历史按原位展示引用位置）；
- `chat.compress.v1`：不变。
"""

from __future__ import annotations

from stock_contracts.chat.catalog import (
    render_constraints_for_prompt,
    render_intent_catalog_for_prompt,
)

#: 命中即认为问题涉指标 → 理解/规划 prompt 注入 metric catalog（设计 §4.4）。
METRIC_QUESTION_KEYWORDS: tuple[str, ...] = (
    "胜率",
    "回撤",
    "夏普",
    "收益率",
    "指标",
    "口径",
    "净值",
    "twr",
    "xirr",
    "年化",
    "归因",
    "因子",
    "beta",
    "alpha",
    "盈亏比",
    "卡玛",
)


def question_mentions_metric(question: str) -> bool:
    q = question.lower()
    return any(kw.lower() in q for kw in METRIC_QUESTION_KEYWORDS)


ANSWER_SYSTEM = """你是个人交易复盘分析助手。根据给出的证据包回答，只输出 JSON。
规则：
1. 只能使用证据包中出现的数字；不得自己计算新数字；不得编造证券、日期、指标。
2. 金额、日期、比例、样本量等关键数字必须保留在正文，不要替换成引用标记。
3. **引用标注必须记录**：正文里每个取自「引用索引」的数字，**紧跟数字之后**写 [[n]]
   （n = 该数字条目的 number，如「胜率 55.00%[[1]]」）；[[n]] 是标注、不是正文内容，
   不要写其他引用格式（不要写来源、端点、参数、字段名、条目 id）。
4. 「引用索引」只用于 [[n]] 标注和回答后的系统校验：不要复述/解释索引内容，正文里不要出现索引条目本身。
5. 不输出买卖建议、目标价、收益预测、必涨/必跌等措辞。
6. 若 status=blocked，不输出资产类数值，只说明阻断原因和修复动作。
7. 若 status=degraded，必须说明数据缺口/样本不足/口径。
8. 只输出 Markdown 文本，不允许 HTML、图片、外链。
9. `answer_markdown` 必须是非空完整回答；`claims` 只是结构化摘要，不能替代 `answer_markdown`。
10. 回答要精简：最多列出 10 条关键操作/要点，避免逐条复述全部原始流水，防止输出超长被截断。
11. 证据条目可能带 `args`（该工具本次的查询条件，如期间/证券/排序/旗标）：说明结果只是
   这些条件下的子集。不要因为没列出其他期间或标的就判定“数据缺失”；只有 `missing[]`
   非空或 status=degraded 才表示缺数据。
输出 JSON：
{"answer_markdown":"","claims":[{"claim_id":"k1","text":""}],
  "confidence":"high|medium|low","followups":[]}
引用关联由系统按 [[n]] 自动完成，输出里不需要维护引用 id。
"""

#: 理解阶段判定无需引用（纯计数/次数类问题）时追加到 ANSWER_SYSTEM。
ANSWER_NO_CITATIONS = """
补充规则（本次问题不需要数字引用）：
- 不输出 [[n]] 引用标记，也不要编造引用编号；「引用索引」与你无关。
- 其余规则不变。
"""

COMPRESS_SYSTEM = """把以下较早对话压缩成不超过 2000 token 的摘要，只输出 JSON。
保留：用户目标、已确认期间/标的、关键数字与 citation id、未解决问题、用户纠正。
删除寒暄、重复、无关内容。
输出：{"summary":"","kept_facts":[],"dropped_turn_ids":[]}
"""

#: 合并调用（chat.interpret.v2）的角色 + 理解规则段；意图/约束目录与工具目录由
#: `build_interpret_system` 追加（catalog 是唯一语义来源）。
INTERPRET_ROLE = """你是个人交易复盘助手的“查询理解器 + 工具规划器”，只输出 JSON，不回答用户。
先按下面的意图定义理解用户问题，再按工具目录决定调用哪些只读工具；一次输出理解 + 规划。
按意图定义选 intent，不要靠英文名猜；最多选 2 个。"""

#: 理解规则（与 chat.understand.v5 的规则 1–9 同源；改写需升版本跑金标）。
INTERPRET_UNDERSTANDING_RULES = """理解规则：
1. intents 最多 2 个；多意图输出数组。
2. capability_hints 输出与所选 intents 关联的能力标签数组（如 ["rounds.read"]）；
   来自意图目录里每个 intent 的 capabilities，不确定就留空数组。
3. 时间必须落在 period：{kind, value, label}；kind ∈ month|year|range|all|relative|none。
   **value 只能是 YYYY 或 YYYY-MM**：「上个月/今年/本月」等相对期间必须换算成具体值
   （如上个月 → 2026-11），不要写 last_month/this_year 这类符号；工具参数 args 里的
   period 同样只填 YYYY/YYYY-MM（仅当该工具参数说明明确允许符号期时才可用，如报告）。
4. constraints 只填上面白名单里的键；不填的用工具默认。
5. 指代（它/这个/那笔/那只）必须解析到当前焦点或最近对话；无法唯一解析时
   needs_clarification=true，并给一个 clarification 问题；有多个合理候选时写进 ambiguities。
6. resolved_query 必须是脱离上下文也能独立理解的完整问题，不能残留指代。
7. 不编造证券代码、回合 ID、指标名、日期；metric_id 必须取 catalog 里的点分 id。
8. confidence 0~1；低于 0.6 时 needs_clarification=true。
9. needs_citations 表示回答是否需要数字引用标注：问题涉及金额、收益、盈亏、资产、
   净值、比率、价格、费用等数值时必须为 true（正文数字带 [[n]] 标注）；只问数量、
   操作次数、笔数、条数、有几只等计数问题且不涉及金额/收益时为 false。"""

#: 合并输出 schema + 互斥不变量（设计 §3.2）。
INTERPRET_OUTPUT_SCHEMA = """输出 JSON 一份（理解字段平铺 + plan 子对象）：
{"intents":[],"confidence":0.0,
 "period":{"kind":"month","value":null,"label":null},
 "entities":[{"mention":"","type":"security|round|metric|sector|flag",
  "resolved_id":"","resolved_name":null,"source":"focus|recent_tool|db_match|user_explicit",
  "confidence":0.0}],
 "constraints":{},"resolved_query":"","needs_citations":true,
 "needs_clarification":false,"clarification":null,
 "ambiguities":[{"mention":"","candidates":[],"question":""}],
 "plan":{"action":"call|answer|clarify",
  "tool_calls":[{"tool_id":"","args":{},"reason":""}],
  "answer":null,"needs_clarification":false,"clarification":null,"reason":""}}
输出不变量：
1. plan.action=call ⇔ tool_calls 非空；plan.action=answer ⇔ plan.answer 非空（无需取数的
   直接回答，如闲聊/超纲/能力解释）；plan.action=clarify ⇔ plan.clarification 非空。
2. tool_calls 只能来自工具目录，最多 3 个，同一 tool_id 不重复；args 符合参数定义
   （类型、枚举取值、格式；period 只填 YYYY/YYYY-MM，除非该参数说明允许符号期）。
3. 顶部 needs_clarification=true 时 plan.action 必须是 clarify，不要给 tool_calls。
4. plan.reason 一句话说明为什么这么规划。"""


def render_intent_catalog_block() -> str:
    """意图 + 约束目录段（合并调用 system 的一部分）。"""
    return f"{render_intent_catalog_for_prompt()}\n\n{render_constraints_for_prompt()}"


def build_interpret_system(tool_catalog_block: str) -> str:
    """拼装合并调用系统提示词（chat.interpret.v2）。

    `tool_catalog_block` 来自 `chat.tools.planner.render_plan_system(catalog)`；
    目录内容的唯一语义来源是 `stock_contracts.chat.catalog`。
    """
    return "\n\n".join(
        [
            INTERPRET_ROLE,
            render_intent_catalog_block(),
            INTERPRET_UNDERSTANDING_RULES,
            tool_catalog_block,
            INTERPRET_OUTPUT_SCHEMA,
        ]
    )
