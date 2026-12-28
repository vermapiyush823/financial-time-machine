from __future__ import annotations

import asyncio
import inspect
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Any

from fastapi import HTTPException, status
from motor.motor_asyncio import AsyncIOMotorCollection
from pymongo.errors import PyMongoError

from app.core.config import settings
from app.db.mongo import get_finance_doc_chunks_collection
from app.rag.embeddings import embed_query
from app.schemas.contracts import (
    RetrievedChunk,
    SearchFinanceDocsInput,
    SearchFinanceDocsOutput,
)

__all__ = [
    "BM25_INDEX_NAME",
    "DEFAULT_RRF_K",
    "DEFAULT_TOP_K",
    "FINANCE_FINANCIAL_YEAR",
    "PER_BRANCH_LIMIT",
    "VECTOR_CANDIDATES",
    "VECTOR_INDEX_NAME",
    "RetrievedChunk",
    "SearchFinanceDocsInput",
    "SearchFinanceDocsOutput",
    "build_bm25_search_pipeline",
    "build_vector_search_pipeline",
    "reciprocal_rank_fusion",
    "search_finance_docs",
]

FINANCE_FINANCIAL_YEAR = "2026-27"
VECTOR_INDEX_NAME = "finance_vector_index"
BM25_INDEX_NAME = "finance_bm25_index"
VECTOR_CANDIDATES = 50
PER_BRANCH_LIMIT = 10
DEFAULT_TOP_K = 3
DEFAULT_RRF_K = 60


def _regime_values(regime: str) -> list[str]:
    return list(dict.fromkeys([regime, "both"]))


def build_vector_search_pipeline(
    query_embedding: Sequence[float],
    *,
    topic: str | None = None,
    regime: str | None = None,
    limit: int = PER_BRANCH_LIMIT,
    num_candidates: int = VECTOR_CANDIDATES,
) -> list[dict[str, Any]]:
    """Build MongoDB Atlas $vectorSearch aggregation pipeline with FY 2026-27 hard filter."""
    vector_filter: dict[str, Any] = {"financialYear": {"$eq": FINANCE_FINANCIAL_YEAR}}
    if topic is not None:
        vector_filter["topic"] = {"$eq": topic}
    if regime is not None:
        vector_filter["regime"] = {"$in": _regime_values(regime)}

    return [
        {
            "$vectorSearch": {
                "index": VECTOR_INDEX_NAME,
                "path": "embedding",
                "queryVector": list(query_embedding),
                "numCandidates": num_candidates,
                "limit": limit,
                "filter": vector_filter,
            }
        },
        {
            "$project": {
                "_id": 0,
                "chunkId": 1,
                "sourceDoc": 1,
                "sectionRef": 1,
                "content": 1,
                "financialYear": 1,
                "topic": 1,
                "regime": 1,
                "score": {"$meta": "vectorSearchScore"},
            }
        },
    ]


def build_bm25_search_pipeline(
    query: str,
    *,
    topic: str | None = None,
    regime: str | None = None,
    limit: int = PER_BRANCH_LIMIT,
) -> list[dict[str, Any]]:
    """Build MongoDB Atlas $search BM25 aggregation pipeline with FY 2026-27 hard filter."""
    filters: list[dict[str, Any]] = [
        {"equals": {"path": "financialYear", "value": FINANCE_FINANCIAL_YEAR}},
    ]
    if topic is not None:
        filters.append({"equals": {"path": "topic", "value": topic}})
    if regime is not None:
        filters.append({"in": {"path": "regime", "value": _regime_values(regime)}})

    return [
        {
            "$search": {
                "index": BM25_INDEX_NAME,
                "compound": {
                    "filter": filters,
                    "must": [
                        {
                            "text": {
                                "query": query,
                                "path": ["content", "sectionRef"],
                            }
                        }
                    ],
                },
            }
        },
        {"$limit": limit},
        {
            "$project": {
                "_id": 0,
                "chunkId": 1,
                "sourceDoc": 1,
                "sectionRef": 1,
                "content": 1,
                "financialYear": 1,
                "topic": 1,
                "regime": 1,
                "score": {"$meta": "searchScore"},
            }
        },
    ]


def _chunk_dedup_key(doc: Mapping[str, Any]) -> str:
    chunk_id = doc.get("chunkId")
    if isinstance(chunk_id, str) and chunk_id:
        return chunk_id
    return f"{doc['sourceDoc']}::{doc['sectionRef']}"


def reciprocal_rank_fusion(
    vector_results: Sequence[Mapping[str, Any]],
    bm25_results: Sequence[Mapping[str, Any]],
    *,
    rrf_k: int = DEFAULT_RRF_K,
    top_k: int = DEFAULT_TOP_K,
) -> list[RetrievedChunk]:
    """Fuse vector and BM25 ranked documents via Reciprocal Rank Fusion (RRF)."""
    entries: dict[str, dict[str, Any]] = {}

    def _accumulate(results: Sequence[Mapping[str, Any]], source_kind: str) -> None:
        for rank, doc in enumerate(results, start=1):
            key = _chunk_dedup_key(doc)
            raw_score = float(doc["score"]) if doc.get("score") is not None else 0.0
            entry = entries.get(key)
            if entry is None:
                entry = {
                    "sourceDoc": str(doc["sourceDoc"]),
                    "sectionRef": str(doc["sectionRef"]),
                    "content": str(doc["content"]),
                    "rrf_score": 0.0,
                    "vector_score": 0.0,
                    "bm25_score": 0.0,
                }
                entries[key] = entry
            entry["rrf_score"] += 1.0 / (rrf_k + rank)
            if source_kind == "vector":
                entry["vector_score"] = max(entry["vector_score"], raw_score)
            else:
                entry["bm25_score"] = max(entry["bm25_score"], raw_score)

    _accumulate(vector_results, "vector")
    _accumulate(bm25_results, "bm25")

    ranked = sorted(
        entries.values(),
        key=lambda item: (
            -item["rrf_score"],
            -item["vector_score"],
            -item["bm25_score"],
            item["sourceDoc"],
            item["sectionRef"],
        ),
    )

    return [
        RetrievedChunk(
            sourceDoc=item["sourceDoc"],
            sectionRef=item["sectionRef"],
            content=item["content"],
            score=item["rrf_score"],
        )
        for item in ranked[:top_k]
    ]


async def _execute_aggregate(
    collection: Any,
    pipeline: list[dict[str, Any]],
    limit: int = PER_BRANCH_LIMIT,
) -> list[dict[str, Any]]:
    try:
        cursor = collection.aggregate(pipeline)
        if inspect.isawaitable(cursor):
            cursor = await cursor
        if isinstance(cursor, list):
            return list(cursor[:limit])
        return list(await cursor.to_list(length=limit))
    except (PyMongoError, TimeoutError, OSError) as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="MongoDB service is unavailable.",
        ) from exc


def _max_raw_score(docs: Sequence[Mapping[str, Any]]) -> float | None:
    scores = [float(doc["score"]) for doc in docs if doc.get("score") is not None]
    return max(scores) if scores else None


async def search_finance_docs(
    query: str,
    topic: str | None = None,
    regime: str | None = None,
    *,
    collection: AsyncIOMotorCollection[dict[str, Any]] | Any | None = None,
    query_embedder: Callable[[str], Awaitable[list[float]]] | None = None,
    top_k: int = DEFAULT_TOP_K,
    rrf_k: int = DEFAULT_RRF_K,
    min_rrf_score: float | None = None,
    min_vector_score: float | None = None,
    min_bm25_score: float | None = None,
) -> SearchFinanceDocsOutput:
    """Run hybrid Vector + BM25 search with RRF fusion and anti-hallucination fallback."""
    validated = SearchFinanceDocsInput(query=query, topic=topic, regime=regime)
    target_collection = (
        collection if collection is not None else get_finance_doc_chunks_collection()
    )
    embedder = query_embedder if query_embedder is not None else embed_query
    query_vector = await embedder(validated.query)

    vector_pipeline = build_vector_search_pipeline(
        query_vector,
        topic=validated.topic,
        regime=validated.regime,
        limit=PER_BRANCH_LIMIT,
    )
    bm25_pipeline = build_bm25_search_pipeline(
        validated.query,
        topic=validated.topic,
        regime=validated.regime,
        limit=PER_BRANCH_LIMIT,
    )

    vector_results, bm25_results = await asyncio.gather(
        _execute_aggregate(target_collection, vector_pipeline, PER_BRANCH_LIMIT),
        _execute_aggregate(target_collection, bm25_pipeline, PER_BRANCH_LIMIT),
    )

    fused = reciprocal_rank_fusion(
        vector_results,
        bm25_results,
        rrf_k=rrf_k,
        top_k=top_k,
    )
    if not fused:
        return SearchFinanceDocsOutput(status="NO_VERIFIED_DOC_FOUND", chunks=[])

    rrf_threshold = min_rrf_score if min_rrf_score is not None else settings.rag_min_rrf_score
    vector_threshold = (
        min_vector_score if min_vector_score is not None else settings.rag_min_vector_score
    )
    bm25_threshold = (
        min_bm25_score if min_bm25_score is not None else settings.rag_min_bm25_score
    )

    top_rrf_score = fused[0].score
    if top_rrf_score < rrf_threshold:
        return SearchFinanceDocsOutput(status="NO_VERIFIED_DOC_FOUND", chunks=[])

    top_vector_score = _max_raw_score(vector_results)
    top_bm25_score = _max_raw_score(bm25_results)

    if top_vector_score is not None and top_vector_score < vector_threshold:
        return SearchFinanceDocsOutput(status="NO_VERIFIED_DOC_FOUND", chunks=[])

    if top_vector_score is None and (top_bm25_score is None or top_bm25_score < bm25_threshold):
        return SearchFinanceDocsOutput(status="NO_VERIFIED_DOC_FOUND", chunks=[])

    return SearchFinanceDocsOutput(status="OK", chunks=fused)
