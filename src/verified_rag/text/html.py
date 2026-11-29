"""Turn filing HTML into a flat list of text and table blocks (design.md section 7, step 3).

Uses only the standard library's HTML parser: SEC filings are (X)HTML with inline XBRL, and the
structure we need (block boundaries, tables, hidden XBRL headers) is in the markup itself, so no
layout model is needed (ADR-11).

Rules:
- Content inside ``script``, ``style``, ``head``, ``ix:header`` and any element styled
  ``display:none`` is dropped.
- Block-level tags end the current text block. Inline tags (``span``, ``ix:*``, ``a``) don't.
- Tables become rows of cleaned cells. SEC tables put "$", ")" and "%" in cells of their own and
  use empty spacer cells; those are merged or dropped. A table with one row of up to three cells
  is layout, not data, and becomes a text block.
"""

import re
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Literal

_SKIP = frozenset({"script", "style", "head", "title", "ix:header"})
_VOID = frozenset({"br", "hr", "img", "meta", "link", "input", "col", "area", "base", "wbr"})
_BLOCK = frozenset(
    {
        "p", "div", "h1", "h2", "h3", "h4", "h5", "h6", "li", "ul", "ol", "br", "hr",
        "section", "article", "blockquote", "pre", "center", "dl", "dt", "dd", "body",
    }
)  # fmt: skip
_HIDDEN = re.compile(r"display\s*:\s*none", re.IGNORECASE)
_SPACE = re.compile(r"\s+")
_ZERO_WIDTH = re.compile("[​‌‍﻿]")


def clean(text: str) -> str:
    """Collapse whitespace (including non-breaking spaces) and drop zero-width characters."""
    return _SPACE.sub(" ", _ZERO_WIDTH.sub("", text)).strip()


@dataclass(frozen=True)
class Block:
    kind: Literal["text", "table"]
    text: str  # for tables, a markdown rendering
    rows: tuple[tuple[str, ...], ...] = ()


def _merge_cells(cells: list[str]) -> list[str]:
    out: list[str] = []
    pending_prefix = ""
    for cell in cells:
        if not cell:
            continue
        if cell in {"$", "€", "£", "¥"}:
            pending_prefix = cell
            continue
        if out and (cell in {")", "%", ")%", "%)"} or cell.startswith(")")):
            out[-1] += cell
            continue
        out.append(pending_prefix + cell)
        pending_prefix = ""
    return out


def to_markdown(rows: list[list[str]]) -> str:
    width = max(len(r) for r in rows)
    padded = [r + [""] * (width - len(r)) for r in rows]
    lines = ["| " + " | ".join(c.replace("|", "/") for c in r) + " |" for r in padded]
    lines.insert(1, "|" + "---|" * width)
    return "\n".join(lines)


class _BlockParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.blocks: list[Block] = []
        self._stack: list[tuple[str, bool]] = []  # (tag, hides its content)
        self._hidden = 0
        self._text: list[str] = []
        self._table_depth = 0
        self._rows: list[list[str]] = []
        self._row: list[str] = []
        self._cell: list[str] = []

    # --- helpers -----------------------------------------------------------------------------

    def _flush_text(self) -> None:
        text = clean("".join(self._text))
        self._text = []
        if text:
            self.blocks.append(Block("text", text))

    def _end_cell(self) -> None:
        self._row.append(clean("".join(self._cell)))
        self._cell = []

    def _end_row(self) -> None:
        if self._cell:
            self._end_cell()
        cells = _merge_cells(self._row)
        self._row = []
        if cells:
            self._rows.append(cells)

    def _end_table(self) -> None:
        self._end_row()
        rows, self._rows = self._rows, []
        if not rows:
            return
        if len(rows) == 1 and len(rows[0]) <= 3:
            self.blocks.append(Block("text", clean(" ".join(rows[0]))))
            return
        self.blocks.append(Block("table", to_markdown(rows), tuple(tuple(r) for r in rows)))

    # --- HTMLParser hooks --------------------------------------------------------------------

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag not in _VOID:
            style = next((v or "" for k, v in attrs if k == "style"), "")
            hides = tag in _SKIP or bool(_HIDDEN.search(style))
            self._stack.append((tag, hides))
            self._hidden += hides
        if self._hidden:
            return
        if tag == "table":
            if self._table_depth == 0:
                self._flush_text()
            self._table_depth += 1
        elif self._table_depth == 1 and tag == "tr":
            self._end_row()
        elif self._table_depth == 1 and tag in {"td", "th"}:
            self._cell = []
        elif self._table_depth >= 1:
            if tag in _BLOCK or tag in {"td", "th", "tr"}:
                self._cell.append(" ")
        elif tag in _BLOCK:
            self._flush_text()

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        # <br/> and other self-closing tags: a boundary, nothing pushed on the stack.
        if self._hidden:
            return
        if self._table_depth >= 1:
            self._cell.append(" ")
        elif tag in _BLOCK:
            self._flush_text()

    def handle_endtag(self, tag: str) -> None:
        if tag in _VOID:
            return
        # Pop to the matching open tag (filings are XHTML, but tolerate stray end tags).
        if not any(t == tag for t, _ in self._stack):
            return
        was_hidden = self._hidden > 0
        while self._stack:
            open_tag, hides = self._stack.pop()
            self._hidden -= hides
            if open_tag == tag:
                break
        if was_hidden:  # nothing was collected while hidden
            return
        if tag == "table" and self._table_depth:
            self._table_depth -= 1
            if self._table_depth == 0:
                self._end_table()
        elif self._table_depth == 1 and tag in {"td", "th"}:
            self._end_cell()
        elif self._table_depth == 1 and tag == "tr":
            self._end_row()
        elif self._table_depth >= 1:
            self._cell.append(" ")
        elif tag in _BLOCK:
            self._flush_text()

    def handle_data(self, data: str) -> None:
        if self._hidden:
            return
        if self._table_depth:
            self._cell.append(data)
        else:
            self._text.append(data)

    def close(self) -> None:
        super().close()
        if self._table_depth:
            self._table_depth = 0
            self._end_table()
        self._flush_text()


_DECLARED = re.compile(rb"""(?:encoding|charset)\s*=\s*["']?([A-Za-z0-9_-]+)""")
# Labels browsers treat as Windows-1252 (WHATWG); filings often say ASCII but contain cp1252.
_CP1252_LABELS = {"ascii", "us-ascii", "iso-8859-1", "latin-1", "latin1", "windows-1252"}


def decode_html(raw: bytes) -> str:
    """Decode with the declared encoding, then UTF-8, then Windows-1252."""
    found = _DECLARED.search(raw[:2048])
    declared = found.group(1).decode("ascii").lower() if found else None
    candidates = ["utf-8", "cp1252"]
    if declared and declared not in _CP1252_LABELS and declared != "utf-8":
        candidates.insert(0, declared)
    for encoding in candidates:
        try:
            return raw.decode(encoding)
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode("cp1252", errors="replace")


def parse_html(raw: bytes | str) -> list[Block]:
    """Parse a document into text and table blocks, in document order."""
    text = decode_html(raw) if isinstance(raw, bytes) else raw
    parser = _BlockParser()
    parser.feed(text)
    parser.close()
    return parser.blocks
