# 星星助手架构说明（面向项目开发者）

> 读者：本仓后端 / 前端开发者。目标：30 分钟内建立对「星星助手」端到端的心智模型，知道每一块在哪、改哪、会触发哪些门禁。
>
> 本文所有断言均带可点击的代码锚点（项目相对路径 `../../../...#Lx-Ly`）。**现状事实**与**推断/建议**已显式分区，请勿把建议当成既有机制。
>
> 配图：archify 静态图 / 可交互 HTML（2026-12-08 重新生成，已含暂停/恢复与 checkpointer，见 §2）；本文另附 mermaid 图（GitHub / VSCode 原生渲染）。

> 配套阅读：[面向 Agent 入门者的学习文档](02-agent-learning-guide.md)——由浅入深，以本系统为例讲怎么从零搭一个 Agent。
>
> **2026-12-25 更新**：新增 §4「ChatState 字段与落盘边界」与 §8.1「checkpoint 生产化待办」；工具口径改为 **15 内置 / 13 启用**且为单一路径（`TOOL_PLATFORM_ENABLED` 已下线）；Planner/理解/作答 prompt 版本对齐 `chat.plan.v4` / `chat.understand.v4` / `chat.answer.v4`。

---

## 1. 总览

星星助手是**单轮问答的确定性编排系统**：把用户一句自然语言问题，变成「语义理解 → 白名单只读工具取数 → 模板/LLM 措辞 → 数字与引用校验 → 降级 → 持久化」的固定流水线，通过 SSE 推给前端悬浮窗。

边界口诀（[chat/AGENTS.md §定位](../../../backend/packages/delivery/src/stock_delivery/chat/AGENTS.md#L6-L22)）：

> **编排在 delivery，业务取数在 review，协议/SSE 在 api，展示在 web。**

它**故意不是**一个自由 Agent：没有 `AgentExecutor`、没有任意工具调用（[chat/AGENTS.md §依赖铁律](../../../backend/packages/delivery/src/stock_delivery/chat/AGENTS.md#L24-L39)）。唯一例外是 2026-12-22 落地的受控检索工具 `docs_search`（帮助文档 RAG：pgvector + 硅基流动 embedding/rerank，检索与向量 SQL 在 review/platform，delivery 只做规划路由），**不扩到对话历史或跨会话记忆**。**checkpointer 只用于执行断点**（暂停/恢复/澄清挂起），不存业务事实，也不替代 `chat_*` 业务表与回放。正确性靠「固定拓扑 + 白名单 + 校验降级 + 全量留痕可回放」保证，而不是靠模型自律。

---

## 2. 分层架构

```mermaid
flowchart TB
    subgraph FE["前端 frontend/apps/web/src/assistant"]
        SA["StarAssistant.tsx 悬浮窗"]
        AR["AssistantRuntime.tsx run() 异步生成器 + 停止按钮"]
        SSE["sse.ts CRLF/多行解析"]
        TL["timeline.tsx 轨迹渲染"]
        CAP["capabilities/CapabilityDialog.tsx 能力介绍弹窗"]
    end

    subgraph API["应用层 stock_api（HTTP/SSE 适配）"]
        RT["routers/chat.py\n取数鉴权 / inflight 闸门 / SSE 编码 / stop(=暂停)·resume·clarify / _resolve_llm"]
    end

    subgraph DL["交付层 stock_delivery.chat（确定性编排，无 DB 无 SSE）"]
        GR["graph.py 固定 StateGraph\n可选 checkpointer；启用时 await_clarification + interrupt"]
        RT2["runtime.py 节点实现\nrestore_from_state 回灌"]
        UD["understanding.py 意图/期间/指代"]
        CTX["context.py 10 轮窗口 + 800K 压缩"]
        PROV["provider.py OpenAiCompat / Fake"]
        CMP["composer.py 模板答案"]
        VAL["validator.py 数字/引用/建议/HTML 校验"]
        TOOLS["tools/ ToolRegistry·RulePlanner·LlmPlanner·ToolExecutor"]
    end

    subgraph RV["业务取数 stock_review（实现端口）"]
        FACADE["ChatQueryFacade implements ChatDataPort"]
        BUILTIN["provider.py BUILTIN_SPECS 15 个内置只读工具（13 启用）"]
    end

    subgraph PF["平台层 stock_platform"]
        REPO["repositories/chat ChatRepository（显式 user_id）"]
        INFL["chat_inflight.py ChatInflightRegistry 进程内闸门（pause/resume）"]
        CHK["chat_checkpointer.py\nAsyncPostgresSaver 单例（库自建表，不走 RLS）"]
        CFG["config.py Settings（LLM_*/CHAT_* 配置）"]
        REG["llm_registry 解析 config/llm_providers.json"]
        DB[("PostgreSQL + RLS\n+ LangGraph checkpoint 表")]
    end

    subgraph CT["契约层 stock_contracts.chat（零依赖，唯一来源）"]
        PORT["ports.py ChatDataPort / LlmClient"]
        CAT["catalog.py 语义契约目录"]
        ENUM["enums.py ChatStatus / ToolName / Intent"]
        DTO["dto.py ChatMessageOut / ToolResult ..."]
    end

    SA --> AR --> SSE --> RT
    RT -->|注入 facade/repo/llm| DL
    GR --> RT2
    RT2 --> UD & CTX & CMP & VAL & TOOLS & PROV
    TOOLS -->|调用工具| FACADE
    FACADE --> BUILTIN --> REPO --> DB
    PROV -->|/chat/completions| EXT[("智谱 / 小米 OpenAI-compatible")]
    RT2 -->|持久化| REPO
    RT -->|注入 saver + thread_id=turn_id| CHK
    CHK --> DB
    DL -.只依赖协议.-> CT
    RT -.装配实现.-> RV
```

分层铁律 L1–L5 由 import-linter 在 `make typecheck` 强制（根 [AGENTS.md](../../../AGENTS.md)）。对星星助手最关键的一条：**`stock_delivery` 只依赖 `stock_contracts` + `stock_platform`，禁止 import `stock_review` / `stock_api` / `sqlalchemy`**（[delivery/AGENTS.md §1](../../../backend/packages/delivery/AGENTS.md)）。业务数据通过契约端口 `ChatDataPort.invoke()` 进入，实现 `ChatQueryFacade` 由 API 层构造后注入（[ports.py](../../../backend/packages/contracts/src/stock_contracts/chat/ports.py#L12-L15)，装配点 [router chat.py L564](../../../backend/services/api/src/stock_api/routers/chat.py#L564)）。

### 现成架构图（archify，2026-12-08 重新生成）

![星星助手架构图](../../../.archify/architecture-star-assistant-20261201-162121/pictures/star-assistant-agent.png)

- 静态 PNG（2580×3032）：[star-assistant-agent.png](../../../.archify/architecture-star-assistant-20261201-162121/pictures/star-assistant-agent.png)
- 可交互 HTML：[star-assistant.html](../../../.archify/architecture-star-assistant-20261201-162121/star-assistant.html)（自包含、无外链，浏览器直接打开）
- 2026-12-08 重新生成：已包含 `await_clarification`（`interrupt` 挂起 · ≤2 轮）、`checkpoint 断点表`（`thread_id=turn_id` · TTL 7 天 · 库自建 · 无 RLS）与 API 层 `stop/resume/clarify`，与 §3 / §5.2 一致。

> 这两份资产是单一来源，位于仓库根 `.archify/architecture-star-assistant-20261201-162121/`（目录名沿用首次生成时间戳），**不要复制第二份到别处**。archify 再次生成会新建带时间戳的目录，届时需同步更新所有引用路径。

---

## 3. 运行时编排：固定 LangGraph 拓扑

[graph.py L14-L82](../../../backend/packages/delivery/src/stock_delivery/chat/graph.py#L14-L82) 定义了**固定**拓扑。`build_graph(runtime, checkpointer=None)` 支持两种模式：未启用 checkpointer 时 `graph.compile()` 无断点、澄清为一次性回答；启用时注入 `AsyncPostgresSaver`，澄清分支改为 `await_clarification`（`interrupt()` 挂起），并可按 `thread_id=turn_id` 从断点续跑。

```mermaid
flowchart TD
    START([START]) --> load_context[load_context\n装载上下文/压缩]
    load_context --> understand[understand\nLLM 理解 + 规则回落]
    understand -->|route_after_understand| D{clarify?}
    D -->|clarify| AC{启用 checkpointer?}
    AC -->|是| awaitc["await_clarification\ninterrupt() 挂起\nCommand(resume) 后回 understand"]
    AC -->|否（旧行为）| compose
    awaitc -.恢复后重跑.-> understand
    D -->|tools| execute_tools[execute_tools\n白名单取数 ≤预算]
    execute_tools --> compose[compose\n模板答案 + claims/citations]
    compose -->|route_after_compose| C{走 LLM 措辞?}
    C -->|answer| answer[answer\nLLM 只重述证据数字]
    C -->|validate| validate
    answer --> validate[validate\n数字白名单/引用/禁建议/HTML]
    validate -->|route_after_validate| V{结果}
    V -->|persist| persist[persist\n落 6 表（幂等）]
    V -->|retry 仅 1 次| answer
    V -->|fallback| fallback[fallback\n降级模板]
    fallback --> persist
    persist --> END([END])
```

关键约束（[chat/AGENTS.md §1](../../../backend/packages/delivery/src/stock_delivery/chat/AGENTS.md#L42-L67)）：

- `answer` 只允许重试 **1 次**（`retry_count == 1`），禁止无限自循环。
- 条件边路由函数都在 `runtime.py`：`route_after_understand` / `route_after_clarification` / `route_after_compose` / `route_after_validate`。
- **状态是唯一真相**：`ChatState` 必须 JSON 可序列化；节点出口统一写回 `events/event_seq/graph_version`；跨节点产物禁止只放 `self._xxx`。恢复时新 runtime 先 `restore_from_state(snapshot.values)` 再 `ainvoke(None, config)`。
- **checkpointer 归平台层**：saver 单例、连接池、`setup()` 建表在 `stock_platform.chat_checkpointer`，由 API 注入；delivery 不建连接池、不直接写 checkpoint 表。
- 新增/删除节点必须同步改 `graph.py`、`state.py`、`runtime.py`、`chat/AGENTS.md §1` 与 `test_runtime.py`。

---

## 4. 数据库设计

6 张**业务表**，全部带 `user_id` 外键（`ON DELETE CASCADE`），由 PostgreSQL RLS 按 `app.user_id` 租户隔离。模型定义集中在 [models.py L419-L604](../../../backend/packages/platform/src/stock_platform/models.py#L419-L604)。另有 LangGraph checkpoint 表由库自建（见本节末，不走 RLS）。

```mermaid
erDiagram
    user ||--o| chat_conversation : "唯一 user_id"
    chat_conversation ||--o{ chat_message : conversation_id
    chat_conversation ||--o{ chat_turn : conversation_id
    chat_turn ||--o{ chat_message : turn_id
    chat_turn ||--o{ chat_turn_event : turn_id
    chat_turn ||--o{ chat_tool_call : turn_id
    chat_turn ||--o{ chat_llm_call : turn_id

    chat_conversation {
        string id PK
        uuid user_id FK "UNIQUE"
        string title
        text summary "压缩摘要写回这里"
        int summary_tokens
        int summary_version
        jsonb focus "指代锚点"
        int window_turns "默认 10"
        int turn_count
    }
    chat_message {
        string id PK
        string conversation_id FK
        uuid user_id FK
        string turn_id FK "可空"
        string role "CHECK in user/assistant, 宽 16"
        text content
        jsonb content_json
        int token_count
        string status "宽 32: ok/degraded/.../abort"
    }
    chat_turn {
        string id PK
        string conversation_id FK
        uuid user_id FK
        string user_message_id
        string assistant_message_id
        text question
        text resolved_query
        jsonb understanding
        jsonb context_manifest
        jsonb plan "0025: 规划结果"
        string planner "0025: rules/llm"
        jsonb pending_prompt "0027: 澄清挂起提示"
        string status
        string degrade_reason
        bool llm_used
        bool fallback
        int latency_ms
    }
    chat_turn_event {
        string id PK
        string turn_id FK
        uuid user_id FK
        int seq "UNIQUE(turn_id,seq)"
        string kind
        string phase
        jsonb payload "不含完整 args/结果/key"
    }
    chat_tool_call {
        string id PK
        string turn_id FK
        int seq
        string tool_name
        jsonb args
        jsonb result
        string status
        string error_code
        int latency_ms
    }
    chat_llm_call {
        string id PK
        string turn_id FK
        int seq
        string purpose "understand/answer/plan/compress"
        string provider
        string model
        jsonb request "不存 API key"
        jsonb response
        int prompt_tokens
        int completion_tokens
        string status
        string error_code
    }
```

### 字段含义（逐表）

**`chat_conversation`（会话）**

| 字段 | 类型 | 含义 |
|---|---|---|
| `id` | String(40) | 会话主键 |
| `user_id` | UUID（FK user） | 所属用户；**唯一约束**（每用户一个会话） |
| `title` | String(80) | 会话标题（默认「我的复盘」） |
| `summary` | Text | 滚动压缩摘要（长上下文压缩结果写回这里） |
| `summary_tokens` | Integer | 摘要 token 估算 |
| `summary_message_id` | String(40) | 摘要覆盖到的最后一条消息 ID（增量摘要游标） |
| `summary_version` | Integer | 摘要版本号（重算 / 乐观锁用） |
| `focus` | JSONB | 会话焦点 / 指代锚点（当前关注的证券、回合等） |
| `window_turns` | SmallInteger | 上下文滑动窗口轮数（默认 10） |
| `turn_count` | Integer | 会话累计轮数 |
| `deleted_at` | timestamptz | 软删时间（非空即已删除） |

**`chat_message`（消息）**

| 字段 | 类型 | 含义 |
|---|---|---|
| `id` | String(40) | 消息主键 |
| `conversation_id` | String(40)（FK） | 所属会话 |
| `user_id` | UUID（FK user） | 所属用户（RLS 隔离键） |
| `turn_id` | String(40)（可空） | 所属轮次 ID |
| `role` | String(16) | 角色：`user` / `assistant`（CHECK 约束） |
| `content` | Text | 消息正文 |
| `content_json` | JSONB | 结构化消息体（卡片 / 富文本候选；纯文本时为 null） |
| `token_count` | Integer | token 估算数 |
| `status` | String(32) | 消息状态：`ok/degraded/blocked/needs_clarification/error/abort` |
| `created_at` | timestamptz | 创建时间 |
| `deleted_at` | timestamptz | 软删时间 |

**`chat_turn`（轮次审计主记录）**

| 字段 | 类型 | 含义 |
|---|---|---|
| `id` | String(40) | 轮次主键 |
| `conversation_id` | String(40)（FK） | 所属会话 |
| `user_id` | UUID（FK user） | 所属用户 |
| `user_message_id` | String(40) | 本轮用户消息 ID |
| `assistant_message_id` | String(40) | 本轮助手消息 ID |
| `question` | Text | 用户原始问题 |
| `resolved_query` | Text | 消解指代 / 补全槽位后的查询 |
| `understanding` | JSONB | 语义理解输出（意图 / 期间 / 实体 / 槽位 / 置信度） |
| `context_manifest` | JSONB | 本轮上下文清单（纳入的历史轮次 / 摘要 / 证据） |
| `plan` | JSONB | 工具规划结果 `ToolPlan`（action / calls / reason） |
| `planner` | String(16) | 实际使用的规划器：`rules` / `llm` |
| `pending_prompt` | JSONB | 澄清挂起提示（问题 / 可选项 / 轮次、上限）；恢复后清空（0027） |
| `status` | String(24) | 轮次终态：`ok/degraded/blocked/needs_clarification/error/abort`；暂停/澄清挂起为 `paused` / `awaiting_input` |
| `degrade_reason` | String(40) | 降级原因码（`DegradeReason`） |
| `llm_used` | Boolean | 本轮是否实际调用 LLM |
| `fallback` | Boolean | 是否走了降级模板（校验失败兜底） |
| `latency_ms` | Integer | 端到端耗时（毫秒） |
| `created_at` | timestamptz | 创建时间 |

**`chat_turn_event`（轮次执行事件，append-only）**

| 字段 | 类型 | 含义 |
|---|---|---|
| `id` | String(40) | 事件主键 |
| `turn_id` | String(40)（FK） | 所属轮次 |
| `user_id` | UUID（FK user） | 所属用户 |
| `seq` | SmallInteger | 轮内事件序号（`UNIQUE(turn_id, seq)`，保证顺序） |
| `kind` | String(40) | 事件类型（`plan.created` / `tool.call.started` / `answer.started` / `turn.cancelled` 等） |
| `phase` | String(16) | 阶段：`understanding/plan/tools/answer/done` |
| `payload` | JSONB | 事件负载（脱敏：不含完整工具参数 / 结果 / 密钥） |
| `created_at` | timestamptz | 创建时间（180 天 TTL 清理） |

**`chat_tool_call`（工具调用留痕，回放用）**

| 字段 | 类型 | 含义 |
|---|---|---|
| `id` | String(40) | 调用主键 |
| `turn_id` | String(40)（FK） | 所属轮次 |
| `user_id` | UUID（FK user） | 所属用户 |
| `seq` | SmallInteger | 轮内工具调用序号 |
| `tool_name` | String(40) | 工具名（`ToolName`） |
| `args` | JSONB | 调用参数 |
| `result` | JSONB | 工具返回结果 |
| `status` | String(24) | 调用状态 |
| `error_code` | String(40) | 失败错误码 |
| `row_count` | Integer | 返回行数 |
| `result_bytes` | Integer | 结果字节数（预算 / 瘦身用） |
| `latency_ms` | Integer | 耗时（毫秒） |
| `created_at` | timestamptz | 创建时间 |

**`chat_llm_call`（LLM 调用留痕，回放用）**

| 字段 | 类型 | 含义 |
|---|---|---|
| `id` | String(40) | 调用主键 |
| `turn_id` | String(40)（FK） | 所属轮次 |
| `user_id` | UUID（FK user） | 所属用户 |
| `seq` | SmallInteger | 轮内 LLM 调用序号 |
| `purpose` | String(24) | 用途：`understanding` / `planning` / `answer` / `compression` 等 |
| `provider` | String(24) | 供应商 id（`zhipu` / `xiaomi`） |
| `model` | String(80) | 模型名 |
| `prompt_version` | String(40) | Prompt 版本号（如 `chat.plan.v4`） |
| `request` | JSONB | 请求体（**已剔除密钥**） |
| `response` | JSONB | 响应体 |
| `prompt_tokens` | Integer | 输入 token |
| `completion_tokens` | Integer | 输出 token |
| `total_tokens` | Integer | 总 token |
| `latency_ms` | Integer | 耗时（毫秒） |
| `status` | String(24) | 调用状态 |
| `error_code` | String(40) | 失败错误码 |
| `created_at` | timestamptz | 创建时间 |

### 表清单与迁移来源

| 表 | 作用 | 关键列 / 约束 | 迁移 |
|---|---|---|---|
| `chat_conversation` | 每用户 1 个会话（`user_id` 唯一） | `summary*` 存压缩摘要、`focus` 存指代锚点 | `0020_chat_assistant` |
| `chat_message` | 消息（user/assistant） | `role` CHECK 约束、`status` 宽 32 | `0020` + `0021` 加宽 status |
| `chat_turn` | 一轮问答审计主记录 | `plan`/`planner`（0025）、`pending_prompt`（0027）、`degrade_reason`、`fallback`、`llm_used` | `0020` + `0025` + `0027` |
| `chat_turn_event` | 执行过程事件 append-only | `UNIQUE(turn_id, seq)`，180 天 TTL | `0022_chat_turn_event` |
| `chat_tool_call` | 工具调用原始参数/结果（回放用） | `args`/`result` JSONB | `0020` |
| `chat_llm_call` | LLM 原始请求/响应/usage（回放用） | **不存 API key** | `0020` |

> 迁移文件：[0020](../../../backend/migrations/versions/0020_chat_assistant.py) / [0021](../../../backend/migrations/versions/0021_chat_message_status_width.py) / [0022](../../../backend/migrations/versions/0022_chat_turn_event.py) / [0024](../../../backend/migrations/versions/0024_user_llm_prefs.py) / [0025](../../../backend/migrations/versions/0025_llm_planner_plan.py) / [0027](../../../backend/migrations/versions/0027_chat_pause_resume.py)。

### LangGraph checkpoint 表（库自建，不归 Alembic）

暂停/恢复使用 `AsyncPostgresSaver`，表由 `saver.setup()` 在启动期自建（`checkpoints` / `checkpoint_blobs` / `checkpoint_writes` 等，命名以库版本为准），**不进 Alembic、不走 RLS**：

- `thread_id = turn_id`：每轮一条断点链；由 API 在鉴权后使用，天然按用户隔离。
- 单例与连接池在 [chat_checkpointer.py](../../../backend/packages/platform/src/stock_platform/chat_checkpointer.py)：`CHAT_CHECKPOINTER_ENABLED` 控制启用，`CHAT_CHECKPOINTER_DSN` 缺省复用 owner DSN。
- TTL `CHAT_CHECKPOINT_TTL_DAYS=7`；API 启动期 best-effort `gc()`：超时仍为 `paused`/`awaiting_input` 的 turn 置 `abort`，并删除过期 `thread_id` 断点。
- checkpoint 只存执行态（`ChatState`），**不存业务事实**；业务数据仍以 `chat_*` 表为唯一来源。

### ChatState 字段与落盘边界（2026-12-25 核对）

`ChatState` 的每个键都是 `StateGraph(ChatState)` 的通道（[state.py L8-L38](../../../backend/packages/delivery/src/stock_delivery/chat/state.py#L8-L38)）：节点返回的 patch 写入通道后，由 `AsyncPostgresSaver` 在**每个 super-step 全量快照**落盘；`total=False` 只表示某些分支不写（该轮该键缺省），不代表“不落盘”。`graph.py` 的 `_node` 包装在每个节点出口额外写回 `events / event_seq / graph_version`（[graph.py L25-L35](../../../backend/packages/delivery/src/stock_delivery/chat/graph.py#L25-L35)）。

| 字段 | 含义（写入节点） | 是否落 checkpoint | 原因 |
|---|---|---|---|
| `question` | 本轮问题；澄清补充后合并为新文本（入口 / `await_clarification`） | 存 | 恢复后要重跑 `understand`，必须还原“补充后的问题” |
| `conversation` | 会话对象（id / 历史 / 摘要） | **不存**（通道从未写入） | 会话与历史是跨轮业务数据，只在 `chat_conversation/chat_message`；放 checkpoint 会重复存大对象并破坏“业务数据只在表”的边界 |
| `context` | 上下文用量快照（`load_context`） | 存 | 体积小，`persist`/前端要展示占用；恢复后不必重建 |
| `understanding` | 语义理解结果（意图/期间/实体/指代） | 存 | 恢复后 `compose/answer` 复用，避免二次调 LLM 导致同轮漂移 |
| `results` | 工具结果 JSON（`execute_tools`） | 存 | 校验/作答的证据包；恢复后不重复取数，保证暂停前后一致 |
| `answer` | 作答草稿 `AnswerDraft`（`compose/answer/await_clarification`） | 存 | `validate/persist` 与 SSE `done` 都读它；已生成答案不能因暂停丢失 |
| `status` | 轮次状态（ok / degraded / aborted…） | 存 | 路由依赖它（澄清超限 `abort` → 直接 `persist`） |
| `degrade_reason` | 降级原因码 | 存 | 恢复后继续降级分支，并原样落 `chat_turn.degrade_reason` |
| `validation_errors` | 校验错误列表（`validate`） | 存 | 重试要把全部错误回传模型；恢复后清零会把“已失败”洗成“通过” |
| `validation_warnings` | 校验警告列表 | 存 | 与错误一起回传，重试/落库需要完整告警 |
| `retry_count` | 已重试次数 | 存 | 硬性限制只重试 1 次，恢复后归零会无限重试 |
| `answer_attempts` | `answer` 实际调用次数 | 存 | `>=2` 强制 `fallback`，防校验脏状态死循环（2026-12-17 修复） |
| `bundle` | 上下文装配结果（focus、压缩摘要等） | 存 | 恢复后避免重跑历史装配/压缩（可能触发 LLM），保证确定性与预算 |
| `citations` | 引用列表（编号/来源） | 存 | `validate` 校验 `[[n]]`、最终回答与 trace 都依赖 |
| `template` | 确定性模板答案（`compose`） | 存 | LLM 失败/零工具时直接持久化；恢复后仍要能输出兜底答案 |
| `last_plan` | 最近一次 Planner 计划 | 存 | `persist` 要写 `chat_turn.plan`，trace 要展示规划决策 |
| `last_planner` | 计划来源（`rules` / `llm`） | 存 | 与 plan 一起落库/展示 |
| `llm_used` | 本轮是否成功调用过 LLM | 存 | 持久化、回放与统计的语义依据 |
| `tool_logs` | 工具调用留痕（seq/args/结果） | 存 | 恢复后 `persist` 直接写 `chat_tool_call`，不重放工具；seq 保序 |
| `llm_logs` | LLM 调用留痕（含 `request`/`response`/usage） | 存 | 写 `chat_llm_call`、预算与重试计数；**注意会带入完整 prompt 与原始响应（见 §8.1）** |
| `events` | 执行时间线快照（每节点出口） | 存 | 恢复后 SSE 按 `from_seq` 续传，暂停前后时间线不丢 |
| `event_seq` | 事件序号游标（每节点出口） | 存 | 去重与续传的唯一依据 |
| `graph_version` | 图版本（每节点出口） | 存 | 版本不匹配拒绝恢复，避免新拓扑套旧断点 |
| `clarify_count` | 已追问轮数 | 存 | 追问上限 `CHAT_CLARIFY_MAX_ROUNDS=2`，恢复后必须延续 |
| `pending_prompt` | 澄清挂起提示 | 字段本身恒写 `None`（形式上有通道） | 真实提示在 `interrupt(prompt)` 的断点载荷 + `chat_turn.pending_prompt`，再存一份会形成第二真相来源 |

补充：

- **未启用 checkpointer**（`CHAT_CHECKPOINTER_ENABLED=false`）时以上字段全部不落盘；澄清走一次性回答，停止即终结。
- **始终不进 checkpoint** 的内容：完整 prompt 之外的密钥、runtime 实例对象（锁/信号量/仓储）、业务表数据（消息/轮次/留痕本身）。但注意 `llm_logs`/`tool_logs` 目前会把请求与结果一并带入断点（见 §8.1）。
- `resume/clarify` 的入口是 API 先按 `user_id` 取到该 turn，再用 `thread_id=turn_id` 读断点；checkpoint 表本身没有 `user_id` 列、不走 RLS。

RLS 谓词统一为 `user_id = NULLIF(current_setting('app.user_id', true), '')::uuid`，由 API 层 `state.db.session(user_id=uid)` 在事务内 `SET LOCAL`（[platform/AGENTS.md §1](../../../backend/packages/platform/AGENTS.md)）。即使仓储漏过滤也不会串号，但**仓储方法仍必须显式收 `user_id`**（根 AGENTS.md 坑 3）。

---

## 5. 关键机制

### 5.1 SSE 协议（编码在 api 层，不在 delivery）

[router chat.py L655-L857](../../../backend/services/api/src/stock_api/routers/chat.py#L655-L857)。`Accept: text/event-stream` 走流式，否则返回完整 `ChatMessageOut`。

事件顺序（`_sse_event` 帧格式见 [L855-L857](../../../backend/services/api/src/stock_api/routers/chat.py#L855-L857)）：

```
普通问答：meta → step(×N, 带 seq, 即执行轨迹) → delta(×N, 正文 48 字/片, 20ms) → done(完整 message + timeline)
暂停：    meta → step(...) → step(kind=turn.paused) → done(status=paused)
澄清挂起：meta → step(...) → step(kind=turn.needs_clarification, pending_prompt=...) → done(status=awaiting_input)
恢复：    meta(status=resuming, from_seq=N) → step(仅 seq>N) → ... → done(status=ok)
```

暂停/恢复端点：`POST /chat/turns/{id}/stop`（API-122，语义=暂停）、`/resume`（API-123）、`/clarify`（API-124，body `{answer_text}`）。恢复流用 `from_seq` 过滤暂停前已推过的 step，避免前端重复渲染。异常路径发 `error` 事件（RFC 7807 字段）；**delivery 只产出最终 `ChatMessageOut`，不拼 SSE 字符串**（[chat/AGENTS.md §9](../../../backend/packages/delivery/src/stock_delivery/chat/AGENTS.md#L216-L232)）。前端解析在 [sse.ts](../../../frontend/apps/web/src/assistant/sse.ts)，消费在 [AssistantRuntime.tsx](../../../frontend/apps/web/src/assistant/AssistantRuntime.tsx)。

### 5.2 并发闸门与暂停/恢复

**进程内 in-flight 闸门**：[chat_inflight.py L30-L95](../../../backend/packages/platform/src/stock_platform/chat_inflight.py#L30-L95) 的 `ChatInflightRegistry`，按用户计数，`CHAT_MAX_INFLIGHT` 默认 1（[config.py L188](../../../backend/packages/platform/src/stock_platform/config.py#L188)）。溢出 → 429 `CHAT_TURN_IN_PROGRESS` + `Retry-After: 5`（[router L185-L187](../../../backend/services/api/src/stock_api/routers/chat.py#L185-L187)）。另有限速 `CHAT_RPM=3` / `CHAT_DAILY_TURNS=50`（[config.py L186-L187](../../../backend/packages/platform/src/stock_platform/config.py#L186-L187)）。`paused` / `awaiting_input` 不占 in-flight 配额（`mark_paused` 释放槽位）。

**暂停语义**（[router L275-L302](../../../backend/services/api/src/stock_api/routers/chat.py#L275-L302)）：用户「停止」=「暂停」，turn 保留 checkpoint 可恢复，不再写「用户已停止对话」的终结消息。

```mermaid
sequenceDiagram
    participant FE as 前端
    participant API as routers/chat.py
    participant G as LangGraph 后台 task
    participant DB as PostgreSQL
    FE->>API: POST stopTurn (API-122)
    API->>API: cancel_event 置位 + mark_paused
    G-->>API: TurnCancelledError / CancelledError
    API->>DB: A 会话回滚半写（不污染）
    API->>API: _spawn_pause_persist 独立任务（asyncio.shield）
    API->>DB: turn 置 paused（不落 assistant 消息）
    API-->>FE: SSE step(kind=turn.paused) + done(status=paused)
    FE->>API: POST resumeTurn (API-123, ?from_seq=N)
    API->>G: ainvoke(None, thread_id=turn_id)
    G-->>API: 从 checkpoint 续跑未完成节点
    API-->>FE: meta(resuming) + step(seq>N) + done(ok)
```

要点：

- 暂停收尾走 `_spawn_pause_persist`（独立任务 + `asyncio.shield`），即使前端断连、本协程被取消，DB 仍完成 `paused` 落库；状态枚举 `ChatStatus.PAUSED = "paused"`（[enums.py L8-L17](../../../backend/packages/contracts/src/stock_contracts/chat/enums.py#L8-L17)）。
- 恢复：`POST /resume` 重新构造 runtime → `restore_from_state(snapshot.values)` → `ainvoke(None, config)` 续跑；最终 `persist()` 以 `assistant_message_id` 幂等。
- 澄清：启用 checkpointer 时 `interrupt()` 挂起，`POST /clarify` 用 `Command(resume={"text": ...})` 恢复；追问上限 `CHAT_CLARIFY_MAX_ROUNDS=2`，超限结束为 `abort`。`GET /chat/conversation` 返回 `pending_turn`（`paused`/`awaiting_input` + `pending_prompt`），重开对话恢复「继续」/澄清输入。
- 新 turn 开启即作废旧 pending turn：发送新消息时若存在 `paused`/`awaiting_input` 旧轮次，先置 `abort` 并清 `pending_prompt`，不可再恢复；仍 `running` 的旧轮次由 429 在途闸门拦截。
- 超时：checkpoint 保留 7 天（`CHAT_CHECKPOINT_TTL_DAYS`），启动期 `gc()` 把超时仍挂起的 turn 结束为 `abort` 并删除断点。

### 5.3 上下文与压缩

[context.py L47-L118](../../../backend/packages/delivery/src/stock_delivery/chat/context.py#L47-L118)：

- 滑动窗口 `LLM_HISTORY_TURNS` 默认 10 轮（[config.py L177](../../../backend/packages/platform/src/stock_platform/config.py#L177)）。
- 触发压缩阈值 `LLM_CONTEXT_WINDOW_TOKENS × LLM_CONTEXT_COMPRESS_RATIO` = 1M × 0.8 = 800K（[config.py L175-L176](../../../backend/packages/platform/src/stock_platform/config.py#L175-L176)）。
- 压缩链：工具结果瘦身 → 滚动摘要写回 `chat_conversation.summary` → 硬截断。**不新增表、不做 RAG/向量**。
- 历史按 `created_at + id` 稳定排序（同一轮时间戳可能完全相同）；构建时必须排除当前已落库的用户消息（[chat/AGENTS.md §4](../../../backend/packages/delivery/src/stock_delivery/chat/AGENTS.md#L117-L126)）。

### 5.4 语义契约与 Planner（单一来源）

`stock_contracts.chat.catalog` 是**零依赖**的语义契约唯一来源（[catalog.py L1-L15](../../../backend/packages/contracts/src/stock_contracts/chat/catalog.py#L1-L15)），含四份契约：

| 契约 | 内容 | 消费者 |
|---|---|---|
| `INTENT_CATALOG` | 15 个意图的定义/正反例/槽位/关联能力 | understand prompt、能力发现 |
| `CAPABILITY_CATALOG` | 14 个能力标签的定义/粒度/提供方/回退 | Planner prompt、能力发现 |
| `CONSTRAINTS_SCHEMA` | 结构化槽位白名单与值域 | 理解/规划校验 |
| `TOOL_CONTRACTS` | 15 个内置工具（13 启用）的输入/输出字段语义 | Planner、执行器 schema 校验 |

`LlmPlanner`（[tools/planner.py L443-L504](../../../backend/packages/delivery/src/stock_delivery/chat/tools/planner.py#L443-L504)）渲染目录调 LLM 出 `chat.plan.v4`，由 `CHAT_PLANNER_MODE=auto|rules|llm`（[config.py L193](../../../backend/packages/platform/src/stock_platform/config.py#L193)）切换；`llm` 模式失败**不回落规则**（设计决议）。规划结果落 `chat_turn.plan`/`planner`，供回放。能力发现 `GET /chat/capabilities`（API-120，[router L82](../../../backend/services/api/src/stock_api/routers/chat.py#L82)）把同一份目录渲染给前端「能力介绍」弹窗（[CapabilityDialog.tsx](../../../frontend/apps/web/src/assistant/capabilities/CapabilityDialog.tsx)）。

#### 5.4.1 规则引擎与 LLM Planner 的降级策略

工具选择由两个 Planner 产出统一的 `ToolPlan`（`action ∈ call|answer|clarify` + `calls`），再交给 `ToolExecutor` 执行：

- **`RulePlanner`（规则引擎，确定性兜底，不调 LLM）**：按 `INTENT_ROUTES`（意图→能力路由表，内存常量、不落库，[planner.py L50-L78](../../../backend/packages/delivery/src/stock_delivery/chat/tools/planner.py#L50-L78)）把理解出的意图映射到能力，再在工具目录里选内置工具；每条路由可配 `fallback_capability`（如 `round_detail` 缺 `round_id` 时回退 `rounds.read`），必需参数仍缺失也走回退；对 `tool_id` 去重、单轮最多 3 个；完全无匹配 → `clarify`（「当前工具目录没有匹配的能力」），否则 `reason=rule_fallback`（[planner.py L81-L130](../../../backend/packages/delivery/src/stock_delivery/chat/tools/planner.py#L81-L130)）。
- **`LlmPlanner`（LLM 规划）**：渲染工具目录给 LLM，要求输出 JSON 计划（`prompt_version=chat.plan.v4`；v4 起要求报告类问题优先调 `load_report` 做上期对比）；解析先用 `json_repair` 容错，再做结构校验、工具必须在目录内、不可重复、参数过 schema、单轮 ≤ `MAX_PLAN_CALLS=3`（[planner.py L381-L436](../../../backend/packages/delivery/src/stock_delivery/chat/tools/planner.py#L381-L436)）。

**选择逻辑**由 `CHAT_PLANNER_MODE` 决定（`runtime._select_and_plan`，[runtime.py L357-L402](../../../backend/packages/delivery/src/stock_delivery/chat/runtime.py#L357-L402)）：

| 模式 | 何时用 LLM | LLM 规划失败后的行为 |
|---|---|---|
| `rules` | 从不用 | 不涉及（始终规则引擎） |
| `auto`（默认） | `llm_enabled` 为真时 | 回退 `RulePlanner`（发 `plan.fallback`，仍照常作答） |
| `llm` | 始终用 | **不回落规则**，转 `clarify` 让用户补充（设计 §5.6） |

**LlmPlanner 内部降级链**（[planner.py L472-L504](../../../backend/packages/delivery/src/stock_delivery/chat/tools/planner.py#L472-L504)）：

1. 调 LLM（`purpose=planning`，`max_tokens=CHAT_PLANNER_LLM_MAX_TOKENS`，默认 1024）。
2. 解析 + 规范化校验；失败且仍有修复次数（`CHAT_PLANNER_MAX_REPAIR`，默认 1）→ 发 `plan.repair`，把上次输出与错误原因追加进消息，请模型修正后重试。
3. LLM 层抛 `LlmError`（鉴权 / 超时 / 限流 / 内容过滤等）→ **立即停止修复**，直接进入降级。
4. 修复次数耗尽 → 发 `plan.fallback`，返回 `RulePlanner().plan()`；在 `auto` 模式下这就是最终计划，在 `llm` 模式下 runtime 会把它替换成 `clarify`。

**可观测**：`plan.started` / `plan.repair` / `plan.fallback` / `plan.created` 事件写入 `chat_turn_event`；最终 `planner`（rules/llm）、`repairs`、`fallback` 落到 `chat_turn.plan`/`planner`，并计入指标 `CHAT_PLANNER_TOTAL{mode,result}`，`result ∈ success|repaired|fallback|rules`（[runtime.py L404-L414](../../../backend/packages/delivery/src/stock_delivery/chat/runtime.py#L404-L414)）。

### 5.5 工具白名单（单一路径，不允许任意工具调用）

15 个内置只读工具（**13 个启用**）定义在 [provider.py 的 BUILTIN_SPECS](../../../backend/packages/review/src/stock_review/application/chat/provider.py)：`assets_query / trades_query / rounds_query / round_detail / portfolio_snapshot / period_summary / performance_metrics / nav_summary / benchmark_summary / data_quality / metric_explain / load_report / docs_search`（13 启用）+ `attribution_summary / sector_exposure`（`enabled=false` 下线，实现与契约保留）。**2026-12-15 下线归因/板块工具**；**2026-12-23 新增 `benchmark_summary`**（同期间基准涨跌/回撤）；**2026-12-22 新增 `docs_search`**（帮助文档检索，仅内置、不暴露 MCP、单轮最多 2 次，检索与向量 SQL 在 review/platform，delivery 只做规划路由）：`ToolRegistry.snapshot()`、Planner 目录、`GET /chat/capabilities` 与 legacy `_tools_for()` 都不再暴露这两个下线工具，执行器对残留调用返回 `TOOL_NOT_ALLOWED`。

**唯一路径**（[chat/AGENTS.md §1/§2](../../../backend/packages/delivery/src/stock_delivery/chat/AGENTS.md#L42-L97)）：`ToolRegistry.snapshot()` → `RulePlanner`/`LlmPlanner` → `ToolExecutor.execute()`。执行器（[executor.py L30-L70](../../../backend/packages/delivery/src/stock_delivery/chat/tools/executor.py#L30-L70)）统一做：`side_effect != "read"` 拒绝、schema 校验、去重缓存、超时、预算 `CHAT_MAX_TOOL_CALLS`（默认 6，[config.py L197](../../../backend/packages/platform/src/stock_platform/config.py#L197)）。

> `TOOL_PLATFORM_ENABLED` 已于 2026-12-18 下线（2026-12-19 曾整份回滚导致报告生成必然失败，现由 `test_tool_platform_flag_guard` 锁死）；`runtime._tools_for()` 仅作未注入 registry 的测试兜底，不是可切换的产品路径，**禁止加回开关**。

内置工具元数据在 `stock_review/application/chat/provider.py` 的 `BUILTIN_SPECS` + handler；`ChatQueryFacade` 是唯一数据入口。
`builtin.trades_query` 自 2026-12-15 起默认 `mode=summary`（汇总 + `category_label_summary`，无逐笔 items/citations），仅 `mode=full` 返回逐笔明细；报告编排显式注入 `mode=full`。

### 5.6 校验与降级

[validator.py L118-L187](../../../backend/packages/delivery/src/stock_delivery/chat/validator.py#L118-L187) 强制：

- 数字必须落在工具结果 / citations 白名单内（金额/价格/数量严格；日期/序号记 warning 不阻断）。
- 引用标记 `[[n]]` 存在且编号有效。
- 禁止买卖建议 / 收益预测 / 目标价。
- 清洗 HTML / 脚本 / 外链图片。

失败处理（[chat/AGENTS.md §7](../../../backend/packages/delivery/src/stock_delivery/chat/AGENTS.md#L175-L193)）：首次校验失败 → 重试 `answer` 一次 → 仍失败 → `fallback` 节点出降级模板，**绝不 500**。降级原因写入 `AnswerDraft.degrade_reason` + `chat_turn.degrade_reason`，并给 `degrade_message` / `what_to_do`。原因枚举见 `DegradeReason`（[enums.py L17-L27](../../../backend/packages/contracts/src/stock_contracts/chat/enums.py#L17-L27)）。

### 5.7 回放（可观测 / 可复现）

`runtime.persist()` 把 `chat_tool_call` / `chat_llm_call` / `chat_message` / `chat_turn` / `chat_turn_event` 全量落库（任一失败整轮失败，不留半轮）。基于此提供：

- `GET /chat/turns/{id}/trace`：查看单轮轨迹。
- `POST /chat/turns/{id}/replay`（[router L403](../../../backend/services/api/src/stock_api/routers/chat.py#L403)）：`deterministic`（用存储的工具参数重跑）/ `llm`（用存储的 answer request）/ `full`（understanding + tools + answer 全量重放）。

前端「问答历史」页可回放轨迹。事件 `chat_turn_event` 有 180 天 TTL（`CHAT_TIMELINE_RETENTION_DAYS`，[config.py L191](../../../backend/packages/platform/src/stock_platform/config.py#L191)），聊天主记录默认永久（`CHAT_RETENTION_DAYS=0`）。

---

## 6. 技术栈

| 层 | 选型 |
|---|---|
| 编排 | LangGraph `StateGraph`（固定拓扑；可选 `AsyncPostgresSaver`，仅存执行断点） |
| LLM SDK | langchain-openai `ChatOpenAI(max_retries=0)`（重试在 runtime 统一管） |
| 兼容层 | `OpenAiCompatProvider`（任意 OpenAI-compatible `/chat/completions`） + `FakeProvider`（CI） |
| HTTP | FastAPI + `StrictQueryRoute`，RFC 7807 错误中间件 |
| 流式 | SSE（`text/event-stream`），前端 `assistant-ui` 原语 + React + Tailwind（`tw-` 前缀全局化） |
| DB | PostgreSQL + RLS + Alembic 迁移，SQLAlchemy 2 async |
| 校验/修复 | Pydantic v2、json-repair、tiktoken |
| 质量门禁 | mypy strict + import-linter（L1–L5）+ ruff + `make api-check`（契约完整性） |

模型目录（[config/llm_providers.json](../../../config/llm_providers.json)）：智谱 `glm-4.7-flash` / `glm-4-flash`（key 环境变量 `GLM_API_KEY`，`supports_thinking=true`）、小米 `mimo-v2.6-flash` / `mimo-v2.6-pro`（`MIMO_API_KEY`）。按请求经用户 `llm` 偏好动态路由（`_resolve_llm`，[router L518-L529](../../../backend/services/api/src/stock_api/routers/chat.py#L518-L529)），改设置下一条消息生效、无需重启；但改 `.env` / 目录需重启（Settings 启动加载）。

---

## 7. 扩展性槽点

> 下列「现状」是已观测到的约束；「建议」是推断方向，**不一定已立项**，落地前需走设计。

| # | 现状（事实） | 影响 | 建议方向（未做） |
|---|---|---|---|
| 1 | `ChatInflightRegistry` 是**单进程内存**态（[chat_inflight.py](../../../backend/packages/platform/src/stock_platform/chat_inflight.py)），部署为单进程 uvicorn | 多副本部署时每副本各自计数，`CHAT_MAX_INFLIGHT` 退化为 best-effort；停止 `task.cancel()` 也只在命中副本生效 | 若要多副本，需把 in-flight 与取消信号外移到 Redis/PG（行锁 + `SKIP LOCKED`），或前端 sticky session |
| 2 | 工具双路径**已收口**：`TOOL_PLATFORM_ENABLED` 2026-12-18 下线，唯一路径是 `ToolRegistry → Planner → ToolExecutor`；`runtime._tools_for()` 仅测试兜底 | 若后续有人误加回开关会分叉；已由 `test_tool_platform_flag_guard` 锁死 | 保持单一实现；legacy `_tools_for()` 可在测试迁移完成后评估删除 |
| 3 | checkpoint 只存**执行断点**（`thread_id=turn_id`，TTL 7 天），不存业务事实；对话历史**无 RAG/跨会话记忆**，仅有 `docs_search` 的帮助文档受控检索（[chat/AGENTS.md §依赖铁律](../../../backend/packages/delivery/src/stock_delivery/chat/AGENTS.md#L33-L39) 仍禁止 delivery 内做 RAG） | 长会话仍靠 10 轮窗口 + 滚动摘要；无法跨会话检索个人历史 | 当前是**有意取舍**（确定性 > 灵活性）。checkpoint 解决暂停/恢复与澄清挂起；若要做个人历史检索需先过设计，且不能破坏「数字必须来自工具证据」的校验前提 |
| 4 | 供应商目录改动需重启 API；`llm_enabled` 在进程启动时解析 | 加新模型/换 key 不能热更新；用户偏好可热切但 provider 目录不行 | 目录可做配置中心热加载（注意 key 不落库、不打日志） |
| 5 | 压缩摘要串行写回 `chat_conversation.summary`，无并发合并保护 | 同一用户并发 turn（虽被 in-flight 限到 1）写 summary 可能后写覆盖先写 | in-flight=1 已规避；若放开并发需加乐观锁 / 版本列（已有 `summary_version`） |
| 6 | LLM 重试 `_complete_with_retry` 只在 runtime 层处理 429/超时/5xx/坏 JSON；`AUTH`/`CONTENT_FILTER`/`NOT_CONFIGURED` 不重试 | 符合预期，但 429 退避是 `LLM_RETRY_BACKOFF_SECONDS × 2^attempt`（默认 2s），高并发下可能放大流量 | 已有 `LLM_DAILY_TOKEN_BUDGET`、`CHAT_RPM` 兜底；监控 token/失败率即可 |
| 7 | 指标目录 `MetricCatalogEntry` 运行时由 `stock_review.metrics.registry` 生成，不硬编码 | 防漂移，但 prompt 体积随指标数增长 | 已有 `render_metric_catalog()` 集中渲染；关注 token 成本 |

---

## 8. 遗留问题（来自设计文档 / AGENTS.md，明确未做）

- **能力发现未做项**：能力点击埋点、输入联想 / 追问 / tooltip、「问得最多的问题」聚类（根 [AGENTS.md §0](../../../AGENTS.md) LLM Planner 段落）。
- **多副本 / 水平扩展**：in-flight 与取消未跨进程同步（见 §7.1）。
- **跨会话记忆 / 对话历史向量检索**：刻意不做；帮助文档检索已由 `docs_search` 落地（2026-12-22），范围仅 `docs/user-guide`（见 §7.3）。
- **写操作工具**：工具只能只读，写操作 / 任务提交不属于聊天工具（[chat/AGENTS.md §2](../../../backend/packages/delivery/src/stock_delivery/chat/AGENTS.md#L87-L97)）。
- 其余二期项（月报同源接入等）暂停，见根 [AGENTS.md §0](../../../AGENTS.md)。

### 8.1 checkpoint 生产化待办（2026-12-25 评估）

> 结论：分层边界、状态内聚、幂等与版本校验符合框架规范；但作为**多租户生产**能力仍有下列缺口。以下均为**未做项**，落地前先过设计。

| 级别 | 现状（事实） | 影响 | 建议方向（未做） |
|---|---|---|---|
| P0 | `ChatState.llm_logs` 落盘 `request`（完整 messages）与 `response`（原始返回），`tool_logs` 落盘完整 `args` 与 `result`（[runtime.py L1570-L1635](../../../backend/packages/delivery/src/stock_delivery/chat/runtime.py#L1570-L1635)），并随每步快照进断点表 | 断点表**无 `user_id`、无 RLS**，DB / DBA / 备份可读全部用户的提问、持仓金额与工具结果，与「密钥不入库、留痕最小化」原则冲突 | 落盘前裁剪：只留 hash/摘要/字段名/行数；完整请求响应仍归 `chat_llm_call`，两处职责分开 |
| P0 | 每个 super-step 全量快照一次（8 个节点 ≈ 8 份状态副本），工具结果内部上限 1000 行 × 最多 3 个工具 | checkpoint 写放大与存储成本随轮次/结果线性膨胀，缺单轮 payload 上限与体积指标 | 加单轮 state 体积上限（超限置 `truncated`）与每轮体积/写入耗时指标 |
| P1 | `gc()` 只在 API 启动期 best-effort 执行（[chat_checkpointer.py L84-L121](../../../backend/packages/platform/src/stock_platform/chat_checkpointer.py#L84-L121)） | 长期不重启则断点表持续膨胀；清理失败无告警 | 改为 worker 定时任务，并加「表大小 / 最老断点龄期 / 清理失败」监控 |
| P1 | 超 TTL、GC 误删或 saver 不可用时 `resume`/`clarify` 失败，无专用错误码 | 断点失效只能表现为泛化 4xx/5xx，前端无法提示「断点已失效，请重新提问」 | 新增 `CHECKPOINT_EXPIRED`/`CHECKPOINT_UNAVAILABLE` 错误码 + 前端兜底文案，并补降级测试 |
| P2 | `ChatState.conversation` 声明但从不写入；`pending_prompt` 恒为 `None`，真实提示在 interrupt 载荷与 `chat_turn.pending_prompt` | 形成第二真相来源，后续开发者易误用 | 删除两个无效通道，或在 `state.py` 注明「已废弃 / 仅占位」 |
| P2 | 缺 checkpoint 维度可观测：写入耗时、失败率、断点命中率、连接池使用率 | 容量规划与故障定位只能靠猜；多副本时更明显 | 补 Prometheus 指标与日志；把 saver 连接池规格写入部署容量假设 |

---

## 附：改动时的门禁清单

```bash
# 单测（CI 用 FakeProvider，不调真实模型）
uv run pytest backend/tests/unit/delivery/chat -q
# 分层 + 类型
make typecheck          # mypy strict + import-linter L1~L5 + tsc
make lint
# 契约（改了端点/错误码/工具时）
make api-snapshot && make api-check && make sdk
# 真实 DB（Docker 5433）
make db-up && STOCK_DB_PORT=5433 make test-chat
```

改节点 → 同步 `graph.py` / `state.py` / `runtime.py` / `chat/AGENTS.md §1` / `test_runtime.py`；改 SSE 事件 → 同步 API-Catalog、前端 `sse.ts`、测试；改 prompt → 升 `prompt_version` 并跑 golden。
