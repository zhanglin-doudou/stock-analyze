import { describe, expect, it } from "vitest";
import type { PersonaSummary } from "@sa/api-client";
import {
  PERSONA_TAG_GROUPS,
  assetBuildNeedsDetail,
  assetBuildSummary,
  personaDimensionChanges,
  personaFactRows,
  personaSampleLabel,
  personaSampleRows,
} from "./format";

describe("人物画像展示辅助（零口径）", () => {
  it("dimension 值按 *_units 的 scale 展示，不出现裸整数/null/snake_case", () => {
    expect(personaFactRows({ avg_position_ratio_units: 15_000_000, scale: 8 })).toEqual([
      { label: "平均仓位（比例）", value: "0.15", help: null },
    ]);
    expect(personaFactRows({ avg_top1_equity_units: null, scale: 8 })).toEqual([
      { label: "平均第一大持仓权重（比例）", value: "—", help: null },
    ]);
    expect(personaFactRows({ mystery_key: 1 })).toEqual([]);
  });

  it("样本数不进入 personaFactRows，改由 ToneTag 文案展示", () => {
    expect(personaSampleLabel({ n: 40, min: 40 }, "ok")).toBe("样本数40");
    expect(personaSampleLabel({ n: 3, min: 40 }, "insufficient")).toBe("样本数3，不足40");
  });

  it("单位与标签分开，带问号的指标从文档读取说明", () => {
    const bias = personaFactRows({ disposition_hits: 65, average_down_hits: 178, chase_hits: 22 });
    expect(bias.map((row) => [row.label, row.value])).toEqual([
      ["处置类旗标命中（次）", "65"],
      ["摊平类旗标命中（次）", "178"],
      ["追涨类旗标命中（次）", "22"],
    ]);
    for (const row of bias) expect(row.help).toBeTruthy();
    const risk = personaFactRows({ avg_mae_pct_units: -5_581_535, scale: 8 });
    expect(risk.map((row) => [row.label, row.value])).toEqual([
      ["平均最大不利偏移（比例）", "-0.05581535"],
    ]);
    expect(
      personaFactRows({ median_holding_days: 12 }).find((row) => row.label.startsWith("持有期"))?.help,
    ).toBeNull();
  });

  it("期间类型包含半年度", () => {
    expect(
      personaSampleRows({
        period_kind: "half",
        days: 60,
        entries: 16,
        exits: 15,
        rounds: 15,
        flags: 20,
        rule_measurable: 2,
        rule_data_coverage: 60,
      }),
    ).toEqual([
      ["期间类型", "半年度"],
      ["交易日", "60"],
      ["买入笔数", "16"],
      ["清仓笔数", "15"],
      ["回合数", "15"],
      ["旗标数", "20"],
      ["可判定规则", "2"],
      ["规则数据覆盖", "60%"],
    ]);
  });

  it("四行标签固定分组覆盖 10 个维度", () => {
    expect(PERSONA_TAG_GROUPS.map((group) => group.title)).toEqual([
      "仓位与结构",
      "入场与决策",
      "退出与持有",
      "规则一致性",
    ]);
    expect(PERSONA_TAG_GROUPS.flatMap((group) => group.dims)).toHaveLength(10);
  });

  it("资产构建状态回显与详情引导", () => {
    const build = {
      state: "current",
      definition_version: "2.9",
      has_new_market_data: false,
      last_rows_written: 0,
      rows_count: 0,
      last_status: "degraded",
      last_built_through: "2026-01-31",
    } as const;
    expect(assetBuildSummary(build as never)).toContain("资产表状态：最新");
    expect(assetBuildSummary(build as never)).toContain("最近构建：降级");
    expect(assetBuildNeedsDetail(build as never)).toBe(true);
    expect(assetBuildNeedsDetail({ ...build, last_status: "ok" } as never)).toBe(false);
  });

  it("对比只列标签变化，不做数值计算", () => {
    const make = (id: string, tag: string): PersonaSummary =>
      ({
        persona_id: id,
        dimensions: [
          {
            dimension: "position_level",
            label: "仓位水平",
            status: "ok",
            main_tag: { code: "x", label: tag, dimension: "position_level", definition: "" },
          },
          {
            dimension: "rule_consistency",
            label: "规则一致性",
            status: "insufficient",
            main_tag: null,
          },
        ],
      }) as unknown as PersonaSummary;
    expect(personaDimensionChanges(make("a", "仓位偏高"), make("b", "仓位适中"))).toEqual([
      { dimension: "position_level", label: "仓位水平", from: "仓位适中", to: "仓位偏高" },
    ]);
    expect(personaDimensionChanges(make("a", "仓位偏高"), make("b", "仓位偏高"))).toEqual([]);
  });
});
