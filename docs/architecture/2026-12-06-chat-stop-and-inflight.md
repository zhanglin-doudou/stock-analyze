# 停止对话 + 问答记录可见 + CHAT_MAX_INFLIGHT（设计 v0.1）

> 状态：**已交付（2026-12-06，v0.2 停止状态收敛为 abort）**；§6 四项决策采用推荐方案（真取消后端 / 单进程内存 in-flight / 停止说明文本 / 只加 `ChatStatus.ABORT`）。门禁：`api-check` ✅、`lint` ✅、`typecheck` ✅；后端 chat 相关 44 测试全绿（含 stop/inflight/abort 可见 14 条），前端 assistant 6 测试全绿。
> 关联：[智能分析助手设计](2026-11-20-intelligent-assistant-design.md)（§限流写了「每用户 1 在途」但未落地）、[工具平台重构](2026-11-21-tool-platform-refactor.md)（§限流提到 `CHAT_MAX_INFLIGHT=1`）。

## 0. 一句话

给星星助手加「停止」按钮（真正取消后端执行并释放资源）、让被停止的轮次在「问答历史」可见，并落地 `CHAT_MAX_INFLIGHT` 每用户在途并发闸门（默认 1）。

## 1. 现状盘点（代码事实）

| 维度 | 现状 | 出处 |
|---|---|---|
| 发消息 | `POST /chat/sessions/{id}/messages`，支持 SSE / JSON；先过 `chat_rpm`(3/min) + `chat_daily_turns`(50/day) 限流，再建 turn 跑图 | [chat.py L94-L237](../backend/services/api/src/stock_api/routers/chat.py#L94-L237) |
| 单轮执行 | JSON 模式 `_run_turn` 同步 `await graph.ainvoke`；SSE 模式 `_stream_live_turn` 把图放进 `asyncio.create_task`，步骤事件实时推，answer 在图跑完后分片吐 | [chat.py L532-L694](../backend/services/api/src/stock_api/routers/chat.py#L532-L694) |
| 停止能力 | **无**。无 stop/cancel 端点；无运行中 turn 注册表；前端无停止按钮 | — |
| in-flight 闸门 | **无**。`CHAT_MAX_INFLIGHT` 在设计文档写了但 [config.py](../backend/packages/platform/src/stock_platform/config.py) 无字段、代码无引用 | — |
| 断流后果 | 客户端 abort → graph task 被 cancel → 不跑 `persist` → turn 永远 `status=running`、assistant message 不落库 → 历史里消失或显示「无回答」 | [runtime.persist()](../backend/packages/delivery/src/stock_delivery/chat/runtime.py#L693) |
| 前端 abort | adapter 的 `run` 收 `abortSignal`；catch 里 `yield update("> ⚠ …")` 会**覆盖**已收到的 partial 文本 | [AssistantRuntime.tsx L150-L157](../frontend/apps/web/src/assistant/AssistantRuntime.tsx#L150-L157) |
| 历史页 | `pages/ChatHistory.tsx` 已存在且已路由（数据菜单「问答历史」/ 悬浮窗 header 入口）；按 turn 聚合，`statusLabel` 只识别 ok/blocked/needs_clarification，其余归「已降级」 | [ChatHistory.tsx L60-L70](../frontend/apps/web/src/pages/ChatHistory.tsx#L60-L70) |
| ChatStatus | 只有 `ok/degraded/blocked/needs_clarification/error`，无 abort/stopped；列是 `text` 免迁移加新值 | [enums.py L8-L14](../backend/packages/contracts/src/stock_contracts/chat/enums.py#L8-L14) |
| 部署形态 | entrypoint 单进程 uvicorn；生产可多副本（DEPLOYMENT 写 ≥2），每副本独立进程 | [entrypoint.sh](../infra/docker/entrypoint.sh) |

## 2. 目标

- **G1 停止**：运行中可点停止；后端真正取消 graph、释放 DB 连接与 in-flight 槽；停止动作幂等。
- **G2 记录可见**：被停止的轮次落库为终态，在「问答历史」可见并标注「已停止」。
- **G3 in-flight**：`CHAT_MAX_INFLIGHT`（默认 1）生效；超限返回 429 + `Retry-After`；完成/停止/异常均释放槽。

## 3. 非目标（本期不做）

- **不做跨副本强一致 in-flight**：本期用单进程内存注册表；生产多副本时退化为「同一副本内 1 在途」。若需跨副本强一致，另开任务做 DB 计数表。
- **不做真正逐 token 流式**：当前 answer 是图跑完后分片，保持现状（停止时可能还没生成 answer 文本）。
- **不接 `LLM_MAX_CONCURRENCY` 出站并发闸门**：那是另一个任务（保护 LLM 供应商 + 缩短连接持有时间）。
- 不清理历史遗留的僵尸 `running` turn（进程崩溃留下的）；用户重发不受阻（内存注册表为空即放行）。

## 4. 后端改动清单

### 4.1 运行中 turn 注册表（in-process，单例）

新建 `stock_platform/chat_inflight.py`：`ChatInflightRegistry`（进程级单例，挂到 `state.chat_inflight`）。

```text
dict[user_id -> set[turn_id]]                # 每用户在途 turn 集合
dict[turn_id -> {task, cancel_event, lock}]  # turn 元数据
```

方法：
- `acquire(user_id, turn_id, max) -> bool`：`asyncio.Lock` 保护下，若 `len(inflight[user]) >= max` 返回 False，否则登记 turn_id 返回 True。
- `register_task(turn_id, task)`：绑定后台执行 task（SSE 模式），stop 时 `task.cancel()` 加速中断。
- `cancel_event(turn_id) -> Event | None`：取该 turn 的取消事件，传给 runtime 做节点边界协作式检查。
- `request_cancel(turn_id, user_id) -> bool`：校验归属后置位 `cancel_event` + `task.cancel()`；不在途/非本人/已取消返回 False（幂等）。
- `release(user_id, turn_id)`：从两个 dict 移除（`finally` 必调）。

> 进程重启后内存丢失，DB 里可能残留 `running` turn。不阻断新请求（acquire 看内存不看 DB）；残留 turn 在历史页显示为「进行中」是已知可接受的小瑕疵（§6 待确认是否要启动时清理）。

### 4.2 停止端点 API-122

`POST /chat/turns/{turn_id}/stop`，`operation_id="stopChatTurn"`。

- 鉴权/不泄露：`request_cancel(turn_id, user_id)` 内部校验归属；不存在 / 非本人 / 已结束 / 已停止一律返回 200 `already_terminal`，绝不返回 404（404 会区分「你的已结束 turn」与「他人/不存在」，造成存在性侧信道；统一 200 更安全，符合铁律 #7 不泄露意图）。
- 命中：`request_cancel` → 200 `{ "status": "cancelled", "already_terminal": false }`。
- 未命中（已完成/已停止/本进程无此 turn）：200 `{ "status": "already_terminal", "already_terminal": true }`（幂等，不 404）。
- 契约先行：API-Catalog §1 + §6 → `make api-snapshot` → `make api-check` → 写 router → `make sdk`。

### 4.3 发消息端点接入 acquire / release

在 [chat.py send_message](../backend/services/api/src/stock_api/routers/chat.py#L94)：

1. 限流通过后、建 turn 前：`acquire(user_id, turn_id, settings.chat_max_inflight)` → 失败抛 `ApiError(ErrorCode.CHAT_TURN_IN_PROGRESS, headers={"Retry-After": "5"})`（HTTP 429）。
2. 建 turn 后、执行图前：`register(turn_id, task, cancel_event)`。
3. `_run_turn` / `_stream_live_turn` 的 `finally`：`release(user_id, turn_id)`（异常也释放，防槽泄漏）。
4. cancel 后走「取消持久化」（§4.4）而非正常 persist。

### 4.4 取消检测与取消持久化

- `ChatRuntime` 增加 `cancel_event: threading.Event | asyncio.Event`（注入）；在节点 await 边界检查，命中则抛内部 `TurnCancelled`（不暴露给用户）。
  - 简单实现：在 `load_context / understand / execute_tools / compose / answer / validate` 入口各检查一次（粒度足够：LLM 调用和工具执行是主要耗时点）。
- 捕获 `TurnCancelled` → 走轻量 persist：
  - 写 assistant `chat_message`：content = 「用户已停止对话」；`status=abort`。
  - `update_turn`：`status=abort`，`degrade_reason=null`，记录 `latency_ms`。
  - 已收集的 tool/llm 日志照常落库（已在 `_tool_logs`/`_llm_logs` 内存），保证 trace 可见。
- 新增枚举：`ChatStatus.ABORT = "abort"`；不新增 `DegradeReason`（停止不是降级）。

### 4.5 配置与错误码

- [config.py](../backend/packages/platform/src/stock_platform/config.py) 加 `chat_max_inflight: int = 1`（env `CHAT_MAX_INFLIGHT`，`ge=1`）；同步 `.env.example`。
- [errors.py](../backend/packages/contracts/src/stock_contracts/errors.py) 加 `CHAT_TURN_IN_PROGRESS`，API-Catalog §3 登记：429 / user_message「已有对话在进行中」/ what_to_do「等待当前对话结束，或点击停止后再发」/ retryable=true。

### 4.6 测试

- 单元：registry acquire/release/超限/cancel 幂等。
- API（`STOCK_DB_PORT=5433`）：
  - stop happy：运行中 turn 停止 → 200 cancelled（停止动作）+ turn 落库 `abort` + 槽释放。
  - stop 跨账号 / 不存在 / 已完成 → 一律 200 already_terminal（不泄露存在性）。
  - in-flight：同用户连发第二条 → 429 `CHAT_TURN_IN_PROGRESS` + Retry-After；停止后再发 → 200。
  - 记录可见：`GET /chat/conversation` 能返回 `abort` turn，assistant message 内容为「用户已停止对话」。
  - 异常释放：turn 执行抛错 → 槽释放（不锁死用户）。

## 5. 前端改动清单

### 5.1 停止按钮

- [AssistantRuntime.tsx](../frontend/apps/web/src/assistant/AssistantRuntime.tsx) 的 `PromptComposer`：运行中用 `ThreadPrimitive.If running` 把「发送」换成「停止」按钮，点击：
  1. 调 `api.chat.stopTurn(currentTurnId)`（后端协作式取消 + 落库）。
  2. **不**立即中断 SSE 拉流：等后端推 `done(status=abort, answer=用户已停止对话)`，由 adapter 落定消息——保证「流输出」与「历史记录」同源。按钮在请求期间显示「停止中…」。
  3. 兜底：拿不到 `turn_id` 或 stopTurn 失败时才 `aui.composer.cancel()` 本地中断；后端断流后仍会在独立任务落库。
- `currentTurnId`：adapter 在 SSE `meta` 事件里拿到 `turn_id` 并存到 ref；停止按钮读该 ref。
- adapter catch 改为：abort 时**保留**已收到的 `text`，末尾追加「用户已停止对话」，并把消息状态置为 `incomplete/cancelled`（assistant-ui 的「已中止」），不再用错误文案覆盖 partial。

### 5.2 问答记录可见

- [ChatHistory.tsx](../frontend/apps/web/src/pages/ChatHistory.tsx) `statusLabel`/`statusClass` 加 `abort` → 红色标签「已停止」；确认 `buildTurns` 不过滤该状态。
- 对话气泡：assistant 消息 status 为 `incomplete/cancelled` 时，在时间戳旁显示红色「已停止」徽标（[AssistantRuntime.tsx](../frontend/apps/web/src/assistant/AssistantRuntime.tsx) `MessageStoppedBadge`）。

### 5.3 api-client

- `make sdk` 生成 `stopChatTurn` 类型；若 openapi-typescript 未生成方法，则在 `packages/api-client/src` 手写 `api.chat.stopTurn(turnId)`（POST，带 Bearer）。

## 6. 待人工决策（开发前必须落定）

1. **停止语义**：真取消后端 graph（释放连接 + 落库 abort）vs 仅前端断流（后端跑完落库正常完成）？
   - 结论：**真取消**。否则「停止」和 CHAT_MAX_INFLIGHT 冲突——断流后槽不释放，用户被锁死到图跑完。
2. **in-flight 跨副本**：单进程内存注册表（本期，多副本弱一致）vs DB 计数表（强一致，加迁移 + 每次发消息多一次 DB 往返）？
   - 结论：**单进程内存**，文档标注多副本限制；后续按需升级。
3. **取消时落库内容**：统一下发「用户已停止对话」vs 让前端把已收到的 partial 文本回传后端保存？
   - 结论：**统一下发**（后端是唯一可信来源，实现简单）；前端本地已有 partial 时会保留并追加停止说明。
4. **停止的状态取值**：`ChatStatus.ABORT = "abort"`（message/turn 落库值）vs 新增 `DegradeReason.USER_STOPPED`？
   - 结论：**只用 `ChatStatus.ABORT`**，`degrade_reason` 留空（停止不是降级）。前端 assistant-ui 侧映射为 `incomplete/cancelled`（其枚举无 abort），据此刻画「已中止」。
5. **僵尸 running turn 清理**：进程崩溃残留的 running turn，启动时要不要扫一遍标成 abort/error？
   - 倾向：**本期不做**（影响小，可观测即可）。

## 7. 验收

- 手动：发一条慢问题 → 点停止 → 按钮变回发送、历史页出现「已停止」轮次、可立即再发新问题。
- 门禁：`make lint && make typecheck && make api-check && make sdk`；`STOCK_DB_PORT=5433 make test-p2` + chat 定向测试；前端 `pnpm -r test`。
