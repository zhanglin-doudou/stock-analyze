"""文档切片（设计 §3.3）。

输入应为 ``normalize()`` 之后的文本；本模块只做确定性切分，不读 env、不做 I/O。
全部长度单位为**字符数**（不做 token 计算，避免引入分词依赖与 float）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from stock_core.kb.normalize import sha256_hex

#: 单切片正文字符上限（含标题前缀）。
DEFAULT_MAX_CHARS = 1200
#: 小于此值的片并入上一片（相邻同层小节一起处理）。
DEFAULT_MIN_CHARS = 200
#: 超长段落二次切分时的重叠字符数。
DEFAULT_OVERLAP_CHARS = 120

_HEADING = re.compile(r"^(#{1,3})[ \t]+(.+?)\s*$")
_SENTENCE_ENDS = "。！？.!?\n"


@dataclass(frozen=True, slots=True)
class Chunk:
    """单个检索切片；``chunk_index`` 从 0 连续编号。"""

    chunk_index: int
    heading_path: str
    content: str
    content_sha256: str
    char_len: int


def _prefix(doc_title: str, heading_path: str) -> str:
    if heading_path:
        return f"【{doc_title} · {heading_path}】"
    return f"【{doc_title}】"


def split_sections(text: str) -> list[tuple[str, str]]:
    """按 ATX 标题（``^#{1,3}\\s``）切分，返回 ``(heading_path, body)``。

    - H2/H3 组成 ``"4. 五步导入流程 > 4.1 第 1 步：上传"`` 形式的路径；
    - H1 视为文档标题，不进路径（由调用方传入 ``doc_title``）；
    - 首个标题之前的引言 ``heading_path=""``；空节（无正文）直接丢弃。
    """
    sections: list[tuple[str, list[str]]] = [("", [])]
    stack: dict[int, str] = {}
    for line in text.split("\n"):
        match = _HEADING.match(line)
        if match is None:
            sections[-1][1].append(line)
            continue
        level = len(match.group(1))
        if level == 1:
            stack.clear()
            sections.append(("", []))
            continue
        stack = {key: value for key, value in stack.items() if key < level}
        stack[level] = match.group(2).strip()
        path = " > ".join(stack[key] for key in sorted(stack))
        sections.append((path, []))

    result: list[tuple[str, str]] = []
    for path, lines in sections:
        body = "\n".join(lines).strip("\n")
        if body.strip():
            result.append((path, body))
    return result


def _cut_point(text: str, start: int, limit: int) -> int:
    """在 ``(start, limit)`` 内回退到最近的句末，找不到就硬切。"""
    for idx in range(limit - 1, start, -1):
        if text[idx] in _SENTENCE_ENDS:
            if idx + 1 - start >= (limit - start) // 2:
                return idx + 1
            break
    return limit


def _split_long(paragraph: str, budget: int, overlap: int) -> list[str]:
    """超长段落按句末/换行切分，片间带 ``overlap`` 字符重叠。"""
    pieces: list[str] = []
    start = 0
    length = len(paragraph)
    while start < length:
        limit = min(start + budget, length)
        end = _cut_point(paragraph, start, limit) if limit < length else length
        pieces.append(paragraph[start:end])
        if end >= length:
            break
        start = max(end - overlap, start + 1)
    return pieces


def _pack_section(body: str, *, budget: int, overlap: int) -> list[str]:
    """段内贪心填充至 ``budget``；超长段落走二次切分。"""
    paragraphs = [part.strip("\n") for part in body.split("\n\n") if part.strip()]
    packed: list[str] = []
    current: list[str] = []
    current_len = 0
    for paragraph in paragraphs:
        if len(paragraph) > budget:
            if current:
                packed.append("\n\n".join(current))
                current = []
                current_len = 0
            packed.extend(_split_long(paragraph, budget, overlap))
            continue
        extra = len(paragraph) + (2 if current else 0)
        if current and current_len + extra > budget:
            packed.append("\n\n".join(current))
            current = [paragraph]
            current_len = len(paragraph)
        else:
            current.append(paragraph)
            current_len += extra
    if current:
        packed.append("\n\n".join(current))
    return packed


def _merge_tail(pieces: list[str], *, min_chars: int) -> list[str]:
    """把同节内不足 ``min_chars`` 的尾片并入上一片。

    单节只有一片且不足 ``min_chars`` 时**不跨节合并**：保留各自的标题路径，
    避免相邻小节被吞掉后无法按标题检索（设计 §3.3 算法第 2 步）。
    """
    if len(pieces) < 2 or len(pieces[-1]) >= min_chars:
        return pieces
    merged = f"{pieces[-2]}\n\n{pieces[-1]}"
    return [*pieces[:-2], merged]


def chunk_document(
    doc_title: str,
    text: str,
    *,
    max_chars: int = DEFAULT_MAX_CHARS,
    min_chars: int = DEFAULT_MIN_CHARS,
    overlap_chars: int = DEFAULT_OVERLAP_CHARS,
) -> tuple[Chunk, ...]:
    """把一篇文档切成稳定的切片序列；空文档返回空 tuple（不抛业务错误）。"""
    if max_chars <= 0:
        raise ValueError("max_chars 必须为正数")
    if min_chars < 0 or min_chars > max_chars:
        raise ValueError("min_chars 必须在 0..max_chars")
    if not 0 <= overlap_chars < max_chars:
        raise ValueError("overlap_chars 必须在 0..max_chars-1")

    entries: list[tuple[str, str]] = []
    for heading_path, body in split_sections(text):
        budget = max(1, max_chars - len(_prefix(doc_title, heading_path)) - 1)
        pieces = _pack_section(body, budget=budget, overlap=overlap_chars)
        for piece in _merge_tail(pieces, min_chars=min_chars):
            entries.append((heading_path, piece))

    chunks: list[Chunk] = []
    for index, (heading_path, body) in enumerate(entries):
        content = f"{_prefix(doc_title, heading_path)}\n{body}"
        chunks.append(
            Chunk(
                chunk_index=index,
                heading_path=heading_path,
                content=content,
                content_sha256=sha256_hex(content),
                char_len=len(content),
            )
        )
    return tuple(chunks)
