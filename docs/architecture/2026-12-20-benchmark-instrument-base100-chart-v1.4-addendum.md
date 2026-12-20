# 基准目录与三线看板 v1.4 小修订（r4 四项定稿）

日期：2026-12-20 · 关联设计：[v1.3](2026-12-20-benchmark-instrument-and-base100-chart.md) ·
评审：[r4 High 放行](../../reviews/2026-12-20-design-review-benchmark-instrument-base100-r4-high.md)

本文只记录 r4 的 4 个**非阻塞项**在实现期定稿的口径，不改变 v1.3 的其余结论。

## 1. `n_points` 谓词（旧口径废止）

`n_points = min(limit, 可绘制点数)`，不再沿用旧的「最近 N 个资产行」计数。可绘制点：

```
on_axis ∧ !blocked ∧ (total_assets_units > 0 ∨ 累积收益 C 非空)
```

- 服务端从最新资产行回溯，累计达到 `limit` 即停，`window_start` 为最旧可绘制点；
  历史不足 `limit` 时窗口取**全部**资产行（含窗口前的周末/节假日/pre_base 行）。
- `blocked`、周末、节假日、`pre_base` 行保留在 `points`/原始表，但**不占** `limit`。
- 回归：`test_api_085_assets_chart.py`（周末/blocked/三线基期）与
  `test_api_085_all_zero_assets_is_empty_not_degraded`。

## 2. `empty` 与 `CUM_RETURN_UNAVAILABLE` 优先级

- **无任何可绘制线**（`n_points==0` 且无 blocked 行）→ 顶层 `status="empty"` 优先。
- 有可绘制总资产线、但累积收益/基准不可用 → `status="degraded"` +
  `degraded_reasons`（如 `CUM_RETURN_UNAVAILABLE` / `BENCHMARK_NO_OVERLAP`）。
- 实现：`asset_chart.build_asset_chart` 顶层状态判定顺序为 empty → degraded → ok。

## 3. 新鲜度锚点使用用户 `data_ready_after`

- 锚点 = 最近已完成交易日：`now < data_ready_after` 回退一日，周末顺延；默认 16:30。
- 用户改成 18:00 时，18:00 前仍锚到上一交易日（不再写死 16:30）。
- 实现：`stock_review.application.benchmark.fresh_anchor(clock, data_ready_after)`；
  回归：`test_benchmark_resolver.py`（16:30/18:00、周末、周一盘前、非法值兜底）。

## 4. `not_found` 用户基准的夜间同步策略

- `sync-benchmark` 收集「系统默认 + 全部用户在用的 `benchmark_id` + 3 个历史别名」；
- 目录中不存在的 `not_found` 基准**跳过并记录**（不猜测、不写行情、不回退默认）；
- 历史别名按代理 ETF 行情键同步；指数走 `index_v1` 独立覆盖版本。
- 实现：`stock_api.cli._sync_benchmark`（`--dry-run` 打印跳过项）。

## 兼容与退出

- `GET /settings` 的 `benchmark_id` 字段被 `benchmark` 对象取代；`PATCH /settings`
  携带 `benchmark_id` 仅兼容忽略（不 4xx），基准改走 `PUT /settings/benchmark`。
- `PUT /settings/benchmark` 接受 `benchmark_id=null`：恢复系统默认，`benchmark_source=default`
  （仍走 If-Match/CAS、幂等、审计；冲突 409），满足 AC-18。
- `GET /assets/chart` 的 `v` 保留为 deprecated；三线字段为空时显式 `null`。
- `GET /nav` 的 `benchmark` 参数改为可选（缺省跟随用户设置），响应新增
  `benchmark_name`/`benchmark_status`，`benchmark_id` 必填且不做静默回退。
