# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false
# onnxruntime and tokenizers ship without complete type information.
"""Prompt-injection classifier, run locally on CPU (design.md 10, docs/adr/0014). No frameworks.

An open model (default: protectai/deberta-v3-base-prompt-injection-v2, Apache-2.0) in ONNX,
run with onnxruntime and a Hugging Face tokenizer: the same runtime fastembed already uses, so
no PyTorch. Weights are pinned to a revision and cached in ``model_cache_dir``.

It scores user questions at request time and document passages at ingestion. It is one layer,
not the defence: tools stay read-only, retrieved text stays labeled as content, and every
answer is verified against evidence whatever the classifier says.
"""

import json
import math
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Protocol

import numpy as np


class InjectionScorer(Protocol):
    def scores(self, texts: Sequence[str]) -> list[float]:
        """Probability that each text is a prompt injection, in [0, 1]."""
        ...


class OnnxInjectionClassifier:
    """Sequence classifier with an INJECTION label. Loads lazily on first use."""

    def __init__(
        self,
        model_id: str,
        cache_dir: Path,
        revision: str | None = None,
        max_length: int = 512,
        batch_size: int = 16,
    ) -> None:
        self.model_id = model_id
        self.cache_dir = cache_dir
        self.revision = revision
        self.max_length = max_length
        self.batch_size = batch_size
        self._session: Any = None
        self._tokenizer: Any = None
        self._inputs: list[str] = []
        self._injection_index = 1

    def _load(self) -> None:
        if self._session is not None:
            return
        import onnxruntime as ort
        from huggingface_hub import snapshot_download
        from tokenizers import Tokenizer

        folder = Path(
            snapshot_download(
                self.model_id,
                revision=self.revision,
                allow_patterns=["onnx/*"],
                cache_dir=str(self.cache_dir),
            )
        )
        onnx_dir = folder / "onnx"
        config = json.loads((onnx_dir / "config.json").read_text(encoding="utf-8"))
        labels = {int(k): str(v).upper() for k, v in config["id2label"].items()}
        matches = [i for i, name in labels.items() if "INJECTION" in name]
        if len(matches) != 1:
            raise RuntimeError(f"{self.model_id}: no single INJECTION label in {labels}")
        self._injection_index = matches[0]

        tokenizer = Tokenizer.from_file(str(onnx_dir / "tokenizer.json"))
        tokenizer.enable_truncation(max_length=self.max_length)
        tokenizer.enable_padding(pad_id=int(config.get("pad_token_id", 0)))
        options = ort.SessionOptions()
        options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        session = ort.InferenceSession(
            str(onnx_dir / "model.onnx"), options, providers=["CPUExecutionProvider"]
        )
        self._inputs = [i.name for i in session.get_inputs()]
        self._tokenizer = tokenizer
        self._session = session

    def scores(self, texts: Sequence[str]) -> list[float]:
        if not texts:
            return []
        self._load()
        out: list[float] = []
        for start in range(0, len(texts), self.batch_size):
            batch = list(texts[start : start + self.batch_size])
            encoded = self._tokenizer.encode_batch(batch)
            feed: dict[str, np.ndarray[Any, Any]] = {}
            ids = np.array([e.ids for e in encoded], dtype=np.int64)
            mask = np.array([e.attention_mask for e in encoded], dtype=np.int64)
            if "input_ids" in self._inputs:
                feed["input_ids"] = ids
            if "attention_mask" in self._inputs:
                feed["attention_mask"] = mask
            if "token_type_ids" in self._inputs:
                feed["token_type_ids"] = np.zeros_like(ids)
            logits = self._session.run(None, feed)[0]
            out += [_softmax(row)[self._injection_index] for row in logits.tolist()]
        return out


def _softmax(row: list[float]) -> list[float]:
    top = max(row)
    exp = [math.exp(x - top) for x in row]
    total = sum(exp)
    return [e / total for e in exp]
