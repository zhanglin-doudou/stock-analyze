# 移动端前 4 个高优问题修复计划

## Context

移动视口实测（390×844、360×800）确认：板块页与回合详情存在整页横向溢出，导入首步控件被压缩/裁字，看板在 360px 下被持仓表撑宽。目标是在不改接口、业务口径、后端展示字符串和桌面布局的前提下消除这些高优问题。

## 实施步骤

1. **板块表：将溢出限制在表内**
   - 修改 `pages/sectors/SectorTable.tsx`：在现有 `table.dt-static` 外套复用的 `div.dt-wrap`，行业/概念共用，不迁移到通用 `DataTable`。
   - 修改 `ui/data-table.css`：增加嵌入式滚动容器修饰，保证 `min-width:0/max-width:100%`，避免双重边框和背景；保留后端字符串直出及非首列不换行。

2. **回合口径：窄屏改为两对上下排列的标签—值**
   - 仅修改 `pages/detail.css` 现有 767px 断点：`.detail-stats` 的每行改成两列 Grid，四个单元格自动形成上下两对；覆盖桌面 `th` 宽度，值和长流水 ID 使用 `overflow-wrap:anywhere`。
   - 不改 `RoundDetail.tsx` 数据和语义结构；同一移动规则同时覆盖超卖修订对话框中的同类统计表。

3. **导入首步：字段分组响应式排列并修复上传区**
   - 修改 `pages/Import.tsx`：券商与列对应模板各自分组；窄屏纵向、桌面恢复横排，标签禁止压缩，SelectTrigger 窄屏全宽，使用现有 `tw-` 前缀响应式类。
   - 修改 `styles.css` / `pages/detail.css`：上传区允许换行，按钮改为 token 最小高度并禁止自身压缩，文件名/提示可换行；不改变上传流程和请求参数。

4. **看板：消除 Grid 自动最小尺寸导致的根溢出**
   - 修改 `pages/Dashboard.tsx`：当前持仓表套同一个嵌入式 `.dt-wrap`。
   - 修改 `pages/dashboard.css`：Grid 轨道改为 `minmax(0,1fr)` 并允许子项收缩；继续保留移动端隐藏数量列，剩余内容仅在表内横滚。

5. **回归测试**
   - 在现有 `Sectors.test.tsx`、`Dashboard.test.tsx`、`Import.test.tsx` 增加滚动容器/字段分组结构断言；复用 `RoundDetail.test.tsx` 现有长流水 ID 与内容断言，防止布局改动破坏内容。
   - jsdom 不断言真实像素布局；移动端溢出以真实 Chrome 复测为准。

## 验证

- 在 `frontend` 执行：`pnpm -r lint`、`pnpm -r typecheck`、`pnpm -r test`、`pnpm -r build`、`pnpm budget`。
- 使用固定本地账号 `1234@dev.com`，真实 Chrome 复测 390×844 与 360×800：
  - `/sectors` 行业、概念及 `/dashboard` 根节点 `scrollWidth <= clientWidth`；宽表只允许容器内部横滚。
  - `/rounds/:id` 长流水 ID 完整可见且不撑宽页面。
  - `/import` 标签、Select、上传按钮无逐字竖排或裁字。
- 对以上四页做 1440px 桌面抽查，确认既有布局未回归；再快速巡检其余页面，排除共享 `.detail-stats/.dt-wrap` 样式副作用。

## 范围边界

仅修改上述前端结构、样式和既有测试；不改后端、OpenAPI、业务数据，不处理此前清单中的中低优问题。
