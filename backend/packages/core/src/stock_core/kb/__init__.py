"""帮助中心文档的纯计算内核（规范化 / checksum / 切片）。

只做文本计算：零 I/O、零 wall-clock、无 float。设计见
`docs/architecture/2026-12-22-help-center-doc-rag-design.md` §3.2/§3.3。
"""

from stock_core.kb.chunking import (
    DEFAULT_MAX_CHARS,
    DEFAULT_MIN_CHARS,
    DEFAULT_OVERLAP_CHARS,
    Chunk,
    chunk_document,
    split_sections,
)
from stock_core.kb.normalize import checksum, normalize, sha256_hex

__all__ = [
    "DEFAULT_MAX_CHARS",
    "DEFAULT_MIN_CHARS",
    "DEFAULT_OVERLAP_CHARS",
    "Chunk",
    "checksum",
    "chunk_document",
    "normalize",
    "sha256_hex",
    "split_sections",
]
