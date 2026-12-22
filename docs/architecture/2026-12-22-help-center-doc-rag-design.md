# 帮助中心文档检索（RAG over pgvector）开发设计 v1.0

> 状态：**已评审通过（2026-12-22，技术负责人）并已交付（2026-12-22，T-HC-01~08 完成，证据见任务卡 §3）**。本文只定义设计与契约，不含实现。
> 交付说明：`builtin.docs_search` 已启用（14 内置 / 12 启用）；迁移 `0039_kb_helpdocs` 已在 dev 库验证 up/down；真实 SiliconFlow embedding/rerank 与真实索引已冒烟（3 文档 / 76 切片 / 7 次 embedding），并通过 API 完成「提问 → help_docs → docs_search → 带出处的回答」端到端验证。任务与证据见 [2026-12-22-help-center-doc-rag-tasks](../tasks/2026-12-22-help-center-doc-rag-tasks.md)。
> HITL 提示：H-1（rerank 门槛）与 H-2（是否扩文档范围）可随实现调整；**H-3（生产库装 pgvector）是发布前阻塞项**，未获批不得触碰 prod。
> 需求来源：用户 2026-12-22 需求卡「做一个帮助中心文档检索的 Tool 工具」。
> 影响面：新增只读内置工具 `builtin.docs_search`、新增 3 张公共表、新增离线索引 CLI 与 `make index-docs`、DB 镜像/扩展变更。不改业务口径、不改金额链路。

## 0. 已确认决策（2026-12-22）

| 编号 | 决策 | 结论 | 影响 |
|---|---|---|---|
| D-1 | 工具形态 | **仅内置只读工具**，不新增 REST 检索端点 | 不改 API-Catalog、不跑 `api-snapshot`/`sdk` |
| D-2 | pgvector 依赖 | **dev/prod 镜像换 `pgvector/pgvector:pg16` + 迁移内 `CREATE EXTENSION vector`** | `infra/compose`、`infra/postgres/init`、迁移 0039、`docs/DATABASE.md` |
| D-3 | 索引触发 | **只加 `make index-docs`（CLI）**，不做管理端 API | 无新 API-ID、无 job 队列 |
| D-4 | 异常处理 | 索引为空/未配 key/向量库不可用 → **返回降级结果，不阻断对话** | `ToolResult.status=degraded` + `missing[]` 码 |

## 1. 需求来源与验收标准

### 1.1 需求

用户问「帮助中心/操作指引」类问题时（例如「账单导入第三步怎么选类型」「认知策略的规则覆盖是什么意思」），助手应检索 `docs/user-guide/` 下的帮助文档并给出**带出处的增强回答**，而不是让模型凭记忆编造。

### 1.2 数据与模型

| 项 | 值 |
|---|---|
| 文档源 | 仓库 `docs/user-guide/**/*.md`（当前 3 个文件，约 46.3 KB，估算 40~50 个切片） |
| 向量库 | PostgreSQL + `vector` 扩展（pgvector），schema `platform` |
| 向量模型 | 硅基流动 `BAAI/bge-m3`（1024 维，`POST /v1/embeddings`） |
| 重排模型 | 硅基流动 `BAAI/bge-reranker-v2-m3`（`POST /v1/rerank`） |
| 密钥 | `SILICONFLOW_API_KEY`（只从环境/`.env` 读，不入库、不打印、不进响应） |
| 更新触发 | 按文档 checksum 比对增量：`make index-docs` |

### 1.3 可失败的验收标准

| ID | 验收标准 | 取证方式 |
|---|---|---|
| AC-01 | `make index-docs` 首次运行后，`platform.kb_document` 行数 = 目录内 md 文件数，`kb_chunk` 每行 `embedding` 维度 1024 且非空 | CLI 输出统计 + SQL 查询 |
| AC-02 | 不改文件再跑一次，输出 `new=0 updated=0 deleted=0 skipped=N`，`kb_chunk` 行数与 `embedded_at` 不变 | CLI 输出 + SQL |
| AC-03 | 只改一个文档的一段正文，再跑一次：仅该文档的 chunk 被重写，其余文档 `checksum`/`embedded_at` 不变，且该文档内未变化段落复用原 embedding | 对比 `kb_chunk.id`/`embedded_at` |
| AC-04 | 删除一个 md 再跑：该文档 `status=missing`，其 chunk 全删；检索不再返回该文档 | SQL + 工具调用 |
| AC-05 | 提问「账单导入第 3 步怎么选账单类型」时，`builtin.docs_search` 命中 `2026-11-18-bill-import-guide.md` 的 §4.3，回答中出现该文件标题与章节路径 | 人工功能验收 + trace |
| AC-06 | 未配置 `SILICONFLOW_API_KEY` 时，工具返回 `status=degraded` + `missing=["EMBEDDING_NOT_CONFIGURED"]`，对话正常结束并提示文档检索暂不可用，不 500 | 单测 + 手工 |
| AC-07 | 索引为空时返回 `status=empty` + `INDEX_EMPTY`，助手不编造文档内容 | 单测 |
| AC-08 | rerank 接口失败（超时/5xx/429）时仍返回向量召回结果，`status=degraded`、`missing=["RERANK_UNAVAILABLE"]`、`rerank_used=false` | 桩测试 |
| AC-09 | 工具只读：schema 拒绝未知字段与超长 `query`（>200 字符 422 级参数错误），单轮最多调用 2 次 | `test_tools.py` |
| AC-10 | `make index-docs` 与检索工具全程不出现 tenant 依赖：A/B 账号收到的帮助文档结果一致（帮助文档是非租户公共数据） | 隔离矩阵用例 |
| AC-11 | 未安装 `vector` 扩展时迁移立即失败并给出明确提示，不静默跳过建表 | 空库迁移测试 |
| AC-12 | `make lint` / `make typecheck` / 新增单测全绿；新增/改动接口为零（`api-check` 无 diff） | 门禁输出 |

## 2. 当前实现事实与文档冲突

| 事实（已核实 2026-12-22） | 与本需求的差距 |
|---|---|
| 内置工具元数据单源：`backend/packages/review/src/stock_review/application/chat/provider.py` 的 `BUILTIN_SPECS`（13 个，其中 `enabled=false` 2 个；实际启用 11 个） | 需新增第 14 个 spec（启用后 12 个），并改计数断言 |
| 工具执行唯一路径：`ToolRegistry.snapshot()` → `RulePlanner`/`LlmPlanner` → `ToolExecutor`，数据经 `ChatDataPort` 注入 `ChatQueryFacade` | 新工具按同一路径注册，禁止另开旁路 |
| `stock_delivery.chat` 明令禁止 VectorStore/RAG、禁止 `import stock_review` | 检索与向量 SQL **不得**进 delivery；只在 review 的 handler 里调 platform 仓储 |
| `config/llm_registry.py` 只管理 chat 模型供应商，key 从 env 解析 | 需要新增独立的 embedding/rerank 客户端配置，不复用 chat 供应商目录 |
| 迁移最新为 `0038_benchmark_instrument`；`infra/postgres/init/00-bootstrap.sql` 只建 `citext`/`pgcrypto` | 需迁移 `0039` 建 `vector` 扩展与 3 张表 |
| dev 镜像 `postgres:16`、prod 同款（`infra/compose/docker-compose.dev.yml`）**不含 pgvector** | D-2：换 `pgvector/pgvector:pg16`；生产由 DBA 装扩展（HITL 项 H-3） |
| 现仓无任何 embedding/向量代码（`grep vector/embedding` 仅命中行情/归因无关词） | 全新模块，无旧路径可复用 |
| `docs/user-guide` 当前仅 3 个 md，扁平结构，最大 22 KB | 切片按 H1~H3 切分，无需 OCR/PDF 解析 |
| `ls docs/user-guide` 同时存在 `cognitive-strategy.md`、`cognitive-strategy-tooltips.md` 等中文长文 | 标题层级可作为 chunk 边界，正文含表格：表格行原样保留为正文片段 |

**结论**：无口径冲突，无历史实现需要兼容；风险集中在部署侧（DB 扩展）与外部 API 可用性（D-4 已定降级）。

## 3. 业务口径、公式与边界

### 3.1 术语

| 术语 | 定义 |
|---|---|
| 文档 | `docs/user-guide` 下单个 `.md` 文件，主键为仓库相对路径 `docs/user-guide/xxx.md` |
| 切片（chunk） | 文档按标题与长度切出的检索单元，含 `heading_path` 与正文拼接后的可嵌入文本 |
| checksum | 规范化后全文的 sha256（hex），用于「文档是否变化」的判定 |
| content_sha256 | 单个 chunk 文本的 sha256，用于「同一文档内哪些切片可复用 embedding」 |
| 召回 | 向量余弦相似度 Top-K |
| 重排 | rerank 模型对 Top-K 重新打分，取 Top-N 交给模型 |

### 3.2 规范化与 checksum（唯一实现放 `stock_core.kb`，纯函数）

```text
normalize(text):
  1) 去掉 UTF-8 BOM；
  2) CRLF / CR → LF；
  3) 每行去行尾空白（保留行首缩进，代码块内除外）；
  4) 连续 ≥3 个空行压缩为 1 个空行；
  5) 文末补齐且只保留 1 个换行。

checksum = sha256(normalize(text).encode("utf-8")).hexdigest()
```

- 只依赖文本内容，不掺入 mtime/路径，避免机器差异造成“假更新”。
- 归一化后为空文件 → 该文档 `status=failed`、`error_code=EMPTY_DOCUMENT`，不产生切片。

### 3.3 切片规则（`stock_core.kb.chunking`）

| 参数 | 默认 | 说明 |
|---|---|---|
| `KB_CHUNK_MAX_CHARS` | 1200 | 单切片正文字符上限（含标题前缀） |
| `KB_CHUNK_MIN_CHARS` | 200 | 小于此值的相邻同层小节合并 |
| `KB_CHUNK_OVERLAP_CHARS` | 120 | 超长段落二次切分时的重叠字符数 |

算法：

1. 按 ATX 标题行（`^#{1,3}\s`）切 section，记录 `heading_path`（`"4. 五步导入流程 > 4.1 第 1 步：上传"`）；首个标题之前的引言 `heading_path=""`。
2. 同一 section 内按段落贪心填充至 `MAX_CHARS`；不足 `MIN_CHARS` 的尾段并入上一片。
3. 单段落超 `MAX_CHARS` 时按空行/句号（`。`/`！`/`？`/`.`）切分，片间带 `OVERLAP_CHARS` 重叠。
4. 切片文本 = `【{doc_title} · {heading_path}】\n{body}`，写入 `kb_chunk.content`；`content_sha256 = sha256(该文本)`。
5. `chunk_index` 从 0 连续编号，顺序稳定（同一输入必出同一序列，可作金标）。
6. 全部长度为**字符数（int）**，不做 token 计算（避免引入分词依赖与 float）。

### 3.4 检索与打分（全整数标度）

1. query 预处理：`strip`、去掉首尾标点、长度截断至 200 字符（超长截断而非报错；schema 上限 200 由工具层拒绝）。
2. 向量召回：

```sql
SELECT c.id, c.document_id, c.heading_path, c.content,
       1 - (c.embedding <=> :query_vec) AS cosine_sim
FROM platform.kb_chunk c
JOIN platform.kb_document d ON d.id = c.document_id
WHERE d.status = 'indexed' AND c.embedding IS NOT NULL
ORDER BY c.embedding <=> :query_vec
LIMIT :top_k;          -- 默认 20
```

3. rerank：`POST {SILICONFLOW_BASE_URL}/rerank`，`model=BAAI/bge-reranker-v2-m3`，`documents` 为召回正文（每篇截断 2000 字符），`top_n=5`。
4. **标度整数**：外部返回的是浮点分数，落响应前统一转 `score_bp = int(round(score * 10000))`（0~10000）；向量相似度同样转 `similarity_bp`。响应体不出现 float。
5. 命中门槛：`KB_RERANK_MIN_SCORE_BP=3000`（0.30，经验初值，见 H-1）；过滤后为空 → `status=empty`。
6. 返回条数：默认 5，工具参数 `top_n` 允许 1~8。

### 3.5 状态与缺失码（响应字段，不是 ErrorCode）

| `status` | 触发 | 助手侧行为 |
|---|---|---|
| `ok` | 有命中且数据完整 | 正常引用文档作答 |
| `empty` | 索引已就绪但无命中或全部低于门槛 | 明确说“帮助文档里没找到”，不编造 |
| `degraded` | 索引/向量库/密钥/rerank 部分不可用 | 有结果则答并标注“可能不完整”，无结果则说明检索暂不可用 |

`missing[]` 取值（全部 `severity=info`，不改变 HTTP 语义）：

| 码 | 含义 |
|---|---|
| `EMBEDDING_NOT_CONFIGURED` | 未配置 `SILICONFLOW_API_KEY` |
| `VECTOR_EXTENSION_MISSING` | 库内无 `vector` 扩展 |
| `INDEX_EMPTY` | `kb_chunk` 为空（或全部 `status!=indexed`） |
| `INDEX_STALE` | 最新一次 `kb_ingest_run.status=failed` |
| `RERANK_UNAVAILABLE` | rerank 调用失败，已回退为向量分排序 |

> 与板块口径一致：缺失用 200 + `missing[]` 表达，不可用数值显式 `null`，禁止 0 值冒充。

### 3.6 边界

- 帮助文档是**公共静态内容**，不含用户数据；不按 user 过滤，不做 RLS（显式例外，见 §6）。
- 单次检索不做跨语言翻译；中文问题直接检索中文文档。
- 检索结果不参与任何金额/比率计算，不产生新数字，回答仍受 `validator` 数字白名单约束（引用文档中的数字必须来自工具结果文本）。
- 文档路径必须在 `docs/user-guide` 根内（`resolve()` 后前缀校验），拒绝 `..` 路径。

## 4. 架构边界与数据流

### 4.1 代码归属（遵守 L1~L5）

| 层 | 新增模块 | 职责 | 禁止 |
|---|---|---|---|
| `stock_contracts` | `chat/enums.py`（`ToolName.DOCS_SEARCH`、`Intent.HELP_DOCS`）、`chat/catalog.py`（意图/能力/工具 Data Contract） | 语义契约单一来源 | 不放 SQL/HTTP |
| `stock_core` | `kb/normalize.py`、`kb/chunking.py` | 规范化、checksum、切片（纯计算、零 I/O、零时间） | 不 import 其它仓内包除 contracts |
| `stock_platform` | `kb/siliconflow.py`（embed/rerank 客户端）、`kb/indexer.py`（扫描/比对/写入）、`kb/retriever.py`（召回 SQL）、`repositories/kb.py`、`models.py` 三张表 | 所有 DB 与外部 HTTP | 不做回答措辞 |
| `stock_review` | `application/chat/kb.py`（工具 handler）、`facade.py` 增分支 | 把检索结果转 `ToolResult` + `citations` | 不 import delivery/api |
| `stock_delivery` | `chat/tools/planner.py`（`INTENT_ROUTES` 增一条 + `_merge_args` 注入 `query`） | 规划兜底 | **不引入 VectorStore/RAG**（既有禁令） |
| `stock_api` | `cli.py` 增 `index-docs` 子命令；`routers/chat.py` 装配不变 | 离线入口 | 不新增路由 |

### 4.2 数据流

```text
【离线】make index-docs
  docs/user-guide/**/*.md
    → normalize + checksum（core）
    → 比对 platform.kb_document.checksum
       同 → skip
       新/变 → chunking（core）→ 未变 chunk 复用 embedding → 其余批量 embed（SiliconFlow）
             → 事务写入 kb_document / kb_chunk → 记 kb_ingest_run
       盘上消失 → document.status='missing' + 删除其 chunk

【在线】用户提问
  Router chat → ChatRuntime → ToolRegistry.snapshot → Planner（LLM 为主，规则兜底）
    → ToolExecutor → builtin.docs_search → ChatQueryFacade.invoke
      → KbRetriever：embed(query) → pgvector Top-20 → rerank Top-5
      → ToolResult(status/citations/data)
    → compose/answer → validator（数字白名单）
    → 返回带「文档标题 + 章节路径」的增强回答
```

### 4.3 工具契约

```text
id:        builtin.docs_search
name:      docs_search
title:     帮助文档
capabilities: ("docs.read",)
side_effect: read
risk: low, trust: local
timeout_ms: 12000
max_calls_per_turn: 2
mcp_exposed: false          # D-1：仅内置，不对外暴露 MCP
input_schema:
  { "type":"object", "additionalProperties":false,
    "properties": {
      "query": {"type":"string","minLength":2,"maxLength":200},
      "top_n": {"type":"integer","minimum":1,"maximum":8,"default":5}
    },
    "required":["query"] }
output_schema: {"type":"object"}
```

`data` 结构（`ToolResult.data`）：

```json
{
  "status": "ok|empty|degraded",
  "query_chars": 18,
  "hits": [
    {
      "doc_path": "docs/user-guide/2026-11-18-bill-import-guide.md",
      "doc_title": "账单导入用户指南",
      "heading_path": "4. 五步导入流程 > 4.3 第 3 步：账单类型",
      "chunk_index": 12,
      "snippet": "……（≤400 字符）",
      "score_bp": 8120,
      "similarity_bp": 7350
    }
  ],
  "hit_count": 5,
  "citations": [
    {"number": 1, "doc_path": "...", "heading_path": "...", "chunk_id": "..."}
  ],
  "missing": ["RERANK_UNAVAILABLE"],
  "data_as_of": "2026-12-22T10:00:00+08:00"
}
```

- `snippet` ≤ 400 字符，超长以 `…` 结尾；**不做摘要改写**（避免二次幻觉）。
- `data_as_of` 取最新成功 `kb_ingest_run.finished_at`；无成功记录则 `null`。
- 回答中的引用标记沿用既有 `[[n]]` 机制，`citations[].number` 与 `hits` 一一对应。

### 4.4 装配与注入

- `ChatQueryFacade.__init__` 已收 `Settings`；新增 `kb_retriever: KbRetriever | None = None` 可选参数，缺省由内部按 settings 构造，便于测试注入桩。
- 工具执行分支：`if tool is ToolName.DOCS_SEARCH: return await kb.run(self._ctx, args, prefix=prefix)`。
- `RulePlanner`：新增 `Intent.HELP_DOCS → CapabilityRoute("docs.read")`，并在 `_merge_args` 中注入 `query=understanding.resolved_query`（无 `resolved_query` 时用原问题文本），否则规则路径无必填参数。
- LLM Planner：`upsert` 无需改提示词结构，工具清单由 `ToolSpec` 渲染；`prompt_version` 不变（新工具不改变规划协议）。

## 5. 契约差异清单

### 5.1 DB（迁移 `0039_kb_helpdocs`）

```sql
CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE platform.kb_document (
  id             uuid PRIMARY KEY,
  doc_path       text NOT NULL UNIQUE,          -- docs/user-guide/xxx.md
  doc_title      text NOT NULL,
  checksum       text NOT NULL,                 -- sha256 hex(64)
  size_bytes     integer NOT NULL,
  chunk_count    integer NOT NULL DEFAULT 0,
  status         text NOT NULL DEFAULT 'indexed', -- indexed|failed|missing
  error_code     text,
  last_error     text,
  indexed_at     timestamptz,
  updated_at     timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE platform.kb_chunk (
  id              uuid PRIMARY KEY,
  document_id     uuid NOT NULL REFERENCES platform.kb_document(id) ON DELETE CASCADE,
  chunk_index     integer NOT NULL,
  heading_path    text NOT NULL DEFAULT '',
  content         text NOT NULL,
  content_sha256  text NOT NULL,
  char_len        integer NOT NULL,
  embedding       vector(1024),
  embedding_model text,
  embedded_at     timestamptz,
  UNIQUE (document_id, chunk_index)
);

CREATE INDEX kb_chunk_doc_idx ON platform.kb_chunk(document_id);
CREATE INDEX kb_chunk_embedding_idx ON platform.kb_chunk
  USING hnsw (embedding vector_cosine_ops) WITH (m = 16, ef_construction = 64);

CREATE TABLE platform.kb_ingest_run (
  id            uuid PRIMARY KEY,
  started_at    timestamptz NOT NULL,
  finished_at   timestamptz,
  status        text NOT NULL,          -- running|ok|failed
  files_total   integer NOT NULL DEFAULT 0,
  files_new     integer NOT NULL DEFAULT 0,
  files_updated integer NOT NULL DEFAULT 0,
  files_deleted integer NOT NULL DEFAULT 0,
  files_skipped integer NOT NULL DEFAULT 0,
  files_failed  integer NOT NULL DEFAULT 0,
  chunks_written integer NOT NULL DEFAULT 0,
  embed_calls   integer NOT NULL DEFAULT 0,
  error         text
);
```

- 三张表**无 RLS**（公共帮助文档），无 `user_id` 列；须在 `KbRepository` docstring 显式声明例外（同 `SectorRepository`）。
- 枚举列用 `text` + 应用层校验（不建 PG enum）。
- `vector(1024)` 维度写死；换模型必须重建索引（见 §9）。
- 降级迁移：`downgrade()` 先 drop 表；**不回滚 `CREATE EXTENSION`**（避免误删他人依赖），仅记录说明。
- 依赖新增：`pgvector`（Python 包，SQLAlchemy `Vector` 类型），加入 `pyproject.toml`。

### 5.2 配置（`Settings` 新增，全部来自 env）

| 变量 | 默认 | 说明 |
|---|---|---|
| `SILICONFLOW_API_KEY` | 空 | 为空 → 工具降级 `EMBEDDING_NOT_CONFIGURED`，索引命令退出码 4 |
| `SILICONFLOW_BASE_URL` | `https://api.siliconflow.cn/v1` | 自建代理可覆盖 |
| `KB_EMBEDDING_MODEL` | `BAAI/bge-m3` | 与 `KB_EMBEDDING_DIM` 绑定 |
| `KB_EMBEDDING_DIM` | `1024` | 与 DB 列一致，不一致启动即失败 |
| `KB_RERANK_MODEL` | `BAAI/bge-reranker-v2-m3` | |
| `KB_TOP_K` | `20` | 向量召回条数 |
| `KB_RERANK_TOP_N` | `5` | 重排后返回条数 |
| `KB_RERANK_MIN_SCORE_BP` | `3000` | 标度整数门槛 |
| `KB_DOCS_DIR` | `docs/user-guide` | 相对仓库根 |
| `KB_CHUNK_MAX_CHARS` / `MIN` / `OVERLAP` | 1200 / 200 / 120 | 切片参数 |
| `KB_EMBED_BATCH` | `16` | 单次 embeddings 请求条数 |
| `KB_HTTP_TIMEOUT_S` | `15` | 单次 HTTP 超时 |
| `KB_MAX_RETRIES` | `2` | 传输层失败重试次数（不含 4xx） |
| `KB_RATE_LIMIT_PER_SECOND` | `3` | 全局限速（索引阶段） |

密钥纪律：`SILICONFLOW_API_KEY` 只在 `stock_platform.kb.siliconflow` 内读取，禁止打印、禁止写入 `ToolResult`、禁止进 `chat_llm_call`。

### 5.3 语义契约（`stock_contracts.chat`）

| 文件 | 改动 |
|---|---|
| `enums.py` | `ToolName.DOCS_SEARCH = "docs_search"`；`Intent.HELP_DOCS = "help_docs"` |
| `catalog.py` | `INTENT_CATALOG` 新增 `help_docs`（定义/边界/正反例：「怎么导入账单」→ 命中；「我上个月赚了多少」→ 不命中）；`CAPABILITY_CATALOG` 新增 `docs.read`；`_contract("builtin.docs_search", ...)` 补 Data Contract；`SUGGESTION_CASES` 加 1 条「账单导入第三步怎么选类型？」 |
| `provider.py` | `BUILTIN_SPECS` 增 `docs_search`（`enabled=True`、`mcp_exposed=False`） |
| `planner.py` | `INTENT_ROUTES[Intent.HELP_DOCS] = (CapabilityRoute("docs.read"),)`；`_merge_args` 注入 `query` |

### 5.4 CLI / Makefile

```makefile
.PHONY: index-docs
index-docs:
	@$(PY) -m stock_api.cli index-docs $(ARGS)
```

子命令参数：`--dry-run`（只打印将新增/更新/删除的文档，不联网不写库）、`--force`（忽略 checksum 全量重建）、`--path <子路径>`（只处理某文件/目录）、`--max-files N`（调试用）。

退出码：`0` 成功；`2` 参数/目录错误；`3` 已有索引任务持锁；`4` 未配置 `SILICONFLOW_API_KEY`；`5` 向量扩展缺失；`6` 批处理失败（旧索引保持不变）。

输出（单行 JSON + 人类可读摘要）：

```text
index-docs: new=1 updated=2 deleted=0 skipped=0 failed=0 chunks=43 embed_calls=3
```

### 5.5 前端

无改动。助手「能力介绍」弹窗按 `GET /chat/capabilities` 动态渲染工具表与示例问法，新增工具自动出现；空态建议 chips 同源（后端 `SUGGESTION_CASES`）。需补一条前端契约测试断言（工具表出现「帮助文档」）。

### 5.6 部署

| 环境 | 变更 |
|---|---|
| dev | `infra/compose/docker-compose.dev.yml` 的 `db.image` → `pgvector/pgvector:pg16`；`infra/postgres/init/00-bootstrap.sql` 增 `CREATE EXTENSION IF NOT EXISTS vector;`（幂等）；已有卷需 `make db-reset` 或手工 `CREATE EXTENSION`（写入迁移提示） |
| prod | 云主机 DBA 安装 `pgvector`（H-3）；迁移失败即阻断发布，不回退到无向量模式 |
| 云 DB 同步 | `make sync-market-to-cloud` 不涉及 `platform.kb_*`；帮助文档索引在目标环境各自执行 `make index-docs` |

## 6. 权限、隔离、幂等、并发与审计

| 维度 | 设计 |
|---|---|
| 权限 | 工具为只读、`risk=low`；仅登录用户经助手调用，无新增路由/角色 |
| 隔离 | `kb_*` 为公共内容，**显式无 RLS**；`KbRepository` 方法不收 `user_id`，docstring 注明「公共帮助文档缓存，无租户维度」（对照组：板块 `market.*`）。工具 handler 仍从 `ToolContext` 取 `user_id` 仅用于 trace |
| 越权 | 不存在跨账号数据；隔离矩阵用例断言 A/B 结果一致（AC-10），且工具不出现在管理员专属能力中 |
| 幂等 | 索引以 `doc_path + checksum` 为幂等键；重复执行不产生重复行（`UNIQUE(doc_path)`、`UNIQUE(document_id, chunk_index)`）；工具检索本身幂等 |
| 并发 | 索引命令用 `pg_try_advisory_lock(hashtext('kb_index_docs'))` 单飞，拿不到锁退出码 3；索引期间在线检索继续读旧数据（**先写新 chunk 后替换**：单文档单事务内 delete+insert，提交后可见） |
| 半截写入 | 单文档单事务；任一 embed 批次失败 → 该文档回滚、`status=failed` + `error_code=EMBED_FAILED`，旧 chunk 保留，检索不受影响 |
| 限流/熔断 | 索引阶段全局令牌桶 `KB_RATE_LIMIT_PER_SECOND`；连续 3 次 429/403 → 整批失败（fail-closed，不写入半成品）；在线检索遇 429 只降级不重试放大 |
| 审计 | 索引为运维动作，写 `kb_ingest_run`（非 `audit_log`）；工具调用沿用既有 `chat_tool_call` 留痕（`args` 只留 `query_chars` 与 `top_n`，不留原文全文以外内容——`query` 属用户问题，已由现有会话留痕保存） |
| 日志 | 允许记录 `doc_path`、耗时、命中数、`missing[]`；禁止记录 API key；`query` 按现有聊天日志规则处理 |

## 7. 测试用例设计

### 7.1 分层矩阵

| 层 | 文件 | 用例 |
|---|---|---|
| core 单测 | `backend/tests/unit/core/test_kb_chunking.py` | 规范化（BOM/CRLF/行尾空白/空行压缩）；checksum 稳定性与差异敏感；标题切分；`MIN_CHARS` 合并；超长段落 overlap；`chunk_index` 连续性；空文件 |
| platform 单测 | `backend/tests/unit/platform/test_kb_siliconflow.py` | embed 成功/维度不符/条数不符（fail-closed）；429 重试与熔断；rerank 成功/超时降级；key 缺失抛 `KbNotConfiguredError`；不打印 key |
| platform 单测 | `backend/tests/unit/platform/test_kb_indexer.py` | 新增/未变跳过/更新/删除；chunk 复用（相同 `content_sha256` 不重复 embed）；单文档失败回滚；advisory lock 抢占；`--dry-run` 不联网 |
| review 单测 | `backend/tests/unit/review/test_chat_kb_tool.py` | `ok/empty/degraded` 三态映射；`missing[]` 透传；`score_bp` 为 int；`snippet` 截断；citations 编号连续；异常收敛为 `ToolResult.error` 不抛出 |
| delivery 单测 | `backend/tests/unit/delivery/chat/test_tools.py` / `test_llm_planner.py` | 目录含 `builtin.docs_search`；`_filter_args` 拒绝未知字段；`RulePlanner` 规则兜底注入 `query`；每轮上限 2 |
| 契约单测 | `backend/tests/unit/contracts/test_chat_catalog.py`、`backend/tests/api/test_chat_capabilities.py` | 内置工具计数 14/启用 12；能力目录含 `docs.read` 与示例问法；Data Contract 必填项齐全 |
| 集成（需 DB+扩展） | `backend/tests/integration/test_kb_index_and_search.py` | 用 StubEmbedder（确定性向量）建索引 → 检索排序符合预期；删除文档后不再命中；重复运行不产生新行；无扩展环境迁移失败提示 |
| 迁移测试 | `backend/tests/integration/test_migrations.py`（沿用） | `0039` up/down；`vector` 扩展缺失时抛错信息含 `pgvector` |
| 隔离矩阵 | `backend/tests/isolation/` | A/B 两账号调用 `docs_search` 结果一致（AC-10） |

### 7.2 场景清单（正常/边界/错误/越权/降级/回归）

| ID | 类型 | 输入 | 期望 |
|---|---|---|---|
| T-01 | 正常 | 「账单导入第三步怎么选账单类型」 | 命中 §4.3，`status=ok`，`hits[0].heading_path` 含「4.3」 |
| T-02 | 正常 | 「认知策略的规则覆盖是什么」 | 命中 `cognitive-strategy.md` 对应小节 |
| T-03 | 边界 | `query` 长度 2（最短） | 正常检索，不报错 |
| T-04 | 边界 | `query` 长度 200 | 正常检索；201 → 参数校验错误 |
| T-05 | 边界 | `top_n=1` / `top_n=8` / `top_n=9` | 1、8 正常；9 被 schema 拒绝 |
| T-06 | 错误 | 未配置 API key | `degraded` + `EMBEDDING_NOT_CONFIGURED` |
| T-07 | 错误 | 索引为空 | `empty` + `INDEX_EMPTY` |
| T-08 | 错误 | embedding 返回 1023 维 | 索引命令退出码 6，不写入 |
| T-09 | 越权 | 无 token 直接请求聊天 | 既有 401，工具不可达 |
| T-10 | 越权 | A/B 账号同一问题 | 结果一致（无租户差异） |
| T-11 | 降级 | rerank 超时 | `degraded` + `RERANK_UNAVAILABLE`，仍返回 5 条向量结果 |
| T-12 | 降级 | 迁移未执行（无 `kb_chunk` 表） | `degraded` + `VECTOR_EXTENSION_MISSING`，不 500 |
| T-13 | 回归 | 既有 12 个内置工具调用 | 行为不变；`test-p2`/`test-chat` 全绿 |
| T-14 | 回归 | 报告生成编排 | 不选 `docs_search`（能力不在报告白名单，`reports` 工具集不变） |

## 8. 金标

金标不得由生产输出回填，全部来自独立来源：

| 对象 | 金标来源 | 断言形式 |
|---|---|---|
| 规范化与 checksum | 手写固定样例（含 BOM/CRLF/多空行）与手算 sha256（`printf` 生成后离线核对） | 字符串相等 |
| 切片边界 | 人工从 `2026-11-18-bill-import-guide.md` 摘录 §4.1~§4.5 的期望 `heading_path` 与首句 | 逐片断言 `heading_path` 与 `content.startswith` |
| 向量排序 | 确定性桩 embedder：把词表映射到固定基向量（`hash(word) % 1024` 置 1 后归一），用朴素 Python 遍历算余弦排序 | 排序列表相等 |
| rerank 门槛 | 桩 reranker 返回固定分（如 0.29/0.30/0.31） | `score_bp` 精确 2900/3000/3100，0.30 恰好保留 |
| 真实模型冒烟 | 人工执行：`make index-docs` + 一条真实提问 | 记录输出，标记为人工证据，不进门禁 |

`score_bp` 用 `int(round(score*10000))`，单测覆盖 0.2995/0.2999 的银行家舍入边界，避免与前端展示差异。

## 9. 灰度、迁移、兼容、回滚与旧版本退出

| 项 | 方案 |
|---|---|
| 迁移顺序 | `0039_kb_helpdocs`：建扩展 → 建表 → 建 HNSW 索引。扩展缺失直接失败（AC-11），不降级为普通表 |
| 已有开发卷 | 换镜像后旧卷无扩展：CLI/迁移提示执行 `CREATE EXTENSION vector;`（需超级用户）或 `make db-reset`；不自动删卷 |
| 生产 | DBA 装扩展（H-3）→ 部署 → `make index-docs` → 冒烟一条提问；任一步失败保持旧版本（功能未上线，无用户可见回归） |
| 兼容 | 无外部消费者；工具新增不改变既有工具契约与 HTTP 接口，前端零改动 |
| 灰度 | 无灰度需求。若需临时关闭：将 `ToolSpec.enabled=False` + `DISABLED_TOOL_IDS` 登记（沿用 `attribution_summary` 下线方式），不影响对话其余能力 |
| 回滚 | 代码回滚 + `alembic downgrade 0038`（drop 三表，保留 extension）；索引数据可重建，无业务数据损失 |
| 索引重建 | 换 embedding 模型/维度 → 必须 `--force` 全量重建；维度不一致由启动校验拒绝 |
| 旧版本退出 | 不涉及旧路径；`docs/user-guide` 是唯一源，未来若迁到 CMS 需另立设计（本文不做） |
| 成本边界 | 首次索引约 40~50 片、3 次批量 embed 请求；单次提问 1 次 embed + 1 次 rerank。免费额度限速由 `KB_RATE_LIMIT_PER_SECOND` 兜底 |

## 10. 文档同步清单、HITL 与 SKIP

### 10.1 文档同步清单（实现 PR 内完成）

| 文档 | 改动 |
|---|---|
| `AGENTS.md`（根） | 内置工具计数 13→14（启用 11→12）；门禁命令补 `make index-docs`；本期增量条目 |
| `docs/architecture/v2/API-Catalog.md` | **不改**（无新端点），在 PR 说明中标注 |
| `docs/DATABASE.md` | 新增 `platform.kb_*` 三表、`vector` 扩展与镜像要求 |
| `infra/compose/docker-compose.dev.yml`、`infra/compose/docker-compose.prod.yml`、`infra/postgres/init/00-bootstrap.sql` | pgvector 镜像与扩展初始化 |
| `backend/packages/review/src/stock_review/application/chat/` 相关 AGENTS | 若存在 provider 说明，补新工具 |
| `docs/user-guide/*` | 本设计不改内容；后续新增文档自动被下次 `make index-docs` 收录 |
| `infra/.env.example` | 补 `SILICONFLOW_API_KEY`（占位空值）与 `KB_*` 默认值 |

### 10.2 待人工签署（HITL）

| ID | 事项 | 推荐 | 需要谁 |
|---|---|---|---|
| H-1 | rerank 命中门槛初值 `3000`（0.30） | 接受初值，首轮真实检索后按命中质量调整，调整只改 env | 产品/研发 |
| H-2 | 是否有 `docs/user-guide` 之外的文档需要纳入（如 `docs/guide/`） | 本期只做 `user-guide`，避免与内部开发文档混淆 | 产品 |
| H-3 | 生产库安装 `pgvector` 扩展（需 DBA/超级用户）与镜像变更窗口 | 接受，发布前完成 | 运维/DBA |
| H-4 | 免费额度与限速是否足以支撑线上检索频率（首次索引 3 次批量 + 每次提问 2 次外部调用） | 接受；不足时启用自建代理或付费额度 | 产品/运维 |

### 10.3 明确 SKIP

| 项 | 原因 |
|---|---|
| 真实硅基流动 API 的 CI 自动化测试 | 需要外网与额度，CI 一律用桩；真实调用只做人工冒烟 |
| 帮助中心前端独立检索页 / `/help` 页 | D-1 只做内置工具，页面另行立项 |
| 混合检索（BM25 + 向量）与查询改写 | 首版只做向量 + rerank，避免引入第二套打分口径 |
| 文档内图片/表格结构化解析 | 当前 3 篇为纯 Markdown，表格按文本保留即可 |
| MCP 对外暴露 `docs_search` | D-1；`mcp_exposed=false`，后续如需开放再改 spec |
| 增量索引的定时任务 | D-3 只做 `make` 命令，定时由运维另行接入 |
