import { useEffect, useRef, useState, type ReactElement } from "react";
import { Link, useLocation } from "react-router-dom";
import { Icon } from "../ui/icons";
import { parentLink } from "./navigation";
import "./back-to-parent.css";

/** 顶栏实际高度兜底（主题变量缺失时仍能算出吸附阈值）。 */
const TOPBAR_FALLBACK = 56;

/**
 * 二级/三级页左上角返回上级：路由层级有上级时渲染，一级页返回 null。
 * 滚动越过顶栏后 `position: sticky` 吸附在 `shell-topbar` 下方；`:before/:after` 负责
 * 背景与分隔线的淡入，避免文字直接压在内容上产生跳变。
 */
export function BackToParent(): ReactElement | null {
  const { pathname } = useLocation();
  const parent = parentLink(pathname);
  const ref = useRef<HTMLDivElement>(null);
  const [stuck, setStuck] = useState(false);

  useEffect(() => {
    if (!parent) {
      setStuck(false);
      return;
    }
    function update(): void {
      const element = ref.current;
      if (!element) return;
      const topbar = document.querySelector<HTMLElement>(".shell-topbar");
      const threshold = (topbar?.getBoundingClientRect().height ?? TOPBAR_FALLBACK) + 1;
      const next = element.getBoundingClientRect().top <= threshold;
      setStuck((previous) => (previous === next ? previous : next));
    }
    update();
    window.addEventListener("scroll", update, { passive: true });
    window.addEventListener("resize", update);
    return () => {
      window.removeEventListener("scroll", update);
      window.removeEventListener("resize", update);
    };
  }, [pathname, parent]);

  if (!parent) return null;

  return (
    <div ref={ref} className="back-to-parent" data-stuck={stuck ? "true" : "false"}>
      <Link className="back-to-parent-link" to={parent.to ?? "/"}>
        <span className="back-to-parent-icon" aria-hidden="true">
          <Icon name="chevron" size={14} />
        </span>
        <span>返回{parent.label}</span>
      </Link>
    </div>
  );
}
