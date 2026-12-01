# AGENTS.md — stock_delivery（交付层）

**前置**：必读根目录 `AGENTS.md`。本文件是 **delivery 包级**约定；`chat/` 子模块的详细约定（固定图、理解、上下文、LLM、校验、SSE 边界、文件清单）见 [src/stock_delivery/chat/AGENTS.md](src/stock_delivery/chat/AGENTS.md)，**进入 chat 编码前两份都要读**。

## 定位

stock_delivery 是交付层：把下层能力**编排成「一轮对话 / 一份可交付产物」**。当前唯一落地的是智能助手单轮编排（`chat/`）；`pyproject.toml` 描述里的「报告区块、导出包」尚未实现，新增前先过设计。

| 事实 | 值 |
|---|---|
| 依赖 | `stock_contracts` + `stock_platform`（`pyproject.toml`；实测 27 + 9 处 import） |
| 第三方 | `langgraph`、`langchain(-core/-openai)`、`json-repair`、`tiktoken` |
| 禁止依赖 | `stock_review`、`stock_ledger`、`stock_api`、`stock_worker`、`sqlalchemy` |
| 现有模块 | `src/stock_delivery/chat/`（约 3.8k 行） |
| 类型标记 | `py.typed` 已发布（mypy strict 生效） |

**一句话边界**：编排在 delivery，业务取数在 review（经 `ChatDataPort` 注入），协议/SSE 编码在 api，展示在 web。

## 架构图（星星助手 Agent）

![星星助手 Agent 架构](../../../.archify/architecture-star-assistant-20261201-162121/pictures/star-assistant-agent.png)

- **静态图**：[star-assistant-agent.png](../../../.archify/architecture-star-assistant-20261201-162121/pictures/star-assistant-agent.png)（2568×3032）——前端悬浮窗 → `routers/chat` → 本包固定 LangGraph 图（`load_context → understand → execute_tools → compose → answer → validate → fallback → persist`）→ `ChatQueryFacade` / LLM 供应商 / `chat` 5 表 / 问答历史。
- **可交互版**：[star-assistant.html](../../../.archify/architecture-star-assistant-20261201-162121/star-assistant.html)（自包含 HTML，内联 SVG、无外链，浏览器直接打开）。
- 图中橙色虚线框即 `stock_delivery.chat` 的边界；跨框箭头（`chat.understand.v2` / `chat.answer.v1` / `invoke()` / 5 表落库）都是**端口或注入**，不是直接 import。
- **唯一来源**：两份资产由 archify 于 2026-12-01 生成，直接引用根目录 `.archify/architecture-star-assistant-20261201-162121/`，**不要复制第二份到包内**（避免两处维护）。archify 重新生成会新建带时间戳的目录，届时同步更新本文件里的路径。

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
- HTTP 头、事件帧、`Accept` 协商、限流/幂等都在 `stock_api`；delivery 只产出最终 `ChatMessageOut` 与事件数据。

### 3. LangGraph 固定图，无 checkpointer

```python
graph.compile()   # 不传 checkpointer —— 会话状态只来自 ChatRepository
```

- 拓扑固定；新增/删除节点必须同步 `graph.py`、`state.py`、`runtime.py`、`chat/AGENTS.md` §1 与 `test_runtime.py`。
- `answer` 只允许重试一次（`retry_count == 1`）；禁止无限自循环。
- **双路径**：`TOOL_PLATFORM_ENABLED=false` 走 `runtime._tools_for()` legacy；`true` 走 `ToolRegistry → Planner → ToolExecutor`。两条路径都要保持可用，改工具时不能只改一条。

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
- 改 prompt 内容必须升 `prompt_version`（`chat.understand.v2` / `chat.plan.v1` / `chat.answer.v1`），并跑 golden。

### 7. 执行过程事件

- `ChatRuntime._emit()` 是事件唯一出口：`CHAT_TIMELINE_ENABLED=false` 时直接返回，不写内存也不回调。
- 事件通过 `on_event` 回调实时推给 API 层做 SSE `step`；完整事件在 `persist()` 落 `chat_turn_event`（180 天 TTL）。
- 事件 payload **不放**完整问题、完整 args、完整结果、API key；`args_summary` 只留白名单键。

## 目录清单

| 路径 | 职责 |
|---|---|
| `src/stock_delivery/chat/AGENTS.md` | **chat 子模块详细约定**（本文件的下层入口） |
| `chat/graph.py` | 固定 LangGraph 拓扑；无 checkpointer |
| `chat/state.py` | `ChatState` TypedDict（只放 JSON 可序列化数据） |
| `chat/runtime.py` | 节点实现、工具执行、答案/校验/降级/持久化、事件发射 |
| `chat/context.py` | 10 轮窗口、160K 压缩、understanding messages |
| `chat/understanding.py` | 意图/期间/实体/指代 + 规则回落 |
| `chat/provider.py` | OpenAI-compatible / Fake provider、供应商工厂、错误映射 |
| `chat/composer.py` | 确定性模板答案 + citations/claims |
| `chat/prompts.py` | understand/answer/compress 提示词常量（改则升版本） |
| `chat/validator.py` | 数字白名单 / 引用 / 禁建议词 / HTML 校验 |
| `chat/tools/` | `ToolRegistry` / `ToolCatalog` / `ToolExecutor` / `RulePlanner` + `LlmPlanner` / schema 校验 |
| `.archify/architecture-star-assistant-20261201-162121/pictures/star-assistant-agent.png` | 星星助手 Agent 架构静态图（AGENTS.md 内嵌） |
| `.archify/architecture-star-assistant-20261201-162121/star-assistant.html` | 同图的可交互 HTML 版（自包含，浏览器直接打开） |

> 两份架构资产位于仓库根 `.archify/`，不在 `[tool.hatch.build.targets.wheel] packages = ["src/stock_delivery"]` 内，**不会打进 wheel**。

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

- 测试集中在 `backend/tests/unit/delivery/chat/`（含 `test_runtime.py`、`test_tools.py`、`test_llm_planner.py`、`test_understanding.py`、`test_provider_factory.py` 等）。
- 新增工具：`ToolSpec` + handler + citations + 单元/API 测试；新增/改节点：同步 `graph.py`/`state.py`/`test_runtime.py`/本文件族。

## 相关设计文档

- [智能分析助手完整设计](../../../docs/architecture/2026-11-20-intelligent-assistant-design.md)
- [工具注册 / LLM 理解 / 工具调用重构](../../../docs/architecture/2026-11-21-tool-platform-refactor.md)
- [LLM Planner 开发设计](../../../docs/architecture/2026-11-25-llm-planner-design.md)
- [模型供应商切换](../../../docs/architecture/2026-11-22-llm-provider-switching.md)
