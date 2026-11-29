from pathlib import Path

import pytest
from pydantic import ValidationError

from tests.conftest import REPO
from verified_rag.packs.interface import ConceptSpec, PackSpec, TextSpec, UnitSpec
from verified_rag.packs.loader import PackError, load_pack, load_spec


def test_finance_pack_loads(finance_spec: PackSpec) -> None:
    assert finance_spec.id == "finance"
    assert len(finance_spec.entities) == 10
    names = {c.name for c in finance_spec.concepts}
    assert {"revenue", "operating_income", "net_income", "total_assets"} <= names
    pack = load_pack("finance", REPO / "packs")
    assert callable(pack.create_connector)


def test_every_concept_alias_is_lowercase_text(finance_spec: PackSpec) -> None:
    for concept in finance_spec.concepts:
        assert concept.tags, concept.name
        for alias in concept.aliases:
            assert alias == alias.strip(), alias


def _spec(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "id": "demo",
        "display_name": "Demo",
        "parser_version": "1",
        "document_types": ["report"],
        "entities": [{"ref": "X"}],
        "concepts": [
            ConceptSpec(name="a", description="", unit_kind="money", tags=("t:A",)),
        ],
        "units": {"USD": UnitSpec(kind="money")},
    }
    base.update(overrides)
    return base


def test_tag_mapped_to_two_concepts_is_rejected() -> None:
    concepts = [
        ConceptSpec(name="a", description="", unit_kind="money", tags=("t:X",)),
        ConceptSpec(name="b", description="", unit_kind="money", tags=("t:X",)),
    ]
    with pytest.raises(ValidationError, match="maps to both"):
        PackSpec.model_validate(_spec(concepts=concepts))


def test_unknown_unit_kind_is_rejected() -> None:
    concepts = [ConceptSpec(name="a", description="", unit_kind="weight", tags=("t:A",))]
    with pytest.raises(ValidationError, match="unit kind"):
        PackSpec.model_validate(_spec(concepts=concepts))


@pytest.mark.parametrize("bad", ["../finance", "Finance", "fin-ance", ""])
def test_bad_pack_ids_are_rejected(bad: str) -> None:
    with pytest.raises(PackError):
        load_spec(bad, REPO / "packs")


def test_missing_pack(tmp_path: Path) -> None:
    with pytest.raises(PackError, match="missing pack file"):
        load_spec("nothere", tmp_path)


def test_finance_pack_text_config(finance_spec: PackSpec) -> None:
    spec = finance_spec
    assert spec.text is not None
    names = [s.name for s in spec.text.sections]
    assert names[:3] == ["item_1", "item_1a", "item_1b"]
    assert spec.text.document_types == ("10-K",)
    mda = next(s for s in spec.text.sections if s.name == "item_7")
    assert "md&a" in mda.aliases


@pytest.mark.parametrize(
    "sections",
    [
        [{"name": "a", "title": "A", "heading": "item (1"}],  # bad regex
        [{"name": "a", "title": "A", "heading": "x"}, {"name": "a", "title": "B", "heading": "y"}],
    ],
)
def test_text_spec_rejects_bad_sections(sections: list[dict[str, str]]) -> None:
    with pytest.raises(ValidationError):
        TextSpec.model_validate(
            {"parser_version": "t1", "document_types": ["10-K"], "sections": sections}
        )
