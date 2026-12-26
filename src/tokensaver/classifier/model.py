"""The live-data classifier's model file: logistic-regression weights over embeddings, as JSON.

JSON rather than a pickle: loading it runs no code, and it does not depend on the scikit-learn
version that trained it. Scoring is plain numpy, so the gateway never imports scikit-learn.
"""

import json
import math
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

FORMAT = 1
# The threshold keeps this live recall on Bitext validation (design decision 3)...
MIN_RECALL = 0.99
# ...and the eval gates synthetic validation at this live recall at that threshold.
SYNTHETIC_MIN_RECALL = 0.97


class ModelFileError(ValueError):
    """The model file is missing, unreadable or malformed."""


@dataclass(frozen=True)
class ThresholdChoice:
    threshold: float
    recall: float
    precision: float
    live: int
    static: int
    live_flagged: int
    static_flagged: int


@dataclass(frozen=True)
class LiveDataModel:
    embedding_model: str
    weights: np.ndarray
    bias: float
    threshold: float
    c: float
    metrics: Mapping[str, Any] = field(default_factory=dict)
    trained_on: Mapping[str, Any] = field(default_factory=dict)

    @property
    def dim(self) -> int:
        return int(self.weights.shape[0])

    def scores(self, vectors: np.ndarray) -> np.ndarray:
        """The probability that each row of `vectors` (one embedding per row) is live."""
        logits = np.asarray(vectors, dtype=np.float64) @ self.weights + self.bias
        return 1.0 / (1.0 + np.exp(-logits))

    def to_json(self) -> str:
        """The file's text. No timestamp, so the same training gives the same bytes."""
        document = {
            "format": FORMAT,
            "embedding_model": self.embedding_model,
            "dim": self.dim,
            "threshold": self.threshold,
            "C": self.c,
            "bias": self.bias,
            "metrics": dict(self.metrics),
            "trained_on": dict(self.trained_on),
            "weights": [float(w) for w in self.weights],
        }
        return json.dumps(document, indent=2, sort_keys=True) + "\n"

    def write(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.tmp")
        tmp.write_text(self.to_json(), encoding="utf-8")
        os.replace(tmp, path)

    @classmethod
    def read(cls, path: Path) -> "LiveDataModel":
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            raise ModelFileError(f"no live-data model file at {path}") from exc
        except (OSError, ValueError) as exc:
            raise ModelFileError(
                f"cannot read the live-data model file {path}: {exc}"
            ) from exc
        return cls.from_document(document, path)

    @classmethod
    def from_document(cls, document: Any, path: Path) -> "LiveDataModel":
        def fail(reason: str) -> ModelFileError:
            return ModelFileError(f"invalid live-data model file {path}: {reason}")

        if not isinstance(document, dict):
            raise fail("not a JSON object")
        if document.get("format") != FORMAT:
            raise fail(f"format {document.get('format')!r}, expected {FORMAT}")
        if not isinstance(document.get("embedding_model"), str):
            raise fail("no embedding_model")
        weights = document.get("weights")
        if not isinstance(weights, list) or not weights:
            raise fail("no weights")
        try:
            w = np.asarray(weights, dtype=np.float64)
            bias = float(document["bias"])
            threshold = float(document["threshold"])
            c = float(document.get("C", 0.0))
        except (KeyError, TypeError, ValueError) as exc:
            raise fail(f"bad number ({exc})") from exc
        if w.ndim != 1 or document.get("dim") != w.shape[0]:
            raise fail(
                f"dim {document.get('dim')!r} does not match {w.shape[0]} weights"
            )
        if not (np.isfinite(w).all() and math.isfinite(bias)):
            raise fail("weights or bias are not finite")
        if not 0 <= threshold <= 1:
            raise fail(f"threshold {threshold} is not between 0 and 1")
        return cls(
            embedding_model=document["embedding_model"],
            weights=w,
            bias=bias,
            threshold=threshold,
            c=c,
            metrics=document.get("metrics") or {},
            trained_on=document.get("trained_on") or {},
        )


def choose_threshold(
    live_scores: np.ndarray, static_scores: np.ndarray, min_recall: float = MIN_RECALL
) -> ThresholdChoice:
    """The highest live score at which live recall is at least `min_recall` (design decision 3).

    With n live scores sorted from high to low, recall at the k-th of them is at least k/n, so the
    threshold is the k-th highest live score for the smallest k with k/n >= min_recall.
    """
    live = np.sort(np.asarray(live_scores, dtype=np.float64))[::-1]
    static = np.asarray(static_scores, dtype=np.float64)
    if live.size == 0:
        raise ValueError("no live queries to choose a threshold from")
    k = math.ceil(round(min_recall * live.size, 9))
    return metrics_at(float(live[k - 1]), live, static)


def metrics_at(
    threshold: float, live_scores: np.ndarray, static_scores: np.ndarray
) -> ThresholdChoice:
    """Live recall and precision, and the counts behind them, at `threshold` (a score at or above it is live)."""
    live = np.asarray(live_scores, dtype=np.float64)
    static = np.asarray(static_scores, dtype=np.float64)
    if live.size == 0:
        raise ValueError("no live queries to measure recall on")
    live_flagged = int((live >= threshold).sum())
    static_flagged = int((static >= threshold).sum())
    flagged = live_flagged + static_flagged
    return ThresholdChoice(
        threshold=threshold,
        recall=live_flagged / live.size,
        precision=live_flagged / flagged if flagged else 0.0,
        live=int(live.size),
        static=int(static.size),
        live_flagged=live_flagged,
        static_flagged=static_flagged,
    )
