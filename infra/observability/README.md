# stock-analyze 可观测性接入（Prometheus → Grafana）

本目录只包含两类可直接使用的产物：

| 文件 | 用途 |
|---|---|
| `prometheus/prometheus.yml` | Prometheus 抓取 `api:8000/metrics` 的配置 |
| `grafana/dashboards/stock-analyze-observability.json` | 可直接导入的 Grafana 看板（16 个面板 + 说明） |

Grafana 实例：<https://grafana-8qpx0l89.grafana.tencent-cloud.com/?orgId=1>

## 0. 前提

- 指标端点是 **根路径 `/metrics`**（不是 `/api/v1/metrics`），实现见
  [ops.py](../../backend/services/api/src/stock_api/routers/ops.py#L102-L104)。
- `/metrics` 不经过 web nginx，公网不可达；Prometheus / 托管 Grafana 必须能通过
  内网或公网访问到该端口。Docker 起栈默认不发布 8000，需要叠加
  `infra/compose/docker-compose.metrics.yml`（`METRICS_BIND_IP` 控制绑定地址）。
- 行情类指标只在 `MARKET_MODE=live` 且 `MARKET_LIVE_CACHE_ENABLED=true` 时产生；
  replay 模式下这组序列为空属正常。

## 1. 配置 Prometheus 抓取

### 1.1 自建 Prometheus（与 api 同一 compose 网络）

把 [prometheus/prometheus.yml](prometheus/prometheus.yml) 挂载为
`/etc/prometheus/prometheus.yml`，target 默认 `api:8000`：

```bash
docker run -d --name prometheus \
  --network stock-analyze_sa-net \
  -p 9090:9090 \
  -v "$PWD/infra/observability/prometheus/prometheus.yml:/etc/prometheus/prometheus.yml:ro" \
  prom/prometheus:latest
```

网络名以 `docker network ls` 实际输出为准。验证：

```bash
curl -s http://127.0.0.1:9090/api/v1/targets | grep -o '"health":"[^"]*"'
curl -s http://127.0.0.1:8000/metrics | grep '^sa_' | head
```

### 1.2 多副本（`--scale api=N`）

固定宿主端口无法与多副本共存。改用文件里已给出的 `dns_sd_configs` 段，
让 Prometheus 直接在 `sa-net` 内按服务 DNS 发现所有 `api` 容器。

### 1.3 腾讯云托管 Prometheus（TMP）

TMP 通常不支持直接上传 `prometheus.yml`。在 TMP 控制台新建抓取任务，填写：

| 项 | 值 |
|---|---|
| Job 名 | `stock-analyze-api` |
| 抓取路径 | `/metrics` |
| 协议 / 端口 | `http` / `8000` |
| 目标 | `api:8000`（同 VPC 内网）或云主机内网 IP:8000 |
| 抓取间隔 | `15s` |

若 Prometheus 不在容器网络内，先把 `METRICS_BIND_IP` 设为该云主机内网网卡地址，
并用安全组只放行 Prometheus 所在网段访问 8000。

## 2. 配置 Grafana 数据源

1. 打开 <https://grafana-8qpx0l89.grafana.tencent-cloud.com/?orgId=1> 并登录。
2. 左侧 **Connections → Data sources → Add new data source → Prometheus**。
3. 填写：
   - **Prometheus server URL**：自建 Prometheus 填 `http://<host>:9090`；
     使用 TMP 时填 TMP 控制台给出的 HTTP API 地址（或直接选腾讯云监控数据源）。
   - **Access**：`Server (default)`（由 Grafana 服务端发起请求）。
   - **Scrape interval**：`15s`（与抓取配置一致）。
   - 若 Prometheus 开启了鉴权，在 **Authentication** 里补 Basic Auth / Header。
4. **Save & test**，应显示 `Successfully queried the Prometheus API`。

> 托管 Grafana 必须能访问到 Prometheus 地址：自建 Prometheus 需要公网可达并加访问控制，
> 或者把 Prometheus 部署在腾讯云同 VPC 内使用内网地址。

## 3. 导入 Dashboard

1. **Dashboards → New → Import**。
2. **Upload JSON file**，选择
   `infra/observability/grafana/dashboards/stock-analyze-observability.json`。
3. 在 `Prometheus` 下拉框选择第 2 步建好的数据源（对应 JSON 里的
   `${DS_PROMETHEUS}` 输入）。
4. **Import**。看板 `uid=sa-observability`，默认时间范围最近 6 小时、30s 刷新。

看板内容：

| 分组 | 面板 |
|---|---|
| HTTP | 当前 RPS、5xx 错误率、并发请求、P95 延迟、按状态码请求量、p50/p95/p99、Top 10 路由、并发趋势 |
| 行情 | 拉取次数（ok/empty/error）、拉取耗时 P95、缓存命中率、失败原因、stale fallback |
| 聊天 Planner | 规划次数（mode × result）、规划耗时 P95、fallback 占比 |

## 4. 指标清单（以代码实际埋点为准）

**有数据：**

| 指标 | 标签 | 埋点位置 |
|---|---|---|
| `sa_http_requests_total` | `method`、`route`、`status` | [middlewares.py](../../backend/services/api/src/stock_api/middlewares.py#L74-L76) |
| `sa_http_request_duration_seconds` | `method`、`route` | 同上 |
| `sa_http_inflight` | — | 同上 |
| `sa_market_fetch_total` | `result=ok/empty/error` | [market_live.py](../../backend/packages/platform/src/stock_platform/market_live.py#L479-L516) |
| `sa_market_fetch_seconds` | `result` | 同上 |
| `sa_market_fetch_errors_total` | `reason=unavailable/invalid_data` | 同上 |
| `sa_market_cache_hits_total` | `cache=hit/miss` | [market_live.py](../../backend/packages/platform/src/stock_platform/market_live.py#L1139-L1169) |
| `sa_market_cache_stale_fallback_total` | — | 同上 |
| `sa_chat_planner_total` | `mode=llm/rules`、`result=success/repaired/fallback/rules` | [runtime.py](../../backend/packages/delivery/src/stock_delivery/chat/runtime.py#L389-L399) |
| `sa_chat_planner_duration_seconds` | `mode` | 同上 |

**只定义、未埋点（看板故意不展示）：**

`sa_jobs_total`、`sa_job_duration_seconds`（`observe_job` 装饰器未被调用）、
`sa_sse_connections`、`sa_reconciliation_breaks_total`。定义见
[obs.py](../../backend/packages/platform/src/stock_platform/obs.py#L32-L35)。

## 5. 口径与已知限制

- **HTTP `route` 是原始路径**：middleware 取 `scope["path"]`，带 ID 的路径（如
  `/api/v1/trades/trd_xxx`）会产生高基数序列。看板已提供 `route` 变量和 Top 10 面板；
  若序列过多，建议后续把 middleware 改成路由模板（`request.scope["route"].path`）。
- **`/metrics` 自抓取**：抓取本身也会计入 `sa_http_requests_total`，所有 HTTP 面板已用
  `route!="/metrics"` 排除。
- **行情指标** 只覆盖 live 缓存适配器；`MARKET_MODE=replay` 时无序列，面板为空是预期。
- **Planner 指标** 在 `CHAT_PLANNER_MODE=rules` 下也会产生（`mode="rules"`），
  因此 fallback 占比只在 `mode="llm"` 时有意义；需要区分时在查询里加
  `{mode="llm"}`。

## 6. 后端日志排查方案（Prometheus 不采集日志）

**结论**：Prometheus 只采集 metrics，不采集日志；Grafana 指标里也查不到日志。
本项目的日志由 API / worker 直接写到容器 stdout，生产环境是 JSON 行。排查时用
`docker compose logs` / `docker logs` 读取容器日志，**不需要进入容器找日志文件，也不要试图用 Prometheus 查日志**。

### 6.1 日志实际落在哪里

- API / worker 启动时调用
  `configure_logging(settings.log_level, json_output=settings.env == "prod")`
  （[app.py](../../backend/services/api/src/stock_api/app.py#L160) /
  [runner.py](../../backend/services/worker/src/stock_worker/runner.py#L77)）：
  `STOCK_ENV=prod` 输出 JSON，`local` / `test` 输出控制台文本。
- 生产编排使用 Docker `json-file` 日志驱动，单容器上限 `20m × 5`
  （[docker-compose.prod.yml](../compose/docker-compose.prod.yml#L33-L37)）。
  日志由 Docker 保存在宿主机的容器日志目录；**容器内 `/app` 下没有日志文件**，
  所以 `docker compose exec api sh` 进去找不到日志。
- HTTP 访问日志由 `RequestContextMiddleware` 输出，字段包括 `event=http.request`、
  `method`、`path`、`status`、`duration_ms`、`request_id`、`user_id`；中间件优先透传
  上游 `X-Request-ID`，并在响应头回写 `x-request-id`
  （[middlewares.py](../../backend/services/api/src/stock_api/middlewares.py#L34-L84)）。

### 6.2 标准排查命令

先定义 compose 命令（生产文件路径以实际部署为准）：

```bash
COMPOSE="docker compose --env-file infra/.env.prod -f infra/compose/docker-compose.prod.yml"
```

```bash
# 实时跟踪 api + worker（多副本会按容器名前缀聚合）
$COMPOSE logs -f --tail=200 api worker

# 单服务、按 level 过滤（prod JSON）
$COMPOSE logs --no-log-prefix --no-color --since 24h api 2>&1 \
  | jq -Rr 'fromjson? | select(.level=="error")'

# 用 x-request-id 串起一次请求的全部日志
$COMPOSE logs --no-log-prefix --no-color --since 1h api 2>&1 \
  | jq -c 'select(.request_id=="<x-request-id>")'

# 只看 5xx
$COMPOSE logs --no-log-prefix --no-color --since 1h api 2>&1 \
  | jq -c 'select(.event=="http.request" and (.status|tonumber)>=500)'

# 慢请求（>1s）
$COMPOSE logs --no-log-prefix --no-color --since 1h api 2>&1 \
  | jq -c 'select(.event=="http.request" and .duration_ms>1000)'

# worker 任务 / 心跳
$COMPOSE logs --no-log-prefix --no-color --since 1h worker 2>&1 \
  | jq -c 'select((.event|startswith("job.")) or (.event|startswith("worker.")))'

# 多副本时定位到具体容器
docker ps --format '{{.Names}}' | grep stock-analyze-api
docker logs --since 15m -t <container-name> 2>&1 | jq -c 'select(.level=="error")'

# 服务器没有 jq 时的兜底
$COMPOSE logs --no-color --since 30m api 2>&1 | grep -E '"level":"error"|"status":5'
```

注意：

- `local` / `test` 环境是控制台文本格式，`jq` 不适用；需要 JSON 时设
  `STOCK_ENV=prod` 后重启，或直接用 `grep`。
- `docker compose down`、重新 `up`（容器重建）或滚动发布后，旧容器日志会随容器删除。
- 日志按架构约定不记录金额、明文交易等敏感信息（NFR-1），不要期望从日志里取业务明细。

### 6.3 从 Grafana 指标到日志的定位顺序

1. 在 Grafana 看板确认异常：5xx 错误率、P95 延迟、行情失败原因、Planner fallback。
2. 记下异常时间窗、`route`、`status`——metrics 里没有 `request_id`，只能先缩小范围。
3. 从浏览器 Network 响应头或网关访问日志拿到 `x-request-id`，按 6.2 的 `jq` 过滤，
   得到同一请求的完整日志链。
4. 任务类问题从 worker 日志取 `job id`，再查 `GET /api/v1/jobs/{job_id}` 与任务事件。
5. 一句话：**指标回答“哪条路、什么时候、多严重”，日志回答“具体为什么”**。

### 6.4 保留期与升级路径

- 当前上限约 `20m × 5 = 100MB/容器`，且容器重建后丢失，只适合近期排障。
- 需要跨发布、多副本、长期检索时，再引入 Promtail（采集 Docker 容器日志）+ Loki，
  在 Grafana 添加 Loki 数据源，用 `{service="api"} | json | request_id="..."` 查询。
  这是后续增强，不是当前默认栈的一部分。
