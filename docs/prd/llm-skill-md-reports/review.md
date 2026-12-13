# 设计评审：LLM 驱动的可定制报告（月报/年报）

> 评审对象：`docs/prd/llm-skill-md-reports/spec.md` + `tasks.md`（2026-12-13 版）
> 评审方式：独立交叉评审。关键事实均回到代码核对，不采信文档自洽。
> 评审边界：只读，不改设计/不改生产代码。问题由设计者修订，人工签署结论。

## 结论

**第 1 轮 REQUEST_CHANGES → 第 2 轮 APPROVE（r2，2026-12-13）**

第 1 轮提出 3 个 P0（2 个可触发数据丢失/串线）。设计者按全部推荐解法修订 spec/tasks（r2），人工已签署；第 2 轮逐项复核，问题全部关闭，可进入实现（实现证据仍按 AC/TR 验收）。

## 问题清单

| 编号 | 级别 | 定位 | 反例 / 证据 | 影响 | 建议 |
|---|---|---|---|---|---|
| P0-1 | P0 | spec L40/L43、L108；tasks Task2 L26-27；AC-18 | `models.py:421` `UniqueConstraint("user_id", name="uq_chat_conversation_user")`——每用户仅一条会话；`repositories/chat.py:96-115` `get_or_create_conversation(user_id)`、`get_conversation(user_id)` 均只按 `user_id` 查询 | 设计的“新增 kind 列、每用户再加一个 report 会话”**直接违反唯一约束**，插入即报错；即便放开，聊天侧 `get_or_create_conversation` 会命中这条 report 会话，把后续聊天写进报告会话（会话串线） | 迁移 0020 的唯一约束改为 `(user_id, kind)`（drop/recreate）；`get_or_create_conversation`/`get_conversation` 增加 `kind='chat'` 默认过滤；报告用独立 `get_or_create_report_conversation(user_id, kind='report')` |
| P0-2 | P0 | spec L40/L43、NFR-1；tasks Task2 | `repositories/chat.py:518-528` `delete_conversation` 用 `where user_id==user_id` 删除该用户**全部**会话，FK cascade 清 message/turn/tool_call/event；`reset_conversation:530+` 软删该用户**全部** message；入口 `routers/chat.py:657 DELETE /chat/conversation`（API-115“清空对话”） | **用户生成报告后，在「问答历史」点清除 → 报告正文与执行 trace 被物理删除**，`review.report` 行残留成 dangling turn_id：`GET /reports/{id}` 无正文、`load_report` 失效、详情执行过程空白。属不可逆数据丢失 | `delete_conversation`/`reset_conversation`/`increment_turn_count` 全部加 `kind='chat'` 过滤；报告会话不参与清空；补回归“清空聊天后报告仍可读” |
| P0-3 | P0 | AC-18 L241-247、tasks TR-2.4；Task12 L187 | chat 是**单会话**模型：`GET /chat/conversation`（chat.py:441）、`DELETE /chat/conversation`（657），**不存在** `GET /chat/conversations`；前端 `ChatHistory.tsx:35/146` 用 `ChatConversationOut`（单会话+messages），非会话列表 | AC-18 与测试 `test_report_conversation_excluded_from_chat_history` 基于“会话列表过滤”，**在真实接口/前端模型下无法执行**，验收不可落地 | AC-18 改为“报告 turn 不出现在 `GET /chat/conversation` 返回的 messages 中”；隔离靠 P0-1 的 kind 方案；测试断言改到该接口 |
| P1-4 | P1 | AC-4 L157、FR-2.4 L59（`data_as_of=该期最后交易日`） | 反例：2026-11-15 生成 2026-11 月报，该期最后交易日=11-28（未来），但指标/净值只到 11-14 | 期中生成时 `data_as_of` 指向未来/不存在的数据，口径错误、前端“数据截止日”失真 | `data_as_of = min(该期最后交易日, 已同步最新交易日)` 或取该期 nav 最新日期；AC-4 断言改为“≤该期最后交易日且为已有交易日” |
| P1-5 | P1 | FR-4.2/4.3 L72-73；AC-10/AC-11；Task11 | 反例：11-28 16:30 触发但 bars 未同步；tick 在 12-01 运行，“今天是否 11 月最后交易日”恒 false → 宽限重试永不成立；AC-11 却要求 3 天内重试 | 行情晚到时自动月报**系统性漏生成**；触发条件与宽限逻辑自相矛盾 | 调度改为评估“上一个已结束 period 的最后交易日 T；若 now∈[T 16:30, T+宽限] 且该期 bars 已同步且无 auto 报告→入队”，不依赖“今天是最后交易日” |
| P1-6 | P1 | FR-4.4、Task11、NFR-5 | worker 为多副本消费（`stock_worker.runner`）；“先查无 auto 再入队”存在 TOCTOU；单飞 scope `{user}:report:{type}:{period}` 未区分 trigger，auto 与 manual 互相阻塞 | 多副本重复入队 / manual 重生成被 auto 误挡，自动报告不稳定 | DB 部分唯一索引 `unique(user_id,type,period) where trigger='auto' and status<>'failed'` 硬去重；先 `insert on conflict do nothing` 占位再入队；单飞 scope 区分 trigger |
| P1-7 | P1 | FR-5.1 L79、AC-7、NFR-4 | 月报正文约 5–15KB Markdown，作为工具结果进 LLM context；对比上月+上年会叠加挤爆上下文 | 对比总结质量下降/被截断，成本不可控 | 定义 `max_content_chars`（如 8000）与超限摘要回落（返回关键指标摘要而非全文）；NFR-4 增加“工具结果字符预算” |
| P1-8 | P1 | AC-8 L185-191、Task6 | `chat/tools/planner.py:48-78 INTENT_ROUTES` 无 report/compare 意图；`stock_contracts/chat/catalog.py` 无对应 intent/capability；Task6 仅提 `BUILTIN_SPECS`+legacy 路径 | 聊天问“对比上月月报”在 LLM 不可用走规则兜底时**不会触发** `load_report` | Task3/6 明确新增 Intent（或复用）+ `INTENT_ROUTES` 映射 + catalog capability；补规则兜底测试 |
| P2-9 | P2 | Task8 有界 ≤8 步 | `chat/tools/executor.py:33` `max_calls_per_turn: int = 6` | 报告 plan 若 >6 次调用被 `TURN_BUDGET_EXCEEDED` 截断，与“≤8 步”不一致 | 报告用独立 executor/配置步数上限（settings）；与 spec 对齐 |
| P2-10 | P2 | Task9 L138“先调 rebuild-period” | `stock_worker/handlers.py:135-137` 调 `rebuild_period_job(queue,session,job,clock,market_data)`，入参是 `job`；内部用 `rebuild_rounds_for_user`/`build_assets` | 直接“复用 job handler”会把 report job 当 rebuild job 解析，语义错 | 抽取 `build_period(user_id, period, ...)` 编排函数，job 与 report 共用；Task9 写明抽取点 |
| P2-11 | P2 | AC-17“执行过程可见”、FR-2.4 | `chat_turn_event` 注释“180 天 TTL”+`delete_events_before` | 报告永久保留但执行 trace 180 天后消失，AC-17 对老报告不可满足 | 明确 TTL：report turn 的 event 不参与清理（按 kind 排除），或 AC-17 标注“近 180 天可查” |
| P2-12 | P2 | FR-2.4 status、Task8 persist | `chat_turn.status` 默认 `"ok"`（models.py:505）、`chat_message.status` 默认 `ok`；报告要 `pending/running/succeeded/failed` | 同一 turn 两处状态口径不一致，回放/详情可能矛盾 | 报告状态只认 `review.report`；persist 时显式映射 chat_turn/chat_message 状态；文档化 |
| P2-13 | P2 | Task1 L10“在 §6 标注” | API-Catalog 引用 API-042 的位置：L99(§1)、L963(§6)、L1104(§13 D2，含 Content-Disposition 验收)；L465 为 API-039 详情段 | 只改 §6 会残留 §1/§13 与前端引用，`api-check`/文档不一致 | Task1 明确同时改 §1/§4 详情/§6/§13；grep 前端 `reports/.*download` |
| P2-14 | P2 | Task1 L12 vs AC-6 L173 | AC-6 要求跨租户复用 `NOT_FOUND`，Task1 却新增 `REPORT_NOT_FOUND` | 错误码口径二义 | 跨租户复用 `NOT_FOUND`；仅“报告存在但未完成”用 `REPORT_NOT_READY`；删除 `REPORT_NOT_FOUND` |
| P2-15 | P2 | NFR-8 L103“≤60s（含 rebuild）” | 大账户 rebuild 本身可能 >60s | 写成门禁会假红 | 改为“rebuild ≤ 现有 API-083 同量级；report 编排额外 ≤30s”，标注目标非硬门禁 |
| P2-16 | P2 | Task12 L187“复用 ChatHistory”、AC-5 | `ChatHistory.tsx` 是整页（标题/清除按钮/空态）；可复用的是 `assistant/timeline.tsx:127 TimelineList`；AC-5 默认列表无分页 | 报告详情嵌整页会带无关 UI；period 增多后列表响应无限增长 | 只复用 `TimelineList`+trace hook；列表加 `limit`/按最近 N 个 period |
| P2-17 | P2 | FR-1.5、Task8 L123“快照写入薄表” | 仅存 `skill_hash` 无法还原旧报告当时的指令全文 | 审计断裂，“数字来自哪次取数”不可复核 | thin 表增 `skill_content`（或独立快照表），存全文而非仅 hash |

## 处置（第 2 轮复核，2026-12-13）

| 编号 | 状态 | 修订落点 |
|---|---|---|
| P0-1 | 已修订 | spec 架构决策：唯一约束改 `(user_id, kind)`；`ChatRepository` 的 get_or_create/get_conversation/delete/reset/increment 全部 `kind='chat'` 限定；tasks Task2 同步 |
| P0-2 | 已修订 | 同上；新增 **AC-19 清空对话不删除报告** + TR-2.5 + Task14 回归 |
| P0-3 | 已修订 | AC-18 改为 `GET /chat/conversation` 的 messages 不含 report turn；测试名改 `test_report_turn_excluded_from_chat_conversation` |
| P1-4 | 已修订 | FR-2.4/AC-4：`data_as_of = min(期末最后交易日, 最新可用交易日)` |
| P1-5 | 已修订 | FR-4.2/4.3 + AC-10/AC-11 + Task11：改为“评估上一个已结束 period”，窗口可跨月 |
| P1-6 | 已修订 | FR-4.4/NFR-5 + Task2/11：部分唯一索引 `(user,type,period) where auto and <>failed` + `on conflict do nothing`；单飞 scope 含 trigger |
| P1-7 | 已修订 | FR-5.1 + TR-6.5：`max_content_chars`（默认 8000）超限摘要回落 |
| P1-8 | 已修订 | FR-5.3 + Task6：新增 Intent/`INTENT_ROUTES`/catalog capability + TR-6.4 兜底路由测试 |
| P2-9 | 已修订 | FR-2.2/NFR-4/Task8：独立 ToolExecutor，步数上限 8 |
| P2-10 | 已修订 | FR-2.2/Task9：抽取 `build_period(...)` 共用，禁止把 report job 当 rebuild job |
| P2-11 | 已修订 | AC-17：report turn 的 event 不参与 180 天 TTL |
| P2-12 | 已修订 | FR-2.4/Task8：报告状态以薄表为准，chat_turn.status 映射 running/failed/ok |
| P2-13 | 已修订 | Task1：明确同步改 §1/§4 详情/§6/§13 并 grep 前端 |
| P2-14 | 已修订 | Task1/Q3：复用 `NOT_FOUND`，仅未完成用 `REPORT_NOT_READY`，不新增 `REPORT_NOT_FOUND` |
| P2-15 | 已修订 | NFR-8：rebuild 同 API-083 量级，编排额外 ≤30s（目标非门禁） |
| P2-16 | 已修订 | FR-3.1/Task12：列表加 `limit`/最近 N period；只复用 `TimelineList`，不整页复用 ChatHistory |
| P2-17 | 已修订 | FR-1.5/FR-2.4/Task2：薄表增 `skill_content` 全文快照 |

## 批准（2026-12-13 已签署）

1. 数据模型路线：接受“复用 chat 表 + `kind` 隔离（改唯一约束、读写/清空按 kind 限定）”。✅ 接受。
2. 口径：`data_as_of` 采用“该期已同步最新交易日”。✅ 按 P1-4 推荐解法。
3. 自动触发：跨月宽限重试 + 部分唯一索引硬去重 + scope 含 trigger。✅ 按推荐解法。
4. trace 保留：report turn 的 event 不参与 180 天 TTL，随报告长期保留。✅ 接受。
5. 签署人：用户（2026-12-13），意见“问题清单都按推荐解法”。

## Review History

- 2026-12-13 第 1 轮：结论 REQUEST_CHANGES。提出 P0×3、P1×5、P2×9。关键证据：单会话唯一约束（models.py:421）、清空对话全量删除（chat.py:518-528 / 657）、无 `GET /chat/conversations`（仅单数接口）、INTENT_ROUTES 无报告意图、ToolExecutor 上限 6、rebuild job handler 签名、chat_turn_event 180 天 TTL。待修订后复评。
- 2026-12-13 第 2 轮：结论 **APPROVE**。人工已签署“全部按推荐解法”。逐项复核 17 个问题均已在 spec/tasks（r2）落地：P0 隔离方案（kind + 唯一约束 + 清空排除）、AC-18/AC-19 可执行、`data_as_of` 口径、跨期调度 + 硬去重、工具字符预算、planner 意图、独立 executor、`build_period` 抽取、trace TTL 豁免、状态映射、API-042 移除面、错误码收敛、性能目标、前端复用粒度、`skill_content` 快照。设计可进入实现；实现期按各 AC/TR 取证验收。
