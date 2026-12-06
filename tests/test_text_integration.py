"""End to end on the text path: ingest facts, then text, then search and load passages."""

import dataclasses
from collections.abc import Sequence

import psycopg
import pytest

from tests.text_fakes import HashEmbedder, OverlapReranker
from verified_rag.ingest.pipeline import ingest
from verified_rag.ingest.text_pipeline import ingest_text
from verified_rag.packs.interface import EntityConfig, Pack, PackContext
from verified_rag.store.db import QueryLimits, connect, read_only
from verified_rag.store.templates import TextSearchParams, chunks_by_id, text_search
from verified_rag.text.search import SearchConfig, search_passages
from verified_rag.verify.evidence import load_evidence
from verified_rag.verify.verifier import Passage

pytestmark = pytest.mark.integration

LIMITS = QueryLimits(timeout_ms=3000, max_rows=50)
EXMP = [EntityConfig(ref="EXMP", aliases=("Example",))]


def _one_filing(pack: Pack) -> Pack:
    """The finance pack, reading only the most recent 10-K (the one with an HTML fixture)."""
    assert pack.spec.text is not None
    text = pack.spec.text.model_copy(update={"documents_per_entity": 1})
    return dataclasses.replace(pack, spec=pack.spec.model_copy(update={"text": text}))


@pytest.fixture
def indexed(migrated_db_url: str, fixture_pack: tuple[Pack, PackContext]) -> tuple[str, int]:
    pack, ctx = fixture_pack
    pack = _one_filing(pack)
    with connect(migrated_db_url) as conn:
        assert ingest(conn, pack, ctx, EXMP).ok
        report = ingest_text(conn, pack, ctx, HashEmbedder(), EXMP)
        [result] = report.results
        assert result.status == "written", result.error
        entity_id = int(conn.execute("SELECT entity_id FROM entities").fetchone()[0])  # type: ignore[index]
    return migrated_db_url, entity_id


def test_text_ingest_writes_chunks_and_skips_unchanged(
    indexed: tuple[str, int], fixture_pack: tuple[Pack, PackContext]
) -> None:
    url, _ = indexed
    pack, ctx = fixture_pack
    with connect(url) as conn:
        state = conn.execute(
            "SELECT fiscal_year, status, chunk_count, embedding_model FROM document_texts"
        ).fetchall()
        assert len(state) == 1
        fiscal_year, status, count, model = state[0]
        assert (fiscal_year, status, model) == (2024, "indexed", "test-hash-embedder")
        assert count == conn.execute("SELECT count(*) FROM chunks").fetchone()[0]  # type: ignore[index]
        header = conn.execute(
            "SELECT context_header FROM chunks WHERE section = 'item_7' LIMIT 1"
        ).fetchone()
        assert header is not None
        assert str(header[0]).startswith("Example Corp | 10-K for fiscal 2024 (filed 2024-11-01)")

        again = ingest_text(conn, _one_filing(pack), ctx, HashEmbedder(), EXMP)
        assert [r.status for r in again.results] == ["unchanged"]


def test_hybrid_search_finds_the_reason_passage(indexed: tuple[str, int]) -> None:
    url, entity_id = indexed
    with connect(url) as conn:
        rows = search_passages(
            conn,
            HashEmbedder(),
            OverlapReranker(),
            pack_id="finance",
            entity_id=entity_id,
            query="why did net sales increase",
            fiscal_year=2024,
            sections=None,
            limits=LIMITS,
            config=SearchConfig(candidates=10, rerank_pool=10, top_k=3),
        )
    assert rows
    assert "Widget Pro line" in rows[0].text
    assert rows[0].section == "item_7"
    assert rows[0].ref == f"chunk_{rows[0].chunk_id}"


@pytest.mark.parametrize("mode", ["keyword", "vector", "hybrid"])
def test_each_retriever_and_the_filters(indexed: tuple[str, int], mode: str) -> None:
    url, entity_id = indexed
    embedder = HashEmbedder()
    query = "patent lawsuit contingencies"
    with connect(url) as conn:
        params = TextSearchParams(
            pack_id="finance",
            entity_id=entity_id,
            query=query,
            embedding=embedder.embed_query(query),
            mode=mode,  # type: ignore[arg-type]
            limit=5,
        )
        rows = text_search(conn, params, LIMITS)
        assert any("patent lawsuit" in r.text for r in rows)
        only_risk = text_search(conn, params.model_copy(update={"sections": ["item_1a"]}), LIMITS)
        assert all(r.section == "item_1a" for r in only_risk)
        other_year = text_search(conn, params.model_copy(update={"fiscal_year": 2019}), LIMITS)
        assert other_year == []


def test_search_runs_as_the_read_only_reader(indexed: tuple[str, int]) -> None:
    url, _ = indexed
    with connect(url) as conn:
        with read_only(conn, LIMITS):
            assert conn.execute("SELECT count(*) FROM v_chunks").fetchone()[0] > 0  # type: ignore[index]
        with pytest.raises(psycopg.errors.InsufficientPrivilege), read_only(conn, LIMITS):
            conn.execute("SELECT count(*) FROM chunks")


def test_passages_load_as_evidence(indexed: tuple[str, int]) -> None:
    url, _ = indexed
    with connect(url) as conn:
        chunk_id = int(
            conn.execute(
                "SELECT chunk_id FROM chunks WHERE text LIKE '%%patent lawsuit%%'"
            ).fetchone()[0]  # type: ignore[index]
        )
        ref = f"chunk_{chunk_id}"
        evidence = load_evidence(conn, [ref, "chunk_999999"], LIMITS)
        assert set(evidence) == {ref}
        passage = evidence[ref]
        assert isinstance(passage, Passage)
        assert {2023, 2024} <= passage.years  # fiscal year, plus "fiscal 2023" in the text
        assert "example corp" in passage.entity_names
        assert passage.description.startswith("Example Corp 10-K FY2024, Item 8.")
        assert chunks_by_id(conn, [chunk_id], LIMITS)[chunk_id].text == passage.text


def test_failed_fetch_is_recorded(
    migrated_db_url: str, fixture_pack: tuple[Pack, PackContext]
) -> None:
    pack, ctx = fixture_pack  # three 10-Ks wanted; only one has an HTML fixture
    with connect(migrated_db_url) as conn:
        assert ingest(conn, pack, ctx, EXMP).ok
        report = ingest_text(conn, pack, ctx, HashEmbedder(), EXMP)
        assert not report.ok
        assert sorted(r.status for r in report.results) == ["failed", "failed", "written"]
        statuses = conn.execute(
            "SELECT status, count(*) FROM document_texts GROUP BY status ORDER BY status"
        ).fetchall()
        assert statuses == [("failed", 2), ("indexed", 1)]
        with read_only(conn, LIMITS):  # failed documents' chunks are invisible
            visible = conn.execute("SELECT count(DISTINCT document_id) FROM v_chunks").fetchone()
        assert visible == (1,)


class _WordScorer:
    """Fake injection classifier: flags passages containing a marker word."""

    def __init__(self, word: str) -> None:
        self.word = word

    def scores(self, texts: Sequence[str]) -> list[float]:
        return [0.99 if self.word in t else 0.01 for t in texts]


def test_flagged_passages_disappear_from_search(indexed: tuple[str, int]) -> None:
    from verified_rag.ingest.injection_scan import scan_chunks

    url, entity_id = indexed

    def search() -> list[str]:
        with connect(url) as conn:
            rows = search_passages(
                conn,
                HashEmbedder(),
                OverlapReranker(),
                pack_id="finance",
                entity_id=entity_id,
                query="why did net sales increase",
                fiscal_year=2024,
                sections=None,
                limits=LIMITS,
                config=SearchConfig(candidates=10, rerank_pool=10, top_k=3),
            )
        return [r.text for r in rows]

    assert any("Widget Pro line" in t for t in search())
    with connect(url) as conn:
        total = int(conn.execute("SELECT count(*) FROM chunks").fetchone()[0])  # type: ignore[index]
        report = scan_chunks(
            conn, _WordScorer("Widget Pro"), model_name="fake", threshold=0.9, batch_size=3
        )
        again = scan_chunks(conn, _WordScorer("Widget Pro"), model_name="fake", threshold=0.9)
        flagged = conn.execute(
            "SELECT chunk_id FROM chunks WHERE injection_flagged ORDER BY chunk_id"
        ).fetchall()
    assert report.scanned == total
    assert again.scanned == 0  # already scored: nothing to redo
    assert [r[0] for r in flagged] == sorted(report.flagged)
    assert report.flagged
    assert not any("Widget Pro line" in t for t in search())  # gone from v_chunks
    with connect(url) as conn:
        hidden = chunks_by_id(conn, report.flagged, LIMITS)
    assert hidden == {}  # and can't be loaded as evidence either
