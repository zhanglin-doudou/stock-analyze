import type { ReactElement } from "react";
import guideMarkdown from "../../../../../../docs/user-guide/cognitive-strategy.md?raw";
import { PageGuide } from "../../components/PageGuide";

/**
 * 策略详情底部的模块使用指南：正文来自 `docs/user-guide/cognitive-strategy.md`
 * （产品维护，原样渲染；不解析、不改写口径），默认折叠。
 */
export function StrategyGuide(): ReactElement {
  return (
    <PageGuide
      id="strategy-guide"
      title="认知策略使用指南"
      content={guideMarkdown}
      className="strategy-guide"
    />
  );
}
