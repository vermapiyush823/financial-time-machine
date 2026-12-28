from __future__ import annotations

import hashlib
import re
from pathlib import Path

from app.schemas.contracts import FinanceDocChunk

DEFAULT_FINANCE_DOCS_DIR = Path(__file__).resolve().parents[2] / "data" / "finance_docs"

_SECTION_HEADING_RE = re.compile(r"^##\s+(.+?)\s*$")
_FENCE_RE = re.compile(r"^\s*(```|~~~)")
_TABLE_SEPARATOR_RE = re.compile(r"^\s*\|?(?:\s*:?-{3,}:?\s*\|)+\s*:?-{3,}:?\s*\|?\s*$")


def compute_chunk_id(source_doc: str, section_ref: str) -> str:
    """Compute a deterministic SHA-256 chunk ID from sourceDoc and sectionRef."""
    payload = f"{source_doc}::{section_ref}".encode()
    return hashlib.sha256(payload).hexdigest()


def _strip_quotes(raw: str) -> str:
    trimmed = raw.strip()
    if len(trimmed) >= 2 and trimmed[0] == trimmed[-1] and trimmed[0] in {"'", '"'}:
        return trimmed[1:-1]
    return trimmed


def parse_frontmatter(markdown_text: str) -> tuple[dict[str, str], str]:
    """Parse leading YAML-style frontmatter block and return (metadata, body)."""
    lines = markdown_text.splitlines()
    if not lines or lines[0].strip() != "---":
        raise ValueError("Document must start with YAML-style '---' frontmatter.")

    closing_idx: int | None = None
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            closing_idx = idx
            break

    if closing_idx is None:
        raise ValueError("Frontmatter block is missing closing '---' delimiter.")

    metadata: dict[str, str] = {}
    for line in lines[1:closing_idx]:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if ":" not in stripped:
            raise ValueError(f"Invalid frontmatter line: {line!r}")
        key, raw_value = stripped.split(":", 1)
        metadata[key.strip()] = _strip_quotes(raw_value)

    body = "\n".join(lines[closing_idx + 1 :])
    return metadata, body


def _is_pipe_row(line: str) -> bool:
    stripped = line.strip()
    return stripped.startswith("|") and stripped.endswith("|") and stripped.count("|") >= 2


def _table_column_count(line: str) -> int:
    stripped = line.strip().strip("|")
    return len(stripped.split("|"))


def validate_markdown_tables(markdown: str) -> None:
    """Verify every Markdown table in a chunk is complete and structurally intact."""
    lines = markdown.splitlines()
    in_fence = False
    idx = 0

    while idx < len(lines):
        line = lines[idx]
        if _FENCE_RE.match(line):
            in_fence = not in_fence
            idx += 1
            continue
        if in_fence:
            idx += 1
            continue

        if _TABLE_SEPARATOR_RE.match(line):
            raise ValueError("Found Markdown table separator row without a header row.")

        if _is_pipe_row(line):
            if idx + 1 >= len(lines) or not _TABLE_SEPARATOR_RE.match(lines[idx + 1]):
                raise ValueError(f"Broken Markdown table header without separator: {line!r}")

            header_cols = _table_column_count(line)
            sep_cols = _table_column_count(lines[idx + 1])
            if header_cols != sep_cols:
                raise ValueError(
                    f"Markdown table column mismatch: header={header_cols}, separator={sep_cols}"
                )

            idx += 2
            body_rows = 0
            while idx < len(lines) and _is_pipe_row(lines[idx]):
                if _TABLE_SEPARATOR_RE.match(lines[idx]):
                    raise ValueError("Unexpected nested separator row inside Markdown table.")
                if _table_column_count(lines[idx]) != header_cols:
                    raise ValueError(f"Markdown table row column mismatch: {lines[idx]!r}")
                body_rows += 1
                idx += 1

            if body_rows == 0:
                raise ValueError("Broken Markdown table with zero data rows.")
            continue

        idx += 1


def _split_sections_by_h2(body: str) -> list[tuple[str, str]]:
    """Split Markdown body strictly on '## ' headings while keeping tables intact."""
    lines = body.splitlines()
    sections: list[tuple[str, list[str]]] = []
    current_heading: str | None = None
    current_lines: list[str] = []
    in_fence = False
    in_table = False

    for idx, line in enumerate(lines):
        if _FENCE_RE.match(line):
            in_fence = not in_fence

        if not in_fence:
            if (
                not in_table
                and _is_pipe_row(line)
                and idx + 1 < len(lines)
                and _TABLE_SEPARATOR_RE.match(lines[idx + 1])
            ):
                in_table = True
            elif in_table and not _is_pipe_row(line) and not _TABLE_SEPARATOR_RE.match(line):
                in_table = False

        if not in_fence and not in_table:
            heading_match = _SECTION_HEADING_RE.match(line)
            if heading_match:
                if current_heading is not None:
                    sections.append((current_heading, current_lines))
                current_heading = heading_match.group(1).strip()
                current_lines = [line]
                continue

        if current_heading is not None:
            current_lines.append(line)

    if current_heading is not None:
        sections.append((current_heading, current_lines))

    return [
        (section_ref, "\n".join(section_lines).strip())
        for section_ref, section_lines in sections
    ]


def chunk_markdown_document(
    markdown_text: str,
    *,
    default_source_doc: str | None = None,
) -> list[FinanceDocChunk]:
    """Chunk a single curated finance Markdown file by '## ' sections."""
    metadata, body = parse_frontmatter(markdown_text)

    source_doc = metadata.get("sourceDoc") or default_source_doc
    if not source_doc:
        raise ValueError("Missing required 'sourceDoc' metadata.")

    financial_year = metadata.get("financialYear")
    regime = metadata.get("regime")
    topic = metadata.get("topic")
    if not financial_year or not regime or not topic:
        raise ValueError(
            f"Document '{source_doc}' missing required metadata (financialYear, regime, topic)."
        )

    sections = _split_sections_by_h2(body)
    if not sections:
        raise ValueError(f"Document '{source_doc}' contains no '## ' sections.")

    chunks: list[FinanceDocChunk] = []
    seen_chunk_ids: set[str] = set()

    for section_ref, content in sections:
        validate_markdown_tables(content)
        chunk_id = compute_chunk_id(source_doc, section_ref)
        if chunk_id in seen_chunk_ids:
            raise ValueError(
                f"Duplicate sectionRef '{section_ref}' found in document '{source_doc}'."
            )
        seen_chunk_ids.add(chunk_id)

        chunks.append(
            FinanceDocChunk(
                chunkId=chunk_id,
                financialYear=financial_year,  # type: ignore[arg-type]
                regime=regime,  # type: ignore[arg-type]
                topic=topic,  # type: ignore[arg-type]
                sourceDoc=source_doc,
                sectionRef=section_ref,
                content=content,
            )
        )

    return chunks


def load_and_chunk_file(path: Path) -> list[FinanceDocChunk]:
    """Read and chunk a single Markdown file from disk."""
    markdown_text = path.read_text(encoding="utf-8")
    return chunk_markdown_document(markdown_text, default_source_doc=path.name)


def load_and_chunk_directory(
    docs_dir: Path = DEFAULT_FINANCE_DOCS_DIR,
) -> list[FinanceDocChunk]:
    """Load and deterministically chunk all Markdown files in docs_dir."""
    if not docs_dir.is_dir():
        raise FileNotFoundError(f"Finance docs directory not found: {docs_dir}")

    md_files = sorted(docs_dir.glob("*.md"))
    if not md_files:
        raise FileNotFoundError(f"No Markdown files found in: {docs_dir}")

    chunks: list[FinanceDocChunk] = []
    for path in md_files:
        chunks.extend(load_and_chunk_file(path))
    return chunks
