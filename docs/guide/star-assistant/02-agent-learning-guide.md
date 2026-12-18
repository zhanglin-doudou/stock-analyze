# 从零做一个 Agent：以「星星助手」为例

> 读者：想入门 Agent 开发的工程师。你可能会用大模型 API，但没亲手搭过一个「能干活、不出错、可上线」的问答助手。
>
> 方法：不讲抽象概念，直接拿本仓的 **星星助手** 当样板，一步步拆给你看——**先想什么、后想什么、每一步在代码里长什么样**。代码锚点可点击（项目相对路径 `../../../...#Lx-Ly`），建议边读边跳转。
>
> 前置阅读：[面向开发者的架构说明](01-developer-architecture.md)（本文的「事实底稿」，所有机制细节以那篇为准）。

---

## 0. 先达成一个共识：什么是「Agent」，什么不是

很多人以为 Agent =「接个大模型 SDK」。其实接 SDK 只是最后一步。一个能上线的问答 Agent，至少要回答这几个问题：

1. 用户的话是什么意思？（**理解**）
2. 该去查哪些数据？（**规划 / 工具选择**）
3. 查到的数据怎么变成一句人话？（**生成**）
4. 模型胡说八道怎么办？（**校验 / 降级**）
5. 用户中途想停、或者模型超时怎么办？（**控制**）
6. 出了问题能不能复现？（**留痕 / 回放**）

星星助手的做法是：**把这 6 件事做成一条固定流水线，而不是全丢给模型自由发挥**。这是入门者最该先建立的观念——

> **Agent 的成熟度，不取决于模型多聪明，而取决于你在模型之外套了多少「约束」和「兜底」。**

---

## 1. 动手写代码前，先想清楚 4 件事

初学者最常见的错误：`pip install langchain` → 写个 prompt → 调模型 → 「我的 Agent 做好了」。然后一问具体数字就错、一给建议就违规、一上线就被刷爆。

在写第一行代码前，先在纸上（或文档里）回答下面 4 个问题。星星助手每个问题的取舍都给你做参照。

### 1.1 业务边界：它到底「能做什么、不能做什么」？

先画一条线：**哪些问题该回答、哪些该拒绝、哪些该澄清**。这条线决定了后面所有设计。

星星助手的线（[chat/AGENTS.md §2 意图表](../../../backend/packages/delivery/src/stock_delivery/chat/AGENTS.md#L75-L85)）：

- ✅ 能：查自己的资产、收益、回合、流水、指标、归因、板块、数据质量（11 个只读工具）。
- ❌ 不能：给买卖建议 / 目标价 / 收益预测（[validator.py 禁建议词](../../../backend/packages/delivery/src/stock_delivery/chat/validator.py#L118-L187)）。
- ❓ 要澄清：指代不明（「它涨了吗」没有唯一目标）时回 `needs_clarification`，而不是瞎猜。

> 为什么先想这个？因为**边界 = 安全**。一个没有边界的 Agent 迟早会说出不该说的话。把边界写进「语义契约」（见 §3.3），让理解、规划、校验都引用同一份，而不是散落在各处的 if-else。

### 1.2 正确性：回答错了怎么办，能不能证明它没错？

问答类 Agent 最怕「一本正经地胡说」。星星助手的策略是**数字必须有出处**：

- 模型只能重述工具返回的数字，不能自己算、不能编。
- [validator.py](../../../backend/packages/delivery/src/stock_delivery/chat/validator.py#L118-L187) 把答案里的每个数字拿去和「工具结果白名单」比对，不在就判失败。
- 引用必须用 `[[n]]` 标记，且编号对应真实 citation。

> 入门要点：**不要相信模型的算术，也不要相信它的记忆**。凡是关键数字，都从你的数据源拿，让模型只负责「措辞」。模型负责表达，程序负责事实。

### 1.3 安全与合规：数据会不会串号、会不会泄露、能不能审计？

- **租户隔离**：6 张表全带 `user_id`，PostgreSQL RLS 兜底，仓储方法显式收 `user_id`（[models.py L419-L604](../../../backend/packages/platform/src/stock_platform/models.py#L419-L604)）。A 用户永远看不到 B 用户的数据。
- **敏感信息**：API key 只从环境变量读，**不打日志、不入库、不写 trace**（[chat/AGENTS.md §5](../../../backend/packages/delivery/src/stock_delivery/chat/AGENTS.md#L128-L156)）。`chat_llm_call` 存 request/response 但剔除 key。
- **可审计**：每轮的理解、工具调用、LLM 请求、执行事件全量落库，可 trace、可 replay（见 §4.6）。

> 入门要点：从第一天就把「这个用户的数据别人能不能看到」「出了事能不能查到是谁、什么时候、调了什么」想清楚。补做隔离的成本远高于一开始就做。

### 1.4 成本与体验：花多少钱、等多久、失败了长什么样？

- LLM 调用要钱要时间。星星助手限制：每轮最多 3 个（legacy）/ 6 次（平台）工具调用、`LLM_RETRY_ON_429` 最多 3 次调用、`CHAT_RPM=3` / `CHAT_DAILY_TURNS=50` 限速（[config.py L186-L197](../../../backend/packages/platform/src/stock_platform/config.py#L186-L197)）。
- 体验：SSE 流式输出（不是转圈等 10 秒）、可中途停止、失败给降级文案而不是 500。

> 入门要点：**先算清「一次回答的成本和延迟上限」，再决定用多大的模型、调几次**。免费额度也会用完；429 时无脑加大重试只会把自己打挂。

---

## 2. 再想架构：分层、端口、固定图 vs 自由 Agent

### 2.1 为什么要分层？——「换模型」不该改业务代码

星星助手的分层（详见 [Doc 1 §2](01-developer-architecture.md#2-分层架构)）：

```
前端（展示） → api（协议/SSE） → delivery（编排） → review（业务取数） → platform（DB/配置）
                                      ↑ 只认契约端口
                              contracts（DTO/枚举/端口/语义契约，零依赖）
```

核心手法叫 **端口与注入（Ports & Adapters）**：delivery 层（编排）**只依赖接口**，不依赖实现。

看真实代码——`delivery` 要查数据，但它**不 import** `stock_review`，只认一个协议 [ChatDataPort](../../../backend/packages/contracts/src/stock_contracts/chat/ports.py#L12-L15)：

```python
class ChatDataPort(Protocol):
    async def invoke(self, tool: ToolName, args: Mapping[str, Any]) -> ToolResult: ...
```

真正的实现 `ChatQueryFacade` 在 `stock_review`，由 **api 层** 构造好注入进来（[router L564](../../../backend/services/api/src/stock_api/routers/chat.py#L564)）。

> 这带来的好处：编排逻辑可以单独测试（塞个 fake 数据端口就行）；换数据源、换模型，都不用改编排。import-linter 会强制这条边界（`make typecheck`），下层一旦反向 import 上层就报错。

入门者常犯的错：把「调模型」「查数据库」「拼 HTTP 响应」全写在一个文件里。后果是改一处崩三处。**先画分层图，再写代码。**

### 2.2 固定图 vs 自由 Agent Loop：新手该选哪个？

这是 Agent 开发最核心的架构抉择：

| 维度 | 固定图（星星助手） | 自由 Agent Loop（如 ReAct） |
|---|---|---|
| 流程 | 节点和连线写死，模型只在节点内干活 | 模型自己决定「下一步思考 / 调工具 / 回答」，可循环 |
| 正确性 | 高——每一步可控、可校验 | 低——模型可能绕圈、漏步骤、调错工具 |
| 灵活性 | 低——加能力要改图 | 高——给新工具就能自己用 |
| 成本 | 可预测——调用次数有上限 | 不可控——可能无限循环烧 token |
| 适合 | 业务边界清晰、要合规、要对账的场景 | 开放式探索、研究助理、容忍出错的场景 |

星星助手选了**固定图**，因为它要回答的是「我这个月赚了多少」这类**必须准确**的问题，错一个数字就是事故。它的拓扑写死在 [graph.py L14-L82](../../../backend/packages/delivery/src/stock_delivery/chat/graph.py#L14-L82)：

```
load_context → understand → (await_clarification | execute_tools) → compose → (answer | validate)
answer → validate → (persist | retry | fallback) → persist → END
```

并且**故意不做自由 Agent**：不用 `AgentExecutor`、不允许模型任意调工具（[chat/AGENTS.md §依赖铁律](../../../backend/packages/delivery/src/stock_delivery/chat/AGENTS.md#L33-L40)）。它确实用了 LangGraph 的 **checkpointer**，但只用来存「执行断点」（暂停后继续、澄清时挂起），业务事实仍从 `chat_*` 表读、仍可全量回放——**断点 ≠ 记忆，也 ≠ RAG**。

> 给入门者的建议：**第一个 Agent 用固定图**。等你能稳定控制「模型什么时候被调用、调用几次、结果怎么校验」之后，再尝试给模型更多自主权。一上来就做自由 Agent，99% 的时间会花在「它为什么又瞎调工具 / 死循环」上。

### 2.3 一个判断流程

```mermaid
flowchart TD
    Q[要做一个问答 Agent] --> B{业务边界清晰<br>且出错代价高?}
    B -->|是| FIXED[选固定图: 理解→工具→答案→校验→降级]
    B -->|否| LOOP[可考虑自由 Agent Loop]
    FIXED --> P{数据来自自有系统?}
    P -->|是| PORT[用端口注入: delivery 不碰 DB/HTTP]
    P -->|否| RAG[考虑 RAG / 向量检索]
    LOOP --> GUARD[必须加: 最大步数 / 工具白名单 / 预算 / 人类确认]
```

---

## 3. 技术实现：拆星星助手的每一块

下面按「一轮回答」的时间顺序，带你过一遍真实代码。目标不是让你背代码，而是让你看到**每个设计决策在代码里的落点**。

### 3.1 语义理解：别全信模型，要有规则兜底

`understand` 节点（[runtime.py L151-L231](../../../backend/packages/delivery/src/stock_delivery/chat/runtime.py#L151-L231)）调 LLM 解析出：意图、期间、实体、指代。但模型会抽风（比如 `glm-4-flash` 可能返回 `confidence=0`、`period.value=null`）。

所以有一条铁律（[chat/AGENTS.md §3](../../../backend/packages/delivery/src/stock_delivery/chat/AGENTS.md#L99-L115)）：

> 低质量输出（`confidence <= 0` 或 `resolved_query` 为空）**必须回落到规则理解**，不能把每个问题都变成「请补充」。

并且像「本月赚了多少」这种高确定性问法，由 `understanding._explicit_intents()` **规则优先覆盖**模型输出，强制归到 `portfolio`（读资产表）而不是 `performance`（读指标）——因为业务上「赚了多少元」和「收益率多少」是两个口径。

> 入门要点：**LLM 输出是「建议」，不是「事实」**。在它后面接一层确定性规则做修正和兜底，体验和准确率都会上一个台阶。

### 3.2 工具：白名单 + 单一工具链 + 预算

工具是 Agent 的「手」。星星助手的手有严格约束（[chat/AGENTS.md §2](../../../backend/packages/delivery/src/stock_delivery/chat/AGENTS.md#L62-L97)）：

1. **白名单**：只有 11 个内置只读工具，模型不能自己发明工具。
2. **只读**：[ToolExecutor 强制 `side_effect == "read"`](../../../backend/packages/delivery/src/stock_delivery/chat/tools/executor.py#L69-L71)，否则拒绝。聊天不做写操作。
3. **预算**：单轮工具调用上限 `CHAT_MAX_TOOL_CALLS`（默认 6），超了返回 `TURN_BUDGET_EXCEEDED` 而不是继续调。
4. **去重**：相同 `(tool_id, args)` 命中缓存，不重复查。
5. **schema 校验 + 超时**：参数不对直接报错；每个工具独立超时。

> 入门要点：**永远不要让模型能调用任意工具 / 任意代码**。即使是开源框架的 default 行为，也要加白名单和预算。工具是 Agent 出事的最高发区。

### 3.3 语义契约：让「理解 / 规划 / 校验 / 前端」说同一种语言

这是星星助手里一个值得学的设计：把「意图、能力、槽位、工具」做成一份**单一来源**的目录 [catalog.py](../../../backend/packages/contracts/src/stock_contracts/chat/catalog.py#L1-L15)，放在零依赖的 contracts 层，谁都能引用：

- 理解 prompt 从它渲染；
- 合并调用（`chat.interpret.v2`，理解+规划一次输出）从它渲染意图/约束/工具列表；
- 能力发现 API（`GET /chat/capabilities`）把它推给前端「能力介绍」弹窗；
- 前端空态的建议问法 chips 也和它同源。

好处：**改一个意图，全链路同步**，不会出现「后端认这个意图、前端没提示」的漂移。

> 入门要点：当你发现同一个概念（比如「意图」「工具」）在 3 个地方各写了一份，就该把它上提成一份契约了。**重复定义 = 漂移的温床。**

### 3.4 生成答案：模型只「措辞」，不「算数」

`composer` 先产一个**确定性模板答案**（带 citations，模型挂了也能用），然后 `answer` 节点可选地让 LLM 把模板润色成人话（[chat/AGENTS.md §6](../../../backend/packages/delivery/src/stock_delivery/chat/AGENTS.md#L158-L173)）。

关键约束：**金额、比率只渲染后端给的字符串，delivery 层不做任何计算**（根 AGENTS.md 坑 1：全仓禁止 float，金额用标度整数，边界才转字符串）。模型不许算新数字、不许给买卖建议。

> 入门要点：把「算」和「说」分开。程序算（精确、可复现），模型说（自然、得体）。让模型算数是 Agent 出 bug 的重灾区。

### 3.5 校验与降级：给模型上「最后一道闸门」

[validator.py](../../../backend/packages/delivery/src/stock_delivery/chat/validator.py#L118-L187) 在答案出门前检查：数字有没有出处、引用对不对、有没有建议词、有没有 HTML/脚本。

失败不抛 500，而是走降级链（[Doc 1 §5.6](01-developer-architecture.md#56-校验与降级)）：重试 1 次 → 还失败 → `fallback` 出模板文案 + `degrade_reason` + `what_to_do`。

> 入门要点：**设计「失败时用户看到什么」和设计「成功时」一样重要**。永远要有一条降级路径，让用户在模型抽风时仍得到一个体面的、可操作的回应，而不是一个报错页。

### 3.6 SSE 流式 + 中途停止 + 留痕回放

**流式输出**：[router chat.py L663-L857](../../../backend/services/api/src/stock_api/routers/chat.py#L663-L857) 用 SSE，事件 `meta → step → delta → done`，正文 48 字一片、20ms 一片，让用户感觉在「实时打字」。

**中途暂停/继续**（[Doc 1 §5.2](01-developer-architecture.md#52-并发闸门与暂停恢复) 有时序图）：用户点「停止」= **暂停**——后台任务取消、半写回滚、turn 置 `paused`（保留 checkpoint，不落 assistant 消息）；稍后点「继续」走 `POST /resume`，从断点续跑。澄清挂起则用 `interrupt()` 把问题存进 checkpoint，`POST /clarify` 用 `Command(resume=...)` 恢复；重开对话时 `GET /chat/conversation` 的 `pending_turn` 会带回「继续」或澄清提示。

> 入门要点：**"停止"不一定是"终止"**。能把停止做成可恢复的暂停，体验和容错会好很多；但前提是你的中断点能持久化，且恢复时能把运行时状态重新装回来。

**留痕回放**：每轮的工具参数/结果、LLM request/response、执行事件全量入库，提供 `GET /trace` 和 `POST /replay`（`deterministic|llm|full`）。线上出问题，拿 turn_id 就能原样复现。

> 入门要点：这三件事（流式、停止、回放）是「demo Agent」和「产品 Agent」的分水岭。流式决定体验，停止决定可控，回放决定能不能排障。**没有回放的 Agent，线上出问题你只能猜。**

---

## 4. 扩展性：现在能用，以后变大怎么办？

做第一个 Agent 时不用追求完美，但要**留好长大的口子**。星星助手在这些点上的考虑值得参考：

### 4.1 多模型 / 多供应商

模型供应商做成目录 [config/llm_providers.json](../../../config/llm_providers.json)，用统一的 `OpenAiCompatProvider`（任何 OpenAI-compatible 接口都能接）。用户可在设置页选模型，按请求动态路由（`_resolve_llm`，[router L518-L529](../../../backend/services/api/src/stock_api/routers/chat.py#L518-L529)），改了下条消息生效，不用重启。

CI 用 `FakeProvider`，不花真钱、不依赖网络。

> 入门要点：**把「模型」当成可替换的依赖**，用一个薄适配层包住。这样从 A 模型换到 B 模型，业务代码一行不动。

### 4.2 多工具

新工具的真实扩展点（2026-12-18 起单一入口）：`stock_review/application/chat/provider.py` 的 `BUILTIN_SPECS` + handler + citations + 测试；`ToolName` 是数据端口枚举（新工具加枚举值）。规则兜底要选中该工具时，同步补 `chat/tools/planner.py` 的 `INTENT_ROUTES` 与金标 `test_rule_planner_golden.py`。

> 现状槽点（事实）：~~双路径长期并存是维护负担~~ **已结案（2026-12-18）**——`TOOL_PLATFORM_ENABLED` 下线、legacy `_tools_for()` 删除，工具链与登记点均收敛为一条（[Doc 1 §7.2](01-developer-architecture.md#7-扩展性槽点)、[设计](../../architecture/2026-12-18-tool-platform-retirement-unified-interpret.md)）。

### 4.3 长上下文

策略是「滑动窗口 + 压缩」而不是「无限堆 token」：默认取最近 10 轮，超 800K token 就压缩（工具结果瘦身 → 滚动摘要 → 截断），摘要写回 `chat_conversation.summary`（[context.py L47-L118](../../../backend/packages/delivery/src/stock_delivery/chat/context.py#L47-L118)）。

> 入门要点：**上下文不是越大越好**，越大越贵越慢、模型注意力越分散。先想好「一轮回答真正需要哪些历史」，再决定窗口和压缩策略。

### 4.4 多副本（水平扩展）—— 这里是星星助手的已知短板

`ChatInflightRegistry` 是**单进程内存**的（[chat_inflight.py](../../../backend/packages/platform/src/stock_platform/chat_inflight.py)），部署也是单进程 uvicorn。好处是简单，坏处是**多副本时 in-flight 计数与暂停/恢复信号不跨进程同步**，只能 best-effort。checkpoint 本身是持久化的（`AsyncPostgresSaver`），跨进程恢复没问题，但「谁在跑、还能不能再跑」的闸门仍是进程内的。

> 入门要点：单进程内存状态（计数器、锁、正在运行的 task 引用）是最容易被忽略的扩展瓶颈。**如果一开始就预计要多副本，把这些状态放到 Redis/PG**；如果确定单进程，就在文档里写清楚「不支持多副本」，别让人误以为能横向扩。

### 4.5 可观测

每次 LLM 调用写结构化日志（成功 `info` / 失败 `error`，含 provider/model/tokens/latency，**不含 messages 正文和 key**）；`chat_turn` 记录 `llm_used`/`fallback`/`degrade_reason`/`latency_ms`；`chat_turn_event` 记录完整轨迹。这些是排障和成本分析的基础。

---

## 5. 业务角度：技术之外的事

技术能跑通不代表能上线。星星助手在「业务正确」上的几个坚持：

- **零口径**：前端只渲染后端给的 `*_pct` / `*_display` 字符串，不做 `Number()`/`parseFloat`，避免浮点误差（根 AGENTS.md 板块铁律 6，聊天回答同理）。
- **降级文案要可操作**：失败不只说「出错了」，而是给 `what_to_do`（比如「稍后重试，或缩小时间范围」）。
- **合规可回放**：金融场景下，每一句回答都要能追溯到数据来源和计算过程，回放机制就是为此。
- **用户偏好**：模型选择、（未来的）回答风格都走用户偏好组，不写死。

> 入门要点：把自己当成**挑剔的用户 + 合规审计员**各用一遍你的 Agent。用户看到的每一个字、每一个状态、每一次失败，是不是都说得过去？

---

## 6. 对比成熟的问答助手：DeepSeek / 豆包

把星星助手和成熟产品比，不是为了分高下，而是看清楚**不同设计哲学的取舍**。下面的事实基于公开文档（[DeepSeek API 文档](https://api-docs.deepseek.com/api/create-chat-completion)、[火山方舟文档](https://ark.volcengine.com/region:cn-beijing/docs/latest-model)），星星助手的事实来自本仓代码。

### 6.1 它们是什么

| | 星星助手（本仓） | DeepSeek（API/产品） | 豆包 / 火山方舟 |
|---|---|---|---|
| 定位 | 嵌入股票复盘工具的**垂直领域**问答 Agent | 通用大模型 + 推理模型（R1），开放 API | 通用助手 + 企业办公 + 开放平台（火山方舟） |
| 编排 | **固定图**，模型在节点内受控调用 | 提供模型能力 + function calling，**编排由调用方自定** | 提供模型 + Managed Agents 框架（记忆、沙箱工具等） |
| 推理 | 用 LLM 做理解/措辞，无显式 CoT | R1 有显式深度思考（推理链） | 支持 `thinking` / `reasoning_effort` 深度思考 |
| 上下文 | 10 轮窗口 + 800K 压缩 | 最高 128K 上下文 | 长上下文 + 可挂载 MemoryStore |

### 6.2 星星助手的优势

1. **确定性与可审计**：固定图 + 数字白名单 + 全量留痕回放，每一句回答都能复现和追责。这在金融/对账场景是刚需，通用模型做不到。
2. **数据安全边界硬**：租户 RLS 隔离 + 工具白名单 + 只读 + 禁建议词，模型「出事」的面被压到最小。
3. **成本可控**：调用次数、token、RPM 都有上限，不会出现自由 Agent 无限烧钱的情况。
4. **降级有保障**：模型挂了、校验失败了，都有模板兜底，用户永远拿到体面回应。

### 6.3 星星助手的不足（相对成熟产品）

1. **没有真正的记忆**：会话靠滚动摘要，没有跨会话的长期记忆库；而豆包的 Managed Agents 支持 MemoryStore 异步整理（去重、合并、洞察沉淀），DeepSeek 生态也有各类记忆方案。
2. **没有 RAG / 知识库**：不能接外部文档检索；豆包企业版支持百万篇文档搜索，DeepSeek 也常配合 RAG 使用。星星助手刻意不做（[Doc 1 §7.3](01-developer-architecture.md#7-扩展性槽点)）。
3. **灵活性低**：固定图意味着加全新能力要改代码、改图、改测试；通用 Agent 给个新工具就能自己摸索着用。
4. **不支持开放式推理 / 多步探索**：R1 的深度思考、豆包的 deep-thinking 适合「帮我研究一下 X」这类开放问题；星星助手只擅长「查一个确定的数」。
5. **多副本扩展未解决**：in-flight 内存态限制了水平扩展；成熟平台天然支持分布式。

### 6.4 一句话总结取舍

> **星星助手 = 用「约束和兜底」换「准确和可控」**，适合边界清晰、出错代价高的垂直业务。
> **DeepSeek / 豆包 = 用「模型能力和开放生态」换「灵活和通用」**，适合开放式、探索式场景，或作为你自己 Agent 的「模型供应商」。

两者不冲突：你完全可以**用 DeepSeek 或豆包的模型当星星助手的 LLM 供应商**（它们都是 OpenAI-compatible 接口，接到 `OpenAiCompatProvider` 即可），同时保留星星助手的固定图、校验、隔离这套「安全带」。这正是分层 + 端口注入的价值——**模型可换，安全不变**。

---

## 7. 给入门者的 Checklist

做一个 Agent 前，逐条确认：

- [ ] **业务边界**写下来了吗？哪些能答、哪些拒绝、哪些澄清？
- [ ] **关键事实**是程序算的还是模型算的？（应该是前者）
- [ ] 有没有**校验闸门**？模型输出不合法时会怎样？
- [ ] 有没有**降级路径**？模型挂了用户看到什么？
- [ ] 有没有**留痕和回放**？出问题能复现吗？
- [ ] **租户隔离**做了吗？A 能看到 B 的数据吗？
- [ ] **API key** 不会进日志 / 数据库 / trace 吧？
- [ ] **成本和延迟**有上限吗？（工具次数、重试、限速）
- [ ] **分层和端口**清晰吗？换模型要改编排吗？
- [ ] 是**固定图**还是自由 loop？如果是 loop，有最大步数和工具白名单吗？
- [ ] 支持**流式**和**中途停止**吗？
- [ ] 文档里写清楚了**已知短板**（比如不支持多副本）吗？

做完这些，你的 Agent 就从「能跑的 demo」变成「能上线的产品」了。

---

## 延伸阅读

- [面向开发者的架构说明](01-developer-architecture.md)（机制细节 + 代码锚点）
- [智能分析助手完整设计](../../../docs/architecture/2026-11-20-intelligent-assistant-design.md)
- [LLM Planner 开发设计](../../../docs/architecture/2026-11-25-llm-planner-design.md)
- [模型供应商切换](../../../docs/architecture/2026-11-22-llm-provider-switching.md)
- [delivery 层依赖边界](../../../backend/packages/delivery/AGENTS.md) / [chat 子模块约定](../../../backend/packages/delivery/src/stock_delivery/chat/AGENTS.md)
