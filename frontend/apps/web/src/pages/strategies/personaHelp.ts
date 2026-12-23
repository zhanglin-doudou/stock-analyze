import personaMarkdown from "../../../../../../docs/user-guide/cognitive-strategy-persona.md?raw";

/**
 * 人物画像帮助文案的唯一来源：`docs/user-guide/cognitive-strategy-persona.md`。
 *
 * 文档里两张固定表格：
 * - `| 维度代码 | 维度 | 维度说明 | 默认样本 |`：维度卡标题旁问号的说明；
 * - `| 字段 | 展示名 | 说明 | 卡片问号 |`：evidence 字段的展示名、口径与是否带问号。
 *
 * 前端只解析、不改写口径；缺行时不猜文案（渲染侧直接跳过）。
 */
export interface PersonaDimensionHelp {
  code: string;
  label: string;
  description: string;
  sample: string;
}

export interface PersonaEvidenceHelp {
  key: string;
  /** 维度卡里的展示名，单位放在括号里（如「提前止盈（笔数）」）。 */
  name: string;
  description: string;
  /** 是否在维度卡该行旁渲染 QuestionText 问号。 */
  question: boolean;
}

export interface PersonaHelpTables {
  dimensions: Map<string, PersonaDimensionHelp>;
  evidence: Map<string, PersonaEvidenceHelp>;
}

type TableMode = "dimension" | "evidence" | null;

function cellsOf(line: string): string[] {
  return line
    .split("|")
    .slice(1, -1)
    .map((cell) => cell.trim());
}

function isSeparator(cell: string): boolean {
  return /^:?-{3,}:?$/.test(cell);
}

/** 解析人物画像文档的两张表；表头决定后续行的归属，遇到非表格行即结束当前表。 */
export function parsePersonaHelp(markdown: string): PersonaHelpTables {
  const dimensions = new Map<string, PersonaDimensionHelp>();
  const evidence = new Map<string, PersonaEvidenceHelp>();
  let mode: TableMode = null;
  let inTable = false;
  for (const rawLine of markdown.split("\n")) {
    const line = rawLine.trim();
    if (!line.startsWith("|")) {
      mode = null;
      inTable = false;
      continue;
    }
    const cells = cellsOf(line);
    if (cells.length === 0 || cells.every(isSeparator)) continue;
    if (!inTable) {
      // 表格首行是表头，只用来决定这张表的类型。
      inTable = true;
      const head = cells[0];
      mode = head === "维度代码" ? "dimension" : head === "字段" ? "evidence" : null;
      continue;
    }
    if (mode === "dimension") {
      const [code, label, description, sample] = cells;
      if (!code || !label || !description) continue;
      dimensions.set(code, { code, label, description, sample: sample ?? "" });
    } else if (mode === "evidence") {
      const [key, name, description, question] = cells;
      if (!key || !name || !description) continue;
      evidence.set(key, { key, name, description, question: question === "是" });
    }
  }
  return { dimensions, evidence };
}

const HELP_TABLES = parsePersonaHelp(personaMarkdown);

/** 维度代码 → 文档说明；文档缺行时返回 null。 */
export function personaDimensionHelp(code: string): PersonaDimensionHelp | null {
  return HELP_TABLES.dimensions.get(code) ?? null;
}

/** evidence 字段 → 文档展示名与说明；文档缺行时返回 null（该行不渲染）。 */
export function personaEvidenceHelp(key: string): PersonaEvidenceHelp | null {
  return HELP_TABLES.evidence.get(key) ?? null;
}

export { HELP_TABLES as PERSONA_HELP_TABLES };
