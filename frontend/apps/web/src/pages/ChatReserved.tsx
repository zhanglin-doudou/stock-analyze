import type { ReactElement } from "react";
import { Link } from "react-router-dom";

/**
 * 星星助手对话页预留入口（/chat）。
 * 对话主界面仍由右下角悬浮窗提供；本页只保证一级入口与历史页不 404，不渲染任何假数据。
 */
export function ChatReserved(): ReactElement {
  return (
    <div className="card" data-testid="chat-reserved">
      <h1>星星助手</h1>
      <p>
        对话入口保留在右下角悬浮窗；本页是 <code>/chat</code> 一级路由的预留页，避免直接访问时
        404。
      </p>
      <p className="muted">历史问答可回放：提问、工具调用与引用来源都会保留。</p>
      <p>
        <Link className="btn btn-ghost" to="/chat/history">
          查看问答历史
        </Link>
      </p>
    </div>
  );
}
