# 帮助中心文档检索（RAG over pgvector）任务拆分（v1.1，已交付）

> 状态：v1.1（2026-12-22）。T-HC-01~08 已完成，逐任务证据与 SKIP 见 §3；真实外呼因本机无 key 未冒烟。
>
> 设计依据：[帮助中心文档检索开发设计 v1.0](../architecture/2026-12-22-help-center-doc-rag-design.md)。口径/契约/测试矩阵以设计为准，本文不复述。
>
> 范围基线（评审冻结）：**无新增 REST 端点**（`make api-check` 零 diff、不跑 `api-snapshot`/`sdk`）、**无前端功能改动**（仅补契约断言）、**不改金额/口径链路**。
>
> HITL：H-1（rerank 门槛 3000）与 H-2（文档范围）可随实现调整；**H-3（生产库装 pgvector）是发布前阻塞项**，未获批不得触碰 prod。

## 1. 总表

| ID | 任务 | 依赖 | 产出 | 验收 | 负责角色 | 阶段 | 执行 |
|---|---|---|---|---|---|---|---|
| T-HC-01 | 契约冻结（工具 spec / 意图 / 能力 / Data Contract） | 设计 §4.3/§5.3 | `ToolName.DOCS_SEARCH`、`Intent.HELP_DOCS`、`docs.read` 能力、`builtin.docs_search` 契约与 `SUGGESTION_CASES`；`BUILTIN_SPECS` 预注册（`enabled=False`） | 目录 15 意图（含 unknown）/14 能力/14 工具契约；`api-check` 零 diff；契约导入期 fail-fast | 后端 | 必做 | 串行（先于全部） |
| T-HC-02 | 纯计算：规范化 / checksum / 切片 | 设计 §3.2/§3.3 | `stock_core.kb.{normalize,chunking}`（零 I/O、零时钟、无 float） | 手算 sha256 与人工摘录金标；`chunk_index` 连续；`make test-core` 绿 | 后端 | 必做 | 可与 01/03 并行 |
| T-HC-03 | 数据前置：pgvector 镜像 + 迁移 0039 + ORM/仓储 + 配置 | 设计 §5.1/§5.2/§5.6 | dev 镜像与 init 扩展；`0039_kb_helpdocs`（3 表 + HNSW）；ORM/`KbRepository`；`KB_*`/`SILICONFLOW_*` 配置 | 迁移 up/down、无扩展失败有提示；`gate-rls` 登记公共表例外；mypy 绿 | 后端 | 必做 | 可与 01/02 并行 |
| T-HC-04 | 外部客户端：embedding / rerank | 03；设计 §3.4/§5.2 | `stock_platform.kb.siliconflow`（批量/超时/重试/限速/熔断/key 纪律） | 维度条数 fail-closed；429 熔断；key 不进日志；rerank 可降级 | 后端 | 必做 | 03 后串行 |
| T-HC-05 | 离线索引链：`indexer` + `make index-docs` | 02、03、04；设计 §3.2/§5.4/§6 | 扫描→比对→切片→复用→批量 embed→单文档事务；advisory lock；CLI 退出码 | 新增/未变跳过/更新/删除/chunk 复用/失败回滚/dry-run；AC-02 幂等 | 后端 | 必做 | 04 后串行 |
| T-HC-06 | 在线检索：`KbRetriever` + `docs_search` handler + facade 分支 | 01、03、04、05；设计 §3.4/§3.5/§4.4 | 召回 SQL + rerank + `score_bp`；`ToolResult` 三态/`missing[]`/citations；spec 翻 `enabled=True` | 三态与降级四例；排序金标；既有工具回归（T-13） | 后端 | 必做 | 05 后串行 |
| T-HC-07 | 规划路由与能力目录 | 01、06；设计 §5.3/§5.5 | `INTENT_ROUTES[HELP_DOCS]` + `_merge_args` 注入 `query`；能力弹窗契约断言 | 规则/LLM 两路都能选中且参数非空；前端 tsc 绿 | 后端 + 前端 | 必做 | 06 后串行 |
| T-HC-08 | 端到端验收、隔离与文档同步 | 01~07；设计 §7/§10 | T-01~T-14 取证；隔离矩阵；文档同步清单 | AC-01~AC-12 逐条有证据；门禁全绿；SKIP 如实登记 | 测试 + 后端 | 必做 | 串行（最后） |

## 2. 关键任务详情

### T-HC-01 契约冻结

**范围**

- `stock_contracts/chat/enums.py`：`ToolName.DOCS_SEARCH = "docs_search"`、`Intent.HELP_DOCS = "help_docs"`。
- `stock_contracts/chat/catalog.py`：`INTENT_CATALOG` 13→14（不含 unknown；含 unknown 共 15，边界正例「怎么导入账单」、反例「我上个月赚了多少」）；`CAPABILITY_CATALOG` 12→13（`docs.read`，含 `market.quote.read` 共 14）；`_contract("builtin.docs_search", ...)` 补 Data Contract；`SUGGESTION_CASES` 增「账单导入第三步怎么选类型？」。
- `stock_review/application/chat/provider.py`：`BUILTIN_SPECS` 13→14，**本任务 `enabled=False` 预注册**（`mcp_exposed=False`、`side_effect=read`、`risk=low`、`timeout_ms=12000`、`max_calls_per_turn=2`）；T-HC-06 落地 handler 后翻 `enabled=True` 并改计数 12。
- input_schema：`query`（string，2..200，必填）、`top_n`（integer，1..8，默认 5）、`additionalProperties=false`。

**验收**

- `test_chat_catalog.py`：意图 15 / 能力 14 / 工具契约 14，`attach_contracts` 导入期校验通过（spec 集合 == `TOOL_CONTRACTS`）。
- `test_chat_capabilities.py`：API 能力目录只暴露 `enabled=True` 的工具，故 `docs_search` 在 T-HC-01 **不出现**（仍 11 个）；契约存在性由 `test_chat_catalog.py` 的兜底目录断言覆盖，T-HC-06 启用后 API 断言改 12。
- `make api-check` 零 diff；`contracts/openapi.json` 不变。

**回滚/停止**：纯新增，删除条目即回滚；若与 `DISABLED_TOOL_IDS` 机制冲突 → 停止升级。

### T-HC-02 纯计算规范化与切片

**范围**

- `stock_core/kb/{__init__,normalize,chunking}.py`；切片参数由调用方注入，**core 不读 env**。
- normalize：去 BOM、CRLF/CR→LF、行尾空白（代码块内保留缩进）、连续 ≥3 空行压 1、文末单换行；`checksum=sha256(normalize(text))`，不掺 mtime/路径。
- chunking：ATX `^#{1,3}\s` 切 section 记 `heading_path`；段内贪心 `MAX_CHARS`；尾片不足 `MIN_CHARS` 并入上一片；超长段按空行/句号切分带 `OVERLAP_CHARS`；文本 `【{doc_title} · {heading_path}】\n{body}`；`chunk_index` 从 0 连续；长度一律字符数。
- 归一化后为空 → 返回显式空结果（落库状态由 T-HC-05 决定），core 不抛业务错误。

**验收**

- `test_kb_chunking.py`：BOM/CRLF/行尾空白/空行压缩；checksum 稳定性与单字符敏感；`MIN_CHARS` 合并；超长段落 overlap；空文件。
- 金标独立构造：手算 sha256 + 人工从 `2026-11-18-bill-import-guide.md` 摘录 §4.1~§4.5 的 `heading_path` 与首句，**不得用实现输出回填**。
- `make test-core`（含覆盖门禁）、`make typecheck`（import-linter）绿。

**回滚/停止**：新增模块，删除即回滚；若需引入分词/token → 停止（设计 §3.3-6 明确不引入）。

### T-HC-03 数据前置：镜像 + 迁移 0039 + ORM/仓储

**范围**

- dev：`infra/compose/docker-compose.dev.yml` 的 `db.image` → `pgvector/pgvector:pg16`；`infra/postgres/init/00-bootstrap.sql` 两处各加 `CREATE EXTENSION IF NOT EXISTS vector;`。
- 迁移 `backend/migrations/versions/0039_kb_helpdocs.py`：建扩展 → `platform.kb_document` / `kb_chunk` / `kb_ingest_run`（列/约束按设计 §5.1）→ `kb_chunk_doc_idx` + `hnsw (embedding vector_cosine_ops) WITH (m=16, ef_construction=64)`；`downgrade()` drop 三表、**不 drop 扩展**。
- ORM 三模型（`schema="platform"`）与 `KbRepository`（公共数据，**无 `user_id`**，docstring 注明例外）；枚举列 `text` + 应用层校验。
- `pyproject.toml` 增 `pgvector`；`Settings` 增 §5.2 全部变量；启动校验 `KB_EMBEDDING_DIM` 与 `vector(1024)` 一致，不一致 fail-fast。
- `docs/DATABASE.md` 增 0039 条目；`stock_api/version.py::SCHEMA_VERSION` bump。

**验收**

- `make db-up` 后 `STOCK_DB_PORT=5433 uv run alembic upgrade head` → `downgrade -1` → 再 upgrade；`make migrate-check` 无漂移。
- `test_migrations.py`：0039 up/down；**无 `vector` 扩展时迁移失败且报错含 `pgvector`**（AC-11），不静默跳过。
- `make gate-rls`：三表在 `scripts/ci/gate_rls_coverage.py` 显式登记为无 RLS 公共表。
- `uv run mypy backend/packages/platform` 绿；`KbRepository` 方法无 `user_id` 参数。

**回滚/停止**：`alembic downgrade 0038` 删表保留扩展；**H-3 未批准禁止改 prod compose 或执行 prod 迁移**。旧开发卷无扩展只提示手工 `CREATE EXTENSION` 或 `make db-reset`，不自动删卷。

### T-HC-04 embedding / rerank 客户端

**范围**

- `stock_platform/kb/siliconflow.py`：`embed(texts)`（`KB_EMBED_BATCH=16`）、`rerank(query, docs, top_n)`；`KB_HTTP_TIMEOUT_S`、`KB_MAX_RETRIES`（仅传输层）、`KB_RATE_LIMIT_PER_SECOND` 令牌桶。
- 失败分类：4xx（除 429）不重试；连续 3 次 429/403 熔断整批 fail-closed；维度/条数不符抛错不写部分结果。
- key 缺失 → `KbNotConfiguredError`；key 只在模块内读取，禁止打印、禁止进日志/`ToolResult`/`chat_llm_call`。

**验收**

- `test_kb_siliconflow.py`：embed 成功/维度不符/条数不符；429 重试与熔断；4xx 不重试；rerank 超时抛可降级异常；key 缺失；caplog 与异常文本无 key 明文。

**回滚/停止**：新增模块，删除即回滚；若需新增供应商目录或改 chat 供应商配置 → 停止（设计 §2）。

### T-HC-05 离线索引链

**范围**

- `stock_platform/kb/indexer.py`：扫描 `KB_DOCS_DIR`（`resolve()` 前缀校验，拒绝 `..`）→ normalize/checksum → 与 `kb_document.checksum` 比对（同→skip、新/变→切片）→ 同 `content_sha256` 复用 embedding → 批量 embed → **单文档单事务** delete+insert → 记 `kb_ingest_run`；盘上消失 → `status='missing'` 并删 chunk。
- 单飞：`pg_try_advisory_lock(hashtext('kb_index_docs'))`，拿不到退出码 3；索引期间在线检索读旧数据。
- `stock_api/cli.py` 增 `index-docs` + `Makefile` 目标；参数 `--dry-run/--force/--path/--max-files`；退出码 `0/2/3/4/5/6`；输出单行统计。

**验收**

- `test_kb_indexer.py`：新增/未变跳过/更新/删除/chunk 复用/单文档失败回滚（`status=failed`+`EMBED_FAILED`，旧 chunk 保留）/advisory lock 抢占/`--dry-run` 零外部调用与零写入。
- CLI：无 key→4、无扩展→5、参数或目录错→2、持锁→3、批处理失败→6 且旧索引不变。
- 集成：连续两次执行第二次 `new=0 updated=0 deleted=0`，`kb_chunk` 行数与 `embedded_at` 不变（AC-02）。

**回滚/停止**：索引可重建，回滚代码后保留表，`--force` 可全量重算；若需写 `audit_log` 或调 API → 停止（设计 §6 只写 `kb_ingest_run`）。

### T-HC-06 在线检索与工具 handler

**范围**

- `stock_platform/kb/retriever.py`：按 §3.4 SQL 召回 Top-20（`d.status='indexed'`、`embedding IS NOT NULL`）→ rerank Top-5 → `score_bp/similarity_bp` 转 int → 门槛 `KB_RERANK_MIN_SCORE_BP`。
- `stock_review/application/chat/kb.py`：`ToolResult`（`status/query_chars/hits/hit_count/citations/missing/data_as_of`），`snippet≤400` 不摘要改写，citations 沿用 `[[n]]`。
- `facade.py`：可选 `kb_retriever` 注入（测试桩），执行分支 `if tool is ToolName.DOCS_SEARCH`。
- `provider.py`：`docs_search` 翻 `enabled=True`，计数断言改 14 内置 / 12 启用。

**验收**

- `test_chat_kb_tool.py`：三态、`missing[]` 透传、`score_bp` 为 int、`snippet` 截断、citations 连续、异常收敛为 `ToolResult.error`。
- 集成：桩 embedder 建索引后排序符合朴素余弦金标；删文档后不再命中。
- 降级：无 key→`EMBEDDING_NOT_CONFIGURED`；空索引→`INDEX_EMPTY`；表/扩展缺失→`VECTOR_EXTENSION_MISSING` 且不 500；rerank 失败→`RERANK_UNAVAILABLE` + `rerank_used=false`。
- schema 拒绝未知字段、`query>200`、`top_n=9`；单轮 ≤2 次；`make test-chat`、`make test-p2` 绿。

**回滚/停止**：`enabled=False` + `DISABLED_TOOL_IDS` 登记即下线；若必须把向量 SQL 放进 `stock_delivery` → 停止（分层禁令）。

### T-HC-07 规划路由与能力目录

**范围**

- `stock_delivery/chat/tools/planner.py`：`INTENT_ROUTES[Intent.HELP_DOCS] = (CapabilityRoute("docs.read"),)`；`_merge_args` 注入 `query = resolved_query or 原问题`。
- LLM planner 仅由 `ToolSpec` 渲染获得新工具，不改协议、不 bump `prompt_version`。
- 前端：能力弹窗与空态 chips 走 `GET /chat/capabilities`，**只补契约断言**（工具表出现「帮助文档」）。

**验收**

- `test_tools.py`：目录含 `builtin.docs_search`、`_filter_args` 拒绝未知字段、每轮上限 2。
- `test_llm_planner.py` 与规则兜底用例：「怎么导入账单」→ `help_docs` → `docs_search` 且 `args.query` 非空。
- 前端契约断言绿；`make lint`（前端 tsc）绿。

**回滚/停止**：删除一条路由即回滚；若需改 planner 协议或提示词版本 → 停止（超出设计范围）。

### T-HC-08 端到端验收与文档同步

**范围**

- 取证：首跑/复跑（AC-01/02）、改文（AC-03）、删文（AC-04）、真实提问命中 §4.3（AC-05，人工冒烟）、四类降级（AC-06/07/08/11）、只读与上限（AC-09）、A/B 一致（AC-10）、门禁（AC-12）。
- 隔离：`backend/tests/isolation/` 增 A/B 同问一致；工具不出现在管理员专属能力。
- 文档同步（设计 §10.1）：根 `AGENTS.md`（内置工具 13→14 / 启用 11→12、门禁补 `make index-docs`、本期增量条目）、`docs/DATABASE.md`、`infra/compose/*.yml`、`infra/postgres/init/00-bootstrap.sql`、`infra/.env.example`、review chat 相关 AGENTS；`API-Catalog.md` 不改并在 PR 说明标注「无新增端点」。

**验收**

- `make lint`、`make typecheck`、`make test-p2`、`make test-core`、`make gate-rls`、`make api-check` 全绿。
- T-01~T-14 逐条记录输入/期望/实际；真实模型冒烟标注「人工证据，不进门禁」。
- 文档同步逐项 diff；`sdk` 无变化。

**回滚/停止**：整体回滚 = 代码回滚 + `alembic downgrade 0038`（保留扩展）；**H-3 未批准不部署 prod**；H-1 门槛偏离 3000 需在验收记录写明依据。

## 3. 进度与证据

| ID | 状态 | 证据 |
|---|---|---|
| T-HC-01 | completed | 2026-12-22 契约冻结完成。改动：`enums.py`（`DOCS_SEARCH`/`HELP_DOCS`）、`catalog.py`（`help` 域 + `help_docs` 意图 + `docs.read` 能力 + 契约 + 建议问法）、`provider.py`（`_spec` 增 `mcp_exposed` 参数，`docs_search` 预注册 `enabled=False`）。证据：`pytest tests/unit/contracts/test_chat_catalog.py tests/unit/review/test_chat_provider.py tests/unit/delivery/chat/test_tools.py tests/unit/delivery/chat/test_llm_planner.py -q` → 43 passed；`STOCK_DB_PORT=5433 pytest tests/api/test_chat_capabilities.py -q` → 4 passed；`make api-check` → 通过（端点覆盖/operationId/错误码/示例 0 违规、`openapi.json` 零 diff）；`mypy packages/contracts packages/review` → 无问题；`ruff check` 通过。基线提示：`ruff format --check backend` 在 25 个与本任务无关的旧文件上有格式漂移（ruff 0.17.1），非本次改动引入（本次改动的 4 个文件已格式化）。 |
| T-HC-02 | completed | 2026-12-22 纯计算完成。新增 `stock_core/kb/{__init__,normalize,chunking}.py`（零 I/O、零时钟、无 float；切片参数由调用方注入）。实现口径：H1 视为文档标题不进路径；同节尾片 < `MIN_CHARS` 并入上一片（单节小片不跨节合并，保住各自标题便于 AC-05 检索）。证据：`pytest tests/unit/core --cov=stock_core --cov-fail-under=100 -q` → 715 passed / **100.00%**；`test_kb_chunking.py` 真实文档金标断言 §4.1~§4.5 标题路径与首句（人工摘录）+ checksum 金标为 `shasum -a 256` 手算常量；`mypy packages/core` → 66 files no issues；`ruff check`/`ruff format --check` 通过。 |
| T-HC-03 | completed | 2026-12-22 数据前置完成。改动：`infra/compose/docker-compose.dev.yml` 换 `pgvector/pgvector:pg16`；`infra/postgres/init/00-bootstrap.sql` 两处加 `CREATE EXTENSION vector`；迁移 `0039_kb_helpdocs`（先校验扩展可用性，缺失/无权限均抛含 pgvector 的 RuntimeError）；ORM `KbDocument/KbChunk/KbIngestRun`（HNSW 索引同源）；`KbRepository`（无 `user_id`，docstring 注明公共数据例外）；`Settings` 增 `KB_*`/`SILICONFLOW_*` + 维度/切片参数 fail-fast；`pgvector>=0.3` 依赖；`docs/DATABASE.md` 0039 条目；`SCHEMA_VERSION` bump。证据：`alembic upgrade head` → `downgrade -1`（kb 表 0）→ `upgrade head`（3 表）全部成功；`alembic check` → `No new upgrade operations detected`；`STOCK_DB_PORT=5433 make gate-rls` → 全绿（三表无 `user_id`，门禁只扫租户表，无需豁免登记）；`mypy packages/platform` → 无问题；`pytest tests/unit/platform/test_kb_migration.py` → 4 passed（含 AC-11 缺扩展 fail-fast）。**环境提示**：本机 5432 的 `stock_owner` 无 superuser，迁移会给出「由 DBA 执行 CREATE EXTENSION」的明确错误；本次已用超级用户 `bean` 手工建扩展后重跑成功。 |
| T-HC-04 | completed | 2026-12-22 外呼客户端完成。新增 `stock_platform/kb/siliconflow.py`：`embed`（按 `KB_EMBED_BATCH` 分批、条数/维度不符 fail-closed）、`rerank`（每篇截断 2000 字、`score_bp=int(round(x*10000))` 且 0~10000 截断、降序取 top_n）、`_RateLimiter`（令牌桶）、仅传输层/429/5xx 重试、连续 3 次 429/403 熔断、key 缺失 `KbNotConfiguredError`（key 不进日志/异常文本）。依赖显式声明 `httpx>=0.27`。证据：`STOCK_DB_PORT=5433 pytest tests/unit/platform/test_kb_siliconflow.py` → 13 passed（成功/分批保序/维度不符/条数不符/401 不重试且异常无 key/429 重试成功/连续 429 熔断且下次零请求/传输错误重试/缺 key 零 HTTP/rerank 排序与标度/rerank 失败可降级/坏 payload/空输入）；`make typecheck` 与 `mypy packages/platform` → 无问题；`ruff check`/`format` 通过。 |
| T-HC-05 | completed | 2026-12-22 离线索引链完成。新增 `stock_platform/kb/indexer.py`（扫描→checksum 比对→切片→同 sha 复用 embedding→批量 embed→单文档单事务→`kb_ingest_run`；advisory lock 先于 start_run；dry-run 只读）；`cli.py` 增 `index-docs`（`--dry-run/--force/--path/--max-files`，退出码 0/2/3/4/5/6）；`Makefile` 增 `index-docs`；`tests/conftest.py` 清库纳入 kb 三表。证据：`STOCK_DB_PORT=5433 pytest tests/integration/test_kb_indexer.py` → 12 passed（AC-01 首跑 2 文档 2 切片且 `vector_dims=1024`；AC-02 复跑 new/updated/deleted=0、切片 id+embedded_at 字符串完全一致；AC-03 仅改 a.md 时只调用 1 次 embedding 且 b 的切片不变；AC-04 删文件后 `status=missing`、切片 0；dry-run 零写入且能报 deleted；EMPTY_DOCUMENT/EMBED_FAILED 保留旧切片；持锁退出码 3）；`make index-docs ARGS='--dry-run'` → `new=3 ... chunks=76 embed_calls=0`（真实 3 篇帮助文档，33/8/35 片）；`make index-docs` → 真实首跑 `new=3 chunks=76 embed_calls=7`，复跑 `new=0 updated=0 deleted=0 skipped=3 chunks=0`，两次 `kb_chunk(id, embedded_at)` 聚合 md5 完全一致；`make index-docs ARGS='--path ../etc'` → 明确报错退出码 2；未配 key 时退出码 4（已于 2026-12-22 补 key 前后各验证一次）。基线：`tests/unit/platform/test_report_templates.py` 2 条断言失败为存量问题（本次未改报告模板）。 |
| T-HC-06 | completed | 2026-12-22 在线检索完成。新增 `stock_platform/kb/retriever.py`（pgvector 余弦 Top-K SQL → rerank → `*_bp` 整数 → 门槛过滤；扩展/密钥/空索引/陈旧/rerank 五类降级码 + 实现补充 `EMBEDDING_UNAVAILABLE`）；`stock_review/application/chat/kb.py`（`ToolResult` + `snippet≤400` 不改写 + `citations` 与 hits 一一对应）；`facade.py` 增 `DOCS_SEARCH` 分支与可注入 `kb_retriever`；`provider.py` 翻 `enabled=True`（仅内置，`mcp_exposed=False`）。证据：`STOCK_DB_PORT=5433 pytest tests/integration/test_chat_kb_tool.py` → 9 passed（排序/门槛、snippet 401 截断、无 key=EMBEDDING_NOT_CONFIGURED、空索引=INDEX_EMPTY、rerank 失败=RERANK_UNAVAILABLE+`rerank_used=false`+回退向量序、`INDEX_STALE`、扩展缺失降级、`score_bp` 为 int）；契约/工具/能力回归 `pytest tests/unit/contracts/test_chat_catalog.py tests/unit/review/test_chat_provider.py tests/unit/delivery/chat/test_tools.py tests/api/test_chat_capabilities.py` → 40 passed（启用工具 11→12、能力目录出现 `builtin.docs_search`）；`mypy packages/platform packages/review` → 155 files no issues；ruff 通过。**SKIP**：真实 rerank/embedding 外呼（无 key）。 |
| T-HC-07 | completed | 2026-12-22 规划路由完成。`planner.py`：`INTENT_ROUTES[Intent.HELP_DOCS] = (CapabilityRoute("docs.read"),)`；`_merge_args` 对 `docs_search` 注入 `query = resolved_query or "帮助文档"`（截断 200）；LLM planner 未改协议/`prompt_version`，新工具由 `ToolSpec` 自动渲染。前端无功能改动：能力弹窗与空态 chips 全部来自 `GET /chat/capabilities`，`docs_search` 自动出现；`make typecheck` 的 `apps/web tsc --noEmit` 通过。证据：`pytest tests/unit/delivery/chat/test_tools.py tests/unit/delivery/chat/test_llm_planner.py` → 21 passed（规则路由 query 注入与兜底词、`validate_args` 拒绝未知字段/超 200 字/top_n=9、执行器返回 `TOOL_ARGUMENT_INVALID`、`render_plan_system` 含 `builtin.docs_search`、`_parse_plan` 接受合法 docs_search 并拒绝未知参数）；`mypy packages/delivery` → 23 files no issues；`make typecheck` → import-linter 5 kept / tsc 全绿。**SKIP**：真实 LLM 规划冒烟（无 `SILICONFLOW_API_KEY`/模型上下文），以规则兜底 + 解析单测覆盖。 |
| T-HC-08 | completed（含 SKIP） | 2026-12-22 验收与文档同步完成。**AC 取证**：AC-01/02/03/04 → `tests/integration/test_kb_indexer.py`（首跑/幂等/仅改文档重写且只 1 次 embedding/删文档 missing）；AC-06/07/08 → `tests/integration/test_chat_kb_tool.py`（`EMBEDDING_NOT_CONFIGURED` / `INDEX_EMPTY` / `RERANK_UNAVAILABLE`+`rerank_used=false`）；AC-09 → `test_docs_search_schema_rejects_unknown_and_out_of_range` + 执行器 `TOOL_ARGUMENT_INVALID`；AC-10 → `tests/isolation/test_kb_public_docs.py`（A/B 同问 `data`/`citations` 完全一致 + 仓储无 `user_id`）；AC-11 → `tests/unit/platform/test_kb_migration.py`（缺扩展 fail-fast + 无权限提示）；AC-12 → 门禁见下。**门禁**：`make typecheck` 全绿（mypy strict + import-linter 5 kept + web tsc）；`api-check`、`api-snapshot --check`、`gate_endpoint_coverage`、`gate_tenant_coverage` 全绿（**零新增端点**，`openapi.json` 无 diff）；`pytest tests/contract` 124 passed；`pytest -m isolation` 298 passed；`pytest tests/unit/core --cov=stock_core --cov-fail-under=100` 715 passed / 100%；`pytest tests/unit/review tests/integration -m 'not live'` 680 passed / 1 failed（**存量**：`test_assets_incremental` 期望 holdings 版本 `1.0|`，实得 `1.1|2.9`，与本次无关）；KB 新增用例合计 `40 passed`（索引 12 + 工具 9 + 隔离 2 + 客户端 13 + 迁移 4）；聊天相关 API 回归 21 passed。**文档同步**：根 `AGENTS.md`（内置/启用 14/12、新增本期条目、门禁加 `make index-docs`）、`docs/DATABASE.md`（0039）、`infra/compose/docker-compose.dev.yml`、`infra/postgres/init/00-bootstrap.sql`、`infra/.env.example`、`docs/guide/star-assistant/01-developer-architecture.md`、`docs/architecture/2026-11-20-intelligent-assistant-design.md`、设计文档状态改「已交付」；`API-Catalog.md` 未改（无新增端点）。**真实冒烟（2026-12-22 补 `SILICONFLOW_API_KEY` 后）**：① AC-05 已真实验证——`make index-docs` 真实入库 3 文档 / 76 切片 / 7 次 embedding（复跑 `skipped=3` 且切片哈希不变）；在新进程 API（8001，避免 8000 旧环境变量）提问「账单导入第 3 步怎么选账单类型」→ `understanding.intents=[help_docs]`、调用 `builtin.docs_search` 1 次（737 ms）、top1 命中 §4.3（`score_bp=9956`/`similarity_bp=8323`），回答以《账单导入用户指南》4.3 开篇并带 `[[1]]`~`[[5]]` 出处。**SKIP（如实登记）**：① 上游 429/403 熔断与 rerank 5xx 只有桩验证（真实服务未制造故障）；② 完整 `pytest tests/api` 在本机 >10 分钟被挂起（非失败），已用聊天相关 21 条 API 回归替代；③ `make lint` 的 `ruff format --check backend` 在 25 个存量未格式化文件上失败（非本次改动，本次 4 个文件已格式化，`ruff check` 通过）；④ `infra/compose/docker-compose.prod.yml` 未动——prod 无内置 db 容器，生产装 pgvector 属 **H-3** 未批准项。 |
