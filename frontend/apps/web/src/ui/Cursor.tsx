export interface CursorProps {
  hasMore: boolean;
  nextCursor: string | null;
  onNext: () => void;
  onReset?: () => void;
  /** 重置按钮文案；默认「回到第一页」，追加式列表可传「回到顶部」。 */
  resetLabel?: string;
  disabled?: boolean;
}

/** 游标分页控件：只支持向后翻页，或重置（回到第一页/顶部）。 */
export function Cursor({
  hasMore,
  nextCursor,
  onNext,
  onReset,
  resetLabel = "回到第一页",
  disabled,
}: CursorProps) {
  return (
    <div className="cursor">
      <button className="btn" type="button" disabled={disabled || !hasMore || !nextCursor} onClick={onNext}>
        下一页
      </button>
      {onReset ? (
        <button className="btn btn-ghost" type="button" disabled={disabled} onClick={onReset}>
          {resetLabel}
        </button>
      ) : null}
    </div>
  );
}
