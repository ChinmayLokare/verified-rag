"""Evidence references: the IDs the model and the verifier pass around.

``f_12`` is a fact, ``calc_3`` a calculation, ``chunk_88`` a document passage (M3).
"""

import re
from dataclasses import dataclass
from typing import Literal

RefKind = Literal["fact", "calc", "chunk"]

_PREFIX: dict[RefKind, str] = {"fact": "f", "calc": "calc", "chunk": "chunk"}
_KIND: dict[str, RefKind] = {v: k for k, v in _PREFIX.items()}
_PATTERN = re.compile(r"^(?P<prefix>f|calc|chunk)_(?P<id>[1-9]\d{0,17})$")


class RefError(ValueError):
    pass


@dataclass(frozen=True)
class Ref:
    kind: RefKind
    id: int

    def __str__(self) -> str:
        return f"{_PREFIX[self.kind]}_{self.id}"


def fact_ref(fact_id: int) -> str:
    return str(Ref("fact", fact_id))


def calc_ref(calc_id: int) -> str:
    return str(Ref("calc", calc_id))


def chunk_ref(chunk_id: int) -> str:
    return str(Ref("chunk", chunk_id))


def parse_ref(text: str) -> Ref:
    match = _PATTERN.match(text.strip())
    if match is None:
        raise RefError(f"not a fact, calculation or passage reference: {text!r}")
    return Ref(_KIND[match["prefix"]], int(match["id"]))
