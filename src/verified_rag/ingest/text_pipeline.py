"""Text path ingestion: fetch, parse, section, chunk, embed, commit (design.md section 7).

Works on documents the facts path already stored: for each entity, the pack's most recent
``documents_per_entity`` documents of the text document types. Each document is written in one
transaction. A document whose raw-HTML hash, parser version and embedding model are unchanged
is skipped, so re-running is safe and cheap.

Each chunk is embedded with a context header (entity, document, fiscal year, section) in front,
so a passage like "Revenues increased 1%" still says whose revenues and which year.
"""

import hashlib
from collections import Counter
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, LiteralString

import psycopg
from psycopg.rows import class_row

from verified_rag.ingest.periods import FiscalYearEnd, fiscal_year_of
from verified_rag.packs.interface import (
    EntityConfig,
    Pack,
    PackContext,
    TextConnector,
    TextDocumentRef,
    TextSpec,
)
from verified_rag.text.chunk import ChunkDraft, chunk_document
from verified_rag.text.html import parse_html
from verified_rag.text.models import Embedder

# Bump when the core HTML parser or chunker output changes (the pack has its own version).
TEXT_PARSER_VERSION = "text-1"


def text_parser_version(spec: TextSpec) -> str:
    return f"{TEXT_PARSER_VERSION}+{spec.parser_version}"


@dataclass(frozen=True)
class _DocRow:
    document_id: int
    external_id: str
    source_uri: str
    doc_type: str
    period_end: date | None
    filed_at: datetime | None
    entity_external_id: str
    entity_name: str
    ticker: str
    fiscal_year_end: str | None
    content_hash: str | None
    parser_version: str | None
    embedding_model: str | None
    status: str | None


@dataclass
class DocumentTextResult:
    ticker: str
    external_id: str
    fiscal_year: int | None
    status: str = "failed"  # written | unchanged | parsed (dry run) | failed
    error: str | None = None
    chunks: int = 0
    sections: dict[str, int] = field(default_factory=dict[str, int])

    @property
    def ok(self) -> bool:
        return self.status != "failed"


@dataclass
class TextIngestReport:
    results: list[DocumentTextResult] = field(default_factory=list[DocumentTextResult])

    @property
    def ok(self) -> bool:
        return all(r.ok for r in self.results)


_DOCUMENTS: LiteralString = """
SELECT d.document_id, d.external_id, d.source_uri, d.doc_type, d.period_end, d.filed_at,
       e.external_id AS entity_external_id, e.name AS entity_name,
       coalesce(e.attributes->>'ticker', e.external_id) AS ticker,
       e.attributes->>'fiscal_year_end' AS fiscal_year_end,
       t.content_hash, t.parser_version, t.embedding_model, t.status
FROM (
    SELECT d.*, row_number() OVER (
        PARTITION BY d.entity_id ORDER BY d.filed_at DESC NULLS LAST, d.external_id DESC) AS rn
    FROM documents d
    WHERE d.pack_id = %(pack_id)s AND d.doc_type = ANY(%(doc_types)s) AND d.status = 'indexed'
) d
JOIN entities e ON e.entity_id = d.entity_id
LEFT JOIN document_texts t ON t.document_id = d.document_id
WHERE d.rn <= %(per_entity)s
  AND (upper(e.attributes->>'ticker') = ANY(%(refs)s) OR e.external_id = ANY(%(refs)s))
ORDER BY ticker, d.filed_at
"""


def context_header(row: _DocRow, fiscal_year: int | None, section_title: str) -> str:
    filed = row.filed_at.date().isoformat() if row.filed_at else "unknown date"
    year = f"fiscal {fiscal_year}" if fiscal_year else "unknown fiscal year"
    return f"{row.entity_name} | {row.doc_type} for {year} (filed {filed}) | {section_title}"


def _fiscal_year(row: _DocRow) -> int | None:
    if row.period_end is None:
        return None
    return fiscal_year_of(row.period_end, FiscalYearEnd.parse(row.fiscal_year_end))


def _vector(values: Sequence[float]) -> str:
    return "[" + ",".join(f"{v:.7g}" for v in values) + "]"


def ingest_text(
    conn: psycopg.Connection,
    pack: Pack,
    ctx: PackContext,
    embedder: Embedder | None,
    entities: Sequence[EntityConfig] | None = None,
    progress: Callable[[str], None] | None = None,
    fiscal_years: Collection[int] | None = None,
) -> TextIngestReport:
    """Ingest document text. With ``embedder=None`` it's a dry run: parse and report only.

    By default each entity's ``documents_per_entity`` most recent documents are read. With
    ``fiscal_years``, the documents for those fiscal years are read instead (e.g. the older
    10-Ks an eval set needs).
    """
    spec = pack.spec.text
    if spec is None:
        raise ValueError(f"pack {pack.spec.id} has no text configuration")
    connector = pack.create_connector(ctx)
    if not isinstance(connector, TextConnector):
        raise ValueError(f"pack {pack.spec.id}'s connector can't fetch documents")
    version = text_parser_version(spec)
    refs = [e.ref.upper() for e in (entities if entities is not None else pack.spec.entities)]
    with conn.cursor(row_factory=class_row(_DocRow)) as cur:
        rows = cur.execute(
            _DOCUMENTS,
            {
                "pack_id": pack.spec.id,
                "doc_types": list(spec.document_types),
                "per_entity": spec.documents_per_entity if fiscal_years is None else 10_000,
                "refs": refs,
            },
        ).fetchall()

    if fiscal_years is not None:
        wanted = set(fiscal_years)
        rows = [r for r in rows if _fiscal_year(r) in wanted]
    report = TextIngestReport()
    for row in rows:
        fiscal_year = _fiscal_year(row)
        result = DocumentTextResult(row.ticker, row.external_id, fiscal_year)
        report.results.append(result)
        try:
            _one(conn, pack.spec.id, spec, connector, embedder, row, fiscal_year, version, result)
        except Exception as exc:  # one bad document must not stop the run
            result.status, result.error = "failed", f"{exc.__class__.__name__}: {exc}"[:500]
            if embedder is not None:
                _mark_failed(conn, pack.spec.id, row, fiscal_year, version, embedder, result.error)
        if progress is not None:
            progress(_describe(result))
    return report


def _describe(r: DocumentTextResult) -> str:
    head = f"{r.ticker:<5} {r.external_id} FY{r.fiscal_year}"
    if not r.ok:
        return f"FAILED  {head}: {r.error}"
    return f"{r.status:<9} {head}: {r.chunks} chunks"


def _one(
    conn: psycopg.Connection,
    pack_id: str,
    spec: TextSpec,
    connector: TextConnector,
    embedder: Embedder | None,
    row: _DocRow,
    fiscal_year: int | None,
    version: str,
    result: DocumentTextResult,
) -> None:
    raw = connector.fetch_document(
        TextDocumentRef(row.entity_external_id, row.external_id, row.source_uri)
    )
    digest = hashlib.sha256(raw).hexdigest()
    if embedder is not None and (
        row.content_hash,
        row.parser_version,
        row.embedding_model,
        row.status,
    ) == (digest, version, embedder.name, "indexed"):
        result.status = "unchanged"
        return

    drafts = chunk_document(parse_html(raw), spec, table_prefix=row.external_id)
    result.chunks = len(drafts)
    result.sections = dict(Counter(d.section for d in drafts))
    if not drafts:
        raise ValueError("no indexable sections found")
    if embedder is None:
        result.status = "parsed"
        return

    headers = [context_header(row, fiscal_year, d.section_title) for d in drafts]
    vectors = embedder.embed_documents(
        [f"{h}\n{d.text}" for h, d in zip(headers, drafts, strict=True)]
    )
    _write(
        conn, pack_id, row, fiscal_year, digest, version, embedder.name, drafts, headers, vectors
    )
    result.status = "written"


def _upsert_state(
    conn: psycopg.Connection, pack_id: str, row: _DocRow, values: dict[str, Any]
) -> None:
    conn.execute(
        "INSERT INTO document_texts (document_id, pack_id, fiscal_year, content_hash,"
        " parser_version, embedding_model, status, error, chunk_count, updated_at)"
        " VALUES (%(document_id)s, %(pack_id)s, %(fiscal_year)s, %(content_hash)s,"
        " %(parser_version)s, %(embedding_model)s, %(status)s, %(error)s, %(chunk_count)s, now())"
        " ON CONFLICT (document_id) DO UPDATE SET fiscal_year = EXCLUDED.fiscal_year,"
        " content_hash = EXCLUDED.content_hash, parser_version = EXCLUDED.parser_version,"
        " embedding_model = EXCLUDED.embedding_model, status = EXCLUDED.status,"
        " error = EXCLUDED.error, chunk_count = EXCLUDED.chunk_count, updated_at = now()",
        {"document_id": row.document_id, "pack_id": pack_id, **values},
    )


def _write(
    conn: psycopg.Connection,
    pack_id: str,
    row: _DocRow,
    fiscal_year: int | None,
    digest: str,
    version: str,
    model: str,
    drafts: list[ChunkDraft],
    headers: list[str],
    vectors: list[list[float]],
) -> None:
    with conn.transaction():
        conn.execute("DELETE FROM chunks WHERE document_id = %s", (row.document_id,))
        with (
            conn.cursor() as cur,
            cur.copy(
                "COPY chunks (pack_id, document_id, section, section_title, table_id, ordinal,"
                " text, context_header, embedding, embedding_model) FROM STDIN"
            ) as copy,
        ):
            for draft, header, vector in zip(drafts, headers, vectors, strict=True):
                copy.write_row(
                    (
                        pack_id,
                        row.document_id,
                        draft.section,
                        draft.section_title,
                        draft.table_id,
                        draft.ordinal,
                        draft.text,
                        header,
                        _vector(vector),
                        model,
                    )
                )
        _upsert_state(
            conn,
            pack_id,
            row,
            {
                "fiscal_year": fiscal_year,
                "content_hash": digest,
                "parser_version": version,
                "embedding_model": model,
                "status": "indexed",
                "error": None,
                "chunk_count": len(drafts),
            },
        )


def _mark_failed(
    conn: psycopg.Connection,
    pack_id: str,
    row: _DocRow,
    fiscal_year: int | None,
    version: str,
    embedder: Embedder,
    error: str,
) -> None:
    with conn.transaction():
        conn.execute("DELETE FROM chunks WHERE document_id = %s", (row.document_id,))
        _upsert_state(
            conn,
            pack_id,
            row,
            {
                "fiscal_year": fiscal_year,
                "content_hash": "",
                "parser_version": version,
                "embedding_model": embedder.name,
                "status": "failed",
                "error": error,
                "chunk_count": 0,
            },
        )
