# LangGraph Checkpointer 接入方案：多轮暂停与恢复

> 本文档是一个**研究与方案**，尚未立项。目标：让星星助手的 LangGraph 运行具备「可在任意节点边界暂停、可多次暂停恢复、进程重启后恢复仍有效」的能力。

---

## 0. 需求定义

| 能力 | 含义 | 当前是否支持 |
|---|---|---|
| 单次停止 | 正在跑的 turn 被用户叫停，落库一条「用户已停止对话」的 abort 消息 | ✅（协作式 cancel_event + TurnCancelledError + shield 落库） |
| 多次暂停 / 恢复 | turn 跑到一半暂停 → 稍后恢复 → 还能再暂停 → 再恢复 | ❌（停了就是 abort，不可逆） |
| 进程重启后恢复 | 服务重启时暂停的 turn 能从中断点继续 | ❌（checkpoint 不存在，运行时上下文丢了） |
| 节点级粒度 | 在执行到某个具体节点（如 tool 执行后、answer 输出中）时暂停 | ❌（只在节点边界 cancel，无法中途细粒度） |
| 恢复态 SSE | 恢复执行时 SSE 流要正确衔接、前端能区分「暂停点前已推过的事件」和「恢复后新产生的事件」 | ❌ |

**目标状态**：用户在对话过程中按「暂停」→ 收到 `step` 事件 `kind=turn.paused` → SSE 正常 `done`（状态 `paused`）→ 稍后按「继续」→ SSE 从暂停节点继续推事件 → `done`（状态 `ok`）。暂停/恢复可往返 ≥ 1 次；服务重启后恢复仍有效。

---

## 1. 可行性评估

### 1.1 利好（已有设计天然对齐）

| 利好 | 证据 |
|---|---|
| **LangGraph >= 1.0 已装** | `backend/packages/delivery/pyproject.toml`：`langgraph>=1.0,<2.0` |
| **State 纯 JSON 可序列化** | `ChatState` 是 `TypedDict`，全 `dict/list/str/int/bool`，没有运行时对象（asyncio.Queue、客户端、锁）。这是 checkpointer 能工作的**最大前提** |
| **节点边界清晰、每个节点内检查 cancel** | `_check_cancel()` 在 `runtime.py` 的每个长循环前调用，当前协作式取消机制已跑通 |
| **PostgreSQL 已用** | 项目 DB 就是 PG，`AsyncPostgresSaver` 是天然匹配（用 psycopg 3，与现有 asyncpg 不冲突） |
| **单进程起步** | 入口是单进程 uvicorn（`infra/docker/entrypoint.sh`），起步阶段无需多副本协调 |

### 1.2 障碍（必须解决）

| # | 障碍 | 根因 | 改造量 |
|---|---|---|---|
| 1 | **Graph 每次请求重建 + 闭包依赖** | `build_graph(runtime)` 每次请求新建 graph 实例，节点方法 BoundMethod 捕获了 `ChatRuntime`（含 DB session、LLM client）。checkpointer 恢复时 **graph 会重新调用节点方法，但 runtime 实例不是同一个** | 中：改成图在进程启动时一次性编译并**注入 runtime factory**，每次调用传入 thread_id 关联 checkpoint，节点内部用 factory 构造新 runtime |
| 2 | **persist 节点非幂等** | `runtime.persist()` 每次调用都 `record_tool_call`/`record_llm_call`/`append_message`/`update_turn`（[runtime.py L712-L793](../../../backend/packages/delivery/src/stock_delivery/chat/runtime.py#L712-L793)）。从中间 checkpoint 恢复时 persist 不会被重跑（checkpointer 只跑未完成节点），但**设计上要明确：persist 节点跑过就永远不再跑** | 小：persist 前加一个「done 标记」写回 state 或 DB，恢复时跳过已完成节点——或者**把 persist 分成两段**：pre-persist（写 turn_event/llm_logs/tool_logs）和 final-persist（只做 append_message + update_turn），前者可重复，后者严格一次 |
| 3 | **当前停止是 abort 语义，不是 pause 语义** | stop 端点当前行为是**立即回滚 A 会话 + shield 落库 abort**（[chat.py L763-L797](../../../backend/services/api/src/stock_api/routers/chat.py#L763-L797)）。暂停语义是**不回滚、保持 checkpoint、turn 状态标记为 paused、inflight 释放但保留 turn_id** | 中：新增 `pauseChatTurn` 端点（或给 stop 端点加 `mode=pause|abort` 参数），把当前协作式 cancel 改造成**抛 interrupt / 抛 PausedError**，让 checkpointer 在该点落 checkpoint |
| 4 | **SSE 事件衔接** | 当前 SSE 流是「一请求一流」，恢复时要开**新的 SSE 流**（不能在 HTTP/1.1 跨请求继续同一流）。前端要能识别「哪些 step 事件是暂停前已收过的」——需在 `step.seq` 基础上新增 `checkpoint_id` / `resumed_from` | 中：后端 `done` 事件在 paused 时携带 `checkpoint_id`；前端暂停时存 checkpoint_id；恢复请求把 checkpoint_id 传给后端，后端过滤已推过的 seq 再从恢复点继续推 |
| 5 | **inflight 闸门** | `ChatInflightRegistry` 当前是「有 inflight → 拒绝新 turn」。暂停后要**释放 inflight**（让用户恢复时不算"新 inflight"），但要把 turn_id 登记为「paused 中」防止被 stop 误删或被新建 turn 抢占 | 小：给 inflight registry 加 `pause`/`resume` 方法，内部维护 `paused: set[turn_id]` |
| 6 | **Replay 语义冲突** | 当前 replay 三个模式（deterministic/llm/full）都是「全新跑一遍」，与 checkpoint 恢复（跑未完成节点）是两条路径。需要明确：replay 不影响 checkpoint；checkpoint 恢复是生产路径，replay 是调试路径 | 小：文档化冲突边界，不改 replay 逻辑 |
| 7 | **异步 saver 选型与依赖** | 项目用 asyncpg，但 `langgraph-checkpoint-postgres` 用 psycopg 3。两者并行不冲突，但需要：① 新增 psycopg[binary] 依赖；② 额外建一个 checkpoint schema（LangGraph 自己的表，和本仓业务表分开）；③ 配置 checkpoint DB URI（可复用现有 STOCK_DB_URL 或独立） | 小：新增 `langgraph-checkpoint-postgres` 依赖 + 迁移脚本 |

### 1.3 风险矩阵

| 风险 | 概率 | 影响 | 缓解 |
|---|---|---|---|
| Checkpoint 序列化失败（state 里有不可序列化字段） | 低 | 高（恢复不工作） | 当前 `ChatState` 已纯，建议加 CI 测试：构造完整 state → `json.dumps` 成功 |
| 恢复时依赖注入错误（runtime 闭包问题） | 高 | 高（恢复出来跑挂） | 图改为启动时编译 + runtime factory 注入，用 `configurable={"thread_id": turn_id}` 关联；恢复请求走独立入口重新构造 runtime |
| persist 重复落库 | 低（checkpointer 只跑未完成节点） | 中（脏数据） | persist 前在 state 里加 `_persisted=True`，若已为 True 则跳过；配合 `update_turn` 的 upsert 语义 |
| 多副本部署下 checkpoint 并发冲突 | 低（当前单进程） | 中 | AsyncPostgresSaver 自带乐观锁（version column），升级多副本时天然支持 |
| SSE 事件重复推送导致前端状态混乱 | 中 | 中 | 前端持久化已收事件 seq 集合；恢复请求携带 resume_from_seq，后端从该 seq+1 开始推 |

### 1.4 结论

**可做，风险可控**。最大难点是「闭包依赖 → factory 注入」和「暂停语义 vs 当前 abort 语义融合」，没有原则性 blocker。建议走 **Phase 1 原型验证（MemorySaver + 单节点暂停） → Phase 2 AsyncPostgresSaver + 全链路** 的两阶段路径。

---

## 2. 方案总览

```mermaid
flowchart TB
    subgraph BEFORE["现状：无 checkpointer"]
        BFE[前端 stop 按钮] -->|POST /chat/turns/{id}/stop| BAPI[router: stopChatTurn]
        BAPI -->|置位 cancel_event + task.cancel| BG[graph.ainvoke]
        BG -->|节点内 _check_cancel 抛 TurnCancelledError| BABORT[会话回滚 + shield 落库 abort]
    end

    subgraph AFTER["目标：checkpointer + pause/resume"]
        AFE[前端 暂停/继续 按钮]
        AFE -->|POST /chat/turns/{id}/pause| APAUSE[router: pauseChatTurn]
        APAUSE -->|graph.interrupt 或抛 PausedError| ACP[AsyncPostgresSaver\n写 checkpoint]
        ACP --> ARELEASE[inflight.release（标记 paused）]
        ACP --> ASSETDONE[SSE 推 step.kind=turn.paused + done.status=paused]

        AFE -->|POST /chat/turns/{id}/resume| ARESUME[router: resumeChatTurn]
        ARESUME -->|thread_id=turn_id + checkpoint_id| AGRF[重新 build_graph + ainvoke\n从上次 checkpoint 续跑]
        AGRF -->|graph 跑完| APERSIST[persist 节点]
        APERSIST --> ADONE[SSE 推 done.status=ok/degraded/...]
    end

    ACP -.- AGRF
```

---

## 3. 详细改造点

### 3.1 依赖层

**新增依赖**（`backend/packages/delivery/pyproject.toml`）：

```toml
"langgraph-checkpoint>=2.0,<3.0",
"langgraph-checkpoint-postgres>=2.0,<3.0",
"psycopg[binary]>=3.1,<4",
```

> 注：langgraph-checkpoint 是基础包，langgraph-checkpoint-postgres 是 PG 实现。两者版本号需匹配（同主版本）。psycopg 和现有 asyncpg 并行，不冲突。

**新增配置**（`backend/packages/platform/config.py`）：

```python
chat_checkpointer_enabled: bool = False            # 开关，默认 false 不破坏现状
chat_checkpointer_dsn: str | None = None           # checkpoint 库 URI（可复用 STOCK_DB_URL）
# 若 DSN 为空且 enabled=true，复用 STOCK_DB_URL
```

**DB 侧**：AsyncPostgresSaver 首次启动需执行 `setup()` 建表。选择：
- 在迁移脚本里加一张 checkpoint schema（`stock_chat_checkpoints` 表），或
- 运行时自动建表（saver.setup()）

推荐后者——checkpointer 表归 LangGraph 自己管，和业务表解耦。

### 3.2 Graph 编译与 Checkpointer 注入

**当前**（[graph.py L13-L45](../../../backend/packages/delivery/src/stock_delivery/chat/graph.py#L13-L45)）：

```python
def build_graph(runtime: ChatRuntime) -> Any:
    graph = StateGraph(ChatState)
    graph.add_node("load_context", runtime.load_context)  # ← 闭包捕获 runtime
    ...
    return graph.compile()                                # ← 无 checkpointer
```

**目标**：图在**进程启动时一次性编译**，节点方法改成**接收 runtime_factory + turn_id**，runtime 每次调用时动态构造。

```python
# graph_factory.py（新增文件）
def make_graph(checkpointer: BaseCheckpointSaver | None) -> CompiledStateGraph:
    graph = StateGraph(ChatState)
    # 节点方法从 BoundMethod 改成普通函数，内部通过 runtime_factory 构造 runtime
    graph.add_node("load_context", _mk_node("load_context"))
    graph.add_node("understand", _mk_node("understand"))
    ...
    if checkpointer is not None:
        return graph.compile(checkpointer=checkpointer)
    return graph.compile()

# 节点函数签名：从 config 里取 configurable，定位 runtime
async def _load_context_node(state: ChatState, config: RunnableConfig) -> dict[str, Any]:
    turn_id = config["configurable"]["thread_id"]
    runtime = runtime_registry.get(turn_id)  # 从 registry 拿（pause/resume 时重新构造并注册）
    return await runtime.load_context(state)
```

**但这里有一个现实可行的简化**——不需要这么激进地拆 runtime factory。因为 LangGraph 的 checkpointer **不序列化节点函数本身**（只序列化 state），节点函数还是闭包绑定。恢复时只要**重新构造一个与暂停时"等价"的 runtime 实例**，让 graph 从上次 checkpoint 的 state 继续调用它就行。

更务实的路径：

```python
# 启动时编译一次（全局单例）
_graph: CompiledStateGraph | None = None

def get_graph(runtime: ChatRuntime, checkpointer: BaseCheckpointSaver | None) -> CompiledStateGraph:
    global _graph
    if _graph is None or checkpointer is not None:
        # 每次注入新 runtime（闭包会重建），但 checkpointer 是稳定的
        graph = StateGraph(ChatState)
        graph.add_node("load_context", runtime.load_context)
        graph.add_node("understand", runtime.understand)
        ...
        _graph = graph.compile(checkpointer=checkpointer)
    return _graph
```

> 这里其实 LangGraph checkpointer 的工作方式是：`graph.ainvoke(state, config={"configurable": {"thread_id": xxx}})` —— thread_id 是关联 checkpoint 序列的唯一键。graph 本身可以每次重建，只要 checkpointer 是同一个持久化实例、thread_id 一致，LangGraph 就会自动去加载上次 checkpoint 的 state、从断点继续。
>
> 所以**真正的关键**是：
> 1. checkpointer 实例要持久化（全局单例，进程内常驻）
> 2. 每次调 `graph.ainvoke` 时必须传 `config={"configurable": {"thread_id": turn_id}}`
> 3. 暂停后恢复时，graph 重新 build_graph（新 runtime 闭包），但传同一个 thread_id，LangGraph 就会自动续跑

这个发现意味着**图不需要启动时预编译**，保持现有 `build_graph(runtime)` 模式也可以，只是在 `compile()` 时注入 checkpointer、调用时传 thread_id 即可。这大幅降低改造量。

### 3.3 暂停机制：interrupt() vs 协作式信号

LangGraph 提供两种暂停方式：

| 方式 | 机制 | 恢复方式 | 适用场景 |
|---|---|---|---|
| **`graph.interrupt(state)`** | 在节点内调用，LangGraph 在 checkpoint 后**立即返回**（不跑后续节点），`invoke` 结束但 graph 状态保留 | `graph.ainvoke(Command(resume=value), config=configurable)` —— 可以传用户输入（如澄清） | 需要"用户介入"的场景（澄清审批、参数补全） |
| **抛异常 + checkpointer 自动保存** | 节点内抛自定义异常（如 `PausedError`），LangGraph 的 `store_intermediate_steps` 会在异常发生时自动 checkpoint | 捕获异常后重新 `graph.ainvoke(None, config=configurable)` | 程序式暂停（定时配额到、人工点暂停按钮） |

**本仓场景选第二种（抛异常）**，原因：
- 当前 cancel 链路已经是「节点内检查 → 抛异常 → 外层处理」模式（`TurnCancelledError`），和这个方向一致
- pause 不需要用户额外输入（不像澄清需要用户补字段），只是"停在这里稍后继续"
- `interrupt()` 会改变节点内控制流，对现有 runtime 代码侵入更大

**具体做法**：

1. 在 `ChatRuntime` 里加 `pause_event: asyncio.Event | None = None`（和 `cancel_event` 对称），节点长循环里加 `if self.pause_event.is_set(): raise TurnPausedError()`
2. 在 `graph.py` 里**每个节点的条件边之后**加一个统一的 checkpoint 节点——不，不需要额外节点，checkpointer 会在**每个节点自动 checkpoint**（这是 LangGraph checkpointer 的默认行为）
3. 或者更简单：在 `runtime.py` 现有 `_check_cancel()` 方法旁边加 `_check_pause()`，在长循环、节点入口都检查

```python
class TurnPausedError(Exception):
    """用户主动暂停当前轮次：checkpointer 会自动保存当前状态，恢复时从这里继续。"""

# runtime.py 每个长循环内
async def execute_tools(self, state: ChatState) -> dict[str, Any]:
    for call in plan.calls:
        self._check_pause()    # ← 新增
        self._check_cancel()
        ...
```

**暂停时序**（协作式）：

```
前端点暂停 → 置位 pause_event
→ execute_tools 循环内 _check_pause() → 抛 TurnPausedError
→ LangGraph 自动在该节点完成后 checkpoint（因为抛异常前节点已执行到暂停点，state 已更新）
→ graph.ainvoke 结束，异常冒泡到 router
→ router 捕获 TurnPausedError → 存 checkpoint_id → 释放 inflight（标记 paused）
→ SSE 推 step.kind=turn.paused + done.status=paused + checkpoint_id
```

> ⚠️ 上面关于「抛异常 + checkpointer 自动 checkpoint」的描述需要实测确认——LangGraph 遇到异常时是否确实保存了当前 checkpoint（答案是：是的，因为 checkpointer 在节点**执行后**保存 state，异常发生在节点内部，但如果节点是原子性的、暂停点在节点**执行到一半**，可能 state 还没被 checkpoint 捕获）。
>
> 更稳妥的做法是：在 `_check_pause()` 前让节点先返回已累积的 state，让 graph 到节点边界再下 checkpoint。这意味着**暂停粒度 = 节点粒度**，不能在一个长节点的中途暂停。
>
> 当前 graph 有 8 个节点，最长的节点是 `execute_tools`（循环调多个工具）和 `answer`（调 LLM）。如果接受「在节点完成边界暂停」，实现最简洁；如果要更细粒度，需要把长节点拆成多个子节点。

### 3.4 恢复入口与 SSE 衔接

**新增端点**（API-Catalog 需登记）：

| 端点 | 方法 | 作用 |
|---|---|---|
| `/chat/turns/{turn_id}/pause` | POST | 暂停在途 turn（幂等：已暂停/已终态返回 `already_terminal`） |
| `/chat/turns/{turn_id}/resume` | POST | 从上次 checkpoint 恢复执行（SSE 流） |

**恢复 SSE 流的事件协议**（参考经验 1429436）：

```
# 前端已收到 checkpoint_id（pause 时 done 事件里带）
# 恢复请求 POST /chat/turns/{id}/resume
# 后端：
#  1. 重新 build_graph（新 runtime 闭包），compile 带 checkpointer
#  2. graph.ainvoke(None, config={"configurable": {"thread_id": turn_id, "checkpoint_id": <pause 点>}})
#  3. 这次调用 LangGraph 会从 checkpoint 恢复 state，继续跑未完成节点
#  4. SSE 事件过滤：后端维护 sent_seq 集合，恢复时只推 seq > sent_seq 的 step
meta(status="resuming", from_checkpoint=...)
step(kind=plan.created, seq=10)     # 恢复后新产生的事件
...
done(status=ok)
```

**前端改造**（参考经验 1429436）：

- 暂停状态：存 `checkpoint_id` + `resumed_from_seq`
- 恢复按钮 → `resumeCheckpointSSE(turnId, checkpointId)` → 用**与初次执行同构的事件聚合器**（复用现有 `AssistantRuntime.run()` 事件回调）
- `onPaused` 分支支持二次暂停并提前 return，避免误清理暂停态
- SSE AbortController 单活管理：新流启动前 abort 旧流

### 3.5 数据库层

**AsyncPostgresSaver 表结构**（LangGraph 自建，大致如下，实际以库版本为准）：

```sql
-- 运行时自动 setup()，不归本仓 Alembic 管
CREATE TABLE IF NOT EXISTS checkpoints (
    thread_id TEXT NOT NULL,
    checkpoint_id TEXT NOT NULL,
    checkpoint_ns TEXT NOT NULL DEFAULT '',
    checkpoint_bytes BYTEA NOT NULL,       -- state 序列化（msgpack 或 json）
    metadata_bytes BYTEA,                  -- configurable / checkpoint_ns / version
    created_at TIMESTAMP NOT NULL,
    PRIMARY KEY (thread_id, checkpoint_id, checkpoint_ns)
);
CREATE INDEX IF NOT EXISTS idx_checkpoints_thread
  ON checkpoints (thread_id, created_at DESC);
```

**thread_id 映射**：直接用 `turn_id`（每个 turn 一条 checkpoint 链）。

**清理策略**：checkpoint 表可以和 `chat_turn_event` 一样设 TTL（180 天），由独立清理任务执行。

### 3.6 inflight 闸门

当前 `ChatInflightRegistry`：

```python
# 现有
async def acquire(self, user_id, turn_id): ...   # 注册
async def release(self, user_id, turn_id): ...   # 释放
async def cancel_event(self, turn_id) -> asyncio.Event: ...  # 取/建事件
async def request_cancel(self, turn_id, user_id): ...         # 置位
async def register_task(self, turn_id, task): ...             # task 注册
```

**改造**：

```python
# 新增
async def mark_paused(self, user_id, turn_id): ...   # 从 inflight 移出，加入 paused 集合
async def mark_resuming(self, user_id, turn_id): ...  # 从 paused 移出，重新 acquire

# acquire 时检查：若 turn_id 在 paused 集合，走 mark_resuming 逻辑
# release 时根据 turn_id 当前状态决定：paused → 不释放；completed → 释放
```

同时 `CHAT_MAX_INFLIGHT` 规则要调整：paused 的 turn **不占** inflight 配额，否则用户暂停一个再新建就被拒。

### 3.7 persist 节点幂等性增强

虽然 checkpointer 只跑未完成节点（persist 跑过后就 skip），但为保险：

```python
async def persist(self, state: ChatState) -> dict[str, Any]:
    # 幂等保护：查 DB 是否已存在 assistant_message_id
    existing = await self.repo.get_turn(self.user_id, self.turn_id)
    if existing and existing.get("assistant_message_id"):
        # persist 已执行过，直接返回 state 中的 answer/status
        return {"status": state.get("status"), "answer": state.get("answer")}
    ...  # 原逻辑
```

或者更轻量：在 `ChatState` 里加 `_persisted: bool` 标志，persist 节点入口检查、末尾置 True。checkpointer 恢复时 `_persisted=True` → 跳过。

---

## 4. 实施路径（分阶段）

### Phase 0：最小原型验证（1–2 人日）

**目标**：在一个干净的实验环境里跑通「启动 checkpoint → 暂停 → 恢复 → 继续跑完」。

**不接星星助手主链路**，只写一个独立脚本验证 LangGraph checkpointer 的行为：

```python
# prototype/checkpoint_pause_demo.py
import asyncio
from langgraph.graph import StateGraph, START, END
from langgraph.checkpoint.memory import MemorySaver

class MyState(TypedDict):
    count: int
    paused: bool

def step1(state): return {"count": state["count"] + 1}
def step2(state):
    if state["count"] >= 2 and not state.get("paused"):
        raise RuntimeError("USER_PAUSE")  # pause 点
    return {"count": state["count"] + 1}
def step3(state): return {"count": state["count"] + 1}

async def main():
    saver = MemorySaver()
    graph = StateGraph(MyState)
    graph.add_node("step1", step1)
    graph.add_node("step2", step2)
    graph.add_node("step3", step3)
    graph.add_edge(START, "step1")
    graph.add_edge("step1", "step2")
    graph.add_edge("step2", "step3")
    graph.add_edge("step3", END)
    compiled = graph.compile(checkpointer=saver)

    cfg = {"configurable": {"thread_id": "t1"}}
    try:
        await compiled.ainvoke({"count": 0}, cfg)
    except RuntimeError as e:
        print("PAUSED after step2, state count=", end="")
        s = await compiled.get_state(cfg)
        print(s.values)
        # 恢复：set paused=True
        await compiled.aupdate_state(cfg, {"paused": True})
        final = await compiled.ainvoke(None, cfg)
        print("FINAL:", final)
```

**要验证的关键行为**：
1. 抛异常后 checkpointer 是否真的保存了 state（`get_state(cfg)` 能不能读到）
2. 恢复时 `ainvoke(None, cfg)` 是从 step2 继续还是从头跑
3. `aupdate_state` 能不能在恢复前改 state（比如 set paused flag）
4. 用 AsyncPostgresSaver 替换 MemorySaver 后行为一致吗
5. 用 `graph.astream_events` 流式执行时 checkpoint 行为一致吗

**验收标准**：上面 5 条全过。有任何一条不过，先解决再进 Phase 1。

### Phase 1：核心链路接入（4–6 人日）

| 任务 | 产出 |
|---|---|
| 依赖 + 配置 + DB | langgraph-checkpoint-postgres 装包、config 加开关、AsyncPostgresSaver 单例初始化 |
| Graph compile 改造 | `build_graph(runtime)` → `build_graph(runtime, checkpointer)`；调用时加 `config={"configurable": {"thread_id": turn_id}}` |
| 暂停机制 | `TurnPausedError` + `_check_pause()` + pause 端点 |
| inflight 改造 | ChatInflightRegistry 加 pause/resume 方法 |
| persist 幂等 | 加 `_persisted` flag |
| Phase 1 测试 | 单测：暂停点 checkpoint 存在 → 恢复继续跑 → persist 只执行一次 |

### Phase 2：SSE + 前端（3–5 人日）

| 任务 | 产出 |
|---|---|
| resume 端点 + SSE | 复用 `_stream_live_turn` 逻辑，加 `resume_from_seq` 过滤 |
| SSE 事件协议 | pause done 事件带 `checkpoint_id`；resume meta 事件带 `from_checkpoint` |
| 前端暂停按钮 | 暂停态 UI、checkpoint_id 存 state |
| 前端恢复按钮 | `resumeCheckpointSSE` 消费流、事件复用、AbortController 单活 |
| 前端二次暂停 | onPaused 分支提前 return |

### Phase 3：打磨 + 清理（2–3 人日）

| 任务 | 产出 |
|---|---|
| checkpoint TTL 清理 | 独立清理任务，与 chat_turn_event 对齐 |
| 错误码 | 新增 `TURN_ALREADY_PAUSED` / `TURN_NOT_PAUSED` / `CHECKPOINT_NOT_FOUND` |
| replay 边界文档化 | checkpoint 恢复 ≠ replay；两者互不干扰 |
| 多副本验证 | 进程重启后恢复有效（AsyncPostgresSaver）；多副本 checkpoint 乐观锁正常 |

---

## 5. 关键开放问题（Phase 0 必须回答）

| # | 问题 | 影响 | 验证方式 |
|---|---|---|---|
| Q1 | **抛异常 + checkpointer 是否自动保存最后一个完成节点的 checkpoint？** | 决定 Phase 1 暂停机制设计（抛异常 vs interrupt） | Phase 0 原型，step2 内抛异常后 `get_state()` 读不到 state 就说明不行 |
| Q2 | **`graph.ainvoke(None, cfg)` 恢复时，会不会重新执行已经 checkpoint 过的节点？** | 决定 persist 幂等性强度要求 | Phase 0 原型，加计数器 step 里打印，看恢复后 step1/step2 是否重复打印 |
| Q3 | **如果 pause 点在 `execute_tools` 循环中（已经调了 2 个工具，要调第 3 个前暂停），checkpoint 里 state.results 是只含 2 个工具结果还是空？** | 决定暂停粒度 | Phase 0 原型，在 step2 模拟循环，抛异常前手动 `state["count"] = 2`，看恢复时 count 是不是 2 |
| Q4 | **`graph.compile(checkpointer=saver)` + 每次新建闭包 runtime，恢复时节点方法里的 `self.repo` / `self.cancel_event` 是新的 runtime 实例，还是旧的？** | 决定是否需要 factory 模式 | Phase 0 原型，runtime 类实例化两次，checkpoint 恢复时打印 id |
| Q5 | **AsyncPostgresSaver 和现有 asyncpg 连接池会不会有 DB 连接数竞争？** | 决定 checkpoint DSN 是复用还是独立 | Phase 0 原型，同时开 asyncpg 连接池和 AsyncPostgresSaver，看 pg_stat_activity |

---

## 6. 不在本次范围内

- **真正的 HITL（人类在环）审批**：interrupt() + Command(resume=...) 模式，用于"破坏性操作需人工确认"。本仓当前工具全只读，不需要。
- **RAG / 跨会话记忆**：checkpointer 只管单会话执行状态，不管知识检索。
- **多副本分布式锁**：AsyncPostgresSaver 自带乐观锁（version column），升级多副本时天然支持，Phase 1 先单进程。
- **replay 模式改造**：replay 是"全新跑一遍"，和 checkpoint 恢复互不干扰。

---

## 附：代码锚点速查

| 位置 | 文件（相对 docs/guide/star-assistant/） | 说明 |
|---|---|---|
| graph 编译 | `../../../backend/packages/delivery/src/stock_delivery/chat/graph.py#L13-L45` | 每次请求新建 graph，无 checkpointer |
| ChatState | `../../../backend/packages/delivery/src/stock_delivery/chat/state.py#L8-L18` | 纯 TypedDict，可序列化 |
| ChatRuntime 构造 | `../../../backend/packages/delivery/src/stock_delivery/chat/runtime.py#L74-L115` | 闭包捕获所有运行时依赖 |
| persist 节点 | `../../../backend/packages/delivery/src/stock_delivery/chat/runtime.py#L712-L793` | 非幂等，需加保护 |
| cancel_persist | `../../../backend/packages/delivery/src/stock_delivery/chat/runtime.py#L795+` | abort 路径落库 |
| build_graph 调用 | `../../../backend/services/api/src/stock_api/routers/chat.py#L626-L628` | `ainvoke` 不传 config |
| SSE 流式执行 | `../../../backend/services/api/src/stock_api/routers/chat.py#L652-L804` | cancel 链路上游 |
| inflight registry | `../../../backend/packages/platform/src/stock_platform/chat_inflight.py` | 当前只有 acquire/release/cancel |
| stop 端点 API-122 | `../../../backend/services/api/src/stock_api/routers/chat.py#L263-L283` | 当前 abort 语义 |
| 依赖 | `../../../backend/packages/delivery/pyproject.toml` | langgraph>=1.0 |
| DB 驱动 | `../../../backend/packages/platform/pyproject.toml` | asyncpg>=0.30 |
| 单进程入口 | `../../../infra/docker/entrypoint.sh` | uvicorn 无 workers |
