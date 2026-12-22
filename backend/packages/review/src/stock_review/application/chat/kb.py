"""`docs_search`：帮助中心文档检索（只读、公共数据、带出处）。

设计 `docs/architecture/2026-12-22-help-center-doc-rag-design.md` §3.5/§4.3。

- 检索结果转 `ToolResult`：`data.status` 用 ok/empty/degraded 三态；
  `missing[]` 透传 `KbRetriever` 的降级码（info 级，不抛 HTTP 错误）。
- `snippet` ≤ 400 字符且**不改写**（避免二次幻觉）；引用沿用 `[[n]]`（`citations[].number`）。
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any

from stock_contracts.chat.dto import Citation, MissingEntry, ToolResult
from stock_contracts.chat.enums import ToolName
from stock_platform.kb.retriever import KbHit, KbRetriever, RetrievalResult

from ._common import ToolContext, ok

_SNIPPET_MAX_CHARS = 400
_MISSING_MESSAGES = {
    "EMBEDDING_NOT_CONFIGURED": "未配置 SILICONFLOW_API_KEY，帮助文档检索暂不可用",
    "EMBEDDING_UNAVAILABLE": "embedding 服务暂不可用，帮助文档检索已降级",
    "VECTOR_EXTENSION_MISSING": "数据库未安装 pgvector，帮助文档检索暂不可用",
    "INDEX_EMPTY": "帮助文档索引为空，请先执行 make index-docs",
    "INDEX_STALE": "最近一次索引失败，检索结果可能不完整",
    "RERANK_UNAVAILABLE": "重排服务不可用，已回退为向量相似度排序",
}


def _snippet(content: str) -> str:
    body = content
    first, _, rest = content.partition("\n")
    if first.startswith("【") and first.endswith("】") and rest:
        body = rest
    body = body.strip()
    if len(body) <= _SNIPPET_MAX_CHARS:
        return body
    return body[:_SNIPPET_MAX_CHARS] + "…"


def _hit_payload(hit: KbHit) -> dict[str, Any]:
    return {
        "doc_path": hit.doc_path,
        "doc_title": hit.doc_title,
        "heading_path": hit.heading_path,
        "chunk_index": hit.chunk_index,
        "snippet": _snippet(hit.content),
        "score_bp": hit.score_bp,
        "similarity_bp": hit.similarity_bp,
    }


def _citation(prefix: str, number: int, hit: KbHit, data_as_of: datetime | None) -> Citation:
    heading = hit.heading_path or "（无章节）"
    return Citation(
        citation_id=f"{prefix}{number}",
        label=hit.doc_title,
        value_display=f"{hit.doc_title} · {heading}",
        source_endpoint=hit.doc_path,
        source_params={
            "doc_path": hit.doc_path,
            "heading_path": hit.heading_path,
            "chunk_id": str(hit.chunk_id),
        },
        definition_version=None,
        data_as_of=data_as_of.date() if data_as_of else None,
    )


def build_payload(result: RetrievalResult, query_chars: int) -> dict[str, Any]:
    """把检索结果转成工具响应 `data`（citations 与 hits 一一对应）。"""
    return {
        "status": result.status,
        "query_chars": query_chars,
        "hits": [_hit_payload(hit) for hit in result.hits],
        "hit_count": len(result.hits),
        "citations": [
            {
                "number": number,
                "doc_path": hit.doc_path,
                "heading_path": hit.heading_path,
                "chunk_id": str(hit.chunk_id),
            }
            for number, hit in enumerate(result.hits, start=1)
        ],
        "missing": list(result.missing),
        "data_as_of": result.data_as_of.isoformat() if result.data_as_of else None,
    }


async def run(
    ctx: ToolContext,
    args: Mapping[str, Any],
    *,
    prefix: str,
    retriever: KbRetriever,
) -> ToolResult:
    del ctx  # 帮助文档是公共数据：不需要 user_id / 期间
    query = str(args.get("query") or "").strip()
    raw_top_n = args.get("top_n")
    top_n = int(raw_top_n) if raw_top_n is not None else 5
    top_n = max(1, min(top_n, 8))
    result = await retriever.search(query, top_n=top_n)
    data_as_of = result.data_as_of
    citations = [
        _citation(prefix, number, hit, data_as_of)
        for number, hit in enumerate(result.hits, start=1)
    ]
    missing = [
        MissingEntry(code=code, message=_MISSING_MESSAGES.get(code, code))
        for code in result.missing
    ]
    return ok(
        ToolName.DOCS_SEARCH,
        data=build_payload(result, len(query)),
        citations=citations,
        data_as_of=data_as_of.date() if data_as_of else None,
        missing=missing,
        row_count=len(result.hits),
    )


__all__ = ["build_payload", "run"]
