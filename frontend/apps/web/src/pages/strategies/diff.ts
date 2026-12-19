/**
 * 版本并排 diff（PRD v2.4 §11.2）：纯文本行级 LCS，不涉及任何金额/指标计算。
 * 超过行数上限返回 null，由调用方降级为普通并排查看，避免主线程卡死。
 */

export type DiffKind = "equal" | "remove" | "add";

export interface DiffRow {
  kind: DiffKind;
  left: string | null;
  right: string | null;
}

export const DIFF_MAX_LINES = 1500;

/** 行级 diff：`remove` 只在左、`add` 只在右、`equal` 两侧同一行。 */
export function diffRows(leftText: string, rightText: string): DiffRow[] | null {
  const left = leftText.split("\n");
  const right = rightText.split("\n");
  if (left.length > DIFF_MAX_LINES || right.length > DIFF_MAX_LINES) return null;

  const n = left.length;
  const m = right.length;
  // dp[i][j] = left[i:] 与 right[j:] 的 LCS 长度。
  const dp: number[][] = Array.from({ length: n + 1 }, () => new Array<number>(m + 1).fill(0));
  for (let i = n - 1; i >= 0; i -= 1) {
    for (let j = m - 1; j >= 0; j -= 1) {
      dp[i][j] = left[i] === right[j] ? dp[i + 1][j + 1] + 1 : Math.max(dp[i + 1][j], dp[i][j + 1]);
    }
  }

  const rows: DiffRow[] = [];
  let i = 0;
  let j = 0;
  while (i < n && j < m) {
    if (left[i] === right[j]) {
      rows.push({ kind: "equal", left: left[i], right: right[j] });
      i += 1;
      j += 1;
    } else if (dp[i + 1][j] >= dp[i][j + 1]) {
      rows.push({ kind: "remove", left: left[i], right: null });
      i += 1;
    } else {
      rows.push({ kind: "add", left: null, right: right[j] });
      j += 1;
    }
  }
  while (i < n) {
    rows.push({ kind: "remove", left: left[i], right: null });
    i += 1;
  }
  while (j < m) {
    rows.push({ kind: "add", left: null, right: right[j] });
    j += 1;
  }
  return rows;
}

/** 行号标记：null 表示该侧没有对应行。 */
export function lineNumbers(rows: DiffRow[]): Array<{ left: number | null; right: number | null }> {
  let leftNo = 0;
  let rightNo = 0;
  return rows.map((row) => {
    const left = row.left === null ? null : (leftNo += 1);
    const right = row.right === null ? null : (rightNo += 1);
    return { left, right };
  });
}
