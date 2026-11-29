"""Embedding and reranking models behind small protocols (design.md 8.3, ADR-11).

The defaults run locally on CPU through fastembed (ONNX, no PyTorch), so ingestion and search
cost nothing per call. Model names come from config. Tests use fakes that satisfy the same
protocols. fastembed is imported lazily so commands that don't need it stay fast.
"""

from collections.abc import Sequence
from pathlib import Path
from typing import Any, Protocol, cast

EMBEDDING_DIM = 384  # chunks.embedding is vector(384); a model must match it


class Embedder(Protocol):
    @property
    def name(self) -> str: ...

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]: ...

    def embed_query(self, text: str) -> list[float]: ...


class Reranker(Protocol):
    @property
    def name(self) -> str: ...

    def score(self, query: str, texts: Sequence[str]) -> list[float]:
        """One relevance score per text; higher is more relevant."""
        ...


class ModelError(RuntimeError):
    pass


def _floats(vector: Any) -> list[float]:
    return [float(x) for x in cast(Sequence[float], vector)]


class FastEmbedder:
    def __init__(self, model: str, cache_dir: Path | None = None, batch_size: int = 32) -> None:
        try:
            from fastembed import TextEmbedding
        except ImportError as exc:  # pragma: no cover - dependency is declared
            raise ModelError("fastembed is not installed") from exc
        self._name = model
        self._batch_size = batch_size
        self._model = TextEmbedding(model, cache_dir=str(cache_dir) if cache_dir else None)
        dim = len(self.embed_query("dimension check"))
        if dim != EMBEDDING_DIM:
            raise ModelError(f"{model} makes {dim}-dimension vectors; the schema needs 384")

    @property
    def name(self) -> str:
        return self._name

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        vectors = self._model.passage_embed(list(texts), batch_size=self._batch_size)
        return [_floats(v) for v in vectors]

    def embed_query(self, text: str) -> list[float]:
        return _floats(next(iter(self._model.query_embed(text))))


class FastReranker:
    def __init__(self, model: str, cache_dir: Path | None = None) -> None:
        try:
            from fastembed.rerank.cross_encoder import (  # pyright: ignore[reportMissingTypeStubs]
                TextCrossEncoder,
            )
        except ImportError as exc:  # pragma: no cover - dependency is declared
            raise ModelError("fastembed is not installed") from exc
        self._name = model
        self._model = TextCrossEncoder(model, cache_dir=str(cache_dir) if cache_dir else None)

    @property
    def name(self) -> str:
        return self._name

    def score(self, query: str, texts: Sequence[str]) -> list[float]:
        if not texts:
            return []
        return [float(s) for s in self._model.rerank(query, list(texts))]
