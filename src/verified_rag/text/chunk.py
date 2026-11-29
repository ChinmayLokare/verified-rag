"""Split parsed blocks into sections, then into chunks (design.md section 7, steps 3 and 6).

Sections come from the pack (``TextSpec.sections``): a short, non-table block whose text
matches a section's heading regex starts that section. Sections only move forward in the
pack's order, so a heading-like line that points backwards (a cross-reference) is ignored.
Tables are never headings; that rules out the table of contents.

Chunks:
- Prose is packed paragraph by paragraph up to ``max_chars``. A paragraph that is too long is
  split at sentence ends, and a sentence that is still too long at word boundaries. A chunk
  never spans two sections.
- Each table is its own chunk, as markdown. Large tables are split by rows, repeating the
  header row. Sections with ``tables: false`` skip their tables.
- Text before the first heading (the cover page) and sections with ``index: false`` are
  dropped.
"""

import re
from dataclasses import dataclass

from verified_rag.packs.interface import SectionSpec, TextSpec
from verified_rag.text.html import Block, to_markdown

MAX_HEADING_CHARS = 200
MAX_CHARS = 1000
MAX_TABLE_CHARS = 2000
MIN_TABLE_CHARS = 40

_SENTENCE_END = re.compile(r"(?<=[.!?;])\s+(?=[A-Z(\"“•])")


@dataclass(frozen=True)
class SectionedBlock:
    section: SectionSpec
    block: Block


@dataclass(frozen=True)
class ChunkDraft:
    ordinal: int
    section: str
    section_title: str
    table_id: str | None
    text: str


def assign_sections(blocks: list[Block], spec: TextSpec) -> list[SectionedBlock]:
    patterns = [re.compile(s.heading, re.IGNORECASE) for s in spec.sections]
    noise = [re.compile(n, re.IGNORECASE) for n in spec.noise]
    current = -1
    out: list[SectionedBlock] = []
    for block in blocks:
        if block.kind == "text":
            if any(n.search(block.text) for n in noise):
                continue
            if len(block.text) <= MAX_HEADING_CHARS:
                for i in range(max(current, 0), len(patterns)):
                    if patterns[i].match(block.text):
                        current = i
                        break
        if current >= 0:
            out.append(SectionedBlock(spec.sections[current], block))
    return out


def _split_long(text: str, limit: int) -> list[str]:
    if len(text) <= limit:
        return [text]
    pieces: list[str] = []
    for sentence in _SENTENCE_END.split(text):
        while len(sentence) > limit:
            cut = sentence.rfind(" ", 0, limit)
            cut = cut if cut > limit // 2 else limit
            pieces.append(sentence[:cut].strip())
            sentence = sentence[cut:].strip()
        if sentence:
            pieces.append(sentence)
    return pieces


def _pack(pieces: list[str], limit: int) -> list[str]:
    chunks: list[str] = []
    current = ""
    for piece in pieces:
        if current and len(current) + 1 + len(piece) > limit:
            chunks.append(current)
            current = piece
        else:
            current = f"{current}\n{piece}" if current else piece
    if current:
        chunks.append(current)
    return chunks


def _table_chunks(rows: tuple[tuple[str, ...], ...], limit: int) -> list[str]:
    header, body = list(rows[0]), [list(r) for r in rows[1:]]
    whole = to_markdown([header, *body])
    if len(whole) <= limit or not body:
        return [whole]
    parts: list[str] = []
    batch: list[list[str]] = []
    for row in body:
        if batch and len(to_markdown([header, *batch, row])) > limit:
            parts.append(to_markdown([header, *batch]))
            batch = []
        batch.append(row)
    if batch:
        parts.append(to_markdown([header, *batch]))
    return parts


def chunk_document(
    blocks: list[Block],
    spec: TextSpec,
    table_prefix: str,
    max_chars: int = MAX_CHARS,
    max_table_chars: int = MAX_TABLE_CHARS,
) -> list[ChunkDraft]:
    """Section and chunk one document. ``table_prefix`` makes table IDs unique per document."""
    drafts: list[ChunkDraft] = []
    prose: list[str] = []
    prose_section: SectionSpec | None = None
    tables = 0

    def add(section: SectionSpec, text: str, table_id: str | None = None) -> None:
        drafts.append(ChunkDraft(len(drafts), section.name, section.title, table_id, text))

    def flush() -> None:
        nonlocal prose
        if prose_section is not None and prose:
            for text in _pack(prose, max_chars):
                add(prose_section, text)
        prose = []

    for item in assign_sections(blocks, spec):
        section, block = item.section, item.block
        if section is not prose_section:
            flush()
            prose_section = section
        if not section.index:
            continue
        if block.kind == "text":
            prose.extend(_split_long(block.text, max_chars))
            continue
        tables += 1
        if not section.tables or len(block.text) < MIN_TABLE_CHARS:
            continue
        flush()
        table_id = f"{table_prefix}#t{tables}"
        for text in _table_chunks(block.rows, max_table_chars):
            add(section, text, table_id)
    flush()
    return drafts
