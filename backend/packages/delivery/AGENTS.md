# AGENTS.md — stock_delivery（交付层）

**前置**：必读根目录 `AGENTS.md`。本文件是 **delivery 包级**约定；`chat/` 子模块的详细约定（固定图、理解、上下文、LLM、校验、SSE 边界、文件清单）见 [src/stock_delivery/chat/AGENTS.md](src/stock_delivery/chat/AGENTS.md)，**进入 chat 编码前两份都要读**。

## 定位

stock_delivery 是交付层：把下层能力**编排成「一轮对话 / 一份可交付产物」**。当前落地的是智能助手单轮编排（`chat/`）与 LLM 可定制报告生成（`reports/`，2026-12-13）；`pyproject.toml` 描述里的「导出包」尚未实现，新增前先过设计。

| 事实 | 值 |
|---|---|
| 依赖 | `stock_contracts` + `stock_platform`（`pyproject.toml`；实测 27 + 9 处 import） |
| 第三方 | `langgraph`、`langchain(-core/-openai)`、`json-repair`、`tiktoken` |
| 禁止依赖 | `stock_review`、`stock_ledger`、`stock_api`、`stock_worker`、`sqlalchemy` |
| 现有模块 | `src/stock_delivery/chat/`（约 3.8k 行）+ `src/stock_delivery/reports/`（LLM 报告 plan-execute） |
| 类型标记 | `py.typed` 已发布（mypy strict 生效） |

**一句话边界**：编排在 delivery，业务取数在 review（经 `ChatDataPort` 注入），协议/SSE 编码在 api，展示在 web。

## 架构图（星星助手 Agent）

![星星助手 Agent 架构](../../../.archify/architecture-star-assistant-20261201-162121/pictures/star-assistant-agent.png)

- **静态图**：[star-assistant-agent.png](../../../.archify/architecture-star-assistant-20261201-162121/pictures/star-assistant-agent.png)（2580×3032）——前端悬浮窗 → `routers/chat`（stop/resume/clarify）→ 本包固定 LangGraph 图（`load_context → understand →(await_clarification | execute_tools) → compose → answer → validate → fallback → persist`）→ `ChatQueryFacade` / LLM 供应商 / `chat` 5 表 + 执行事件 / 问答历史；右侧另有 `checkpoint 断点表`（`thread_id=turn_id` · TTL 7 天 · 库自建 · 无 RLS）。
- **可交互版**：[star-assistant.html](../../../.archify/architecture-star-assistant-20261201-162121/star-assistant.html)（自包含 HTML，内联 SVG、无外链，浏览器直接打开）。
- 图中橙色虚线框即 `stock_delivery.chat` 的边界；跨框箭头（`chat.understand.v2` / `chat.answer.v1` / `invoke()` / 5 表落库 / 注入 saver）都是**端口或注入**，不是直接 import。
- **唯一来源**：两份资产由 archify 于 2026-12-08 重新生成（含暂停/恢复与 checkpointer），直接引用根目录 `.archify/architecture-star-assistant-20261201-162121/`（目录名沿用首次生成时间戳），**不要复制第二份到包内**（避免两处维护）。archify 再次生成会新建带时间戳的目录，届时同步更新本文件里的路径。
- **图已同步 2026-12-07 架构变更**：图中包含 `await_clarification`（`interrupt()` 挂起 · ≤2 轮）、`checkpoint 断点表`（`thread_id=turn_id` · TTL 7 天 · 库自建 · 无 RLS）、API 层 `stop/resume/clarify`，以及「注入 saver · 恢复读取」「恢复重跑」两条边；细节以本文件 §3、[chat/AGENTS.md](src/stock_delivery/chat/AGENTS.md) §1/§8/§9 与[设计文档](../../../docs/architecture/2026-12-07-chat-pause-resume-checkpointer-design.md)为准。

## 规则速查

### 1. 分层铁律：只依赖 contracts/platform，禁止反向 import

```python
# DO — 业务数据从端口进来（实现由 API 层注入）
from stock_contracts.chat.ports import ChatDataPort

class ChatRuntime:
    def __init__(self, *, data_port: ChatDataPort, ...): ...

# DON'T — delivery 不得 import review/ledger 的实现
from stock_review.application.chat.facade import ChatQueryFacade   # 错：反向依赖业务层
from stock_api.routers.chat import ...                             # 错：反向依赖 HTTP 层
```

- import-linter L5 把 `stock_delivery` 列为「任何下层不得依赖 api/worker」的受保护下层；同时**本包也不得依赖 review/ledger**。
- `stock_review` 的 `ChatQueryFacade` 是 `ChatDataPort` 的**实现**，由 `stock_api` 构造后注入；delivery 只认协议。
- 若确实需要下层的 DTO，把它上提到 `stock_contracts`，不要临时 `import stock_review.*`。

### 2. 不碰 DB、不拼 SSE

```python
# DON'T — delivery 里直接开 Session / 拼事件流
session = AsyncSession(...)          # 错：DB 会话由 API 层开、由仓储端口持有
yield f"event: step\ndata: {...}"   # 错：SSE 编码在 stock_api.routers.chat
```

- 持久化只走注入的 `ChatRepository` / 仓储端口；方法必须显式收 `user_id`。
- checkpoint 的读写只经 LangGraph saver（API 注入）；delivery 不直接 `select/insert` checkpoint 表，也不管理其连接池。
- HTTP 头、事件帧、`Accept` 协商、限流/幂等都在 `stock_api`；delivery 只产出最终 `ChatMessageOut` 与事件数据。

### 3. LangGraph 固定图；checkpointer 由 API 注入（可选）

```python
# DO — 本包只编译图；saver 由 stock_api 从 stock_platform.chat_checkpointer 取后注入
graph.compile(checkpointer=saver)

# DON'T — 本包自建连接池 / 建表 / 直接读写 checkpoint 表
AsyncConnectionPool(...); await saver.setup()   # 错：checkpointer 生命周期归 platform + api
```

- 拓扑固定；新增/删除节点必须同步 `graph.py`、`state.py`、`runtime.py`、`chat/AGENTS.md` §1 与 `test_runtime.py`。
- `answer` 只允许重试一次（`retry_count == 1`，另有 `answer_attempts >= 2` 硬上限）；禁止无限自循环。
- 单轮 LLM 预算由 `_check_budget()` 统一兜底（`CHAT_MAX_LLM_CALLS_PER_TURN` / `CHAT_LLM_BUDGET_SECONDS`，默认 300s），超限降级 `LLM_CALL_BUDGET_EXCEEDED`。
- `validate` 通过必须回写 `validation_errors: []`；planner 零工具调用（`action != call` 或 `calls` 为空）时 `compose` 直接作答并走 `persist`：LLM planner 返回 `plan.answer`（缺省回落 `reason`），规则 planner 返回固定可读提示，跳过 `answer/validate`；模型规划级 `action=clarify` 产 `needs_clarification` 草稿（不是直答文本）。
- **checkpoint 边界（2026-12-07）**：`build_graph(runtime, checkpointer=None)`；`CHAT_CHECKPOINTER_ENABLED=true`（默认开）时 API 注入 `AsyncPostgresSaver` 单例（`stock_platform.chat_checkpointer`，懒启动 `setup()` 建表），调用时必须带 `config={"configurable": {"thread_id": turn_id}}`。未启用时保持旧行为（无断点、澄清一次性回答）。
- **停止 = 暂停**：`pause_persist()` 只把 turn 置 `paused`，**不落 assistant 消息/留痕/事件**；恢复由 API 的 `resume`/`clarify` 从 checkpoint 续跑，最终 `persist()` 以 `assistant_message_id` 幂等，避免重复写。
- **澄清等待**：启用 checkpointer 时 `understand → await_clarification`，节点内 `interrupt(prompt)` 挂起；恢复用 `Command(resume={"text": ...})`；追问上限 `CHAT_CLARIFY_MAX_ROUNDS=2`，超限结束为 `abort`。未启用时保持 `clarify → compose`。
- **恢复正确性**：所有跨节点产物必须落在 `ChatState`（禁止只放 `self._xxx`）；节点出口统一写回 `events/event_seq/graph_version`；新 runtime 必须先 `restore_from_state(snapshot.values)` 回灌再 `ainvoke(None, config)`；`graph_version` 不匹配拒绝恢复。checkpoint 只存执行态，业务数据仍从 `ChatRepository` 读。
- **工具链单路径（2026-12-18）**：`TOOL_PLATFORM_ENABLED` 已下线，`ToolRegistry → Planner → ToolExecutor` 是唯一工具链（legacy `runtime._tools_for()` 分支已删除）；`ToolName`/`ChatQueryFacade` 是数据端口，保留。新增工具只改 `stock_review/application/chat/provider.py` 的 `BUILTIN_SPECS` + handler（一处登记）。理解与规划为**合并单次调用**（`chat.interpret.v2`），见 [设计](../../../docs/architecture/2026-12-18-tool-platform-retirement-unified-interpret.md)。

### 4. LLM：供应商目录化 + 按请求路由

- 供应商/模型/key 的唯一来源是 **`config/llm_providers.json`**（`stock_platform.llm_registry`）；key 只从环境变量解析，**禁止打印/入库/写 trace**。
- `ChatRuntime(llm_enabled=...)` 是**按请求**解析的值，不要在 runtime 内再读 `settings.llm_enabled`。
- CI/单测一律 `FakeProvider`，禁止在 CI 调真实模型；`.env` 或 `llm_providers.json` 改动后**必须重启 API**。

### 5. 时间注入、金额零 float

```python
# DON'T
from datetime import datetime; now = datetime.utcnow()
total = sum(x.price * x.qty for x in rows)     # float

# DO
today = clock.now()                            # Clock 由构造注入，测试可 FrozenClock 复放
text = f"{money} 元"                           # 只渲染后端给的定点字符串，本层不算账
```

- delivery 不做金额/比率计算；金额、比率一律是下游给的**字符串**，本层只组装、引用、校验。
- 时间相关逻辑（期间归一化、上下文排序）必须收 `Clock`。

### 6. 语义契约单一来源：`stock_contracts.chat.catalog`

- Intent / Capability / Constraints / 工具 Data Contract 的唯一来源是 `stock_contracts.chat.catalog`；理解 prompt、Planner prompt、能力发现 API 都由它渲染，**禁止在 delivery 里另写一份 intent→工具映射**。
- `understanding` 的 `_FIXED`/`_explicit_intents` 等规则只是**兜底修正**，不替代 catalog。
- 改 prompt 内容必须升 `prompt_version`（当前 `chat.interpret.v2` / `chat.answer.v5`），并跑 golden。

### 7. 执行过程事件

- `ChatRuntime._emit()` 是事件唯一出口：`CHAT_TIMELINE_ENABLED=false` 时直接返回，不写内存也不回调。
- 事件通过 `on_event` 回调实时推给 API 层做 SSE `step`；完整事件在 `persist()` 落 `chat_turn_event`（180 天 TTL）。
- 节点出口统一把 `events_snapshot()` 与 `event_seq` 写回 state（`graph.py` 的 `_node` 包装）；恢复时 `restore_from_state()` 回灌，保证暂停前后时间线连续、不丢事件。
- 事件 payload **不放**完整问题、完整 args、完整结果、API key；`args_summary` 只留白名单键。

### 8. reports：只编排不取数（2026-12-13）

- `reports/generator.py` 是固定 plan-execute 图：`plan → execute →（至多一轮 replan）→ compose → validate（失败重试 1 次）→ persist/failed`，**无 checkpoint**；取消/超时由调用方传入的 checkpoint 回调与 `Settings` 上限控制。
- 预算（2026-12-15 P1）：单次 LLM `LLM_TIMEOUT_SECONDS=90`、报告总超时 `REPORT_GENERATE_TIMEOUT_SECONDS=240`；校验失败最多重试 1 次（最多 2 次 compose），且剩余预算不足一次调用时直接 failed；重试只回传错误项 + 上一版正文。
- compose 证据包由 `_compact_results` 生成：`data` 保持 JSON 对象（不二次转义）、保留 `missing[]/truncated/error_code/row_count`、零结果只回摘要、列表按字段上限截断；报告路径用 `view=report` 关闭 nav points / portfolio 跨期 history、词表只留命中 code；`trades_query` 还强制 `mode=full`（正文依赖逐笔流水，不能吃 summary 默认值）。
- 取数只走注入的 `ToolRegistry`/`ToolExecutor`（`load_report` 等只读工具）与 `ReportStore`/`ReportChatStore` 端口；delivery 不 import review/api/worker，不碰 DB。
- 正文是 Markdown：数字必须来自工具结果（`validator` 白名单），禁用原始 `<script>`；失败统一 `ReportGenerationError`，由 worker 落 `failed`。
- 正文与「用户口径说明」面向用户：不得出现工具名、字段路径、snake_case / 点号标识或反引号包裹的取值字段；口径用中文业务名与中文括号备注。首屏固定三段（一句话结论 / 做得好与要改进 / 下月动作；2026-12-19 去掉「核心指标」段），字段路径、截断/缺失与口径细节只允许出现在「附录：数据来源与口径」（`report.compose.v4`，约束见 `COMPOSE_SYSTEM`）。
- **覆盖闸门（2026-12-16 调整）**：`data_quality` 预检到「本期没有任何账单数据」不再失败，按「本期内没有任何操作」生成，并在正文顶部固定加 Markdown 引用（`> 本期没有账单数据，以下内容按「本期内没有任何操作」生成。`）；部分覆盖仍按账单止日降级并在文末标注截止日。
- `prompts.py` 的 `PLAN_SYSTEM`/`COMPOSE_SYSTEM` 改动必须同步报告 golden/集成测试，不新增第二份意图映射。

## 目录清单

| 路径 | 职责 |
|---|---|
| `src/stock_delivery/chat/AGENTS.md` | **chat 子模块详细约定**（本文件的下层入口） |
| `chat/graph.py` | 固定 LangGraph 拓扑；可选注入 checkpointer，启用时含 `await_clarification`（interrupt） |
| `chat/state.py` | `ChatState` TypedDict（含 events/event_seq/graph_version/clarify_count/pending_prompt） |
| `chat/runtime.py` | 节点实现、工具执行、答案/校验/降级/持久化、事件发射 |
| `chat/context.py` | 10 轮窗口、800K 压缩、understanding messages（合并调用的 user 段组装） |
| `chat/understanding.py` | 意图/期间/实体/指代/歧义 + 规则回落（`parse_dict` 供合并解析复用） |
| `chat/interpret.py` | **理解+规划合并单次调用**（`chat.interpret.v2`）：解析/修复/挽救矩阵 + 规则链兜底 |
| `chat/provider.py` | OpenAI-compatible / Fake provider、供应商工厂、错误映射 |
| `chat/composer.py` | 确定性模板答案 + citations/claims |
| `chat/prompts.py` | interpret/answer/compress 提示词常量（改则升版本） |
| `chat/validator.py` | 数字白名单 / 引用 / 禁建议词 / HTML 校验 |
| `chat/tools/` | `ToolRegistry` / `ToolCatalog` / `ToolExecutor` / `RulePlanner` + 规划段校验（`normalize_plan`）/ schema 校验 |
| `reports/generator.py` | 报告 plan-execute 图（plan/execute/replan/compose/validate/persist） |
| `reports/ports.py` | `ReportStore` / `ReportChatStore` 端口（由 worker 注入实现） |
| `reports/prompts.py` | 报告 plan/compose 提示词 |
| `reports/state.py` | `ReportState` TypedDict |
| `.archify/architecture-star-assistant-20261201-162121/pictures/star-assistant-agent.png` | 星星助手 Agent 架构静态图（AGENTS.md 内嵌） |
| `.archify/architecture-star-assistant-20261201-162121/star-assistant.html` | 同图的可交互 HTML 版（自包含，浏览器直接打开） |

> 两份架构资产位于仓库根 `.archify/`，不在 `[tool.hatch.build.targets.wheel] packages = ["src/stock_delivery"]` 内，**不会打进 wheel**。
>
> checkpointer 单例（`AsyncPostgresSaver`）、连接池与建表在 **`stock_platform.chat_checkpointer`**（platform 层），不在本包；本包只通过 `build_graph(..., checkpointer=saver)` 接收已经启动好的 saver。

## 测试与门禁

```bash
# 本包最小门禁
uv run pytest backend/tests/unit/delivery -q
uv run ruff check backend/packages/delivery
uv run mypy backend/packages/delivery

# 涉及真实 DB / 迁移 / API
make db-up
STOCK_DB_PORT=5433 make test-chat
STOCK_DB_PORT=5433 make test-p2

# 涉及契约 / 分层
make typecheck        # 含 import-linter L1~L5
make api-snapshot && make api-check
```

- 测试集中在 `backend/tests/unit/delivery/chat/`（含 `test_runtime.py`、`test_tools.py`、`test_interpret.py`、`test_rule_planner_golden.py`（规则链金标 A1–A14）、`test_understanding.py`、`test_provider_factory.py` 等）。
- 新增工具：`ToolSpec` + handler + citations + 单元/API 测试；新增/改节点：同步 `graph.py`/`state.py`/`test_runtime.py`/本文件族。

## 相关设计文档

- [智能分析助手完整设计](../../../docs/architecture/2026-11-20-intelligent-assistant-design.md)
- [暂停/恢复与澄清等待（checkpointer）](../../../docs/architecture/2026-12-07-chat-pause-resume-checkpointer-design.md)
- [星星助手开发者架构说明](../../../docs/guide/star-assistant/01-developer-architecture.md)
- [工具注册 / LLM 理解 / 工具调用重构](../../../docs/architecture/2026-11-21-tool-platform-refactor.md)
- [LLM Planner 开发设计](../../../docs/architecture/2026-11-25-llm-planner-design.md)
- [工具平台下线 + 理解/规划合并调用（2026-12-18）](../../../docs/architecture/2026-12-18-tool-platform-retirement-unified-interpret.md)
- [模型供应商切换](../../../docs/architecture/2026-11-22-llm-provider-switching.md)
- [LLM 可定制报告（月报/年报）](../../../docs/architecture/2026-12-13-llm-skill-md-reports.md)
