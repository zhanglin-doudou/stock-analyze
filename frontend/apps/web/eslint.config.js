import js from "@eslint/js";
import tseslint from "typescript-eslint";
import reactHooks from "eslint-plugin-react-hooks";
import globals from "globals";

/**
 * Phase 4 · ESLint flat config（web）。
 * 零口径五条规则（no-restricted-syntax / no-restricted-globals）：
 * 1. 禁止 parseFloat / parseInt / Number() / toFixed；
 * 2. 口径字段禁止参与算术（金额 / 价格 / 数量 / 比率 / 展示串）；
 * 3. 禁止用模板字符串或字符串相加把口径字段拼成结论；
 * 4. 禁止裸 fetch / XMLHttpRequest（必须走 @sa/api-client）；
 * 5. 禁止把专有指标名或后端指标/旗标编码直接写进 JSX 文本。
 * 豁免只有三类：`src/charts/geometry.ts`（像素投影）、测试文件、`src/ui`/`src/lib` 的
 * labels、词表与格式化模块（零口径规则的落点）。
 * 说明：零口径门禁同时由 `src/charts/zero-caliber.test.ts` 在 vitest 中兜底，
 * 防止有人绕过 ESLint 直接改测试/构建配置。
 */

/**
 * 后端口径字段名（金额 / 价格 / 数量 / 比率 / 展示串）。
 * 只列后端契约里的定点与展示字段后缀，避免把 `event.target.value`、`index`、
 * `length` 这类纯前端值也扫进来（规则宁窄勿宽）。
 */
const CALIBER_FIELD =
  "/^(?:amount|amounts|price|qty|quantity|units|weight|ratio|pct|pnl|fee|commission|shares|nav|cost|market_value|.*_(?:pct|display|units|amount|price|qty|weight|ratio|bp|value))$/";

/**
 * 口径操作数：除字段名外，`row.value` / `item.value` 这类指标值单元格也算
 * （`value` 这个属性名单独放开，因为表单事件里到处都是 `event.target.value`）。
 */
const CALIBER_OPERAND = `:matches(Identifier[name=${CALIBER_FIELD}], MemberExpression[property.name=${CALIBER_FIELD}], MemberExpression[object.name=/^(?:row|item|metric|drilldown)$/][property.name='value'])`;

/** 算术运算符：二元 `+ - * / %` 与复合赋值 `+= -= *= /= %=`。 */
const ARITH_OPERATOR = "/^(?:[-+*/%]|[-+*/%]=)$/";

/**
 * 结论词：出现在静态文案里、同时直接插值口径字段时，等于前端自己拼结论。
 * 只收结论型词汇，不把「容差」「数据截至」这类中性说明词算进来。
 */
const CONCLUSION_WORD =
  "/跑赢|跑输|超额|优于|劣于|领先|落后|偏高|偏低|高于|低于|盈利|亏损|赚|亏|上涨|下跌|收益|回撤|胜率|占比|倍数/";

/**
 * 裸指标名 / 裸术语：专有指标名必须来自后端 presentation/词表或 `src/ui` 的 labels 模块。
 * 只收「专有名词」，不收「胜率 / 盈亏」这类通用交易词汇，避免把表头文案也算成违规。
 */
const BARE_TERM =
  "/夏普比率|最大回撤|卡玛比率|索提诺|盈亏比|年化收益率|超额收益|持仓集中度/";

/**
 * 裸后端编码：指标/旗标词表里的契约键（`max_drawdown` / `oversell_sell`）。
 * 只收词表内的键，不收泛化的 snake_case，避免把 `data_as_of`、
 * `config/llm_providers.json` 这类开发者提示文案误判成违规。
 */
const BARE_CODE =
  "/\\b(?:max_drawdown|sharpe|sharpe_ratio|sortino|calmar|win_rate|win_rate_pct|profit_factor|payoff_ratio|turnover_rate|hhi|holding_concentration|oversell_sell|chase_high|sell_early|bottom_buy|add_on_dip|intraday_t|swing_t)\\b/";

const ZERO_CALIBER = [
  {
    selector: "CallExpression[callee.name='parseFloat']",
    message: "零口径：业务代码禁止 parseFloat；数值解析仅允许 src/charts/geometry.ts。",
  },
  {
    selector: "CallExpression[callee.name='parseInt']",
    message: "零口径：业务代码禁止 parseInt；数值解析仅允许 src/charts/geometry.ts。",
  },
  {
    selector: "CallExpression[callee.name='Number']",
    message: "零口径：业务代码禁止 Number()；数值解析仅允许 src/charts/geometry.ts。",
  },
  {
    selector: "CallExpression[callee.property.name='toFixed']",
    message: "零口径：业务代码禁止 toFixed；格式化由后端返回，前端不得补零/四舍五入。",
  },
];

/** 口径字段参与算术：金额/价格/数量/比率只能由后端算，前端不得加减乘除。 */
const ZERO_CALIBER_ARITHMETIC = [
  {
    selector: `:matches(BinaryExpression, AssignmentExpression)[operator=${ARITH_OPERATOR}]:has(> ${CALIBER_OPERAND})`,
    message:
      "零口径：金额/价格/数量/比例字段禁止在前端做算术（+ - * / %）；口径计算、换算与聚合由后端返回。",
  },
];

/** 结论拼接：模板字符串或字符串相加把口径字段拼成结论句子。 */
const ZERO_CALIBER_CONCLUSION = [
  {
    selector: `TemplateLiteral:has(TemplateElement[value.raw=${CONCLUSION_WORD}]):has(${CALIBER_OPERAND})`,
    message:
      "零口径：禁止用模板字符串把口径字段拼成结论；结论整句由后端返回，格式化走 src/ui/format.ts、标签走词表/labels。",
  },
  {
    selector: `BinaryExpression[operator='+']:has(> Literal[value=${CONCLUSION_WORD}]):has(> ${CALIBER_OPERAND})`,
    message:
      "零口径：禁止用字符串相加把口径字段拼成结论；结论整句由后端返回，格式化走 src/ui/format.ts、标签走词表/labels。",
  },
];

/** 裸 fetch：页面/组件只能走 @sa/api-client（packages/api-client 不在本 config 范围）。 */
const BARE_FETCH = [
  {
    selector: "CallExpression[callee.name='fetch']",
    message: "裸 fetch：前端必须通过 @sa/api-client 访问后端（apps/web 内禁止直接 fetch）。",
  },
  {
    selector:
      "CallExpression[callee.object.name=/^(?:window|globalThis|self)$/][callee.property.name='fetch']",
    message: "裸 fetch：前端必须通过 @sa/api-client 访问后端（apps/web 内禁止直接 fetch）。",
  },
  {
    selector: "NewExpression[callee.name='XMLHttpRequest']",
    message: "裸 fetch：前端必须通过 @sa/api-client 访问后端，禁止另开 XMLHttpRequest。",
  },
];

/** 裸术语：专有指标名或后端编码直接写进 JSX 文本，绕过词表/labels。 */
const BARE_TERMS = [
  {
    selector: `JSXText[value=${BARE_TERM}]`,
    message:
      "裸术语：指标名必须来自后端 presentation/词表或 src/ui 的 labels 模块，不在页面写死指标名。",
  },
  {
    selector: `JSXText[value=${BARE_CODE}]`,
    message:
      "裸术语：后端编码（如 max_drawdown / oversell_sell）不得直接渲染；请走后端 label/词表或 labels 模块。",
  },
];

export default [
  { ignores: ["dist/**", "node_modules/**", "**/*.d.ts"] },
  js.configs.recommended,
  ...tseslint.configs.recommended,
  {
    files: ["src/**/*.{ts,tsx}"],
    languageOptions: {
      globals: { ...globals.browser },
      parserOptions: { ecmaFeatures: { jsx: true } },
    },
    plugins: { "react-hooks": reactHooks },
    rules: {
      "react-hooks/rules-of-hooks": "error",
      "react-hooks/exhaustive-deps": "warn",
      "@typescript-eslint/no-explicit-any": "off",
      "@typescript-eslint/no-unused-vars": [
        "error",
        { argsIgnorePattern: "^_", varsIgnorePattern: "^_" },
      ],
      "no-undef": "off",
      // 中文 UI 使用全角空格做视觉间隔（JSX 文本），不视为错误。
      "no-irregular-whitespace": [
        "error",
        { skipStrings: true, skipTemplates: true, skipComments: true, skipJSXText: true },
      ],
      "no-restricted-syntax": [
        "error",
        ...ZERO_CALIBER,
        ...ZERO_CALIBER_ARITHMETIC,
        ...ZERO_CALIBER_CONCLUSION,
        ...BARE_FETCH,
        ...BARE_TERMS,
      ],
      "no-restricted-globals": [
        "error",
        {
          name: "fetch",
          message:
            "裸 fetch：前端必须通过 @sa/api-client 访问后端（apps/web 内禁止直接 fetch）。",
        },
      ],
    },
  },
  {
    files: ["src/charts/geometry.ts", "src/**/*.test.{ts,tsx}"],
    rules: { "no-restricted-syntax": "off", "no-restricted-globals": "off", "require-yield": "off" },
  },
  {
    // labels / 词表 / 格式化模块是零口径规则的唯一落点：它们负责把后端串变成可展示文案。
    // 因此这里只保留「禁止解析/格式化数值」与「禁止裸 fetch」，放开算术、结论拼接与裸术语。
    files: [
      "src/ui/format.ts",
      "src/ui/status.ts",
      "src/ui/FlagGlossary.tsx",
      "src/ui/TradeFlagGlossary.tsx",
      "src/lib/signed.ts",
    ],
    rules: {
      "no-restricted-syntax": ["error", ...ZERO_CALIBER, ...BARE_FETCH],
    },
  },
  {
    // UI 全局化：Radix 只能在包装层出现；页面/功能代码按子模块消费 @/components/ui/<component>。
    files: ["src/**/*.{ts,tsx}"],
    ignores: ["src/components/ui/**"],
    rules: {
      "no-restricted-imports": [
        "error",
        {
          paths: [
            {
              name: "@/components/ui",
              message:
                "按需从 @/components/ui/<component> 导入，避免 barrel 把整套 Radix 打进当前页面 chunk。",
            },
          ],
          patterns: [
            {
              group: ["@radix-ui/*"],
              message:
                "Radix 只能在 src/components/ui 内二次封装；页面请从 @/components/ui/<component> 导入项目组件。",
            },
          ],
        },
      ],
    },
  },
];
