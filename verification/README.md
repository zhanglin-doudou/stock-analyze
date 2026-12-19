# 认知策略 P1 前端验收取证（mock 环境）

> 本目录不属于前端交付物，不进入 `frontend.patch`。mock 只用于本机无 PostgreSQL/Docker 时的浏览器取证；
> 真实后端复跑请直接跳过 mock，见第 4 节。

## 1. 启动方式

```bash
# 1) mock API（127.0.0.1:8000，固定种子：s1 低频持有策略 / run1 评估 / 2 条已确认规则）
node verification/strategies-mock.mjs

# 2) 前端 dev server（Vite 代理 /api -> 127.0.0.1:8000，见 vite.config.ts L85-88）
cd frontend && pnpm --filter web dev --port 5173
```

mock 账号切换：Cookie `sa_refresh=main` 为有数据账号，`sa_refresh=empty` 为全新空账号（用于空态）。
真实后端请改用固定测试账号 `1234@dev.com / 1234` 登录。

## 2. 验证脚本

| 脚本 | 用途 |
|---|---|
| `verification/verify-strategies.mjs` | 28 条断言 + 16 张桌面截图，复用已启动桌面 Chrome（CDP `127.0.0.1:9222`） |
| `verification/mobile-check.mjs` | 390×844 下中心/报告/规则 3 张截图 + 横向溢出检查 |
| `verification/strategies-mock.mjs` | mock API（含 API-137~162 的最小契约样本） |

```bash
node verification/verify-strategies.mjs     # 需先启动 §1 两个服务与 CDP Chrome
node verification/mobile-check.mjs
```

脚本内硬编码 `BASE=http://127.0.0.1:5173`、`OUT=<repo>/verification`、Playwright 走
`frontend/node_modules/.pnpm/playwright@1.66.0/...`；换环境时改这三处即可。
启动 Chrome 示例：`google-chrome --remote-debugging-port=9222 --user-data-dir=/tmp/chrome-data`。

## 3. 28 条断言清单

| # | 页面 | 期望 |
|---|---|---|
| 1 | `/strategies` | 「当前策略」卡出现 |
| 2 | `/strategies` | 最新评估 N/M = 1/2 |
| 3 | `/strategies` | 待确认规则提示（待确认 1） |
| 4 | `/strategies` | 展开「分析」组后导航含「认知策略」 |
| 5–7 | `/strategies/s1`（概览） | 当前版本 / 规则状态 / 最近评估 三块 |
| 8–9 | `/strategies/s1/edit` | 正文加载含「组合暴露」；Markdown 预览含「止损 -8%」 |
| 10 | `/strategies/s1/rules` | R01 标签（R01 · 单票权重上限） |
| 11 | 同上 | R08 参数区含「止损线（%）」 |
| 12–13 | 同上 | 「编辑规则阈值」「手工创建规则」弹窗 |
| 14–15 | `/strategies/s1/evaluations` | 期间行存在；N/M 列 = 1 / 2 |
| 16 | `/strategies/s1/evaluations/run1` | M<3 显示「暂不出总体符合度」 |
| 17 | 同上 | 三种判定结果卡 = 3 条 |
| 18–19 | 同上 | 证据抽屉含「持仓权重 0.2015」；「打开对应页面」深链存在 |
| 20–22 | `/strategies/profile` | 维度卡「仓位水平」；中性标签「仓位适中」；样本不足维度 |
| 23–24 | `/strategies/compare?strategy_id=s1` | 口径差异含「行业映射覆盖」；明细含「单票权重上限」 |
| 25 | `/strategies/templates` | 3 张模板卡 |
| 26 | `/strategies/missing` | 404 文案「策略不存在」 |
| 27 | `/strategies`（empty 账号） | 空态「还没有策略」 |
| 28 | `/strategies/profile`（empty 账号） | 空态「还没有可展示的画像」 |

脚本同时收集 console/page error；已知无关 404：`/api/v1/settings`、`/api/v1/auth/verification-policy`（mock 未实现）。

## 4. 真实后端复跑注意

1. 先跑 16a~17b 迁移与种子，建 1 个策略 + ≥1 条已确认规则 + 1 次评估（否则第 1–19 条断言无数据）。
2. 断言 2/15 的 `1/2`、断言 11 的 R08 参数、断言 16 的「M<3」依赖种子数据；真实数据不同时按后端返回值调整期望，不要改页面。
3. 空态两条用第二个空账号（或清空该账号策略数据）复跑。
4. 409/422 文案未进自动断言（需构造 If-Match 过期与非法 rule_params），建议手工补验。
