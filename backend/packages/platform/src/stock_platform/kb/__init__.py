"""帮助中心文档检索（RAG over pgvector）的平台侧实现。

设计 `docs/architecture/2026-12-22-help-center-doc-rag-design.md`：
外呼客户端、离线索引、在线召回都在本子包；不在这里做回答措辞。
"""

from stock_platform.kb.siliconflow import (
    KbCircuitOpenError,
    KbEmbeddingError,
    KbError,
    KbNotConfiguredError,
    KbRerankUnavailableError,
    RerankHit,
    SiliconFlowClient,
)

__all__ = [
    "KbCircuitOpenError",
    "KbEmbeddingError",
    "KbError",
    "KbNotConfiguredError",
    "KbRerankUnavailableError",
    "RerankHit",
    "SiliconFlowClient",
]
