import type { ReactElement } from "react";

/** 应用一句话宣传语（公开分享页页脚）。 */
export const APP_SLOGAN = "记录每一笔交易，沉淀可复用的投资认知。";

/** 分享页页脚：应用地址 + 一句话宣传语（报告分享与人物画像分享共用）。 */
export function SharedFooter(): ReactElement {
  const origin = typeof window !== "undefined" ? window.location.origin : "";
  return (
    <footer className="shared-footer">
      <div className="shared-container shared-footer-inner">
        <p className="shared-footer-slogan">{APP_SLOGAN}</p>
        <a
          className="shared-footer-url"
          href={origin || "/"}
          target="_blank"
          rel="noreferrer noopener"
          aria-label="应用地址"
        >
          {origin || "交易复盘"}
        </a>
      </div>
    </footer>
  );
}
