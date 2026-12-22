"""文档规范化与 checksum（设计 §3.2）。

规范化只依赖文本内容，不掺 mtime/路径，避免机器差异造成“假更新”。
"""

from __future__ import annotations

import hashlib

_BOM = "\ufeff"
_FENCE = "```"


def normalize(text: str) -> str:
    """按 §3.2 规范化文档文本。

    1) 去掉 UTF-8 BOM；
    2) CRLF / CR → LF；
    3) 每行去行尾空白（保留行首缩进；代码块内保留原样）；
    4) 连续 ≥3 个空行压缩为 1 个空行（1~2 个空行保留）；
    5) 文末补齐且只保留 1 个换行。

    首部空行一并丢弃；全空文本返回空串（是否落库由调用方决定）。
    """
    if text.startswith(_BOM):
        text = text[len(_BOM) :]
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")

    out: list[str] = []
    in_fence = False
    blanks = 0
    for line in lines:
        is_fence = line.lstrip().startswith(_FENCE)
        if in_fence:
            out.append(line)
            if is_fence:
                in_fence = False
            continue
        if is_fence:
            _flush_blanks(out, blanks)
            blanks = 0
            out.append(line.rstrip())
            in_fence = True
            continue
        clean = line.rstrip()
        if clean == "":
            blanks += 1
            continue
        _flush_blanks(out, blanks)
        blanks = 0
        out.append(clean)

    while out and out[-1] == "":
        out.pop()
    if not out:
        return ""
    return "\n".join(out) + "\n"


def _flush_blanks(out: list[str], blanks: int) -> None:
    """把待输出空行写入（首部空行丢弃；连续 ≥3 行压成 1 行）。"""
    if not blanks or not out:
        return
    out.extend([""] * (1 if blanks >= 3 else blanks))


def sha256_hex(text: str) -> str:
    """文本的 sha256 十六进制摘要（不做规范化，供 chunk content 使用）。"""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def checksum(text: str) -> str:
    """文档 checksum：``sha256(normalize(text))``。"""
    return sha256_hex(normalize(text))
