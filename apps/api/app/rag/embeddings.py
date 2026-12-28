from __future__ import annotations

from collections.abc import Sequence

from google import genai
from google.genai import types

from app.core.config import settings

DEFAULT_EMBED_BATCH_SIZE = 50


def create_genai_client(api_key: str | None = None) -> genai.Client:
    """Create an official google-genai Client or fail explicitly if key is missing."""
    resolved_key = (api_key if api_key is not None else settings.gemini_api_key).strip()
    if not resolved_key:
        raise RuntimeError("GEMINI_API_KEY is not configured.")
    return genai.Client(api_key=resolved_key)


async def embed_texts(
    texts: Sequence[str],
    *,
    task_type: str = "RETRIEVAL_DOCUMENT",
    model: str | None = None,
    output_dimensionality: int | None = None,
    client: genai.Client | None = None,
    batch_size: int = DEFAULT_EMBED_BATCH_SIZE,
) -> list[list[float]]:
    """Generate embeddings for texts via the official google-genai async client."""
    if not texts:
        return []

    active_client = client if client is not None else create_genai_client()
    active_model = model or settings.gemini_embedding_model
    dimensions = (
        output_dimensionality
        if output_dimensionality is not None
        else settings.gemini_embedding_dimensions
    )
    config = types.EmbedContentConfig(
        task_type=task_type,
        output_dimensionality=dimensions,
    )

    vectors: list[list[float]] = []
    for start in range(0, len(texts), batch_size):
        batch = list(texts[start : start + batch_size])
        response = await active_client.aio.models.embed_content(
            model=active_model,
            contents=batch,
            config=config,
        )
        embeddings = response.embeddings or []
        if len(embeddings) != len(batch):
            raise RuntimeError(
                f"Expected {len(batch)} embeddings from Gemini, received {len(embeddings)}."
            )
        for item in embeddings:
            values = list(item.values or [])
            if not values:
                raise RuntimeError("Gemini returned an empty embedding vector.")
            vectors.append([float(v) for v in values])

    return vectors


async def embed_query(
    query: str,
    *,
    model: str | None = None,
    output_dimensionality: int | None = None,
    client: genai.Client | None = None,
) -> list[float]:
    """Generate a single retrieval query embedding via google-genai."""
    vectors = await embed_texts(
        [query],
        task_type="RETRIEVAL_QUERY",
        model=model,
        output_dimensionality=output_dimensionality,
        client=client,
    )
    return vectors[0]
