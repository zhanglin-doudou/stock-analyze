# 星星助手：暂停/恢复与澄清等待设计（含 Phase 0 状态提升）

> 本文档合并自 `docs/guide/star-assistant/04-self-built-vs-langgraph-checkpointer.md` 与 `05-state-promotion-design.md`，并纳入 **Phase 0 已落地** 的实际进度与新增需求。
>
> 定位：**设计决策 + 实施方案**。现状事实与推断/建议已分区；代码锚点使用项目相对路径（从本文 `docs/architecture/` 出发为 `../../`）。

---

## 1. 需求与验收

| # | 需求 | 验收口径 |
|---|---|---|
| **a** | 对**已停止**的任务可以重新/继续开始 | 用户停止后 turn 不被终结为不可恢复；稍后可点「继续」，从断点续跑至 `ok` |
| **b** | 待澄清任务**等待用户输入**后继续；用户**退出会话**再打开，仍能在对话窗口等输入后继续 | turn 停在 `awaiting_input`；重开对话能取到待澄清提示；用户输入后从断点续跑 |
| **c** | 评估现有方案的健壮性/扩展性，给出更优技术方案 | 见 §4/§9 的对比矩阵与推荐结论 |

**非目标（本期）**：时间倒流任意回退、跨会话长期记忆、破坏性写操作的人工审批。

---

## 2. 现状：Phase 0 状态提升已完成

状态提升是「自研恢复」与「LangGraph Checkpointer」的**共同前置**，已落地并通过门禁：

| 已落地 | 说明 | 代码 |
|---|---|---|
| `ChatState` 新增 8 个跨节点字段 | `bundle / citations / template / last_plan / last_planner / llm_used / tool_logs / llm_logs` | [state.py](../../backend/packages/delivery/src/stock_delivery/chat/state.py#L8-L27) |
| 路由函数改为读 `state` | `route_after_understand` / `route_after_compose` 不再依赖 `self._understanding` | [runtime.py](../../backend/packages/delivery/src/stock_delivery/chat/runtime.py) |
| 节点出口写回 `state` | `load_context`(bundle)、`understand`(llm_used/llm_logs)、`execute_tools`(统一 `_tool_patch`)、`compose`(template)、`answer`(llm_used)、`fallback` | 同上 |
| 消费者读 `state` 快照 | `validate`(period/citations/template)、`persist`(留痕/理解/bundle/plan)、`cancel_persist`(新增可选 `state`) | 同上 |
| 验收测试 | final state 含提升字段且 `json.dumps/json.loads` 往返成功 | [test_runtime.py](../../backend/tests/unit/delivery/chat/test_runtime.py) |

> **重要实施口径（与初版设计不同）**：现有节点返回的是 `self._tool_logs` 等**累积完整列表**，因此实际采用 **overwrite 语义 + 节点返回完整快照**，而非 `Annotated[list, add]` reducer（加 reducer 会重复拼接）。`validate/persist` 从 state 的 JSON 快照读取；节点内部仍用 `self`（单次运行内一致）。
>
> **Phase 1 必须补齐**：真正恢复时 runtime 是新建实例，节点内部读的 `self._understanding/_template/_bundle/...` 为 `None`。需实现 `ChatRuntime.restore_from_state(state)` 做 dataclass 重建 + self 回灌（见 §5.4）。
>
> **类型事实纠正**：`Understanding / AnswerDraft / Citation / ContextBundle / ToolPlan` 均为 **frozen dataclass**（非 Pydantic），重建需显式构造嵌套 dataclass，不能 `model_validate`。

---

## 3. 关键论证：为什么必须状态提升

`ChatRuntime` 原有 10 个跨节点共享的实例变量（`_bundle/_understanding/_citations/_template/_last_plan/_last_planner/_llm_used/_tool_logs/_llm_logs/_started`），且 **路由函数读 `self` 而非 `state`**。checkpointer 恢复的是 `state`，新 runtime 的 `self._understanding=None`，会让 `route_after_understand` 误判为 `clarify` 从而走偏。现有 `chat_turn_event` 是**脱敏审计摘要**（如 `understanding.completed` 只记 `intents/period/confidence`），**不是完整状态快照**，无法反推 ChatState。故：先做状态提升，让 state 成为跨节点唯一真相 —— 已由 Phase 0 完成。

---

## 4. 方案对比与选型

### 4.1 方案 A：自研恢复（复用事件表存快照）

- 在每个节点边界把完整 `ChatState` 写入 `chat_turn_event(kind="checkpoint.saved")`；
- 暂停 = 抛 `TurnPausedError`；恢复 = 读最后快照 + 手写图遍历器按拓扑跳过已完成节点。
- **优点**：0 新依赖；与现有时间线/replay/TTL 统一；完全可控。
- **缺点**：需自研「按已完成节点集合计算下一节点」的图遍历器（LangGraph 内部已有）；**难以复现 `interrupt()` 语义**（节点内挂起 + 带用户输入恢复）；多副本需自建乐观锁；时间倒流需自写。

### 4.2 方案 B：LangGraph Checkpointer（推荐）

- `graph.compile(checkpointer=AsyncPostgresSaver)`；每次调用传 `config={"configurable": {"thread_id": turn_id}}`；
- 恢复 = `graph.ainvoke(None, config)`，LangGraph 自动从断点续跑未完成节点；
- 澄清等待 = 在 clarify 分支调用 `interrupt({...})` 挂起，`Command(resume=user_input)` 恢复；
- **优点**：断点续跑与 interrupt 均为官方能力；AsyncPostgresSaver 持久化，**进程重启/用户重开仍可恢复**；自带乐观锁支持多副本；未来时间倒流/审批可复用。
- **缺点**：新增 `langgraph-checkpoint-postgres` + `psycopg[binary]`（与现有 asyncpg 并行）；checkpoint 表由库自建（不在 Alembic）；需理解 `thread_id/checkpoint_id/checkpoint_ns` 语义。

### 4.3 对比矩阵

| 维度 | 方案 A 自研 | 方案 B Checkpointer |
|---|---|---|
| 需求 a（停止后续跑） | ✅ 可实现 | ✅ 原生 |
| 需求 b（澄清等待 + 退出重进） | ⚠️ 需手写"挂起+带输入恢复"，易错 | ✅ `interrupt()` 原生 |
| 进程重启后恢复 | ✅（快照在 DB） | ✅（AsyncPostgresSaver） |
| 多副本 | ❌ 需自建锁 | ✅ 乐观锁（version） |
| 时间倒流/审批扩展 | ❌ 需自写 | ✅ 原生 |
| 新依赖 | 0 | +checkpoint-postgres、psycopg3 |
| 实现风险 | 中（图遍历/挂起语义） | 低-中（官方语义，需学习） |
| 与 Phase 0 衔接 | ✅ | ✅（状态提升已是前提） |

### 4.4 选型结论

**需求 b 是决定性因素**：澄清等待要求"图在执行中途挂起、持久化、带用户输入恢复、且跨进程/跨会话存活"，这正是 `interrupt()` + checkpointer 的设计目标。自研若要复刻，等于用更多代码重造 LangGraph 引擎，且更难保证正确性。

> **结论：采用方案 B（LangGraph Checkpointer + interrupt）**。Phase 0 已完成状态提升这一最贵的前置，切换成本已很低。保留方案 A 的"快照思想"作为降级/观测补充，但不作为主路径。

---

## 5. 目标架构

### 5.1 组件与数据流

```mermaid
flowchart TB
    subgraph FE["前端 星星助手"]
        UI["对话窗口 / 暂停·继续·澄清输入"]
    end

    subgraph API["stock_api（SSE 适配 + 鉴权 + inflight）"]
        STOP["POST /chat/turns/id/stop"]
        RESUME["POST /chat/turns/id/resume"]
        CLARIFY["POST /chat/turns/id/clarify"]
        STREAM["_stream_live_turn / resume 流"]
    end

    subgraph DL["stock_delivery.chat（确定性编排）"]
        GRAPH["固定 StateGraph + await_clarification(interrupt)"]
        RUNTIME["ChatRuntime + restore_from_state 回灌"]
    end

    subgraph PF["stock_platform"]
        SAVER["AsyncPostgresSaver 单例"]
        INFLIGHT["ChatInflightRegistry pause/resume"]
        DB[("PostgreSQL + RLS")]
    end

    UI --> STOP & RESUME & CLARIFY
    STOP --> STREAM
    RESUME --> STREAM
    CLARIFY --> STREAM
    STREAM --> GRAPH
    GRAPH -->|thread_id=turn_id| SAVER
    GRAPH --> RUNTIME
    SAVER --> DB
    STREAM --> INFLIGHT
```

### 5.2 状态机（turn 生命周期）

```mermaid
stateDiagram-v2
    [*] --> running
    running --> paused: 用户停止即暂停（保留 checkpoint）
    running --> awaiting_input: 触发 clarify 的 interrupt()
    running --> ok: 正常完成
    running --> degraded: 降级完成
    running --> error: 异常
    paused --> running: resume 续跑
    awaiting_input --> running: clarify 提交用户输入 Command(resume)
    paused --> abort: 开启新 turn 或超时 7 天
    awaiting_input --> abort: 开启新 turn、澄清超限或超时
    ok --> [*]
    degraded --> [*]
    error --> [*]
    abort --> [*]
```

> 语义区分（已拍板）：**用户「停止」即「暂停」**，统一走 `paused`（可恢复），不再向用户暴露"永久终止"按钮。`abort` 仅保留为**系统内部终结态**：用户开启新 turn 作废旧轮次、澄清超限（§5.3）或超时（7 天）时由后端结束 turn。

### 5.3 图拓扑改造（澄清等待）

现状澄清是"ask user 作为最终回答"：`understand → clarify → compose → validate → persist`。目标改为可挂起：

```
START → load_context → understand
understand --clarify--> await_clarification --(interrupt 挂起)--> [恢复]
                       await_clarification --(拿到输入)--> understand（带澄清后的问题重跑，限 1-2 次）
understand --tools--> execute_tools → compose → {answer|validate} → validate → {persist|retry→answer|fallback} → persist → END
```

要点：

- `await_clarification` 节点内调用 `interrupt({"question": ..., "options": ..., "turn_id": ...})`；LangGraph 在此落 checkpoint 并返回。
- 恢复时用 `Command(resume={"text": 用户输入})`；该节点重跑，`interrupt()` 返回用户输入，把输入并入会话/问题，路由回 `understand` 重跑。
- **防死循环（已拍板）**：`state["clarify_count"]` 计数，**上限 2 轮**；第 3 轮仍无法确定时**结束当前 turn**（状态 `abort`，提示"信息不足，请重新提问"），不再继续追问。
- **无 checkpointer 时降级**：`interrupt()` 需要 checkpointer；未启用时保持现有 `clarify→compose` 行为不变（功能开关隔离）。

### 5.4 恢复时的 runtime 回灌（关键）

checkpointer 只恢复 `state`；新 runtime 的 `self._xxx` 为空。恢复前必须先回灌：

```python
# 伪代码：router 在 resume 分支
config = {"configurable": {"thread_id": turn_id}}
snapshot = await compiled_graph.aget_state(config)          # 取 checkpoint 的 state
runtime = await _make_runtime(...)                          # 新 runtime
runtime.restore_from_state(snapshot.values)                 # 重建 dataclass + 回灌 self
result = await compiled_graph.ainvoke(None, config)         # 续跑未完成节点
```

`restore_from_state` 需显式重建 frozen dataclass（非 Pydantic）：

```python
def restore_from_state(self, state: ChatState) -> None:
    self._bundle = _bundle_from_state(state)
    self._understanding = _understanding_from_state(state)
    self._template = _template_from_state(state)
    self._citations = _citations_from_state(state)
    self._last_plan = _plan_from_state(state)
    self._last_planner = state.get("last_planner")
    self._llm_used = bool(state.get("llm_used"))
    self._tool_logs = list(state.get("tool_logs") or [])
    self._llm_logs = list(state.get("llm_logs") or [])
    self._tool_seq = max((log.get("seq", 0) for log in self._tool_logs), default=0)
    self._llm_seq = max((log.get("seq", 0) for log in self._llm_logs), default=0)
    self._started = time.monotonic()   # 恢复后重新计时，避免 latency 失真
```

> `_understanding_from_state` 等需按 dataclass 字段显式构造 `PeriodSpec/ResolvedEntity/Intent` 等嵌套对象（当前 Phase 0 只有 `_citations_from_state`，其余待补）。这是 Phase 1 的核心工作量之一。

---

## 6. 数据库设计

### 6.1 LangGraph checkpoint 表（库自建，不归 Alembic）

`AsyncPostgresSaver.setup()` 自动建表（命名以库版本为准），核心结构：

```sql
-- 示意
CREATE TABLE checkpoints (
    thread_id TEXT NOT NULL,
    checkpoint_id TEXT NOT NULL,
    checkpoint_ns TEXT NOT NULL DEFAULT '',
    checkpoint BYTEA NOT NULL,
    metadata BYTEA,
    parent_checkpoint_id TEXT,
    type TEXT,
    PRIMARY KEY (thread_id, checkpoint_id, checkpoint_ns)
);
-- + checkpoint_blobs / checkpoint_writes（同库自管）
```

- `thread_id = turn_id`（每轮一条 checkpoint 链）。
- 与业务表**物理隔离**（由库管理），不参与 RLS；`thread_id` 由 API 层在鉴权后使用，天然按用户隔离。

### 6.2 业务表改动（小迁移）

| 改动 | 说明 |
|---|---|
| `chat_turn.status` 取值扩展 | 新增 `paused` / `awaiting_input`（列为 `text`，无需改列宽） |
| 新增 `chat_turn.checkpoint_ref` | `text null`，记录可恢复的 checkpoint 标识（可选，便于定位） |
| 新增 `chat_turn.pending_prompt` | `jsonb null`，澄清挂起时的提示/可选项（供重开对话渲染） |

> 状态列始终 `text` + 应用层校验，符合本仓"不建 Enum 列"约定。

---

## 7. 接口与 SSE 协议

### 7.1 端点

| 端点 | 方法 | 作用 |
|---|---|---|
| `/chat/turns/{turn_id}/stop` | POST | 停止=暂停在途 turn（保留 checkpoint，置 `paused`，释放 inflight） |
| `/chat/turns/{turn_id}/resume` | POST | 从最新 checkpoint 续跑（SSE，`from_seq` 去重） |
| `/chat/turns/{turn_id}/clarify` | POST | body `{answer_text}`；`Command(resume=...)` 恢复挂起的澄清 |
| `GET /chat/conversation` | GET | **已落地口径**：在既有单会话响应上增加 `pending_turn`（`paused`/`awaiting_input` + `pending_prompt`），重开对话据此继续/弹澄清；不另建 `/conversations/current` |

> **已拍板**：现有 `POST /chat/turns/{turn_id}/stop`（API-122）语义**改为暂停**（幂等）；不再提供用户可触发的"永久终止"。前端「停止」按钮直接调用 stop。原计划的独立 `/pause` 与 stop 完全重复，2026-12-07 合并删除；resume / clarify 顺延编号为 API-123 / API-124。

### 7.3 新 turn 开启即作废旧 pending turn（2026-12-07 追加）

- 发送新消息（API-078）开启新 turn 前，若本会话存在 `paused` / `awaiting_input` 的旧轮次，则把旧轮次置为 **`abort`（终结态）** 并清空 `pending_prompt`，此后旧轮次 `resume` / `clarify` 一律 409 `CHAT_TURN_NOT_RESUMABLE`，`pending_turn` 不再返回它。
- 仍在 `running` 的旧轮次**不**被静默终结：在途闸门（`CHAT_MAX_INFLIGHT`）先返回 429 `CHAT_TURN_IN_PROGRESS`，用户需先停止或等待。
- 旧轮次的 checkpoint 不主动删除，由 7 天 TTL 统一清理；状态已终结即不可恢复。
- **问答历史收口（2026-12-22 修复）**：澄清挂起不经过 `persist`，因此 `awaiting_input` 时额外写一条 `status=needs_clarification` 的 assistant 占位消息（正文=澄清问题，按 `prompt.round` 幂等）；旧轮次被新提问作废时也补一条 `status=abort` 的 assistant 消息。否则问答历史里这些轮次只有提问、没有回答，表现为「提问后没有记录」。

### 7.2 SSE 事件

```
# 暂停
meta(status="running") → step(...) → step(kind=turn.paused, checkpoint_ref=...) → done(status="paused")

# 澄清挂起
meta → step(...) → step(kind=turn.needs_clarification, pending_prompt={...}) → done(status="awaiting_input")

# 恢复（resume / clarify）
meta(status="resuming", from_seq=N) → step(seq>N) → ... → done(status="ok")
```

- 恢复流只推 `seq > from_seq` 的 step，避免前端重复渲染；`from_seq` 由前端持久化（暂停时记录已收最大 seq）。
- **重开对话自动弹澄清输入框（已拍板）**：前端进入对话时读 `GET current`，若存在 `awaiting_input` turn，则**自动弹出澄清输入框**（带入 `pending_prompt`）；提交即 `clarify`。

---

## 8. 关键机制

| 机制 | 设计 |
|---|---|
| **inflight 配额** | `paused`/`awaiting_input` 不占 `CHAT_MAX_INFLIGHT`；新增 `mark_paused`/`mark_resuming`，恢复时重新 acquire |
| **persist 幂等** | 恢复可能重跑节点；`persist` 入口先查 `chat_turn.assistant_message_id`，已存在则跳过落库（避免重复消息/日志） |
| **节点重跑安全** | `load_context/understand/execute_tools/compose/validate/fallback` 幂等；`answer` 的 LLM 重跑可接受；仅 `persist` 非幂等，用上条保护 |
| **SSE 去重** | 后端维护 `from_seq` 游标；恢复流过滤已推事件 |
| **checkpoint TTL（已拍板）** | **保留 7 天**，独立清理任务；`paused`/`awaiting_input` 超 7 天自动结束为 `abort` |
| **graph 版本** | state 内存 `graph_version`，换拓扑时校验，避免旧 checkpoint 套新图 |
| **序列化安全** | CI 增加 `ChatState` 全量 `json.dumps` 测试（Phase 0 已有雏形） |

---

## 9. 健壮性与扩展性评估

### 9.1 现有方案的槽点（已识别）

1. **stop 是终结语义**：当前 stop 回滚会话 + 写 abort，无法恢复 → 不满足需求 a。
2. **澄清是"一次性回答"**：澄清问题作为最终答案落库，turn 结束 → 不满足需求 b。
3. **节点内部读 self**：Phase 0 只把跨节点消费者改成读 state，节点内部仍读 self，恢复需回灌（§5.4）。
4. **日志/事件未进 state**：`_events` 仍在 runtime 内，恢复后丢失；需纳入 state 或从 DB 重建。
5. **单进程 inflight（已拍板：不做多副本）**：inflight 保持进程内存实现即可；不引入 DB/Redis 级协调。若未来上多副本，再借 checkpointer 乐观锁扩展。

### 9.2 推荐增强（按优先级）

| 优先级 | 增强 | 价值 |
|---|---|---|
| P0 | `AsyncPostgresSaver` + `thread_id=turn_id` | 断点续跑、重启可恢复 |
| P0 | `restore_from_state` 全量回灌 | 恢复正确性 |
| P0 | `persist` 幂等保护 | 避免重复落库 |
| P0 | pause/resume/clarify 端点 + SSE 去重 | 需求 a/b 闭环 |
| P1 | `await_clarification` + `interrupt()/Command(resume)` | 澄清等待原生实现 |
| P1 | inflight pause/resume 语义 | 配额正确 |
| P2 | checkpoint TTL（7 天）+ 超时结束 | 资源治理 |
| P2 | graph_version 校验 + 序列化 CI | 演进安全 |
| P3 | 多副本协调 / 时间倒流 / 审批复用 | 扩展性 |

---

## 10. 实施计划

| 阶段 | 内容 | 状态 |
|---|---|---|
| **Phase 0** | 状态提升（ChatState 加字段、路由/消费者读 state、测试） | ✅ 已完成 |
| **Phase 1** | 依赖 + AsyncPostgresSaver 单例 + `thread_id` + `restore_from_state` 回灌 + persist 幂等 | ✅ 已完成 |
| **Phase 2** | pause/resume 端点 + inflight 语义 + SSE（seq 去重） | ✅ 已完成 |
| **Phase 3** | `await_clarification` + `interrupt`/`Command(resume)` + 防死循环 | ✅ 已完成 |
| **Phase 4** | 前端暂停/继续/澄清输入 + 重开对话待办澄清 | ✅ 已完成 |
| **Phase 5** | TTL(7 天)/超时、graph_version、序列化/恢复单测 | ✅ 已完成 |

> 落地口径补充（2026-12-07）：checkpoint 表由 `AsyncPostgresSaver.setup()` 自建，不新增 `checkpoint_ref`；迁移 `0027_chat_pause_resume` 仅加 `chat_turn.pending_prompt`。`events/event_seq` 进入 `ChatState`，节点出口统一写回，恢复后时间线不丢。`persist` 以 `assistant_message_id` 幂等。TTL 清理在 API 启动期 best-effort 执行（`ChatCheckpointer.gc`）。

---

## 11. 风险与缓解

| 风险 | 概率 | 影响 | 缓解 |
|---|---|---|---|
| 恢复时 self 未回灌导致节点崩溃 | 高（不做则必现） | 高 | Phase 1 强制实现 `restore_from_state` 并加恢复单测 |
| persist 重复落库 | 中 | 中 | `assistant_message_id` 存在即跳过 |
| interrupt 无 checkpointer 时报错 | 中 | 高 | 功能开关隔离，未启用走旧 clarify 路径 |
| checkpoint 与业务表数据不一致 | 低 | 中 | checkpoint 只存执行态；业务落库仍以 persist 为唯一出口 |
| psycopg3 与 asyncpg 连接竞争 | 低 | 低 | checkpoint DSN 独立或限连接池；观测 `pg_stat_activity` |
| SSE 事件重复 | 中 | 中 | `from_seq` 游标过滤 |
| 旧 checkpoint 套新拓扑 | 低 | 高 | `graph_version` 校验，不匹配拒绝恢复 |

---

## 12. 决策记录（2026-12-07 已拍板）

| # | 决策 | 落地影响 |
|---|---|---|
| 1 | **停止改为暂停**（可恢复），不再向用户暴露永久终止 | stop 端点语义 = pause；状态机去掉用户侧 abort |
| 2 | 澄清**上限 2 轮**；超限**结束当前 turn**，让用户重新提问 | `clarify_count > 2` → 结束（abort）+ 提示重新提问 |
| 3 | checkpoint **保留 7 天** | TTL 清理任务按 7 天；超时 `paused`/`awaiting_input` 结束为 abort |
| 4 | **不做多副本**（单进程） | inflight 维持进程内存实现，不接 DB/Redis 协调 |
| 5 | 重开对话**自动弹澄清输入框** | 进入对话即拉取 `awaiting_input` 并弹窗 |

---

## 附录：代码锚点（相对 `docs/architecture/`）

| 位置 | 说明 |
|---|---|
| [graph.py](../../backend/packages/delivery/src/stock_delivery/chat/graph.py) | 固定拓扑；Phase 3 需加 `await_clarification` 与 interrupt 分支 |
| [state.py](../../backend/packages/delivery/src/stock_delivery/chat/state.py#L8-L27) | ChatState（Phase 0 已提升字段） |
| [runtime.py](../../backend/packages/delivery/src/stock_delivery/chat/runtime.py) | 节点/路由/persist；Phase 1 加 `restore_from_state` |
| [routers/chat.py](../../backend/services/api/src/stock_api/routers/chat.py) | 构造 runtime、`build_graph`、SSE、stop 端点；Phase 1/2 接入 checkpointer 与 resume |
| [chat_inflight.py](../../backend/packages/platform/src/stock_platform/chat_inflight.py) | inflight 闸门；Phase 2 加 pause/resume |
| [config.py](../../backend/packages/platform/src/stock_platform/config.py) | 新增 `chat_checkpointer_*` 配置 |
