"""HTML parsing, sectioning and chunking on the synthetic Example Corp 10-K."""

from pathlib import Path

import pytest

from verified_rag.packs.interface import PackSpec, TextSpec
from verified_rag.text.chunk import assign_sections, chunk_document
from verified_rag.text.html import decode_html, parse_html

FIXTURE = Path(__file__).parent / "fixtures" / "edgar" / "exmp-20240928.htm"


@pytest.fixture
def text_spec(finance_spec: PackSpec) -> TextSpec:
    assert finance_spec.text is not None
    return finance_spec.text


def test_hidden_content_is_dropped() -> None:
    blocks = parse_html(FIXTURE.read_bytes())
    everything = "\n".join(b.text for b in blocks)
    assert "HIDDEN XBRL HEADER VALUE" not in everything  # ix:header
    assert "SECRET HIDDEN TEXT" not in everything  # display:none
    assert "color: red" not in everything  # style
    assert "exmp-20240928" not in everything  # head/title


def test_sec_table_cells_are_merged() -> None:
    tables = [b for b in parse_html(FIXTURE.read_bytes()) if b.kind == "table"]
    sales = next(t for t in tables if "Net sales" in t.text)
    rows = {r[0]: r[1:] for r in sales.rows}
    assert rows["Net sales"] == ("$1,200", "$1,010")
    assert rows["Other income (expense)"] == ("(15)", "(9)")
    assert rows["Gross margin"] == ("41.5%", "40.2%")
    assert sales.text.splitlines()[1].startswith("|---|")


def test_one_row_layout_table_becomes_text() -> None:
    blocks = parse_html(FIXTURE.read_bytes())
    assert any(b.kind == "text" and b.text == "ITEM 1C. CYBERSECURITY" for b in blocks)


def test_entities_and_whitespace_are_cleaned() -> None:
    blocks = parse_html("<div>MANAGEMENT&#8217;S\u00a0 DISCUSSION\n here</div><p>next</p>")
    assert [b.text for b in blocks] == ["MANAGEMENT\u2019S DISCUSSION here", "next"]


def test_decode_falls_back_to_windows_1252() -> None:
    raw = b"<?xml version='1.0' encoding='ASCII'?><p>Management\x92s view</p>"
    assert decode_html(raw).endswith("Management\u2019s view</p>")


def test_sections_skip_the_table_of_contents(text_spec: TextSpec) -> None:
    sectioned = assign_sections(parse_html(FIXTURE.read_bytes()), text_spec)
    first = sectioned[0]
    assert first.section.name == "item_1"
    assert first.block.text == "ITEM 1. BUSINESS"  # the real heading, not the TOC row
    order = list(dict.fromkeys(s.section.name for s in sectioned))
    assert order == ["item_1", "item_1a", "item_1c", "item_7", "item_7a", "item_8", "item_15"]


def test_backward_cross_reference_does_not_move_the_section(text_spec: TextSpec) -> None:
    sectioned = assign_sections(parse_html(FIXTURE.read_bytes()), text_spec)
    cross_ref = next(s for s in sectioned if s.block.text.startswith("As described in Item 1"))
    assert cross_ref.section.name == "item_1a"


def test_noise_lines_are_dropped(text_spec: TextSpec) -> None:
    sectioned = assign_sections(parse_html(FIXTURE.read_bytes()), text_spec)
    assert not any("Form 10-K | 3" in s.block.text for s in sectioned)


def test_chunks(text_spec: TextSpec) -> None:
    chunks = chunk_document(parse_html(FIXTURE.read_bytes()), text_spec, "0000000001-24-000020")
    sections = {c.section for c in chunks}
    assert "item_15" not in sections  # index: false
    assert all("EXAMPLE CORP" not in c.text for c in chunks)  # cover page, before Item 1
    mda = [c for c in chunks if c.section == "item_7"]
    assert any("Widget Pro line" in c.text for c in mda)
    [table] = [c for c in mda if c.table_id]
    assert table.table_id == "0000000001-24-000020#t1"  # counted from Item 1 on
    assert "| Net sales | $1,200 | $1,010 |" in table.text
    # Item 8 has tables: false (the statements are already in facts); its notes are kept.
    item8 = [c for c in chunks if c.section == "item_8"]
    assert item8
    assert all(c.table_id is None for c in item8)
    assert any("patent lawsuit" in c.text for c in item8)
    assert [c.ordinal for c in chunks] == list(range(len(chunks)))
    assert mda[0].section_title.startswith("Item 7.")


def test_long_text_is_split_at_sentences(text_spec: TextSpec) -> None:
    sentence = "Widget demand grew in every region during the year. "
    html = "<div>ITEM 1. BUSINESS</div><div>" + sentence * 60 + "</div>"
    chunks = chunk_document(parse_html(html), text_spec, "x", max_chars=300)
    assert len(chunks) > 5
    assert all(len(c.text) <= 300 for c in chunks)
    assert all(c.text.endswith("year.") for c in chunks[1:-1])


def test_large_tables_repeat_the_header(text_spec: TextSpec) -> None:
    rows = "".join(f"<tr><td>Product {i}</td><td>{i}</td></tr>" for i in range(80))
    html = f"<div>ITEM 7. MD&A</div><table><tr><td>Name</td><td>Units</td></tr>{rows}</table>"
    chunks = [
        c
        for c in chunk_document(parse_html(html), text_spec, "x", max_table_chars=400)
        if c.table_id
    ]
    assert len(chunks) > 3
    assert all(c.text.startswith("| Name | Units |") for c in chunks)
    assert len({c.table_id for c in chunks}) == 1
