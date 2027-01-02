# Checkpoint 断点续跑：抽象理论、项目实现与三种编排模式对比

> 版本：v1.0 ｜ 日期：2027-01-01 ｜ 状态：已实现（含未做项，见 §2.5）  
> 事实基准：当前仓库代码（`stock_platform/chat_checkpointer.py`、`stock_delivery/chat/`）、  
> [暂停/恢复设计](../architecture/2026-12-07-chat-pause-resume-checkpointer-design.md)、  
> [星星助手开发架构 §8.1](star-assistant/01-developer-architecture.md#81-checkpoint-生产化待办2026-12-25-评估)  
> 唯一事实源：代码与上述设计文档；本文是**方法论 + 现状梳理 + 模式对比**的导读，不改变任何口径。  
> 需同步的下游文档：若后续改动 `CHAT_GRAPH_VERSION`、`ChatState` 字段或 checkpoint 存储，须同步更新 §2.4 与上述设计文档。

---

## 0. 一句话结论

Checkpoint 的本质是**把「执行态」从「进程内存」外置为「可按标识检索的持久化快照」**，从而形成「保存 → 挂起 → 重建 → 续跑」的协议；本项目的星星助手基于 **LangGraph `AsyncPostgresSaver` + `interrupt()/Command(resume)`**，以 `thread_id = turn_id` 标识断点链，每个 super-step 全量落盘 `ChatState`，业务事实另存 `platform.chat_turn` 等表。三种编排模式（Workflow / ReAct / Plan-and-Execute）复用同一套 checkpoint 原语，但**状态结构、落盘频率、幂等边界与恢复粒度**差异显著。

| 读者目的          | 建议章节 |
| ------------- | ---- |
| 建立通用理论框架      | §1   |
| 理解本项目怎么跑、存了什么 | §2   |
| 选型/改造编排模式     | §3   |

---

# 1. Checkpoint 的抽象理论与方法

## 1.1 定义与边界

**Checkpoint（检查点）**：在长时间运行、可能被中断的计算过程中，于某个一致的边界上，把足以重建后续执行的完整状态持久化下来，使进程崩溃、用户暂停或需要人工介入后能够从该边界继续，而不是从头重算。

要区分三类状态，这是理解所有实现的前提：

| 状态类型                   | 内容                                    | 生命周期                           | 项目对应                                         |
| ---------------------- | ------------------------------------- | ------------------------------ | -------------------------------------------- |
| **执行态（Runtime State）** | 图/循环当前处于哪个节点、已产出的中间结果、事件游标、重试计数、挂起等待点 | 由 checkpointer 持久化，按 thread 隔离 | `ChatState` → `checkpoints` 表                |
| **业务态（Domain Facts）**  | 用户可见的结论、审计记录、回复消息、状态机终态               | 独立持久化，带 RLS 与业务约束              | `chat_turn`、`chat_message`、`chat_turn_event` |
| **进程态（Ephemeral）**     | 内存锁、inflight 配额、流式连接、非序列化对象（客户端、连接句柄） | 不可持久化，恢复时必须重建或放弃               | `ChatInflightRegistry`、SSE 连接                |

> 核心原则：**checkpoint 只负责「执行可以接着往下走」，不负责「业务结果是什么」**。  
> 两者混用是最常见的架构错误：把业务真相写进 checkpoint 会绕过 RLS 与业务校验；把执行游标塞进业务表会让恢复逻辑与编排框架耦合。

## 1.2 形式化执行模型

大多数 Agent/工作流框架（LangGraph、Temporal、Durable Functions 等）都可以归约为如下模型：

- **State / Channel**：一份带 schema 的键值状态 $S$，节点只通过 `patch: S → ΔS` 修改它（ reducer 决定如何合并，如覆盖、追加）。
- **Super-step**：一次「读取当前 $S$ → 并发执行一批就绪节点 → 合并 patch → 得到 $S'$」的原子推进。super-step 是**天然的持久化边界**——边界处没有半执行的节点，状态是自洽的。
- **Thread / Run ID**：一条执行链的标识。同一 thread 串行推进，不同 thread 并发互不干扰。
- **Checkpoint**：$C_k = (thread\_id,\ checkpoint\_id,\ parent\_id,\ S_k,\ metadata_k,\ ts_k)$。$parent\_id$ 串成有向无环的**血缘链**，支持回溯、分支与时间旅行调试。
- **Pending Write / Interrupt**：节点执行到中途请求挂起时，把「待注入的恢复值」和中断载荷写入 checkpoint，等待外部 `resume(value)` 唤醒。

恢复的形式化定义：给定最新 $C_k$ 与恢复输入 $u$，从 $C_k$ 的后继节点集合重新构造执行上下文，令 $S_{k+1} = \text{step}(S_k, u)$，血缘链从 $C_k$ 继续延伸。

```mermaid
stateDiagram-v2
    [*] --> Running: 创建 thread_id + 初始 state
    Running --> Checkpointed: super-step 边界落盘 S_k
    Checkpointed --> Running: 下一 super-step
    Checkpointed --> Paused: 用户停止 / 进程崩溃
    Checkpointed --> Interrupted: interrupt(prompt) 等待人工输入
    Paused --> Running: resume() 从最近 C_k 续跑
    Interrupted --> Running: Command(resume=input) 注入输入后重跑挂起点
    Running --> Completed: 到达 END
    Paused --> Aborted: 超过 TTL / 被新轮次作废
    Interrupted --> Aborted: 超过 TTL / 澄清轮数超限
    Completed --> [*]
    Aborted --> [*]
```

## 1.3 三种恢复语义

| 语义                           | 触发                | 恢复动作                                                              | 关键点                                       |
| ---------------------------- | ----------------- | ----------------------------------------------------------------- | ----------------------------------------- |
| **崩溃恢复（Crash Recovery）**     | 进程重启、节点异常、OOM     | 加载最近成功 checkpoint，重跑未完成的 super-step                               | 依赖「至少一次执行」容忍，必须做幂等与副作用去重                  |
| **暂停/续跑（Pause & Resume）**    | 用户主动停止、配额回收       | 保留当前 checkpoint，释放并发槽位；用户回来后重新 acquire 并续跑                        | 暂停时长不得计入耗时指标；不写「已停止」终结消息                  |
| **人机协同挂起（HITL / Interrupt）** | 需要澄清、工具审批、确认高风险操作 | `interrupt(payload)` 挂起并把提示外置；外部带输入 `resume(value)` 唤醒，挂起节点重跑消费该值 | 挂起点必须是**纯等待节点**，不能在已产生外部副作用的节点内 interrupt |

三者的实现共用一套持久化与重建机制，差别只在「恢复输入」和「业务侧状态显示」。

## 1.4 工程方法论：六个必须回答的设计问题

### ① 状态契约：什么进 checkpoint，什么不进

- 进：可 JSON 序列化、决定后续路由的所有字段（原始输入、中间产物、迭代/重试计数、事件游标、版本标记）。
- 不进：连接对象、锁、异步任务句柄、大体积原始响应、密钥与完整用户敏感数据。
- 若节点依赖运行时对象（仓储、配置、LLM 客户端），恢复时**先重建 Runtime，再把快照字段回填到 Runtime 实例**，否则新进程的 `self` 为空会导致节点崩溃或条件路由走偏。这是「状态提升」：把散落在对象属性里的状态提升为单一真相的 state 字典。

### ② 持久化粒度与写放大

- **super-step 全量快照**：实现简单、恢复快、支持任意节点回溯；代价是 $O(\text{步数} \times |\text{state}|)$ 的写放大，state 中有大对象时尤其明显。
- **增量 / 差量快照**：只存 patch，恢复时重放；存储省，但恢复变慢、chain 变长后 fragile，且需要 reducer 的确定性保证。
- 工程折中：对大体积产物（工具结果、LLM 原始响应）做**截断或外置引用（存 hash/ID，不存正文）**，并设单轮 state 体积上限。

### ③ 幂等与副作用边界

Checkpoint 提供的是**至少一次（at-least-once）**&#x6267;行语义：崩溃可能发生在节点执行后、checkpoint 提交前，恢复后该节点会重跑。因此：

- 所有写库/写外部系统的节点必须有幂等键（例如以 `turn_id + assistant_message_id` 判重，存在即跳过）；
- 事件流用单调递增 `seq` + 唯一约束，恢复流只推 `seq > from_seq`，做到客户端去重；
- 不可幂等的外部副作用（下单、发信、扣费）不能放在会被重跑的节点里，应挪到补偿事务或带幂等令牌的调用中。

### ④ 版本兼容与迁移

- 状态 schema 演进（增删字段）需要默认值与向后兼容的 reducer；
- 图拓扑演进（改节点、改边）用 `graph_version` 做**硬闸门**：恢复时版本不匹配即拒绝，防止旧状态套新图产生静默错路由；
- 拒绝时业务侧应给出明确终态与专用错误码，而不是让用户无限重试。

### ⑤ 并发、锁与隔离

- 同一 thread 必须串行执行（乐观锁或按 thread 加锁），否则两个并发 resume 会产生分叉血缘；
- checkpoint 表通常**不带 `user_id`、不走 RLS**（编排框架自建表，且拦截前需读写），租户隔离必须由**入口鉴权 + `thread_id` 绑定用户可访问的实体 ID** 保证；
- 内存态并发闸门（如每用户 inflight=1）在多副本部署下不跨副本一致，需明确写入容量假设或改用分布式锁/DB 计数。

### ⑥ 生命周期治理

- **TTL**：断点不可永久保留，超期挂起态应转为业务终态（如 `abort`），避免「僵尸对话」；
- **GC**：定期删除超期 thread 链；只在应用启动期做 best-effort 清理会在长运行实例上失效，理想位置是独立 worker 定时任务；
- **可观测性**：写入耗时、失败率、断点命中率、表大小、最老断点龄期、连接池使用率，都是容量规划与故障定位的必要指标。

## 1.5 通用实现骨架（伪代码）

```python
async def run_or_resume(thread_id: str, resume_value=None, from_seq: int = 0):
    # 1. 鉴权：确认 thread_id 归属当前用户，且业务实体处于可恢复态
    turn = await repo.get_owned_turn(user_id, thread_id)
    require_resumable(turn.status)
    # 2. 重建运行时对象（仓储 / 配置 / LLM 客户端 / 并发槽位）
    runtime = build_runtime(user_id)
    graph = build_graph(runtime, checkpointer=saver)
    config = {"configurable": {"thread_id": thread_id}}
    # 3. 读最新快照并做版本校验
    snapshot = await graph.aget_state(config)
    if snapshot and snapshot.values.get("graph_version") != GRAPH_VERSION:
        raise VersionMismatch()
    # 4. 回填 runtime 内存态（状态提升的逆操作）
    if snapshot:
        runtime.restore_from_state(snapshot.values)
    # 5. 执行或续跑；interrupt 时以 Command(resume=...) 注入外部输入
    await graph.ainvoke(resume_value if resume_value is not None else initial_input, config)
    # 6. 业务结果幂等落库，SSE 只推 seq > from_seq 的事件
```

## 1.6 常见反模式

| 反模式                       | 后果                   | 正确做法                              |
| ------------------------- | -------------------- | --------------------------------- |
| 把业务终态只存在 checkpoint 里     | 绕过 RLS、无法审计、GC 即丢数据  | 业务态独立落库，checkpoint 只存执行态          |
| 恢复时新建 Runtime 但不回填内存态     | 节点空指针、路由错误           | `restore_from_state()` 显式重建对象内聚状态 |
| 无 `graph_version`         | 发版后旧断点套新图，产生难以复现的错误  | 状态内持久化版本号并硬校验                     |
| 在不可幂等节点内 interrupt        | 恢复后重复调用外部系统          | 把挂起点放在纯等待节点，副作用节点幂等化              |
| checkpoint 存完整 LLM/工具原始报文 | 写放大 + 无 RLS 表的敏感信息泄露 | 裁剪为摘要/hash，正文留在受控审计表              |
| 只在启动时 GC                  | 长运行实例持续膨胀            | 独立定时任务 + 表体积监控                    |

---

# 2. 本项目实现：星星助手暂停/恢复与澄清挂起

## 2.1 组件与开关

| 配置 / 组件                     | 默认值                                   | 作用                                                                                                                      |
| --------------------------- | ------------------------------------- | ----------------------------------------------------------------------------------------------------------------------- |
| `CHAT_CHECKPOINTER_ENABLED` | `True`                                | 关闭时图不挂 checkpointer，走旧的一次性澄清行为                                                                                          |
| `CHAT_CHECKPOINTER_DSN`     | 缺省复用 owner DSN                        | psycopg3 独立连接池（`max_size=4`、`autocommit=True`、`prepare_threshold=0`），与 asyncpg 业务池并行                                    |
| `CHAT_CHECKPOINT_TTL_DAYS`  | `7`                                   | 断点保留期；超期仍 `paused`/`awaiting_input` 的 turn 结束为 `abort`                                                                  |
| `CHAT_GRAPH_VERSION`        | `1`                                   | 图拓扑版本，不匹配拒绝恢复（409 `CHAT_TURN_NOT_RESUMABLE`）                                                                            |
| `CHAT_CLARIFY_MAX_ROUNDS`   | `2`                                   | 澄清追问上限，超限以 `abort` 结束本轮                                                                                                 |
| `ChatCheckpointer`          | `stock_platform/chat_checkpointer.py` | 进程级单例，懒加载 `langgraph`/`psycopg`；`ensure_started()` 建池并执行 `saver.setup()` 幂等建表；API lifespan 主动调用做 fail-fast，退出时 `stop()` |

拓扑见 `stock_delivery/chat/graph.py`：固定 8 节点（`load_context → understand → execute_tools → compose → answer → validate → fallback → persist`），开启 checkpointer 时额外挂 `await_clarification` 节点；`_node` 包装器在每个节点出口统一写回 `events / event_seq / graph_version`，保证恢复后时间线不丢。

## 2.2 三条核心流程

### ① 正常执行与暂停（stop = 暂停，非终止）

1. `POST /chat/turns/{turn_id}/stop`（API-122）→ `_request_pause()` 调用 `ChatInflightRegistry.request_cancel()` 置 `cancel_event`、取消后台 task，并 `mark_paused()` 释放 `CHAT_MAX_INFLIGHT` 槽位。
2. 图节点在边界 `_check_cancel()` 抛 `TurnCancelledError`；`_run_turn` / `_stream_live_turn` 捕获后经 `_spawn_pause_persist()`（独立任务 + `asyncio.shield`，避免取消打断提交）把业务侧置为 `paused`。
3. 已执行的 super-step 均已由 saver 自动落盘 checkpoint，因此原地保留断点，**不写「用户已停止」终结消息**。

### ② 从断点续跑（resume）

`POST /chat/turns/{turn_id}/resume?from_seq=N`（API-123）：

1. `_load_resumable_turn()` 按 `user_id` 校验归属及 `status ∈ {paused, awaiting_input}`，否则 404 / `CHAT_TURN_NOT_RESUMABLE`；重新 `acquire()` inflight 槽。
2. `graph.aget_state({"configurable": {"thread_id": turn_id}})` 取最新快照；无快照或 `graph_version` 不匹配则拒绝恢复（409 `CHAT_TURN_NOT_RESUMABLE`）。
3. **`runtime.restore_from_state(snapshot.values)`**：从 JSON 快照重建 frozen dataclass（`ContextBundle / Understanding / AnswerDraft / Citation / ToolPlan` 等）并回灌 `self._bundle / _understanding / _tool_logs / _llm_logs / _events / _event_seq`，重置 `_started` 避免把暂停时长计入 latency。这是恢复正确性的关键。
4. `graph.ainvoke(None, config)` 由 LangGraph 自动跳过已完成节点续跑；SSE 恢复流只推 `seq > from_seq` 的 step 去重；`finally` 释放 inflight。

### ③ 澄清挂起与带输入恢复（clarify）

启用 checkpointer 时，`understand` 可路由至 `await_clarification`，调用 `interrupt(prompt)` 把澄清问题写入 checkpoint 并挂起：

1. API 从 `__interrupt__` 提取载荷，经 `_mark_awaiting_input()` 写 `chat_turn.status='awaiting_input'`、`pending_prompt` 及一条 `status=needs_clarification` 的 assistant 占位消息。
2. 重开对话时 `GET /chat/conversation` 返回 `pending_turn` 供前端弹出澄清输入框。
3. `POST /clarify` 构造 `Command(resume={"text": ...})` 走同一恢复路径，节点重跑后把补充并入 `question`，路由回 `understand`；`clarify_count >= 2` 时以 `abort` 结束本轮。

## 2.3 其他关键机制

- **幂等落库**：`persist` 以 `chat_turn.assistant_message_id` 已存在即跳过实现幂等，防恢复重跑时重复写入回复消息。
- **隔离与并发**：checkpoint 表无 `user_id`、不走 RLS，由 API 鉴权后用 `thread_id = turn_id` 访问保证租户隔离；`ChatInflightRegistry` 在暂停时释放配额、恢复时重新 acquire（进程内内存，多副本不跨副本一致）。
- **作废旧轮次**：发新消息时把本会话旧的 `paused / awaiting_input` 轮置 `abort` 并清空 `pending_prompt`；旧 checkpoint 不主动删，由 TTL 统一清理。
- **GC**：`ChatCheckpointer.gc()` 把超 7 天仍 `paused / awaiting_input` 的 turn 置 `abort`，并用 `saver.adelete_thread(thread_id)` 删除超 7 天创建的断点链；使用 checkpointer 自己的 owner 连接。

## 2.4 存储的核心字段

### ① LangGraph 自建表（`saver.setup()` 创建，不进 Alembic、不走 RLS）

建表 SQL **不在本仓库**：位于依赖 `langgraph-checkpoint-postgres`（`>=3.2,<4`）的 `langgraph/checkpoint/postgres/base.py` 的 `MIGRATIONS` 列表（共 10 条迁移），由 `ChatCheckpointer.ensure_started()` → `AsyncPostgresSaver.setup()` 按 `checkpoint_migrations.v` 版本顺序执行，建在数据库默认 schema（`public`）下。设计文档 §6.1 的 DDL 标注为「示意」，其中 `checkpoint` / `metadata` 写作 `BYTEA`，**以库内实际 SQL 的 `JSONB` 为准**。`backend/migrations/env.py` 有意忽略 `public` 下反射出来的 checkpoint 表，避免 Alembic autogenerate 误判为漂移。

| 表 | 核心字段 |
|---|---|
| `checkpoint_migrations` | `v INTEGER PRIMARY KEY`（迁移版本记录） |
| `checkpoints` | `thread_id`（= `turn_id`）、`checkpoint_ns`、`checkpoint_id`、`parent_checkpoint_id`、`type`、`checkpoint JSONB`（含 `channel_values` 中的 `ChatState`、`channel_versions`、`versions_seen` 等）、`metadata JSONB DEFAULT '{}'`；主键 `(thread_id, checkpoint_ns, checkpoint_id)` |
| `checkpoint_blobs` | `thread_id`、`checkpoint_ns`、`channel`、`version`、`type`、`blob BYTEA`（可空，超阈值大对象外置）；主键 `(thread_id, checkpoint_ns, channel, version)` |
| `checkpoint_writes` | `thread_id`、`checkpoint_ns`、`checkpoint_id`、`task_id`、`idx`、`channel`、`type`、`blob BYTEA NOT NULL`、`task_path TEXT DEFAULT ''`（节点 pending write，支撑 `interrupt()` 与乐观锁）；主键 `(thread_id, checkpoint_ns, checkpoint_id, task_id, idx)` |

另建 3 个并发索引：`checkpoints_thread_id_idx`、`checkpoint_blobs_thread_id_idx`、`checkpoint_writes_thread_id_idx`（均为 `(thread_id)`）。


### ② `ChatState` 落盘字段（`state.py` 共 25 键，绝大多数随快照落盘）

| 分组             | 字段                                                                                                                                                          |
| -------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------- |
| 执行输入与产物        | `question`、`context`、`understanding`、`results`、`answer`、`status`、`degrade_reason`、`validation_errors`、`validation_warnings`、`retry_count`、`answer_attempts` |
| 状态提升（跨节点运行时产物） | `bundle`、`citations`、`template`、`last_plan`、`last_planner`、`llm_used`、`tool_logs`、`llm_logs`                                                                |
| 断点与事件控制        | `events`、`event_seq`、`graph_version`、`clarify_count`、`pending_prompt`（恒写 `None`）                                                                            |
| 无效占位           | `conversation`（声明但从不写入）                                                                                                                                     |

### ③ 配套业务表（`platform.*`，带 RLS）

| 表                 | 核心字段 / 作用                                                                                                                                                                                                                                                                                                   |
| ----------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `chat_turn`       | `id`(= `turn_id`)、`conversation_id`、`user_id`、`status`（`paused/awaiting_input/ok/degraded/error/abort`）、`pending_prompt JSONB`（问题/选项/轮次/上限）、`assistant_message_id`（幂等键）、`question`、`resolved_query`、`understanding`、`context_manifest`、`plan`、`planner`、`degrade_reason`、`llm_used`、`fallback`、`latency_ms` |
| `chat_turn_event` | `UNIQUE(turn_id, seq)` 存 `kind / phase / payload`，append-only、180 天 TTL，是 SSE `from_seq` 去重依据                                                                                                                                                                                                               |
| `chat_message`    | 用户可见消息，`status=needs_clarification` 的占位消息用于前端澄清弹窗                                                                                                                                                                                                                                                           |

职责边界：**`checkpoints` 回答「下一步从哪个节点接着跑」，`chat_turn` 回答「这轮问答目前是什么业务状态」，`chat_turn_event` 回答「前端已经看过哪些进度」**。

## 2.5 已知缺口（`01-developer-architecture.md §8.1`，均为未做项）

| 级别 | 现状                                                                                                    | 影响 / 建议方向                                                             |
| -- | ----------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------- |
| P0 | `llm_logs` 落盘完整 `request`/`response`，`tool_logs` 落盘完整 `args`/`result`，随每步快照进无 RLS 的断点表                | 敏感信息（提问、持仓金额）暴露面扩大；落盘前裁剪为摘要/hash，正文归 `chat_llm_call`                  |
| P0 | 每 super-step 全量快照（8 节点 ≈ 8 份副本），工具结果上限 1000 行 × 3 个工具                                                 | 写放大与存储膨胀；加单轮 state 体积上限与体积/耗时指标                                       |
| P1 | `gc()` 仅在 API 启动期 best-effort 执行                                                                      | 长运行实例持续膨胀；改 worker 定时任务并加告警                                           |
| P1 | 超 TTL / GC 误删 / saver 不可用无专用错误码                                                                       | 前端无法提示「断点已失效，请重新提问」；补 `CHECKPOINT_EXPIRED` / `CHECKPOINT_UNAVAILABLE` |
| P2 | `ChatState.conversation` 与 `pending_prompt` 为无效/占位通道，真实提示在 `interrupt` 载荷与 `chat_turn.pending_prompt` | 第二真相来源，易误用；删除或标注废弃                                                    |
| P2 | 缺 checkpoint 维度可观测指标                                                                                  | 容量规划与故障定位缺数据；补写入耗时、失败率、断点命中率、连接池使用率                                   |

---

# 3. Checkpoint 在 Workflow / ReAct / Plan-and-Execute 下的实现区别

三者共享 §1 的全部原语（thread、state、super-step、血缘、幂等、TTL），差异来&#x81EA;**「下一步由谁决定」**&#x4EE5;&#x53CA;**「状态里装什么」**。

## 3.1 执行模型速览

| 模式                          | 控制流来源                             | 拓扑                                         | 终止条件                                   | 本项目对应                                                  |
| --------------------------- | --------------------------------- | ------------------------------------------ | -------------------------------------- | ------------------------------------------------------ |
| **Workflow（固定工作流）**         | 代码预先定义                            | 静态 DAG，节点与边固定，条件分支有限                       | 到达 `END`                               | 星星助手当前拓扑（8 节点 + 澄清条件边）                                 |
| **ReAct（Reason + Act）**     | LLM 每轮现场决定                        | 动态循环 `Thought → Action → Observation`，步数未知 | 模型给出 Final Answer 或达到 `max_iterations` | 本项目**未采用**（工具调用集中在 `execute_tools` 节点内）                |
| **Plan-and-Execute（规划-执行）** | Planner 先出计划，Executor 逐项执行，必要时重规划 | 两阶段 + 动态任务列表/子 DAG                         | 全部子任务完成且校验通过                           | 本项目**部分借鉴**：`last_plan`/`last_planner` 仅作规划产物记录，非两阶段编排 |

## 3.2 对比总表

| 维度                      | Workflow                                    | ReAct                                                         | Plan-and-Execute                                                        |
| ----------------------- | ------------------------------------------- | ------------------------------------------------------------- | ----------------------------------------------------------------------- |
| **State 核心结构**          | 业务流水线字段 + 事件游标 + `graph_version`            | `messages` 完整对话/思考历史 + `scratchpad` + `iterations` + `budget` | `plan` 对象（任务 DAG/清单）+ `task_results` + `cursor` + `plan_version` + 修订历史 |
| **检查点触发点**              | 每个 super-step 边界（框架自动）                      | **每次工具调用前后**（最小安全边界）+ LLM 轮次边界                                | 每个子任务完成/失败边界；Planner 产出计划后、每次重规划后                                       |
| **恢复粒度**                | 节点级，确定性最高                                   | 工具调用级 / 一次 LLM 轮次级，动态且不确定                                     | 子任务级 + 计划版本级                                                            |
| **状态大小增长**              | 随节点数线性，可控                                   | 随迭代次数累积消息历史，最快膨胀                                              | 随子任务数与重规划次数增长，但可只保留当前计划 + 摘要                                            |
| **幂等难点**                | 低：节点固定，幂等键易设计                               | **高**：工具调用不可幂等时恢复会造成重复执行/重复扣费                                 | 中：子任务需幂等键 + 计划版本隔离，避免重规划后旧结果污染                                          |
| **interrupt / HITL 位置** | 固定的审核/澄清节点（如本项目 `await_clarification`）      | 工具执行前的审批闸门（高风险工具需人工批准）                                        | 计划生成后的审批闸门、重规划审批、子任务异常升级                                                |
| **重放风险**                | 低：同一输入 + 同一 `graph_version` 基本可重现           | 高：LLM 非确定性 + 工具副作用，恢复点选错会导致「思考重复、动作重复」                        | 中：恢复点必须在子任务边界，不能在 Planner 推理中途                                          |
| **版本兼容重点**              | `graph_version` + state schema 兼容           | 消息格式 / 工具 schema / prompt 版本                                  | **计划 schema 版本** + 执行器能力版本（旧计划能否被新执行器解释）                                |
| **失败恢复策略**              | 重跑失败节点，沿用已完成节点结果                            | 从最近成功的 Observation 之后继续，必要时裁剪历史                               | 重试或替换单个子任务；严重偏差触发重规划而非从头跑                                               |
| **典型实现选型**              | LangGraph `StateGraph` + PostgresSaver（本项目） | LangGraph `create_react_agent` + 工具幂等层 / Temporal             | 持久化任务表 + 事件溯源 / LangGraph 分层图 + 计划版本表                                   |

## 3.3 逐模式展开

### 3.3.1 Workflow：确定性图，checkpoint ≈ 「执行进度 + 状态快照」

Workflow 的节点与边在编译期确定，路由函数是纯逻辑。因此 checkpoint 承担的主要职责是**记住走到哪一步、每步输出了什么**，恢复时不需要重新推理「下一步是什么」。

- **落盘策略**：super-step 边界全量快照即可，血缘链天然对应执行轨迹；如本项目，`_node` 包装器统一写回 `events/event_seq/graph_version`，恢复时 `restore_from_state()` 把快照回填 Runtime。
- **恢复语义**：框架依据 `channel_versions` 判断哪些节点已为当前步贡献过输出，自动跳过；用户暂停时业务侧可释放并发槽位，续跑时重新 acquire。
- **interrupt 形态**：挂起点是图里的显式节点（本项目的 `await_clarification`），通过 `interrupt(prompt)` 暂停、以 `Command(resume=...)` 注入值后重跑该节点，再按条件边回到 `understand`。
- **工程优势与代价**：幂等、测试、回放都最容易；代价是表达力有限，遇到开放性问题只能靠有限条件分支或把 LLM 封进单个节点。
- **适用判断**：流程可枚举、合规要求可解释、需要稳定审计与断点续跑的业务（正是星星助手的场景）。

### 3.3.2 ReAct：动态循环，checkpoint 的核心是「工具边界与消息历史一致性」

ReAct 的控制流由 LLM 在运行时逐步生成，步数、工具序列、是否继续都无法预先知道。检查点若落在「LLM 已产出工具调用、但工具尚未确认完成」的中间态，恢复时极易出现重复调用或状态漂移。

- **状态结构**：必须把 `messages`（含 assistant 的 tool_calls 与对应的 tool 消息）作为**成对原子单元**持久化；另存 `iterations`、`tool_calls_count`、token/费用预算，用于硬性止损。
- **落盘策略**：以「一次工具调用完成」为最小安全边界——工具结果落盘后再写 checkpoint；工具执行前只记录「意图」，不记「已执行」。对高开销或长耗时工具，采用「提交请求 ID → 轮询结果」模式，把幂等令牌写进 checkpoint，崩溃恢复后先按令牌查询是否已成功，而不是重发。
- **interrupt 形态**：典型是**工具审批**：模型决定调用某个写操作工具时，在工具节点前 `interrupt({"tool": ..., "args": ...})`，人工批准后带 `Command(resume={"approved": True})` 才真正执行；拒绝则注入一条拒绝的 tool 消息，让模型自行调整，而不是把进程杀死。
- **恢复要点**：恢复后应重跑「产出下一个决策」的 LLM 轮次，而不是把已经写入 `messages` 的 Thought 再生成一遍；若需重放历史，注意 LLM 非确定性，不要假设相同 prompt 必得相同动作。
- **工程优势与代价**：灵活、能处理开放任务；代价是状态膨胀快（消息历史单调增长）、幂等成本高、可复现性差，通常需要额外的历史压缩/摘要策略。

### 3.3.3 Plan-and-Execute：双层状态，checkpoint 同时承担「恢复」与「计划版本管理」

Plan-and-Execute 把「决策」与「执行」拆开：Planner 产出结构化计划（任务列表或 DAG），Executor 逐个完成任务，若执行反馈表明计划失效则触发 Replan。由此 checkpoint 不再是单一执行链的快照，而是**计划生命周期的记录**。

- **状态结构**：至少三层——① `plan`（任务 ID、依赖、输入、验收条件、`plan_version`）；② `task_results`（按任务 ID 索引的产物/错误）；③ `cursor`（当前执行位置与重试次数）。重规划时保留旧计划血缘用于审计，但执行只认最新版本。
- **落盘策略**：**子任务边界**是自然检查点（一个子任务要么有确定结果，要么有确定错误）；Planner 产出计划后立刻落一次盘，避免「计划已生成但进程崩溃 → 下次重新规划导致计划漂移」。子任务内部若调用 LLM/工具，可再复用 ReAct 级的细粒度快照。
- **interrupt 形态**：在计划审批（执行前由人确认/修改任务）、重规划审批、子任务异常升级处挂起；恢复输入可能是「修改后的计划」，因此挂起点消费的是结构化决策而非单纯文本。
- **恢复要点**：恢复时必须校验 `cursor` 指向的任务与当前 `plan_version` 匹配；若计划已被替换，旧 `task_results` 只能作为上下文证据，不能当作已完成结果直接复用，否则会出现「用旧计划的结果拼新计划」的错配。
- **长期运行形态**：常与持久化任务队列 / 事件溯源结合——每个子任务是一条可重试的 durable 记录，checkpoint 相当于「计划级聚合根快照」，比 ReAct 更适合小时级、天级任务与人工在环流程。

## 3.4 对本项目选型的启示

1. **当前选择是自洽的**：星星助手是固定 Workflow + 局部工具节点 + 澄清 HITL，采用 super-step 全量快照 + `graph_version` + `assistant_message_id` 幂等键，复杂度与可靠性平衡得当。
2. **若演进到 ReAct**（例如让模型自主多轮选工具）：必须补齐①工具调用幂等令牌与结果回收、②`messages` 与工具结果的原子落盘、③迭代/预算计数入 state、④`llm_logs/tool_logs` 裁剪（否则 §2.5 的 P0 风险会随迭代次数线性放大）。
3. **若演进到 Plan-and-Execute**（例如复杂复盘自动生成多步分析计划）：需要在 `ChatState` 之外引入 `plan_version` 与子任务结果表，把检查点粒度从「图节点」上移到「子任务」，并为计划审批新增 `interrupt` 节点。
4. **共性底线不变**：无论哪种模式，业务态与执行态分离、鉴权后按 `thread_id` 隔离、TTL/GC、版本闸门、敏感字段裁剪都是必备项。

---

## 4. 参考文件索引

- 设计：[2026-12-07-chat-pause-resume-checkpointer-design.md](../architecture/2026-12-07-chat-pause-resume-checkpointer-design.md)
- 生产化评估：[01-developer-architecture.md §8.1](star-assistant/01-developer-architecture.md#81-checkpoint-生产化待办2026-12-25-评估)
- Checkpointer 单例：[chat\_checkpointer.py](../../backend/packages/platform/src/stock_platform/chat_checkpointer.py)
- 图拓扑：[graph.py](../../backend/packages/delivery/src/stock_delivery/chat/graph.py)
- 状态定义：[state.py](../../backend/packages/delivery/src/stock_delivery/chat/state.py)
- 运行时恢复：[runtime.py](../../backend/packages/delivery/src/stock_delivery/chat/runtime.py)（`restore_from_state` / `await_clarification` / `persist`）
- API 端点：[chat.py](../../backend/services/api/src/stock_api/routers/chat.py)（API-122 stop、API-123 resume、clarify）
- 业务模型：[models.py](../../backend/packages/platform/src/stock_platform/models.py)（`ChatTurn` / `ChatTurnEvent` / `ChatMessage`）
- 配置：[config.py](../../backend/packages/platform/src/stock_platform/config.py)（`CHAT_CHECKPOINTER_*` / `CHAT_GRAPH_VERSION` / `CHAT_CLARIFY_MAX_ROUNDS`）
