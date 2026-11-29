"""Deterministic stand-ins for the embedding model, reranker and support judge (no downloads)."""

import hashlib
import math
import re
from collections.abc import Sequence

from verified_rag.text.models import EMBEDDING_DIM
from verified_rag.verify.verifier import SupportLabel, SupportVerdict

_WORD = re.compile(r"[a-z]+")


class HashEmbedder:
    """Bag of words hashed into 384 dimensions: texts sharing words point the same way."""

    name = "test-hash-embedder"

    def _vector(self, text: str) -> list[float]:
        vec = [0.0] * EMBEDDING_DIM
        for word in _WORD.findall(text.lower()):
            if len(word) < 3:
                continue
            slot = int(hashlib.sha256(word.encode()).hexdigest()[:8], 16) % EMBEDDING_DIM
            vec[slot] += 1.0
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [v / norm for v in vec]

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        return [self._vector(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._vector(text)


class OverlapReranker:
    """Scores by how many query words a text contains."""

    name = "test-overlap-reranker"

    def score(self, query: str, texts: Sequence[str]) -> list[float]:
        words = {w for w in _WORD.findall(query.lower()) if len(w) >= 3}
        return [float(sum(1 for w in words if w in t.lower())) for t in texts]


class FixedJudge:
    """Returns a preset verdict and records what it was asked."""

    def __init__(self, label: SupportLabel = "supported", quote: str | None = None) -> None:
        self.label: SupportLabel = label
        self.quote = quote
        self.calls: list[tuple[str, str]] = []

    def __call__(self, claim: str, passage: str) -> SupportVerdict:
        self.calls.append((claim, passage))
        quote = self.quote if self.quote is not None else " ".join(passage.split()[:6])
        return SupportVerdict(self.label, quote, "fixed")
