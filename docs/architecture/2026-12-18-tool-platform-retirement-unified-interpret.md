# TOOL_PLATFORM_ENABLED 下线 + 理解/规划合并单次调用 开发设计 v1.1

> 状态：**已实施**（2026-12-18，v1.1 补实现注记；v1.0 经人工评审通过后进入编码）
> 范围：`stock_delivery.chat`（编排）、`stock_contracts.chat`（提示词渲染/DTO 用法）、`stock_api.routers.chat`（装配）、`stock_worker`（报告守卫）、配置与文档退役
> 前置阅读：[LLM Planner 开发设计](2026-11-25-llm-planner-design.md)、[工具平台重构](2026-11-21-tool-platform-refactor.md)、[智能助手完整设计](2026-11-20-intelligent-assistant-design.md)、`backend/packages/delivery/src/stock_delivery/chat/AGENTS.md`
> 本文档替代：`2026-11-25-llm-planner-design.md` §5.2/§5.5/§5.6 的「理解 → 规划两次调用」形态（该文档其余章节仍有效）；`2026-11-21-tool-platform-refactor.md` 的双路径与 `TOOL_PLATFORM_ENABLED` 灰度计划（§"灰度与退出"）由本文档 §9 接管。
> 实现注记（v1.1，与设计稿的差异均已按 HITL 决策落地）：
> - HITL-3 已采纳建议值：合并调用 `purpose="understand_plan"`、`prompt_version="chat.interpret.v2"`；
> - HITL-4 已采纳建议：规划级澄清统一走澄清路径（checkpointer 关：compose 落 `needs_clarification` 草稿，状态仍为 `needs_clarification`）；
> - §3.5 的「llm 模式失败」细化为 **`plan.action=answer` + 降级文案**（`interpret.LLM_MODE_DEGRADE_TEXT`），不是 clarify——避免 LLM 故障时把用户挂进澄清循环；`degrade_reason` 照记，仍不回落规则（AC-5 不变）；
> - §3.2 不变量落地口径：`plan` 段缺失/非法 = 规划段坏（修复 1 次 → 挽救矩阵）；`CHAT_PLANNER_MODE=rules` 时 plan 段**完全不校验不采用**（§3.6）；
> - 报告编排的 `report.plan.v1` 调用改用 `LLM_UNDERSTANDING_MAX_TOKENS`（原 `CHAT_PLANNER_LLM_MAX_TOKENS` 已删）。

## 目录

- [0. 决策摘要](#0-决策摘要)
- [1. 需求来源与验收标准](#1-需求来源与验收标准)
- [2. 当前实现事实与文档冲突](#2-当前实现事实与文档冲突)
- [3. 业务口径、输出结构与边界](#3-业务口径输出结构与边界)
- [4. 架构边界与数据流](#4-架构边界与数据流)
- [5. API / DB / 配置 / 前端契约差异](#5-api--db--配置--前端契约差异)
- [6. 权限、隔离、幂等、并发与审计](#6-权限隔离幂等并发与审计)
- [7. 测试用例设计](#7-测试用例设计)
- [8. 金标与手算向量](#8-金标与手算向量)
- [9. 灰度、迁移、兼容、回滚与旧版本退出](#9-灰度迁移兼容回滚与旧版本退出)
- [10. 文档同步清单、HITL 决策、明确 SKIP](#10-文档同步清单hitl-决策明确-skip)

---

## 0. 决策摘要

本设计处理三件事（一次发布、三个可独立回滚的 PR，见 §9.2）：

| # | 事项 | 决策 |
|---|---|---|
| D1 | `TOOL_PLATFORM_ENABLED` 下线 | **删除 flag 与 legacy `_tools_for()` 双路径**，`ToolRegistry → Planner → ToolExecutor` 成为唯一工具链。前置硬门槛：legacy 与 RulePlanner 的**全意图 args 级对拍矩阵全绿** + 全意图回归通过（§9.1） |
| D2 | 意图识别 LLM 调用与 LLM Planner 调用合并 | **合并为一次调用**（`chat.interpret.v2`），单次输出**理解 + 规划**结构化 JSON（§3.2）；图拓扑不变，规划结果由 `understand` 节点写入 state，`execute_tools` 只执行 |
| D3 | LLM 不可用走 rule planner | 保留并强化现有兜底链：**规则理解（`UnderstandingService._fallback`）+ `RulePlanner`** 成为唯一离线链（legacy 删除后它是唯一规则来源），`CHAT_PLANNER_MODE` 三模式语义不变（§3.6） |

**合并输出结构（D2 的答案）**：用户的最小草案 `{intents, period, entities, tool_calls | answer, needs_clarification}` 可行，但会丢掉 5 个仍在消费的字段（`resolved_query` / `confidence` / `needs_citations` / `clarification` / `ambiguities`）。本设计采用它的**超集**：理解字段平铺 + `plan` 子对象显式判别 `call | answer | clarify`（§3.2）。理由：

1. 下游（模板选择、焦点更新、`chat_turn.understanding` 落库、回放、trace）**独立于规划**消费理解字段，扁平化后要么丢字段要么让规划层代传；
2. 理解段与规划段的**校验/修复必须可分开**——规划段坏掉时仍可挽救理解段、只把规划降级到 RulePlanner（§3.5 挽救矩阵）；
3. `tool_calls | answer` 用 `plan.action` 显式判别比「字段二选一」可校验（`tool_calls` 非空 ⇔ `action=call`）；
4. `entities` / `constraints` 的白名单归一化属于理解域，平铺后容易被规划段的参数校验误伤。

**收益（实测口径，§2.2）**：

- 每轮 happy path 的 LLM 往返从 **3 次 → 2 次**（理解+规划合并 / 作答）；`chat_llm_call` 每轮少一行。
- 省掉第二次调用的 user 段（0.03–0.3K tokens）与一份输出（0.2–0.4K tokens）+ 一次完整网络往返；system 段总量基本持平（≈4.96K → ≈5.0K tokens）。
- **规划不再信息饥饿**：`tool_calls` 的生成能看到原始问题、完整 history、摘要、焦点、`confidence`/`ambiguities`/未解析指代，而不是只有 `resolved_query` 等 6 个字段（§2.3 的丢失清单）。
- 修复（repair）只有一处循环；规划失败可只降级规划、不浪费理解结果。

**非目标**：不改 `compose → answer` 作答调用（工具结果出来后的第二次 LLM 调用）；不改工具实现/取数口径；不改 SSE 帧格式与前端渲染；不做 `attribution_summary`/`sector_exposure` 恢复。

---

## 1. 需求来源与验收标准

### 1.1 需求来源

- 2026-12-18 用户需求（本设计触发）：
  1. 意图识别的 LLM 调用与 LLM planner 的 LLM 调用重复，需要给出合并方案，一次输出 `{intents, period, entities, tool_calls | answer, needs_clarification}` 或更优结构；
  2. 规划阶段 `render_plan_user` 只拿到 `resolved_query`、`intents`、`capability_hints`、`period`、`constraints`、`entities`，没有原始问题、历史，理解阶段的 `confidence`/歧义点/未解析指代都被丢掉；
  3. 规划 system 是整份工具目录（11 个启用工具 + 参数 + 关键字段），是第二次调用的主要 token 来源；
  4. 需要考虑 LLM 不可用时走 rule planner。
- `docs/guide/star-assistant/01-developer-architecture.md` L519 早已登记的风险项：「工具双路径长期并存，新增工具两处都改易漏、行为可能漂移；评估永久切 true 并删除 legacy」。
- `AGENTS.md` 根文档（2026-12-15）：`attribution_summary`/`sector_exposure` 下线后，双路径登记负担进一步上升（每加一个工具要补 `BUILTIN_SPECS` + `ToolName` + `_tools_for()` 三处）。

### 1.2 可失败的验收标准

> 每条都必须能被自动化或人工验收证伪；未达标即不合并。

- **AC-1（单次调用）**：`CHAT_PLANNER_MODE=auto` 且 LLM 可用的 happy path，一轮问答的 `chat_llm_call` 只有 2 行（`understand_plan` + `answer`）；`chat_turn.plan` 与 `chat_turn.understanding` 均来自同一次调用的输出（`chat_llm_call.seq` 相同）。
- **AC-2（信息不丢失）**：合并调用的规划段能取到原始问题原文与完整 history（prompt 证据进 `chat_llm_call.request`，trace 可查）；`understanding.confidence`、`ambiguities`、未解析指代在规划失败降级时仍保留在 `chat_turn.understanding`。
- **AC-3（token/延迟观测）**：合并前后同一组 10 条金标问题的 `prompt_tokens` 合计不高于合并前 105%；端到端 p50 延迟不高于合并前（观测值记录进验收记录，不做硬阈值）。
- **AC-4（LLM 不可用走 rule planner）**：`LLM_PROVIDER=none`（或 key 缺失导致 `llm_enabled=False`）时，任一金标问题返回 200 + 模板/规划答案，`chat_turn.planner="rules"`、`llm_used=false`，工具调用与金标期望的 `tool_id`+args 一致；`CHAT_PLANNER_MODE=auto/rules` 均成立。
- **AC-5（llm 模式不回落）**：`CHAT_PLANNER_MODE=llm` 且合并调用修复后仍失败 → 走澄清/降级，**不**回落 RulePlanner（保持 2026-11-25 设计 §5.6 语义）。
- **AC-6（澄清统一）**：理解级与规划级 `needs_clarification` 任一为真 → 进澄清路径；开启 checkpointer 时可交互追问（≤`CHAT_CLARIFY_MAX_ROUNDS`=2 轮），补充后重新执行合并调用。
- **AC-7（单路径）**：全仓 `grep -r "tool_platform_enabled\|_tools_for"` 代码零命中（文档历史段落除外）；新增一个内置工具只改 `BUILTIN_SPECS` + handler + citations（一处登记）。
- **AC-8（对拍）**：PR-1 冻结的对拍矩阵（§7.1 用例 A1–A14，含差异点 D-a/D-b 裁定后）在删除 legacy 前全绿：RulePlanner 产出的 `tool_id` 集合与 schema 内 args 与 legacy `_tools_for()` 逐条相等。
- **AC-9（回归）**：`STOCK_DB_PORT=5433 make test-chat`、`make test-p2`、`make test-isolation`、`make api-snapshot && make api-check` 全绿；`GET /chat/turns/{id}/trace`、回放（deterministic/llm/full）、SSE 时间线行为不回归。
- **AC-10（报告不受影响）**：`report_generate` worker 在没有 `TOOL_PLATFORM_ENABLED` 配置项的环境正常生成报告（守卫只看 `LLM_PROVIDER`/`llm_enabled`）。

### 1.3 非目标

- 不引入 Agent loop / 多轮 planner 迭代（`MAX_PLAN_CALLS=3`、`CHAT_MAX_TOOL_CALLS=6` 不变）。
- 不做 RAG、不做意图聚类/输入联想（2026-11-25 设计登记的未做项维持未做）。
- 不迁移/不改写历史 `chat_llm_call` / `chat_turn` 数据（旧 `purpose=understanding/planning` 行原样可读）。
- 不在本次处理 `chat.plan` 的 `depends_on` 多步依赖（该字段自始未实现，维持不做）。

---

## 2. 当前实现事实与文档冲突

### 2.1 两次调用的现状（`TOOL_PLATFORM_ENABLED=true`、`CHAT_PLANNER_MODE=auto`）

```text
understand 节点
  messages = [system: UNDERSTANDING_SYSTEM_V2(意图目录+约束目录)]
            + [system: metric catalog(条件)]
            + [system: 对话摘要] + [system: focus JSON]
            + history(≤10 轮) + [user: 原始问题]
  → purpose="understanding" prompt_version="chat.understand.v3" max_tokens=2048
  → UnderstandingService.parse/_normalize（确定性修正）→ state["understanding"]

execute_tools 节点 → _execute_via_tool_platform → _select_and_plan
  messages = [system: render_plan_system(catalog)  ← 整份工具目录]
            + [user: render_plan_user(understanding)]
  → purpose="planning" prompt_version="chat.plan.v3" max_tokens=1024，修复 1 次
  → ToolPlan → ToolExecutor.execute（≤3 calls）
```

关键代码位（2026-12-18 快照）：

| 事实 | 位置 |
|---|---|
| 理解消息组装：system + metric catalog（条件）+ 摘要 + focus + 完整 history + 原始问题 | `chat/context.py` L145–164（`understanding_messages`） |
| 规划 user 只拼 6 个字段：`resolved_query/raw`、`intents`、`capability_hints`、`period`、`constraints`、`entities` | `chat/tools/planner.py` L300–326（`render_plan_user`） |
| 规划 system = 每个工具的 title/能力/能回答/不回答/参数(含枚举)/关键字段 + 硬约束 + 输出 JSON | `chat/tools/planner.py` L254–297（`render_plan_system`） |
| 规划修复重试 1 次，失败回退 `RulePlanner`；`mode=llm` 时失败改 clarify 不回落 | `chat/tools/planner.py` L457–502 + `runtime.py` L750–795 |
| `render_plan_user` 里 `metric_catalog` 仍按「问题提及指标」条件注入 | `planner.py` L322–325 |
| 规划校验用 `catalog.get()`（严格 id）；报告编排用 `catalog.resolve()`（容短名） | `planner.py` L399 vs `reports/generator.py` L638/788 |
| 规划零工具（`action=answer/clarify` 或空 calls）→ `compose` 直答，跳过 answer/validate | `runtime.py` L809–833（`_plan_direct_answer`） |
| legacy 工具选择 `_tools_for()`（意图→`ToolName` 映射，≤3 个，`_dedupe`） | `runtime.py` L1663–1738 |
| 双路径分支：flag + registry/executor 存在才走平台，否则 `_tools_for()` + `data_port.invoke` | `runtime.py` L623–708 |
| `ToolName` + `ChatQueryFacade.invoke` 是**数据端口**（平台路径的 `BuiltinToolProvider` 也走它） | `review/application/chat/facade.py` L61、`review/application/chat/provider.py` L290 |
| `chat_turn.plan`（JSONB）/`planner`（varchar16，取值 llm/rules/legacy） | 迁移 `0025_llm_planner_plan.py`；`models.py` L515–516 |
| `chat_llm_call`：`purpose` varchar(24)、`prompt_version` varchar(40)、request/response JSONB 原样落库 | `models.py` L595–620 |
| LLM 预算：`CHAT_MAX_LLM_CALLS_PER_TURN=12` + `CHAT_LLM_BUDGET_SECONDS=300`，理解/规划/作答/内层重试全计 | `runtime.py` L350–372 |
| 本地 `.env` 已 `TOOL_PLATFORM_ENABLED=true`（报告 worker 依赖它，2026-12-13 起） | `.env` L43；`stock_worker/handlers.py` L378 |
| `Settings` `extra="ignore"`：删除配置字段后残留 env 变量不会报错 | `config.py` L31–35 |

### 2.2 token 实测（`estimate_tokens` 口径，2026-12-18）

> `stock_contracts.chat.tokens.estimate_tokens` 是 CJK 1 token/字 + 安全系数 10% 的近似，**不是供应商计费口径**，只作设计量级依据。测量脚本基于 `BUILTIN_SPECS`（13 个注册工具，`ToolRegistry.snapshot()` 只产出 11 个启用工具）。

| 文本 | 字符 | 估 tokens |
|---|---|---|
| `UNDERSTANDING_SYSTEM_V2`（意图目录 + 约束目录 + 规则 9 条 + 输出 JSON 说明） | 4,598 | **2,673** |
| `render_plan_system(catalog)`（11 个启用工具的目录 + 硬约束 + 输出说明） | 4,621 | **2,283** |
| `render_plan_user(...)`（最小例） | ~70 | **35**（含上下文/实体/约束时 ~0.1–0.3K） |

- 现状两次调用的 system 合计 ≈ **4,956 tokens**；其中**规划调用 95%+ 的输入是工具目录**（2,283 / ≈2,320），即用户指出的「第二次调用主要 token 来源」成立。
- 合并后 system ≈ **5.0K tokens（一次）**：两段角色说明/输出说明去重后基本持平；省去第二次的 user 段 + 一份 0.2–0.4K 输出 + 一次往返。
- **结论**：合并的主收益不是省 system token（几乎持平），而是（a）省一次往返与一份输出、（b）规划拿到完整上下文、（c）修复/兜底链收敛到一处。若后续还要压 token，是**目录瘦身**问题（`关键字段/不回答` 段裁剪），与本次合并正交，见 §3.7 备选方案。

### 2.3 第二阶段信息饥饿清单（用户指出的问题，逐条核实）

`render_plan_user` 目前丢弃、但规划实际需要的信息：

| 丢失项 | 现状去向 | 对规划的影响 |
|---|---|---|
| **原始问题原文** | 只传 `resolved_query`（改写版，`resolved_query` 为空才回落 `raw`） | 「和上个月比呢」「第 2 个呢」的**原始措辞/比较对象**被改写后丢失 |
| **完整 history / 摘要 / focus** | 只在理解调用里出现 | 指代链、追问、上文已确认的标的/期间对规划不可见 |
| **`confidence`** | 落 `chat_turn.understanding`，不进规划 | 低置信时规划照样猜参数，而不是倾向 clarify |
| **`ambiguities`（歧义点）** | DTO 有字段、prompt **从未产出**（`_UnderstandingIn` 无此字段，恒为空） | `await_clarification` 的 `options` 永远为空数组（现存缺口） |
| **未解析指代 / `needs_clarification` 判因** | 只影响 `route_after_understand` | 规划层看不到「为什么不清楚」，只能自己再猜一次 |
| **`needs_citations`** | 只影响证据包 | 与规划无冲突，但合并后应在同一份输出里（见 §3.2） |

### 2.4 与现有文档/契约的冲突

| # | 冲突 | 处置 |
|---|---|---|
| C1 | `chat/AGENTS.md` §10 写 `prompt_version`（`chat.understand.v1` / `chat.answer.v1`），`delivery/AGENTS.md` 写 `chat.understand.v5`，代码实际 `chat.understand.v3` / `chat.plan.v3` / `chat.answer.v4`（`runtime.py` L463/907、`planner.py` L476） | 本次统一为 `chat.interpret.v2`（合并调用）+ `chat.answer.v4`（不变）；三处文档一并修正 |
| C2 | `2026-11-25-llm-planner-design.md` §5.2 仍写 `chat.plan.v1`、§5.3 输出 schema 与实现（`_PlanIn`：`tool_calls/action/reason/needs_clarification/clarification`）不一致 | 加 supersession 注：§5.2/§5.5/§5.6 由本文档 §3 接管 |
| C3 | `2026-11-21-tool-platform-refactor.md` §灰度写「Shadow 1 周 → 灰度 → 退出」，实际 `.env` 2026-12-13 起即 `true`（报告依赖），灰度未按文执行 | §9 以「现状即 true」为基线重写退出计划；原文加注 |
| C4 | 多处文档写「新增工具必须两处登记（`BUILTIN_SPECS` + `ToolName`/`_tools_for`）」（`delivery/AGENTS.md`、`chat/AGENTS.md` §2/§10、guide 02 L223、报告 spec/tasks） | D1 后收敛为一处；列入 §10 文档同步清单 |
| C5 | `Understanding.ambiguities` 在 DTO/事件/澄清 payload 都有消费点，但理解 prompt 从未让它产出 | 本次合并 schema 显式补 `ambiguities`（§3.2），`await_clarification.options` 才真正有内容 |
| C6 | LLM Planner 的 `_normalize_plan` 用严格 `catalog.get()`，短名（如 `load_report`）直接判「未知工具」进修复；报告编排用 `resolve()` 容短名 | 合并后的解析统一用 `catalog.resolve()`（精确 id 优先），列入 §3.5 |

---

## 3. 业务口径、输出结构与边界

### 3.1 口径唯一（不变项）

以下口径**唯一来源不变**，本设计不重复实现：

- Intent / Capability / Constraints / 工具 Data Contract：`stock_contracts.chat.catalog`（理解 prompt、规划目录、能力发现 API 全部由它渲染）。
- 意图→工具兜底路由：`chat/tools/planner.py` 的 `INTENT_ROUTES`（LLM 不可用时的唯一规则映射）；**删除 `_tools_for()` 后它是唯一意图→工具映射**，与 `INTENT_ROUTES` 重复的 `_tools_for` 分支逻辑（sort 关键词、REPORT 优先等）合并进 `RulePlanner._base_args`（现已存在，见 `planner.py` L172–177）。
- 确定性修正（不随合并改变）：`_explicit_intents`（「赚了多少」→PORTFOLIO、最赚/最亏→ROUNDS）、`normalize_constraints` 白名单、`_rule_period`（YYYY/YYYY-MM 归一）、`_rule_needs_citations`、低质量回落 `_fallback`、指代只从 focus 解析。
- 工具硬约束：只读（`side_effect=read`）、≤3 个调用（`MAX_PLAN_CALLS`）、同 `tool_id` 不重复、args 过 `input_schema`、执行预算 `CHAT_MAX_TOOL_CALLS=6`、明细工具不暴露 `limit`。

### 3.2 合并输出 JSON（`chat.interpret.v2`）

> 单次调用输出**一份 JSON**，理解字段平铺 + `plan` 子对象。这是用户草案 `{intents, period, entities, tool_calls | answer, needs_clarification}` 的超集：保留草案的全部字段，并补回下游仍在消费的字段。

```json
{
  "intents": ["trades"],
  "confidence": 0.92,
  "period": {"kind": "month", "value": "2026-11", "label": "上个月"},
  "entities": [
    {"mention": "它", "type": "security", "resolved_id": "600519",
     "resolved_name": "贵州茅台", "source": "focus", "confidence": 0.9}
  ],
  "constraints": {"category": "buy", "flags": ["addon_dip"], "sort": "pnl", "sort_dir": "asc"},
  "resolved_query": "2026-11 买入侧带抄底旗标的交易统计",
  "needs_citations": true,
  "needs_clarification": false,
  "clarification": null,
  "ambiguities": [],
  "plan": {
    "action": "call",
    "tool_calls": [
      {"tool_id": "builtin.trades_query",
       "args": {"period": "2026-11", "category": "buy", "flags": ["addon_dip"]},
       "reason": "统计买入侧抄底旗标笔数"}
    ],
    "answer": null,
    "needs_clarification": false,
    "clarification": null,
    "reason": "需要流水汇总"
  }
}
```

**字段语义与不变量**：

| 字段 | 语义 | 校验/归一化（复用现有实现） |
|---|---|---|
| `intents[]` | ≤2 个 | `_intent()` 白名单；`_explicit_intents()` 规则可覆盖模型 |
| `confidence` | 0~1；`≤0` 或 `resolved_query` 空 = 低质量 → 整体规则兜底（§3.5） | `_normalize` 现有逻辑 |
| `period` | `kind ∈ month|year|range|all|relative|none`；`value` 只收 `YYYY` / `YYYY-MM` | `_period_value_ok` + `_rule_period` 纠正 |
| `entities[]` | `type ∈ security|round|metric|sector|flag`；指代只能来自 focus/最近对话 | `_entity()`；残留代词且无实体 → `needs_clarification=true` |
| `constraints` | 只填白名单键（`normalize_constraints`）；旗标说法以规则映射优先 | 现有 `_rule_constraints` 合并次序 |
| `resolved_query` | 脱离上下文可独立理解的完整问题 | 空则回落原始问题（并判低质量） |
| `needs_citations` | 金额/收益类 true；纯计数类 false | 模型显式给出才用，否则 `_rule_needs_citations` |
| `needs_clarification` / `clarification` | **理解级**：指代不明/歧义/低置信 | `confidence<0.6` 自动置真 |
| `ambiguities[]` | 歧义点：`{"mention","candidates":[...],"question"}`（≤3） | 新增产出（修 C5）；进 `await_clarification.options` |
| `plan.action` | `call` \| `answer` \| `clarify`，显式判别 | 见下不变量 |
| `plan.tool_calls[]` | 仅 `action=call` 时非空；≤3；同 `tool_id` 不重复；args 过 schema | `_validate_args` + `_normalize_plan` 现有逻辑 |
| `plan.answer` | 仅 `action=answer` 时非空：无需取数的直接回答（闲聊/超纲/能力解释） | 非空文本；不允许建议词（validator 不走，需在 prompt 禁 + 简单词表检查） |
| `plan.needs_clarification` / `plan.clarification` | **规划级**：缺关键槽位（如 `round_id`）/参数无法确定 | 与理解级 OR 后进澄清路径（§3.4） |

**不变量（解析器强制）**：

1. `action=call` ⇔ `tool_calls` 非空；`action=answer` ⇔ `plan.answer` 非空；`action=clarify` ⇔ `plan.clarification` 或 `needs_clarification` 为真。
2. `tool_calls[].tool_id` 必须在当轮 `ToolRegistry.snapshot()` 目录内（`resolve()` 精确 id 优先、短名兜底），且 `side_effect=read`。
3. `args` 未知键/枚举越界/类型错 → 视为规划段坏输出（进修复）。
4. 顶部 `needs_clarification=true` 时 `plan.action` 应为 `clarify`；若模型仍给 `tool_calls`，**以顶部为准**进澄清路径（不执行工具）。

### 3.3 提示词结构（`chat.interpret.v2`）

```text
[system-1 角色 + 理解规则]  现 UNDERSTANDING_SYSTEM_V2 的规则 1–9（含 needs_citations 规则）
[system-2 意图目录 + 约束目录]  render_intent_catalog_for_prompt() / render_constraints_for_prompt()
[system-3 工具目录 + 规划硬约束]  render_plan_system 的目录部分（每工具：能力/能回答/不回答/参数/关键字段）
                            + 硬约束 1–6（只选目录内工具/参数合规/不编造/不需数据不调用/澄清/报告优先 load_report）
[system-4 输出 schema + 互斥不变量]  §3.2 的 JSON 结构与 4 条不变量
[user]  metric catalog（条件，question_mentions_metric） + 对话摘要 + focus JSON + 完整 history + 原始问题
```

- 输入侧与现状 `understanding_messages()` **完全一致**（含 `exclude_message_id` 去重、10 轮窗口、800K 压缩），只是 system 多出工具目录段（≈+2.3K tokens，见 §2.2）。
- 渲染函数落点：`chat/prompts.py` 新增 `build_interpret_system(catalog)`；`UNDERSTANDING_SYSTEM_V2` 与 `render_plan_system` 的角色/输出说明合并去重后由它统一产出（**catalog 仍是唯一语义来源**，禁止在 delivery 另写 intent→工具表）。
- `max_tokens`：合并调用取 `LLM_UNDERSTANDING_MAX_TOKENS`（默认 2048 → **3072**，容纳理解+规划两段输出）；删除 `CHAT_PLANNER_LLM_MAX_TOKENS`（§5.3）。
- prompt 内容变更必须升版本（v1 → v2 已于 2026-12-18 参数格式修复时发生）并跑金标（§8.2）。

### 3.4 澄清口径统一（行为变更点）

- **现状**：理解级 `needs_clarification` → 澄清节点（checkpointer 开：`interrupt` 挂起可交互追问；关：一次性回答）；规划级 `action=clarify` → `compose` 直答 `plan.reason` 文本（不可追问）。
- **本设计**：**两级澄清统一走澄清路径**——`needs_clarification = understanding.needs_clarification OR plan.needs_clarification`；澄清文案优先取 `plan.clarification`（更具体，如「请补充哪个回合」），其次 `understanding.clarification`。checkpointer 开启时可交互追问，补充后**重跑合并调用**（`await_clarification` 重置 `understanding` 之外还需重置 `last_plan/last_planner`，见 §4.3）。
- **例外（不进澄清循环）**：规则链「当前工具目录没有匹配的能力」（`RulePlanner` 的 `action=clarify`）是**能力外**不是**信息不足**，保持现状映射为 `action=answer` + 固定可读提示 `_PLAN_TEXT_FALLBACK`（`runtime.py` L83）直答；LLM `plan.action=answer` 用 `plan.answer` 直答（跳过 answer/validate，同现状 `_plan_direct_answer`）。

### 3.5 解析、修复与挽救矩阵

```text
json_repair → dict → _InterpretIn（Pydantic：理解段 + plan 段）
  ├─ 理解段 → UnderstandingService._normalize（现有确定性修正，不改）
  └─ 规划段 → _normalize_plan（现有：action 判别/≤3/去重/_validate_args）；tool_id 用 catalog.resolve()
```

| 情形 | auto | rules | llm |
|---|---|---|---|
| 两段都有效 | 采用（`planner="llm"`） | 理解用模型、规划强制 `RulePlanner`（`planner="rules"`；**plan 段不校验不采用**） | 采用 |
| 规划段坏（修复 1 次后仍坏） | **理解段照用** + `RulePlanner`（`plan.fallback{from:llm,to:rules}`） | 同左 | 降级文案直答（`action=answer` + `LLM_MODE_DEGRADE_TEXT`，`degrade_reason=LLM_BAD_RESPONSE`；不回落规则） |
| 理解段低质量（`confidence≤0` 或 `resolved_query` 空）或 JSON 整体不可解析（修复后） | 整体规则兜底：`_fallback` 理解 + `RulePlanner`（`understanding.fallback{reason}`） | 同左 | 降级文案直答（同上） |
| LLM 调用失败（重试后 429/超时/5xx/未配置） | 整体规则兜底（同上） | — | 降级文案直答（`LLM_*` 原因写 `chat_turn.degrade_reason`） |
| `llm_enabled=False` | 不发起调用，直接整体规则兜底（零 LLM 调用） | 同左 | 降级文案直答（与现状一致） |

> 实现注记（v1.1）：llm 模式的失败分支统一为**降级文案直答**（`plan.action=answer`），
> 不用 `action=clarify`——LLM 故障时挂澄清循环只会让用户对着故障追问；AC-5「不回落规则」不变。

- **挽救原则**：理解段是规划段的前置——理解不可信时**不采用**模型规划（参数可能来自错误实体/期间）；规划坏了但理解可信时**只降级规划**。
- 修复重试 1 次（`CHAT_PLANNER_MAX_REPAIR` 语义保留）：错误列表 + 「只修正 plan 段」回给模型，`model.thinking` 事件继续带 `retry`。
- 事件保持现有 kind（前端零改动）：`understanding.started/completed/fallback`、`plan.started/created/repair/fallback`（合并解析后按序补发）；`turn.needs_clarification` 不变。
- 落库：`chat_turn.understanding` = 理解段快照（`raw.fallback` 标记规则兜底）；`chat_turn.plan` = `ToolPlan` 快照（含 `action/reason/calls`）；`chat_turn.planner` ∈ {`llm`,`rules`}（**`legacy` 取值随 D1 退役**，varchar(16) 足够）。

### 3.6 模式与兜底（`CHAT_PLANNER_MODE` 语义不变）

| 模式 | 行为（合并后） |
|---|---|
| `auto`（默认） | 合并调用；失败/坏输出 → 规则链（规则理解 + RulePlanner） |
| `rules` | 仍发合并调用（理解质量需要 LLM），**忽略 `plan` 段**，强制 `RulePlanner`；`llm_enabled=False` 时全规则链 |
| `llm` | 强制合并调用；失败 → 澄清/降级，**不**回落规则（保持 2026-11-25 §5.6） |

- 「LLM 不可用走 rule planner」= `auto`/`rules` 模式下的兜底链 **规则理解（`_fallback`）→ `RulePlanner`（`INTENT_ROUTES` + `_base_args`）→ `ToolExecutor`**。legacy 删除后 RulePlanner 是唯一规则来源，因此 PR-1 的对拍矩阵是 D1 的硬前置（§7.1/§8.1）。
- `rules` 模式忽略 `plan` 段而仍要求模型输出（一份 prompt、一套金标）；输出浪费 ~0.3K tokens，仅调试/一致性验证场景使用，接受。

### 3.7 备选方案与取舍（考虑过、未采纳）

| 方案 | 结论 | 理由 |
|---|---|---|
| A. 保持两次调用，仅给规划补历史 | 否 | 不解决往返/输出重复；prompt 仍是两套；修复链两处 |
| B. 扁平输出 `{intents, period, entities, tool_calls | answer, needs_clarification}`（用户草案原样） | 部分采纳 | 作为最小可行结构成立，但丢 `resolved_query/confidence/needs_citations/clarification/ambiguities`（§0）；采纳其超集（§3.2） |
| C. 规则预判意图 → 只注入命中的工具子目录（省目录 token） | 否（P2 备选） | 规则误判会把工具从模型视野里删掉，回归成本高；目录仅 ≈2.3K tokens，先做合并 |
| D. 目录瘦身（裁剪 `关键字段/不回答` 段） | 否（P2 备选） | 影响选工具/填参质量，需 A/B 金标；与本次正交 |
| E. 合并后把「理解 + 规划 + 作答」一次调用做完 | 否 | 作答依赖工具结果，物理上必须两段；且数字白名单校验必须在取数后 |
| F. `plan` 段无效时保留模型 `tool_calls` 原样执行 | 否 | 未过 schema 的参数执行是错误数据风险（skill 判定：阻断而非兜底） |

---

## 4. 架构边界与数据流

### 4.1 分层落点（不变）

```text
stock_contracts   catalog 渲染（intent/constraints/工具目录）· DTO（Understanding/ToolPlan/ToolCall）
stock_delivery    chat/prompts.py(build_interpret_system) · chat/understanding.py(解析/归一化)
                  chat/tools/planner.py(RulePlanner/_normalize_plan，LlmPlanner 删除) · runtime.py(节点)
stock_api         装配 ToolRegistry/ToolExecutor（不再看 flag）· trace/回放/SSE
stock_worker      report_generate 守卫去掉 tool_platform_enabled
```

- delivery 仍只依赖 contracts/platform；数据仍从 `ChatDataPort`（`ChatQueryFacade` 实现）经 `BuiltinToolProvider` 进入；DB/SSE 边界不动。
- **`ToolName` / `ChatQueryFacade.invoke` 保留**：它是数据端口（平台路径也在用，`provider.py` L290）；删除的只是 runtime 里的**选工具逻辑**（`_tools_for`）与 legacy 执行分支。

### 4.2 数据流（合并后）

```text
load_context ──► ContextBundle(summary/focus/history/usage)
   │
   ▼
understand（合并调用；1 次 LLM）
   │  messages = interpret_system(+metric catalog)+摘要+focus+history+原始问题
   │  ├─ llm 输出 → _InterpretIn → 理解段 _normalize + 规划段 _normalize_plan
   │  ├─ 失败/低质量 → 规则链：_fallback 理解 + RulePlanner
   │  └─ 写回 state：understanding + last_plan + last_planner + needs_clarification
   ▼
route_after_understand ── needs_clarification? ──► clarify/await_clarification ──(补充)──► understand
   │ 否
   ▼
execute_tools（纯执行，不再规划）
   │  plan.action=call → ToolExecutor.execute(plan.calls)   （≤3 calls，只读闸门/超时/去重）
   │  plan.action≠call → 空结果（compose 直答/澄清已由上游处理）
   ▼
compose ──(plan 直答? 直接 persist)──► answer → validate → persist/fallback
```

### 4.3 节点与 state 变更

| 项 | 变更 |
|---|---|
| 图拓扑 | **不变**（`graph.py`/`graph_version` 不动）：`understand → (clarify | execute_tools) → compose → ...`；checkpoint 跨版本恢复兼容 |
| `understand` 节点 | 吸收原 `_select_and_plan` 的 LLM 规划；产出 `understanding` + `last_plan` + `last_planner` + `needs_clarification`（合并判定） |
| `execute_tools` 节点 | 只消费 `state["last_plan"]`；缺失（防御）时现场 `RulePlanner` 补一次；删除 `_tools_for`/`_dedupe`/legacy 分支 |
| `await_clarification` | 补充后重置 `understanding` 之外增加 `last_plan`/`last_planner` 清空（否则恢复实例带着旧 plan 执行） |
| `restore_from_state` | 已有 `last_plan/last_planner` 回灌（`runtime.py` L396–397），无需新增 |
| `LlmPlanner` 类 | 删除（其校验/修复逻辑并入 interpret 解析）；`RulePlanner`/`ToolPlan`/`render_plan_system` 目录部分保留 |
| 预算 | 合并调用计 1 次 `CHAT_MAX_LLM_CALLS_PER_TURN`；总预算口径不变 |

### 4.4 与报告编排的边界

`reports/generator.py`（plan-execute 图）**不动**：它自带 `plan → execute → replan → compose`，用 `ToolRegistry/ToolExecutor` 取数（`catalog.resolve` 已容短名）。本设计只影响对话链路。worker 的 `tool_platform_enabled` 守卫删除后，报告仍以 `llm_enabled` 为前置（AC-10）。

---

## 5. API / DB / 配置 / 前端契约差异

### 5.1 API：无端点变更

| 项 | 差异 | 处置 |
|---|---|---|
| `POST /chat/sessions/{id}/messages`、`/resume`、`/clarify`、`/stop` | 无 | — |
| `GET /chat/turns/{id}/trace` | `llm_calls[].purpose` 出现新值 `understand_plan`（**HITL-3 待拍板**：或沿用 `understanding`）；`turn.planner` 不再出现 `legacy` | `ChatTraceOut` 结构不变（purpose 是自由串）；前端显示名映射加一条 |
| `POST /chat/turns/{id}/replay` | 不变：deterministic 用 `chat_tool_call.args` 重跑；llm/full 用 `purpose=answer` 的 request | 回归用例覆盖 |
| `GET /chat/capabilities` | 不变（目录渲染同源） | — |

### 5.2 DB：无迁移

- `chat_turn.understanding` / `plan` / `planner` 列形状不变；`planner` 取值域收窄为 `llm|rules`（`legacy` 仅存在于历史行，读取处不得假设枚举闭合）。
- `chat_llm_call` 无新列；`purpose`/`prompt_version` 为自由串，历史 `understanding`/`planning` 行原样可读。
- checkpoint 表/`graph_version` 不变。

### 5.3 配置

| 配置 | 处置 |
|---|---|
| `TOOL_PLATFORM_ENABLED` | **删除字段**；残留 env 变量由 `extra="ignore"` 静默忽略（`.env` 同步删行）；启动日志 warn 一次「已废弃」（可选，P2） |
| `CHAT_PLANNER_MODE` | 保留（语义见 §3.6） |
| `CHAT_PLANNER_MAX_REPAIR` | 保留（合并调用修复次数，仍默认 1） |
| `CHAT_PLANNER_LLM_MAX_TOKENS` | **删除**（合并调用用理解段预算） |
| `LLM_UNDERSTANDING_MAX_TOKENS` | 保留、语义变为「理解+规划合并调用」max_tokens；默认 2048 → **3072** |
| `CHAT_MAX_LLM_CALLS_PER_TURN` / `CHAT_LLM_BUDGET_SECONDS` | 不变 |

### 5.4 前端

- SSE 事件 kind 全部不变（`understanding.*`/`plan.*`/`tool.call.*`/`model.thinking.*`），`timeline.tsx` 无需改动；
- 仅 `purpose` 显示名映射新增 `understand_plan → 「理解 + 规划」`（若 HITL-3 选沿用 `understanding` 则此项取消）；
- trace 页「规划器」徽标取值出现面收窄（无 `legacy`），无代码必须改动。

---

## 6. 权限、隔离、幂等、并发与审计

- **权限/隔离**：无新端点、无新数据面；工具执行仍强制 `side_effect=read` + `ToolContext.scopes={"read"}` + 跨账号 404。隔离负向矩阵（`make test-isolation`）原样回归。
- **幂等**：`persist()` 的 `assistant_message_id` 幂等跳过、暂停/恢复语义不变；澄清恢复重跑合并调用后以最终 `persist` 为准，不会双写。
- **并发/预算**：`CHAT_MAX_INFLIGHT=1`、`CHAT_TURN_DEADLINE_SECONDS`、`CHAT_MAX_LLM_CALLS_PER_TURN`、`CHAT_LLM_BUDGET_SECONDS` 全部不变；合并调用超时/预算耗尽按现有 `LlmError(LLM_CALL_BUDGET_EXCEEDED)` 降级。
- **审计/留痕**：
  - `chat_llm_call.request/response` 原样落库（合并后 request 含完整 history，隐私口径与现状一致——现状理解调用本就含 history）；key 仍禁止入 trace/日志；
  - 事件 payload 脱敏不变（`args_summary` 白名单、不放完整问题/结果）；
  - `chat_turn.plan` 保存最终执行计划（含兜底来源）：`plan.reason` 区分 `llm_plan` / `rule_fallback`，`chat_turn.planner` 记录最终来源；排查「为什么调了这个工具」的证据链不弱于现状。
- **降级可见性**：兜底必须留痕（`understanding.fallback`/`plan.fallback` 事件 + `chat_turn.degrade_reason`），禁止静默切规则。

---

## 7. 测试用例设计

> 分层：解析/归一化单测（delivery unit）、图级行为（delivery unit + FakeProvider）、契约/trace（API）、报告（integration）、隔离（isolation 套件）。金标期望值一律手写（§8），不从生产输出回填。

### 7.1 对拍矩阵（PR-1 先行，D1 硬前置）

冻结文件：`backend/tests/unit/delivery/chat/test_tools.py`（改造为 golden 对拍）。口径：**`tool_id` 集合相等 + 目标工具 `input_schema` 内参数逐键相等**（legacy 会多传 schema 外键如 `flags→rounds_query`，比较前按 schema 过滤；这是已知良性差异，见 §8.1 注）。

> **已知行为差异（PR-1 必须先裁定，不能宣称天然相等）**：
> - **D-a `data_quality` 期间**：legacy 恒传 `{}`（`runtime._tools_for` L1721/1722）；`RulePlanner._merge_args` 会把 `period` 并入（schema 允许 `period`）。裁定建议：以 **RulePlanner 为准**（`data_quality{period}`，支持按期查数据质量），legacy 行为记为过窄。
> - **D-b `load_report` 期间**：legacy 恒 `{"type":"monthly","period":"last_month"}`（L1723）；`RulePlanner._merge_args` 里 `merged.update(base)` 会用理解期覆盖为具体 `YYYY-MM`（如 `2026-11`）。裁定建议：以 **legacy 的符号期为准**（`last_month`/`prev_year`，`load_report` 契约原生支持），PR-1 同时修 `RulePlanner` 的 `_merge_args` 不让 base 覆盖路由显式给的 `period`，避免「上个月月报」被改写成已过去的固定月。
> - 裁定结果写入金标常量并由 HITL-1 签字；未裁定前对拍用例标记 `xfail(strict=False)` 不作为合并门槛。

| # | 输入（Understanding 构造） | 期望 tool_id + 关键 args |
|---|---|---|
| A1 | ASSETS+PORTFOLIO，period=2026-11 | `assets_query{period}` + `portfolio_snapshot{}` |
| A2 | PERFORMANCE，无 period | `performance_metrics{}` |
| A3 | ROUNDS，「最亏」 | `rounds_query{sort:pnl,sort_dir:asc}` |
| A4 | ROUNDS，「最赚」 | `rounds_query{sort:pnl,sort_dir:desc}` |
| A5 | ROUND_DETAIL + entity round=rnd_1 | `round_detail{round_id:rnd_1}` |
| A6 | ROUND_DETAIL，无 round_id | `rounds_query{}`（回落） |
| A7 | TRADES + constraints{category:dividend} | `trades_query{category:dividend}` |
| A8 | TRADES + constraints{flags:[addon_dip,instant_bottom],category:buy} | `trades_query{flags:[...],category:buy}` |
| A9 | NAV，period=2026 | `nav_summary{period:2026}` |
| A10 | METRIC_EXPLAIN + entity metric=max_drawdown | `metric_explain{metric_id:max_drawdown}` |
| A11 | METRIC_EXPLAIN，无 metric | `metric_explain{metric_id:win_rate}` |
| A12 | DATA_QUALITY | `data_quality`（期间口径见 D-a：legacy `{}` vs 规则 `{period}`） |
| A13 | REPORT | `load_report{type:monthly, period:last_month}`（期间口径见 D-b） |
| A14 | ATTRIBUTION / SECTORS / UNKNOWN | 前两者空 plan（工具已下线）；UNKNOWN → `data_quality{}` + `portfolio_snapshot{}` |

### 7.2 合并解析/修复/兜底（新 `test_interpret.py`）

| # | 类型 | 用例 | 期望 |
|---|---|---|---|
| B1 | 正常 | FakeProvider 返回 §3.2 样例 JSON | `Understanding` + `ToolPlan` 逐字段等于金标；`planner="llm"` |
| B2 | 正常 | `plan.action=answer` + `answer` 文本 | 无工具调用；`compose` 直答该文本（跳过 answer/validate） |
| B3 | 边界 | `plan.action=clarify`（缺 round_id） | 进澄清路径（checkpointer 开：interrupt + 补充后重跑合并调用） |
| B4 | 边界 | 顶部 `needs_clarification=true` 但 `plan.tool_calls` 非空 | 按不变量 4：不执行工具，进澄清 |
| B5 | 边界 | `tool_calls` 4 个 / 同 `tool_id` 重复 | 规划段坏 → 修复 1 次 → 仍坏 → RulePlanner；事件 `plan.repair` + `plan.fallback` |
| B6 | 错误 | `tool_id=load_report`（短名） | `resolve()` 命中 `builtin.load_report`，正常执行（修 C6） |
| B7 | 错误 | `tool_id=builtin.sector_exposure`（已下线） | 视为未知工具 → 修复 → 兜底；执行器拒绝 `TOOL_NOT_ALLOWED` 不可达 |
| B8 | 错误 | args 枚举越界（`category=xxx`）/缺必填（`load_report` 无 period） | 修复提示含具体错误；兜底链不执行坏参数 |
| B9 | 错误 | 理解段 `confidence=0` 或 `resolved_query=""` | 整体规则兜底（`understanding.fallback`），模型 `plan` 段**不采用** |
| B10 | 错误 | 整体非法 JSON（修复后仍坏） | 同 B9 |
| B11 | 降级 | `llm_enabled=False` | 零 LLM 调用；`_fallback` 理解 + RulePlanner；`planner="rules"`；`llm_used=false` |
| B12 | 降级 | LLM 429/超时（重试尽） | auto → 规则链；llm → 澄清/降级，`degrade_reason` 正确 |
| B13 | 模式 | `CHAT_PLANNER_MODE=rules` + LLM 可用 | 理解用模型、plan 用 RulePlanner（`planner="rules"`） |
| B14 | 模式 | `CHAT_PLANNER_MODE=llm` + 修复后失败 | `action=clarify`/降级，不回落 RulePlanner（AC-5） |
| B15 | 回归 | 「本月分红」→ constraints 规则优先（`category=dividend`）不被模型覆盖 | 与 `test_understanding.py` 现有断言等价 |
| B16 | 回归 | 「赚了多少」→ `_explicit_intents` 覆盖为 PORTFOLIO | `assets_query`+`portfolio_snapshot` |
| B17 | 回归 | 纯计数问题 `needs_citations=false` | 证据包不含 citations（现有行为） |
| B18 | 回归 | 「它」+ focus.security=600519 / 无 focus | 前者实体解析；后者澄清 |
| B19 | 回归 | 月报/「和上期对比」 | `load_report` 优先出现在 `tool_calls[0]`（prompt 规则断言 + 解析用例） |
| B20 | 预算 | 合并调用计入 `CHAT_MAX_LLM_CALLS_PER_TURN` | 超限抛 `LLM_CALL_BUDGET_EXCEEDED` → 降级；`sa_chat_llm_budget_exceeded_total` +1 |

### 7.3 图级/契约/回归

| # | 层 | 用例 | 期望 |
|---|---|---|---|
| C1 | unit(runtime) | 暂停于 `execute_tools` → resume | `restore_from_state` 后执行同一 `last_plan`，不重发合并调用，`persist` 幂等 |
| C2 | unit(runtime) | 澄清补充后重跑 | `last_plan` 被清空重出，不执行旧 plan |
| C3 | api | trace：`llm_calls` purpose/`prompt_version`、`turn.plan/planner` | 与落库一致；`legacy` 不再产生 |
| C4 | api | 回放 deterministic/llm/full | 与现状逐字段一致（工具结果 diff 逻辑不动） |
| C5 | api | SSE 时间线事件序列 | kind 序列不变（`understanding.completed` 后 `plan.created`） |
| C6 | api | 越权：他人 turn_id trace/replay | 404 `NOT_FOUND`（隔离回归） |
| C7 | integration | `report_generate` 无 `TOOL_PLATFORM_ENABLED` 配置 | 正常生成（AC-10）；LLM 关闭时 `LLM_UNAVAILABLE` 失败 |
| C8 | 全仓 | `make lint` / `make typecheck`（含 import-linter）/ `make api-snapshot && make api-check` / `make sdk` | 全绿 |
| C9 | 全仓 | `STOCK_DB_PORT=5433 make test-chat`、`test-p2`、`test-isolation`、`gate-golden-structure` | 全绿 |

---

## 8. 金标与手算向量

### 8.1 金标来源（独立于生产输出）

1. **规则链金标（§7.1 A1–A14）**：期望值由**业务定义 + legacy `_tools_for()` 现行为**（2026-12-18 快照）人工逐条推导并冻结为测试常量；PR-1 合并时**由人签字**（HITL-1）。删除 legacy 后该金标是 RulePlanner 的唯一对拍基准。
   - 注：legacy 会把 `flags` 等 schema 外键传给 facade（facade 忽略）；对拍口径按目标 schema 过滤后比较，已在 A 表注明。差异点 **D-a/D-b**（`data_quality`/`load_report` 的 period 口径）以 §7.1 的裁定建议为准，裁定后写入金标常量。
2. **合并解析金标（B1–B2）**：`_InterpretIn` → `Understanding`/`ToolPlan` 的期望 JSON 由 §3.2 语义手写（含实体/约束/期间的归一化结果），不由 FakeProvider 输出回填。
3. **提示词金标**：`build_interpret_system()` 渲染断言（目录含 `addon_dip` 等枚举、下线工具不出现、报告优先规则在、输出 schema 不变量在），与 `test_llm_planner.py` 现有渲染断言同源迁移。
4. **手算向量（人工验收用，HITL-2 签字）**：

| 问题 | 期望 intents/period | 期望 tool_calls | 手算依据 |
|---|---|---|---|
| 上个月我做了哪些操作 | TRADES / 2026-11 | `trades_query{period:2026-11}`（`mode` 走 schema 默认 `summary`） | 期间规则 `_rule_period`；`trades_query` 默认 summary |
| 今年抄底了几次 | TRADES / 2026 | `trades_query{period:2026, category:buy, flags:[addon_dip,instant_bottom]}` | 旗标规则 `_flag_constraint`（A8 同源） |
| 我上个月最亏的回合 | ROUNDS / 2026-11 | `rounds_query{period:2026-11, sort:pnl, sort_dir:asc}` | 最亏排序规则（A3） |
| 胜率怎么算 | METRIC_EXPLAIN / — | `metric_explain{metric_id:win_rate}` | 指标词规则（A11） |
| （焦点 600519）它的回合详情 | ROUND_DETAIL | `round_detail{round_id:<focus>}` 或澄清 | 指代只从 focus 解析 |
| 上个月月报和上月对比 | REPORT / 2026-11 | `load_report{type:monthly, period:last_month}` 优先 | 报告优先规则（B19） |
| 帮我写一篇周报 | UNKNOWN | 无调用 + 直答/澄清 | 能力外，RulePlanner 无匹配 → `_PLAN_TEXT_FALLBACK`（§3.4 例外） |

### 8.2 token/延迟基线（观测，不设硬阈值）

- 基线取 §2.2 实测值 + 10 条金标问题合并前的 `chat_llm_call.prompt_tokens/completion_tokens/latency_ms` 合计；
- 合并后同组问题复测，写入验收记录（AC-3）：`prompt_tokens` ≤ 基线 105%，p50 延迟不升；
- `estimate_tokens` 仅作量级参考，验收以 `chat_llm_call` 实际 usage 为准。

---

## 9. 灰度、迁移、兼容、回滚与旧版本退出

### 9.1 兼容性判定（skill 三判断）

| 判断 | 结论 |
|---|---|
| 口径是否唯一 | 是：catalog 单源、`INTENT_ROUTES` 单一规则映射；删除 `_tools_for` 消除第二套映射 |
| 数据是否可得 | 是：token/延迟/trace/`chat_llm_call` 全部可测；对拍金标可从 legacy 行为冻结 |
| 兼容还是重构 | **双路径删除 = 迁移后删旧**（旧行为会漂移→错误数据风险，不保留为长期 fallback，仅作 PR-1 对拍基准后删除）；**合并调用 = 直接演进**（公共 API/DB 契约不变、测试充分、无第二套路径） |

### 9.2 发布序列（三个 PR，各自可独立回滚）

| PR | 内容 | 行为变化 | 退出/验收门槛 |
|---|---|---|---|
| **PR-1** 对拍与冻结 | §7.1 A1–A14 金标对拍测试（`_tools_for` vs RulePlanner）、全意图回归用例补齐、§8.1 手算向量用例 | **无** | 对拍全绿 + HITL-1/2 签字 |
| **PR-2** flag 下线 | 删 `TOOL_PLATFORM_ENABLED` 字段/`.env` 行/`_tools_for`/`_dedupe`/execute_tools legacy 分支/`_record_tool` 的 `ToolName` 联合类型；`_make_runtime` 恒建 registry/executor；worker 守卫删 flag；双登记文档改单登记 | 无（平台路径已是 `.env` 现网行为） | AC-7/AC-8/AC-9；回归全意图 |
| **PR-3** 合并调用 | `chat.interpret.v2` + 解析/修复/挽救矩阵 + `understand`/`execute_tools` 职责调整 + 澄清统一 + 配置调整 + 文档 | 每轮少一次 LLM 调用；规划级澄清改走澄清路径 | AC-1~AC-6、AC-9、AC-10 |

- 顺序理由：先删重复路径（无行为变化、缩小 PR-3 回归面），再上合并调用；PR-3 的任何回退不影响 PR-2。
- 灰度观测指标（PR-3 上线后 1 周）：`CHAT_PLANNER_TOTAL{mode,result}`（fallback/repaired 比例）、`sa_chat_answer_calls`、`sa_chat_llm_budget_exceeded_total`、`chat_turn.degrade_reason` 分布、p50/p95 延迟、每轮 `prompt_tokens`；fallback 率或澄清率显著劣化（相对 PR-2 基线 +50%）→ 回退 PR-3。

### 9.3 回滚

- **无 DB 迁移**：三个 PR 均无 schema 变更，回滚 = 回退镜像/commit。
- **配置回滚**：回退到旧版本后恢复 `.env` 的 `TOOL_PLATFORM_ENABLED=true`（旧代码读 flag；`.env` 行在 PR-2 删除，回滚说明里写明需恢复）。
- **checkpoint 兼容**：图拓扑与 `graph_version` 不变、state 字段只增不减，跨版本恢复（暂停后回滚再 resume）仍可执行；PR-3 回滚到 PR-2 时，checkpoint 里的 `last_plan` 字段旧代码本就认识。
- **数据一致性**：合并调用只改变 `chat_llm_call` 行数与 `purpose` 值，历史数据无需回填。

### 9.4 旧版本退出清单（退役检查表）

| # | 退役对象 | 触发 | 验证 |
|---|---|---|---|
| 1 | `TOOL_PLATFORM_ENABLED`（Settings 字段 + `.env` 行 + `handlers.py` 守卫 + `routers/chat.py` 分支） | PR-2 | `grep -rn "tool_platform_enabled\|TOOL_PLATFORM_ENABLED" backend/` 零命中 |
| 2 | `runtime._tools_for()` / `_dedupe()` / legacy 执行分支 / `_record_tool(tool: ToolName)` | PR-2 | `grep -rn "_tools_for" backend/` 零命中（测试同步删） |
| 3 | `LlmPlanner` 类 + `chat.plan.v3` prompt_version + `CHAT_PLANNER_LLM_MAX_TOKENS` | PR-3 | `grep -rn "LlmPlanner\|chat.plan.v3\|CHAT_PLANNER_LLM_MAX_TOKENS" backend/` 零命中 |
| 4 | `chat.understand.v3` prompt_version 引用 | PR-3 | 统一 `chat.interpret.v2`；历史 `chat_llm_call` 行保留旧值 |
| 5 | 文档双路径表述（6 处，§10） | 随 PR-2/PR-3 | `grep -rn "两条路径\|双路径\|TOOL_PLATFORM_ENABLED" docs/ backend/**/AGENTS.md` 逐条核对（历史设计正文保留 + supersession 注） |
| 6 | `planner` 落库值 `legacy` 的写入点 | PR-2 | 代码不再写；读取处不假设枚举闭合 |

> 历史设计文档（2026-11-21 / 2026-11-25）**不删正文**，只加 supersession 注指向本文档（`sop-doc-governance` 口径）。

---

## 10. 文档同步清单、HITL 决策、明确 SKIP

### 10.1 文档同步清单（随 PR 执行）

| 文档 | 改动 | PR |
|---|---|---|
| `AGENTS.md`（根） | 智能助手条目补「2026-12-18 理解+规划合并、工具平台单路径」；双路径表述删除 | 2/3 |
| `backend/packages/delivery/AGENTS.md` | §3 双路径 bullet、目录清单 `LlmPlanner` 描述、测试段 | 2/3 |
| `backend/packages/delivery/src/stock_delivery/chat/AGENTS.md` | §1/§2/§10/§12：单路径、单登记（`BUILTIN_SPECS` + handler）、`chat.interpret.v2`、prompt 版本表修正（C1） | 2/3 |
| `docs/guide/star-assistant/01-developer-architecture.md` | L467–468 双路径段、L519 风险表结案 | 2 |
| `docs/guide/star-assistant/02-agent-learning-guide.md` | L223 扩展点改一处登记 | 2 |
| `docs/architecture/2026-11-21-tool-platform-refactor.md` | 灰度/退出段加 supersession 注（C3） | 2 |
| `docs/architecture/2026-11-25-llm-planner-design.md` | §5.2/§5.5/§5.6 加 supersession 注（C2） | 3 |
| `docs/architecture/2026-12-13-llm-skill-md-reports.md` + `docs/prd/llm-skill-md-reports/spec.md`/`tasks.md` | 双路径登记表述改单登记（L180/389、spec L31/116、tasks L122） | 2 |
| `docs/architecture/v2/API-Catalog.md` | trace `purpose` 新值/`planner` 取值域说明（若 HITL-3 变更 purpose） | 3 |
| `.env` / `.env.example` | 删 `TOOL_PLATFORM_ENABLED` 行 | 2 |
| 本文档自身 | 评审修订版号 + 评审记录 | 全程 |

### 10.2 HITL 决策（评审通过后按建议值落地）

| # | 决策 | 结论（2026-12-18 评审通过，按建议执行） | 阻塞 |
|---|---|---|---|
| HITL-1 | §8.1 规则链金标期望值（A1–A14）签字，含差异点 D-a/D-b 的口径裁定 | **按 §7.1 裁定建议落地**：D-a 以 RulePlanner 为准（`data_quality{period}`）；D-b 以 legacy 符号期为准（修 `_merge_args`）。金标常量在 `test_rule_planner_golden.py`，待业务口径负责人例行复核签署 | PR-1 合并 |
| HITL-2 | §8.1 手算向量（人工验收）结论 | 待功能验收阶段签署（自动化已按手算向量建用例） | PR-3 合并 |
| HITL-3 | 合并调用 `purpose` 命名 | **采纳建议值 `understand_plan`**；前端 `timeline.tsx` 增 purpose 显示名映射 | 已落地 |
| HITL-4 | 规划级澄清改走澄清路径 | **采纳**：checkpointer 开 → 可交互追问；关 → compose 落 `needs_clarification` 草稿（跳过 answer/数字校验） | 已落地 |
| HITL-5 | PR-2 删除 legacy 的最终批准 | 已按评审通过执行（对拍矩阵全绿后删除，证据见 §11） | 已落地 |

### 10.3 明确 SKIP（本次不做，写明原因）

| SKIP | 原因 |
|---|---|
| 工具目录瘦身（裁剪 `关键字段/不回答` 段） | 与合并正交；需 A/B 金标验证选工具质量（§3.7 D） |
| 规则预判意图 → 工具子目录注入 | 规则误判会遮蔽工具视野，风险 > 收益（§3.7 C） |
| 作答阶段并入合并调用 | 物理不可行（作答依赖工具结果） |
| `ambiguities` 的完整候选枚举（如多只同名证券列 options） | 本次只产出模型可判断的歧义点；DB 候选检索是另一需求 |
| 能力点击埋点 / 输入联想 / 「问得最多的问题」聚类 | 2026-11-25 登记的未做项，维持不做 |
| 历史 `chat_llm_call`（purpose=understanding/planning）回填/改写 | 无必要；读取处兼容旧值 |
| `verify-p2` 总门禁 | Period2-14 暂停项，维持 SKIP（验收记录中如实标注） |

---

## 附：合并前后对照（速查）

| | 合并前（现状） | 合并后 |
|---|---|---|
| LLM 调用（happy path） | 3（understanding / planning / answer） | 2（understand_plan / answer） |
| 规划看到的输入 | `resolved_query`+intents+hints+period+constraints+entities | 原始问题 + 完整 history + 摘要 + focus + 全部理解字段 |
| 输出 | 两份 JSON | 一份 JSON（理解段 + `plan` 段） |
| 修复/兜底链 | 理解兜底 + 规划兜底两处 | 一张挽救矩阵（§3.5） |
| LLM 不可用 | `_fallback` + RulePlanner（平台路径）/`_tools_for`（legacy） | `_fallback` + RulePlanner（唯一） |
| 意图→工具映射 | `INTENT_ROUTES` + `_tools_for` 两套 | `INTENT_ROUTES` 一套 |
| 新增工具登记 | 2~3 处 | 1 处（`BUILTIN_SPECS` + handler + citations） |
| 图拓扑 / API / DB | — | 全部不变 |

---

## 11. 实施记录（2026-12-18，编码 + 自动化验证）

### 11.1 落地代码

| 项 | 落点 |
|---|---|
| 合并调用（`chat.interpret.v2`，`purpose=understand_plan`） | `chat/interpret.py`（`Interpreter` + 挽救矩阵 + `rule_chain`）、`chat/prompts.py`（`INTERPRET_*` + `build_interpret_system`）、`chat/understanding.py`（`parse_dict` + `ambiguities`） |
| 规划段校验/归一化 | `chat/tools/planner.py`（`normalize_plan`/`parse_plan_json`/`validate_args`，`tool_id` 用 `catalog.resolve` 容短名；`LlmPlanner`/`render_plan_user` 删除）；D-b 修复：`_merge_args` 保留路由显式 `period` |
| runtime 节点 | `understand` 吸收规划（写 `understanding/last_plan/last_planner`）、`execute_tools` 纯执行、澄清统一（`_plan_clarify_text`）、`_plan_direct_answer` 取 `plan.answer`、`await_clarification` 补充后清 plan |
| flag 下线 | `config.py`（删 `TOOL_PLATFORM_ENABLED`/`CHAT_PLANNER_LLM_MAX_TOKENS`，`LLM_UNDERSTANDING_MAX_TOKENS` 默认 3072）、`routers/chat.py`（恒建 registry/executor）、`stock_worker/handlers.py`（守卫只看 LLM）、`.env`（删行留注释）、`runtime._tools_for`/`_dedupe` 删除 |
| 前端 | `assistant/timeline.tsx` purpose 显示名映射（`understand_plan → 理解 + 规划`） |

### 11.2 实现期收口的口径问题（超出设计稿的修正）

1. **坏类型理解段 500（回归缺陷）**：`parse_interpret` 未捕获 `parse_dict` 的 `ValidationError`，异常穿透节点。已修：坏类型 = 整体不可解析 → 修复 1 次 → 规则兜底（守卫用例 `test_invalid_understanding_json_falls_back_without_500`）。
2. **澄清草稿与数字白名单/重试冲突**：规划级澄清草稿走 validate 时，追问文案里的数字（如「第 2 个回合」）会被数字白名单判失败并 retry 进 answer LLM。已修：`status=needs_clarification` 草稿跳过数字白名单与重试。
3. **llm 模式降级文案的状态口径**：直答降级文案从 `status=ok` 收口为 **`degraded` + `degrade_reason`**（降级文案不是正常回答）。
4. **trace 不记录工具报错（真实 trace trn_01MA4RXA… 发现）**：`ToolExecutor` 的前置校验失败分支（`TOOL_ARGUMENT_INVALID`/`TOOL_NOT_ALLOWED`/`TURN_BUDGET_EXCEEDED`/缓存命中）走 `continue`，不发 `tool.call.*` 事件也不 `record_tool_call` → `chat_tool_call` 0 行、trace 页面看不到工具调用与报错。已修：**所有终态统一留痕**（started + succeeded/failed 事件 + `chat_tool_call` 落库），报错带 `error_code`/`error_message` 进 trace。
5. **plan args 的 period 未被归一化传导（同一 trace 发现，prompt v1 → v2）**：模型把「上个月」写成 `args.period="last_month"`（理解段已被规则纠正为 `2026-11`，规划段原样透传）→ 执行器 pattern 校验报 `TOOL_ARGUMENT_INVALID`。三道防线已修：
   - **提示词 v2**：参数行渲染 `description` + `pattern`（此前只打 `period(string)`，模型看不到格式）；理解规则/输出不变量明确 `period.value` 与 `args.period` 只填 `YYYY`/`YYYY-MM`；
   - **规划段校验**：`planner.validate_args` 补 `pattern` 检查（非法值当场判规划段坏 → 修复 1 次 → 规则兜底）；
   - **防御归一化**：`enrich_args` 用已归一化的 `understanding.period.value` 覆盖非法 `args.period`（仅对带 pattern 的工具参数；`load_report` 的 `last_month/prev_year` 符号期保留），并从实体补 `security/round_id/metric_id` 缺参。
6. **citations 退出模型输入（`chat.answer.v4`）**：按「citations 只用于回答后校验」口径，作答请求不再携带完整引用（`citation_id`/来源聚合 `citation_sources`/`definition_version`/`data_as_of`），只保留 `[[n]]` 标注所需的最小索引（`number/label/value_display`）；`ANSWER_SYSTEM` 去掉引用内部结构说明（citation_id 示例、来源），模型只学「关键数字保留 + 句末 `[[n]]`」；`used_citations`/`claims[].citation_ids` 由系统按正文 `[[n]]` 回填（模型输出保留兼容）。
7. **体验批（2026-12-18 深夜，用户验收反馈）**：
   - 同一工具单轮调用上限 `max_calls_per_turn` 2→3，并由 `ToolExecutor` 真正拦截（超出记 `TOOL_CALL_LIMIT` 留痕）；
   - `trades_query` 三处口径（工具描述/`mode` 参数说明/规划硬约束）统一引导默认 `summary`（绝大多数分析够用），仅用户明确要逐笔时 `mode=full`；
   - 引用展示收敛：聊天界面不显示 `[[n]]` 标记与引用项；引用项随消息落 `content_json.citations`（形状对齐 `ChatCitationOut`），问答历史页以默认折叠的「数据来源（N）」展示；
   - 执行过程时间线：`model.thinking` 状态文案按 `purpose` 区分（意图规划/组织回答/压缩/报告），重试/规划修正/回退给友好提示（`plan.fallback` 区分「回退规则」与「降级直答」）。
8. **引用记录与展示分工收口（`chat.answer.v5`，2026-12-19 验收反馈）**：
   - 模型必须在**每个取自引用索引的数字之后紧跟 `[[n]]`** 记录 citation number（v4 曾弱化为「句末标注」导致位置丢失）；缺失按**校验错误**处理（重试一次 → 模板兜底），但只考核 **LLM 输出部分**——模板合并进来的数字不归模型负责（`test_llm_answer_without_numbers_keeps_template_numbers` 路径保持）；
   - **展示分工**：聊天界面正则过滤 `[[...]]` 标记与引用项（干净正文）；问答历史按**原位**展示 `[[n]]` 上标（引用位置可见，title 带引用条目），引用项仍在详情区默认折叠块；
   - 时间线**去掉「N 步」计数**（与事件语义对不上、有歧义），摘要只报「M 个工具 · 耗时」。

### 11.3 自动化验证证据（2026-12-18，Docker 开发库 5433）

| 门禁/套件 | 结果 |
|---|---|
| 对拍矩阵（删除 legacy 前）：`test_rule_planner_golden.py` golden + parity | **34 passed**（parity 证据已留档，此后 golden 是唯一基准） |
| `pytest backend/tests/unit/delivery/chat`（含 `test_interpret.py` B 用例、`test_rule_planner_golden.py` A1–A14、runtime 图级） | **117 passed** |
| chat API/集成：`test_chat.py` + `test_chat_stop.py` + `test_chat_capabilities.py` + `test_report_generate_job.py` | **138 passed**（含 chat unit 连跑） |
| 全量 `backend/tests/unit + review + integration -m "not live"` | **1,883 passed / 3 failed**（3 个均为存量失败：`test_report_templates.py`×2、`test_fixtures_deterministic.py`×1，已在 pristine HEAD 复核；属 report-share/模板在途工作，不属本次范围） |
| `make test-isolation` | **211 passed** |
| 前端 `pnpm --filter web test` | **444 passed**（timeline purpose 显示名映射） |
| `make api-snapshot && make api-check` | ✅ 快照无漂移、契约完整 |
| `make typecheck`（mypy strict + import-linter + 前端 tsc） | ✅ |
| `ruff check` + `ruff format --check`（本变更触及文件） | ✅（仓库仍有 10 个存量未格式化文件——audit 系列/cli.py/test_generator.py 等，均未被本变更触及，不夹带格式化） |

> 门禁注意：DB 套件必须**串行**跑（`STOCK_DB_PORT=5433`）；两个套件并发会互相 TRUNCATE 夹具造成假错误（本次已实测并规避）。

### 11.4 待人工签署/后续

- HITL-1 金标例行复核签字、HITL-2 手算向量人工验收（功能验收阶段）。
- AC-3 token/延迟对比基线：合并前系统段 ≈4,956 tokens、合并后 ≈5.0K（estimate 口径）；以 `chat_llm_call` 实际 usage 做一轮 10 条金标复测后写入验收记录。
- 存量 3 个失败（report 模板/夹具）由对应在途工作处理，不阻塞本设计。
