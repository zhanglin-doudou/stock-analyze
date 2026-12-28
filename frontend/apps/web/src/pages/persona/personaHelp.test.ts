import { describe, expect, it } from "vitest";
import {
  PERSONA_HELP_TABLES,
  parsePersonaHelp,
  personaDimensionHelp,
  personaEvidenceHelp,
} from "./personaHelp";

/** 与 `stock_contracts.strategy_persona.PERSONA_DIMENSIONS` 的 10 个维度及展示顺序一致。 */
const DIMENSION_CODES = [
  "position_level",
  "concentration",
  "industry_structure",
  "entry_timing",
  "decision_bias",
  "loss_exit_style",
  "profit_exit_style",
  "holding_patience",
  "risk_profile",
  "rule_consistency",
];

/** 后端会写进 `evidence` 的全部字段；缺文档行会让维度卡少一行。 */
const EVIDENCE_KEYS = [
  "avg_position_ratio_units",
  "avg_hhi_equity_units",
  "avg_top1_equity_units",
  "avg_industry_top1_units",
  "industry_rows",
  "avg_ret_20d_pre_units",
  "avg_dist_high_20_units",
  "avg_up_streak_pre",
  "median_days_to_stop",
  "loss_n",
  "target_hits",
  "early_hits",
  "profit_n",
  "median_holding_days",
  "M",
  "N",
  "pass_pct",
  "rule_coverage",
  "data_coverage",
  "disposition_hits",
  "average_down_hits",
  "chase_hits",
  "avg_mae_pct_units",
];

/** 需要在维度卡内显示 QuestionText 的 8 类指标。 */
const QUESTION_KEYS = [
  "avg_hhi_equity_units",
  "median_days_to_stop",
  "target_hits",
  "early_hits",
  "disposition_hits",
  "average_down_hits",
  "chase_hits",
  "avg_mae_pct_units",
];

describe("人物画像帮助文档", () => {
  it("10 个维度代码按展示顺序都有展示名与说明", () => {
    for (const code of DIMENSION_CODES) {
      const help = personaDimensionHelp(code);
      expect(help, `缺少维度 ${code}`).toBeTruthy();
      expect(help?.description.length).toBeGreaterThan(0);
    }
    expect([...PERSONA_HELP_TABLES.dimensions.keys()]).toEqual(DIMENSION_CODES);
    expect(PERSONA_HELP_TABLES.dimensions.has("cash_buffer")).toBe(false);
  });

  it("后端 evidence 字段全部有展示名与口径说明", () => {
    for (const key of EVIDENCE_KEYS) {
      const help = personaEvidenceHelp(key);
      expect(help, `缺少 evidence ${key}`).toBeTruthy();
      expect(help?.name.length).toBeGreaterThan(0);
      expect(help?.description.length).toBeGreaterThan(0);
    }
  });

  it("只有约定的 8 类指标带卡片问号", () => {
    const flagged = [...PERSONA_HELP_TABLES.evidence.values()]
      .filter((item) => item.question)
      .map((item) => item.key)
      .sort();
    expect(flagged).toEqual([...QUESTION_KEYS].sort());
  });

  it("单位写在展示名括号里，不混进标签", () => {
    expect(personaEvidenceHelp("early_hits")?.name).toBe("提前止盈（笔数）");
    expect(personaEvidenceHelp("target_hits")?.name).toBe("目标价命中（笔数）");
    expect(personaEvidenceHelp("median_days_to_stop")?.name).toBe("止损延迟中位数（天）");
    expect(personaEvidenceHelp("disposition_hits")?.name).toBe("处置类旗标命中（次）");
  });
});

describe("parsePersonaHelp", () => {
  it("表头决定表格类型，其它表格不串行", () => {
    const tables = parsePersonaHelp(
      [
        "| 顺序 | 数据源 | 说明 |",
        "|---|---|---|",
        "| 1 | 账单 | 最上游 |",
        "",
        "| 维度代码 | 维度 | 维度说明 | 默认样本 |",
        "|---|---|---|---|",
        "| position_level | 仓位水平 | 平均仓位 | 季度 ≥20 日 |",
        "",
        "| 字段 | 展示名 | 说明 | 卡片问号 |",
        "|---|---|---|---|",
        "| early_hits | 提前止盈（笔数） | 提前止盈笔数 | 是 |",
      ].join("\n"),
    );
    expect([...tables.dimensions.keys()]).toEqual(["position_level"]);
    expect(tables.evidence.get("early_hits")?.question).toBe(true);
    expect(tables.evidence.has("账单")).toBe(false);
  });
});
