/** 分享图片文件名：HTML title + 时间戳（清理跨平台非法字符，扩展名 .png）。 */
export function shareImageFilename(title: string, timestamp: number = Date.now()): string {
  const safeTitle = title
    // eslint-disable-next-line no-control-regex
    .replace(/[\\/:*?"<>|\u0000-\u001f]/g, " ")
    .replace(/\s+/g, " ")
    .trim();
  return `${safeTitle || "分享图片"}_${timestamp}.png`;
}

/** 触发浏览器下载（Blob URL 用后回收）。 */
export function downloadShareImage(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = filename;
  anchor.style.display = "none";
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 0);
}

/** 截图设备类型：移动端按 440 设备宽度生成，桌面/客户端按 1200 宽度生成。 */
export function detectShareScreenshotDevice(): "desktop" | "mobile" {
  if (typeof window === "undefined") return "desktop";
  const ua = typeof navigator === "undefined" ? "" : navigator.userAgent;
  if (/Mobi|Android|iPhone|iPad|iPod/i.test(ua)) return "mobile";
  if (
    typeof window.matchMedia === "function" &&
    window.matchMedia("(pointer: coarse)").matches
  ) {
    return "mobile";
  }
  return "desktop";
}
