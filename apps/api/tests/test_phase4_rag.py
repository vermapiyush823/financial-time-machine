from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from pymongo import UpdateOne

from app.core.config import Settings
from app.db import mongo as mongo_module
from app.rag.chunker import (
    DEFAULT_FINANCE_DOCS_DIR,
    chunk_markdown_document,
    compute_chunk_id,
    load_and_chunk_directory,
    validate_markdown_tables,
)
from app.rag.embeddings import create_genai_client, embed_query, embed_texts
from app.rag.retriever import (
    BM25_INDEX_NAME,
    VECTOR_INDEX_NAME,
    reciprocal_rank_fusion,
    search_finance_docs,
)
from app.schemas.contracts import (
    FinanceDocChunk,
    SearchFinanceDocsInput,
    SearchFinanceDocsOutput,
)
from scripts.ingest_finance_docs import ATLAS_INDEXES_DIR, ingest_finance_docs


class FakeAggregateCursor:
    """Async cursor fake matching Motor's aggregate().to_list(length=...) interface."""

    def __init__(self, docs: list[dict[str, Any]]) -> None:
        self._docs = docs

    async def to_list(self, length: int | None = None) -> list[dict[str, Any]]:
        if length is None:
            return list(self._docs)
        return list(self._docs[:length])


class FakeFinanceCollection:
    """Offline MongoDB collection fake for testing Hybrid RAG and idempotent ingestion."""

    def __init__(
        self,
        *,
        vector_docs: list[dict[str, Any]] | None = None,
        bm25_docs: list[dict[str, Any]] | None = None,
    ) -> None:
        self.vector_docs = vector_docs or []
        self.bm25_docs = bm25_docs or []
        self.captured_pipelines: list[list[dict[str, Any]]] = []
        self.docs_by_chunk_id: dict[str, dict[str, Any]] = {}
        self.indexes: list[tuple[Any, dict[str, Any]]] = []

    def aggregate(self, pipeline: list[dict[str, Any]]) -> FakeAggregateCursor:
        self.captured_pipelines.append(pipeline)
        first_stage = pipeline[0]
        if "$vectorSearch" in first_stage:
            return FakeAggregateCursor(self.vector_docs)
        if "$search" in first_stage:
            return FakeAggregateCursor(self.bm25_docs)
        return FakeAggregateCursor([])

    async def create_index(self, keys: Any, **kwargs: Any) -> str:
        self.indexes.append((keys, kwargs))
        return str(kwargs.get("name", "idx"))

    async def bulk_write(self, operations: list[UpdateOne], ordered: bool = False) -> Any:
        del ordered
        upserted = 0
        matched = 0
        modified = 0
        for op in operations:
            chunk_id = op._filter["chunkId"]
            payload = op._doc["$set"]
            if chunk_id in self.docs_by_chunk_id:
                matched += 1
                modified += 1
            else:
                upserted += 1
            self.docs_by_chunk_id[chunk_id] = dict(payload)

        class _Result:
            upserted_count = upserted
            matched_count = matched
            modified_count = modified

        return _Result()


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def test_settings_and_atlas_index_definitions() -> None:
    cfg = Settings(_env_file=None, gemini_api_key="test-key")
    assert cfg.gemini_api_key == "test-key"
    assert cfg.gemini_embedding_model == "gemini-embedding-001"
    assert cfg.gemini_embedding_dimensions == 3072

    vector_spec = json.loads((ATLAS_INDEXES_DIR / "vector_index.json").read_text(encoding="utf-8"))
    assert vector_spec["name"] == VECTOR_INDEX_NAME
    assert vector_spec["type"] == "vectorSearch"
    fields = vector_spec["definition"]["fields"]
    vector_field = next(f for f in fields if f["type"] == "vector")
    assert vector_field["path"] == "embedding"
    assert vector_field["numDimensions"] == 3072
    assert vector_field["similarity"] == "cosine"
    filter_paths = {f["path"] for f in fields if f["type"] == "filter"}
    assert filter_paths == {"financialYear", "topic", "regime"}

    bm25_spec = json.loads((ATLAS_INDEXES_DIR / "bm25_index.json").read_text(encoding="utf-8"))
    assert bm25_spec["name"] == BM25_INDEX_NAME
    assert bm25_spec["type"] == "search"
    mapped_fields = bm25_spec["definition"]["mappings"]["fields"]
    assert set(mapped_fields.keys()) == {
        "content",
        "sectionRef",
        "financialYear",
        "topic",
        "regime",
    }


def test_chunker_parses_all_six_docs_with_intact_tables_and_strict_metadata() -> None:
    md_files = sorted(DEFAULT_FINANCE_DOCS_DIR.glob("*.md"))
    assert [p.name for p in md_files] == [
        "01_income_tax_new_regime_fy26_27.md",
        "02_income_tax_old_regime.md",
        "03_capital_gains_equity_debt.md",
        "04_freelance_section_44ada.md",
        "05_epf_ppf_nps_rules.md",
        "06_rbi_loan_prepayment_norms.md",
    ]

    chunks = load_and_chunk_directory(DEFAULT_FINANCE_DOCS_DIR)
    chunks_repeat = load_and_chunk_directory(DEFAULT_FINANCE_DOCS_DIR)
    assert [c.chunkId for c in chunks] == [c.chunkId for c in chunks_repeat]
    assert len(chunks) >= 16

    seen_ids: set[str] = set()
    docs_represented: set[str] = set()
    topics_represented: set[str] = set()
    regimes_represented: set[str] = set()
    table_chunks = 0

    for chunk in chunks:
        assert isinstance(chunk, FinanceDocChunk)
        assert chunk.financialYear == "2026-27"
        assert chunk.regime in {"new", "old", "both"}
        assert chunk.topic in {
            "income_tax",
            "capital_gains",
            "freelance",
            "retirement",
            "loans",
        }
        assert chunk.chunkId == compute_chunk_id(chunk.sourceDoc, chunk.sectionRef)
        assert chunk.chunkId not in seen_ids
        seen_ids.add(chunk.chunkId)

        assert chunk.content.startswith(f"## {chunk.sectionRef}")
        validate_markdown_tables(chunk.content)
        if "|" in chunk.content:
            table_chunks += 1

        docs_represented.add(chunk.sourceDoc)
        topics_represented.add(chunk.topic)
        regimes_represented.add(chunk.regime)

    assert len(docs_represented) == 6
    assert topics_represented == {
        "income_tax",
        "capital_gains",
        "freelance",
        "retirement",
        "loans",
    }
    assert regimes_represented == {"new", "old", "both"}
    assert table_chunks >= 12


def test_chunker_rejects_broken_tables_and_ignores_h2_inside_code_fences() -> None:
    valid_doc = """---
financialYear: "2026-27"
regime: "both"
topic: "income_tax"
sourceDoc: "sample.md"
---

# Sample

## Valid Section With Code Fence

```markdown
## Not A Real Heading
```

| Col A | Col B |
| --- | --- |
| 1 | 2 |
"""
    chunks = chunk_markdown_document(valid_doc)
    assert len(chunks) == 1
    assert chunks[0].sectionRef == "Valid Section With Code Fence"
    assert "## Not A Real Heading" in chunks[0].content

    broken_table_doc = """---
financialYear: "2026-27"
regime: "new"
topic: "income_tax"
sourceDoc: "broken.md"
---

## Broken Table Section

| Slab | Rate |
| ₹0 - ₹4L | 0% |
"""
    with pytest.raises(ValueError, match="Broken Markdown table"):
        chunk_markdown_document(broken_table_doc)

    orphan_sep_table = """## Broken

| --- | --- |
| a | b |
"""
    with pytest.raises(ValueError, match="without a header row"):
        validate_markdown_tables(orphan_sep_table)


def test_reciprocal_rank_fusion_orders_deduplicates_and_truncates() -> None:
    vector_docs = [
        {
            "chunkId": "c1",
            "sourceDoc": "01.md",
            "sectionRef": "Slabs",
            "content": "slabs",
            "score": 0.91,
        },
        {
            "chunkId": "c2",
            "sourceDoc": "01.md",
            "sectionRef": "87A Rebate",
            "content": "rebate",
            "score": 0.87,
        },
        {
            "chunkId": "c3",
            "sourceDoc": "03.md",
            "sectionRef": "LTCG",
            "content": "ltcg",
            "score": 0.82,
        },
        {
            "chunkId": "c4",
            "sourceDoc": "04.md",
            "sectionRef": "44ADA",
            "content": "44ada",
            "score": 0.78,
        },
    ]
    bm25_docs = [
        {
            "chunkId": "c2",
            "sourceDoc": "01.md",
            "sectionRef": "87A Rebate",
            "content": "rebate",
            "score": 6.4,
        },
        {
            "chunkId": "c5",
            "sourceDoc": "05.md",
            "sectionRef": "NPS",
            "content": "nps",
            "score": 4.2,
        },
        {
            "chunkId": "c3",
            "sourceDoc": "03.md",
            "sectionRef": "LTCG",
            "content": "ltcg",
            "score": 3.1,
        },
    ]

    fused = reciprocal_rank_fusion(vector_docs, bm25_docs, rrf_k=60, top_k=3)
    assert len(fused) == 3
    assert [chunk.sectionRef for chunk in fused] == ["87A Rebate", "LTCG", "Slabs"]
    assert fused[0].score == pytest.approx((1.0 / 62.0) + (1.0 / 61.0))
    assert fused[1].score == pytest.approx((1.0 / 63.0) + (1.0 / 63.0))
    assert fused[2].score == pytest.approx(1.0 / 61.0)


@pytest.mark.anyio
async def test_search_finance_docs_returns_ok_and_applies_hard_filters() -> None:
    fake_collection = FakeFinanceCollection(
        vector_docs=[
            {
                "chunkId": "c-rebate",
                "sourceDoc": "01_income_tax_new_regime_fy26_27.md",
                "sectionRef": "Standard Deduction, Section 87A Rebate, and Marginal Relief",
                "content": "## Standard Deduction, Section 87A Rebate...",
                "score": 0.89,
            },
            {
                "chunkId": "c-slabs",
                "sourceDoc": "01_income_tax_new_regime_fy26_27.md",
                "sectionRef": "New Regime Income Tax Slabs (Section 115BAC)",
                "content": "## New Regime Income Tax Slabs...",
                "score": 0.82,
            },
            {
                "chunkId": "c-cess",
                "sourceDoc": "01_income_tax_new_regime_fy26_27.md",
                "sectionRef": "Health & Education Cess, Surcharge, and Allowed Deductions",
                "content": "## Health & Education Cess...",
                "score": 0.77,
            },
            {
                "chunkId": "c-extra",
                "sourceDoc": "03_capital_gains_equity_debt.md",
                "sectionRef": "Section 87A Rebate Exclusion for Special-Rate Capital Gains",
                "content": "## Section 87A Rebate Exclusion...",
                "score": 0.75,
            },
        ],
        bm25_docs=[
            {
                "chunkId": "c-rebate",
                "sourceDoc": "01_income_tax_new_regime_fy26_27.md",
                "sectionRef": "Standard Deduction, Section 87A Rebate, and Marginal Relief",
                "content": "## Standard Deduction, Section 87A Rebate...",
                "score": 5.8,
            },
            {
                "chunkId": "c-extra",
                "sourceDoc": "03_capital_gains_equity_debt.md",
                "sectionRef": "Section 87A Rebate Exclusion for Special-Rate Capital Gains",
                "content": "## Section 87A Rebate Exclusion...",
                "score": 4.9,
            },
        ],
    )

    async def _fake_embedder(_: str) -> list[float]:
        return [0.1, 0.2, 0.3]

    result = await search_finance_docs(
        "Section 87A rebate limit under new regime",
        topic="income_tax",
        regime="new",
        collection=fake_collection,
        query_embedder=_fake_embedder,
    )

    assert isinstance(result, SearchFinanceDocsOutput)
    assert result.status == "OK"
    assert len(result.chunks) == 3
    assert result.chunks[0].sectionRef == (
        "Standard Deduction, Section 87A Rebate, and Marginal Relief"
    )
    assert result.chunks[0].score == pytest.approx(2.0 / 61.0)

    # Verify both $vectorSearch and $search pipelines enforce FY 2026-27 + topic + regime/both
    assert len(fake_collection.captured_pipelines) == 2
    pipelines_by_stage = {next(iter(p[0].keys())): p for p in fake_collection.captured_pipelines}

    vs_stage = pipelines_by_stage["$vectorSearch"][0]["$vectorSearch"]
    assert vs_stage["index"] == VECTOR_INDEX_NAME
    assert vs_stage["limit"] == 10
    assert vs_stage["filter"] == {
        "financialYear": {"$eq": "2026-27"},
        "topic": {"$eq": "income_tax"},
        "regime": {"$in": ["new", "both"]},
    }

    bm25_stage = pipelines_by_stage["$search"][0]["$search"]
    assert bm25_stage["index"] == BM25_INDEX_NAME
    assert bm25_stage["compound"]["filter"] == [
        {"equals": {"path": "financialYear", "value": "2026-27"}},
        {"equals": {"path": "topic", "value": "income_tax"}},
        {"in": {"path": "regime", "value": ["new", "both"]}},
    ]
    assert pipelines_by_stage["$search"][1] == {"$limit": 10}


@pytest.mark.anyio
async def test_search_finance_docs_returns_no_verified_doc_found_on_empty_or_low_scores() -> None:
    async def _fake_embedder(_: str) -> list[float]:
        return [0.1, 0.2, 0.3]

    # Case 1: Empty search results from both vector and BM25
    empty_collection = FakeFinanceCollection(vector_docs=[], bm25_docs=[])
    empty_res = await search_finance_docs(
        "cryptocurrency staking rules",
        collection=empty_collection,
        query_embedder=_fake_embedder,
    )
    assert empty_res.status == "NO_VERIFIED_DOC_FOUND"
    assert empty_res.chunks == []

    # Case 2: Vector score below threshold (0.31 < 0.55)
    low_vector_collection = FakeFinanceCollection(
        vector_docs=[
            {
                "chunkId": "weak-1",
                "sourceDoc": "01_income_tax_new_regime_fy26_27.md",
                "sectionRef": "New Regime Income Tax Slabs (Section 115BAC)",
                "content": "## New Regime Income Tax Slabs...",
                "score": 0.31,
            }
        ],
        bm25_docs=[],
    )
    low_vec_res = await search_finance_docs(
        "unrelated query",
        collection=low_vector_collection,
        query_embedder=_fake_embedder,
    )
    assert low_vec_res.status == "NO_VERIFIED_DOC_FOUND"
    assert low_vec_res.chunks == []

    # Case 3: High vector score on single branch, but top RRF score below custom min_rrf_score
    single_hit_collection = FakeFinanceCollection(
        vector_docs=[
            {
                "chunkId": "single-1",
                "sourceDoc": "01_income_tax_new_regime_fy26_27.md",
                "sectionRef": "New Regime Income Tax Slabs (Section 115BAC)",
                "content": "## New Regime Income Tax Slabs...",
                "score": 0.85,
            }
        ],
        bm25_docs=[],
    )
    low_rrf_res = await search_finance_docs(
        "income tax slabs",
        collection=single_hit_collection,
        query_embedder=_fake_embedder,
        min_rrf_score=0.025,
    )
    assert low_rrf_res.status == "NO_VERIFIED_DOC_FOUND"
    assert low_rrf_res.chunks == []

    # Case 4: BM25-only hit below min_bm25_score
    weak_bm25_collection = FakeFinanceCollection(
        vector_docs=[],
        bm25_docs=[
            {
                "chunkId": "weak-bm25",
                "sourceDoc": "06_rbi_loan_prepayment_norms.md",
                "sectionRef": "RBI Guidelines on Foreclosure and Prepayment Charges",
                "content": "## RBI Guidelines...",
                "score": 0.25,
            }
        ],
    )
    weak_bm25_res = await search_finance_docs(
        "foreclosure",
        collection=weak_bm25_collection,
        query_embedder=_fake_embedder,
    )
    assert weak_bm25_res.status == "NO_VERIFIED_DOC_FOUND"
    assert weak_bm25_res.chunks == []


@pytest.mark.anyio
async def test_rag_input_validation_and_explicit_failures() -> None:
    with pytest.raises(ValidationError):
        SearchFinanceDocsInput(query="   ")

    with pytest.raises(RuntimeError, match="GEMINI_API_KEY"):
        create_genai_client(api_key="   ")


@pytest.mark.anyio
async def test_embed_texts_and_query_use_gemini_client_batching() -> None:
    calls: list[dict[str, Any]] = []

    class _FakeEmbedding:
        def __init__(self, values: list[float]) -> None:
            self.values = values

    class _FakeResponse:
        def __init__(self, count: int) -> None:
            self.embeddings = [_FakeEmbedding([0.25, 0.75]) for _ in range(count)]

    class _FakeModels:
        async def embed_content(self, *, model: str, contents: Any, config: Any) -> Any:
            calls.append({"model": model, "contents": list(contents), "config": config})
            return _FakeResponse(len(contents))

    class _FakeAio:
        def __init__(self) -> None:
            self.models = _FakeModels()

    class _FakeClient:
        def __init__(self) -> None:
            self.aio = _FakeAio()

    fake_client = _FakeClient()
    vectors = await embed_texts(
        ["chunk 1", "chunk 2", "chunk 3"],
        model="gemini-embedding-001",
        output_dimensionality=3072,
        batch_size=2,
        client=fake_client,  # type: ignore[arg-type]
    )
    assert len(vectors) == 3
    assert len(calls) == 2
    assert calls[0]["contents"] == ["chunk 1", "chunk 2"]
    assert calls[1]["contents"] == ["chunk 3"]
    assert calls[0]["config"].task_type == "RETRIEVAL_DOCUMENT"
    assert calls[0]["config"].output_dimensionality == 3072

    query_vec = await embed_query(
        "Section 87A rebate",
        model="gemini-embedding-001",
        output_dimensionality=3072,
        client=fake_client,  # type: ignore[arg-type]
    )
    assert query_vec == [0.25, 0.75]
    assert calls[2]["config"].task_type == "RETRIEVAL_QUERY"

    previous_db = mongo_module._db
    mongo_module._db = None
    try:
        with pytest.raises(HTTPException) as exc_info:
            await search_finance_docs(
                "87A rebate",
                query_embedder=lambda _: _async_vec(),
            )
        assert exc_info.value.status_code == 503
    finally:
        mongo_module._db = previous_db


async def _async_vec() -> list[float]:
    return [0.1, 0.2, 0.3]


@pytest.mark.anyio
async def test_ingest_finance_docs_idempotent_upsert(tmp_path: Path) -> None:
    del tmp_path
    fake_collection = FakeFinanceCollection()

    async def _fake_embed_batch(texts: Any) -> list[list[float]]:
        return [[0.5, 0.5, 0.5] for _ in texts]

    first = await ingest_finance_docs(
        docs_dir=DEFAULT_FINANCE_DOCS_DIR,
        collection=fake_collection,
        embed_fn=_fake_embed_batch,
        ensure_atlas_indexes=False,
    )
    assert first.total_chunks >= 16
    assert first.upserted_count == first.total_chunks
    assert len(fake_collection.docs_by_chunk_id) == first.total_chunks
    assert any(kwargs.get("unique") is True for _, kwargs in fake_collection.indexes)

    # Re-running ingestion updates existing docs cleanly without duplicating chunkId records
    second = await ingest_finance_docs(
        docs_dir=DEFAULT_FINANCE_DOCS_DIR,
        collection=fake_collection,
        embed_fn=_fake_embed_batch,
        ensure_atlas_indexes=False,
    )
    assert second.total_chunks == first.total_chunks
    assert second.upserted_count == 0
    assert second.matched_count == first.total_chunks
    assert len(fake_collection.docs_by_chunk_id) == first.total_chunks
