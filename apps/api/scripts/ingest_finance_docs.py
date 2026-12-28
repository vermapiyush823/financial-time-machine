from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from motor.motor_asyncio import AsyncIOMotorClient, AsyncIOMotorCollection
from pymongo import ASCENDING, UpdateOne
from pymongo.errors import OperationFailure
from pymongo.operations import SearchIndexModel

APPS_API_DIR = Path(__file__).resolve().parents[1]
if str(APPS_API_DIR) not in sys.path:
    sys.path.insert(0, str(APPS_API_DIR))

from app.core.config import settings
from app.rag.chunker import DEFAULT_FINANCE_DOCS_DIR, load_and_chunk_directory
from app.rag.embeddings import embed_texts

logger = logging.getLogger(__name__)

ATLAS_INDEXES_DIR = APPS_API_DIR / "app" / "rag" / "atlas_indexes"
FINANCE_CHUNKS_COLLECTION = "finance_doc_chunks"


@dataclass(frozen=True)
class IngestSummary:
    """Summary returned after chunking, embedding, and upserting finance docs."""

    total_chunks: int
    upserted_count: int
    modified_count: int
    matched_count: int


async def ensure_atlas_search_indexes(collection: AsyncIOMotorCollection[dict[str, Any]]) -> None:
    """Create MongoDB Atlas Vector and BM25 search indexes from JSON specs if missing."""
    existing_names: set[str] = set()
    try:
        existing = await collection.list_search_indexes().to_list(length=None)
        existing_names = {str(idx.get("name")) for idx in existing if idx.get("name")}
    except OperationFailure as exc:
        logger.warning(
            "Skipping Atlas search index check (cluster may not support search indexes): %s",
            exc,
        )
        return

    for spec_name in ("vector_index.json", "bm25_index.json"):
        spec_path = ATLAS_INDEXES_DIR / spec_name
        spec = json.loads(spec_path.read_text(encoding="utf-8"))
        index_name = spec["name"]
        if index_name in existing_names:
            logger.info("Atlas search index '%s' already exists.", index_name)
            continue

        model = SearchIndexModel(
            name=index_name,
            type=spec["type"],
            definition=spec["definition"],
        )
        await collection.create_search_index(model=model)
        logger.info("Created Atlas search index '%s'.", index_name)


async def ingest_finance_docs(
    *,
    docs_dir: Path = DEFAULT_FINANCE_DOCS_DIR,
    collection: AsyncIOMotorCollection[dict[str, Any]] | Any | None = None,
    embed_fn: Callable[[Sequence[str]], Awaitable[list[list[float]]]] | None = None,
    ensure_atlas_indexes: bool = False,
) -> IngestSummary:
    """Chunk, embed, and idempotently upsert finance docs into finance_doc_chunks."""
    if collection is None:
        raise RuntimeError("Target MongoDB collection must be provided.")

    chunks = load_and_chunk_directory(docs_dir)
    active_embed_fn = (
        embed_fn
        if embed_fn is not None
        else (lambda texts: embed_texts(texts, task_type="RETRIEVAL_DOCUMENT"))
    )
    embeddings = await active_embed_fn([chunk.content for chunk in chunks])
    if len(embeddings) != len(chunks):
        raise RuntimeError(
            f"Embedding count mismatch: {len(embeddings)} vectors for {len(chunks)} chunks."
        )

    await collection.create_index(
        [("chunkId", ASCENDING)],
        unique=True,
        name="uniq_finance_chunk_id",
    )

    now = datetime.now(UTC)
    operations: list[UpdateOne] = []
    for chunk, vector in zip(chunks, embeddings, strict=True):
        payload = {
            **chunk.model_dump(mode="json"),
            "embedding": vector,
            "updatedAt": now,
        }
        operations.append(
            UpdateOne(
                {"chunkId": chunk.chunkId},
                {"$set": payload},
                upsert=True,
            )
        )

    result = await collection.bulk_write(operations, ordered=False)

    if ensure_atlas_indexes:
        await ensure_atlas_search_indexes(collection)

    return IngestSummary(
        total_chunks=len(chunks),
        upserted_count=int(result.upserted_count),
        modified_count=int(result.modified_count),
        matched_count=int(result.matched_count),
    )


async def _run_cli(args: argparse.Namespace) -> None:
    if not settings.mongodb_uri.strip():
        raise RuntimeError("MONGODB_URI is not configured.")
    if not settings.gemini_api_key.strip():
        raise RuntimeError("GEMINI_API_KEY is not configured.")

    client: AsyncIOMotorClient[dict[str, Any]] = AsyncIOMotorClient(
        settings.mongodb_uri,
        serverSelectionTimeoutMS=10_000,
        connectTimeoutMS=10_000,
        socketTimeoutMS=20_000,
        tz_aware=True,
    )
    try:
        collection = client[settings.mongodb_db_name][FINANCE_CHUNKS_COLLECTION]
        summary = await ingest_finance_docs(
            docs_dir=args.docs_dir,
            collection=collection,
            ensure_atlas_indexes=args.ensure_atlas_indexes,
        )
        logger.info(
            "Ingestion complete: chunks=%d upserted=%d matched=%d modified=%d",
            summary.total_chunks,
            summary.upserted_count,
            summary.matched_count,
            summary.modified_count,
        )
    finally:
        client.close()


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Ingest curated FY 2026-27 Indian finance Markdown docs into MongoDB Atlas."
    )
    parser.add_argument(
        "--docs-dir",
        type=Path,
        default=DEFAULT_FINANCE_DOCS_DIR,
        help="Directory containing curated Markdown finance documents.",
    )
    parser.add_argument(
        "--ensure-atlas-indexes",
        action="store_true",
        help="Create finance_vector_index and finance_bm25_index on Atlas if missing.",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    args = _parse_args(argv)
    asyncio.run(_run_cli(args))


if __name__ == "__main__":
    main()
