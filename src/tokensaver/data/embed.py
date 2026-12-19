"""Embeddings cached on disk by model and text (design decision 4).

Layout under `data/processed/embeddings/<model-slug>/`:
- `vectors.f32`: L2-normalised float32 vectors, appended batch by batch, read back by memory map;
- `index.parquet`: SHA-256 of each text -> its row in `vectors.f32`;
- `meta.json`: model name and dimension.

A text already in the index is never sent to the model, so a rerun reads the same vectors. `sentence-transformers`
(and torch) is imported only when something has to be embedded, so tests and the split step never load it.
"""

import hashlib
import json
import logging
import os
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any, Protocol

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

logger = logging.getLogger(__name__)

# Texts handed to the encoder at once; it batches them by EMBEDDING_BATCH_SIZE inside.
ENCODE_CHUNK = 2_048
# How often the index is saved while embedding, so an interrupted run keeps most of its work.
SAVE_EVERY_CHUNKS = 8


class Encoder(Protocol):
    dim: int

    def encode(self, texts: Sequence[str]) -> np.ndarray: ...


def text_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def model_slug(model: str) -> str:
    return model.replace("/", "__")


def resolve_device(requested: str) -> str:
    """The requested torch device, or the CPU (with a warning) when it is unavailable."""
    import torch

    available = {
        "mps": torch.backends.mps.is_available(),
        "cuda": torch.cuda.is_available(),
        "cpu": True,
    }.get(requested, False)
    if not available:
        logger.warning("embedding device %r is not available; using the CPU", requested)
        return "cpu"
    return requested


class SentenceTransformerEncoder:
    def __init__(self, model: str, device: str, batch_size: int) -> None:
        from sentence_transformers import SentenceTransformer

        self.device = resolve_device(device)
        self.batch_size = batch_size
        self._model = SentenceTransformer(model, device=self.device)
        dimension = getattr(self._model, "get_embedding_dimension", None)
        dim = (
            dimension() if dimension else self._model.get_sentence_embedding_dimension()
        )
        if dim is None:
            raise RuntimeError(f"{model} does not report an embedding dimension")
        self.dim = int(dim)
        self._mps_peak = 0

    def encode(self, texts: Sequence[str]) -> np.ndarray:
        vectors = self._model.encode(
            list(texts),
            batch_size=self.batch_size,
            normalize_embeddings=True,
            convert_to_numpy=True,
            show_progress_bar=False,
        )
        if self.device == "mps":
            import torch

            self._mps_peak = max(
                self._mps_peak, int(torch.mps.driver_allocated_memory())
            )
        return np.asarray(vectors, dtype=np.float32)

    def extra_memory(self) -> int:
        """The most unified memory mps held after any chunk; the OS does not all count it as resident."""
        return self._mps_peak


class MissingEmbedding(LookupError):
    """A text has no vector in the cache, so the embed step must run first."""


class EmbeddingCache:
    def __init__(self, directory: Path, model: str) -> None:
        self.directory = directory
        self.model = model
        self._vectors = directory / "vectors.f32"
        self._index_path = directory / "index.parquet"
        self._meta_path = directory / "meta.json"
        self.dim: int | None = None
        self.index: dict[str, int] = {}
        if self._meta_path.exists():
            meta = json.loads(self._meta_path.read_text(encoding="utf-8"))
            if meta["model"] != model:
                raise ValueError(
                    f"{directory} holds embeddings of {meta['model']}, not {model}"
                )
            self.dim = int(meta["dim"])
        if self._index_path.exists():
            table = pq.read_table(self._index_path)
            self.index = dict(
                zip(table["hash"].to_pylist(), table["row"].to_pylist(), strict=True)
            )
        self._drop_unindexed_rows()

    def _drop_unindexed_rows(self) -> None:
        """Cut vectors written after the last saved index (an interrupted run), so rows and index agree."""
        if self.dim is None or not self._vectors.exists():
            return
        expected = len(self.index) * self.dim * 4
        if self._vectors.stat().st_size > expected:
            with self._vectors.open("r+b") as f:
                f.truncate(expected)

    def __len__(self) -> int:
        return len(self.index)

    def missing(self, texts: Iterable[str]) -> list[str]:
        """Distinct texts not yet cached, in first-seen order."""
        seen: set[str] = set()
        out = []
        for text in texts:
            h = text_hash(text)
            if h not in self.index and h not in seen:
                seen.add(h)
                out.append(text)
        return out

    def _save_index(self) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        hashes = sorted(self.index, key=self.index.__getitem__)
        table = pa.table({"hash": hashes, "row": [self.index[h] for h in hashes]})
        tmp = self._index_path.with_name(".index.parquet.tmp")
        pq.write_table(table, tmp, compression="zstd")
        os.replace(tmp, self._index_path)
        meta_tmp = self._meta_path.with_name(".meta.json.tmp")
        meta_tmp.write_text(
            json.dumps({"model": self.model, "dim": self.dim}) + "\n", encoding="utf-8"
        )
        os.replace(meta_tmp, self._meta_path)

    def add(self, texts: Sequence[str], encoder: Encoder) -> int:
        """Embed and append every text not yet cached; return how many were embedded."""
        todo = self.missing(texts)
        if not todo:
            return 0
        if self.dim is None:
            self.dim = encoder.dim
        elif self.dim != encoder.dim:
            raise ValueError(
                f"cached vectors have {self.dim} dimensions, the encoder {encoder.dim}"
            )
        self.directory.mkdir(parents=True, exist_ok=True)
        with self._vectors.open("ab") as out:
            for n, start in enumerate(range(0, len(todo), ENCODE_CHUNK), start=1):
                chunk = todo[start : start + ENCODE_CHUNK]
                vectors = np.ascontiguousarray(encoder.encode(chunk), dtype=np.float32)
                if vectors.shape != (len(chunk), self.dim):
                    raise ValueError(
                        f"the encoder returned shape {vectors.shape} for {len(chunk)} texts"
                    )
                out.write(vectors.tobytes())
                for text in chunk:
                    self.index[text_hash(text)] = len(self.index)
                if n % SAVE_EVERY_CHUNKS == 0:
                    out.flush()
                    self._save_index()
                    logger.info(
                        "embedded %d of %d texts", start + len(chunk), len(todo)
                    )
        self._save_index()
        return len(todo)

    def vectors(self, texts: Sequence[str]) -> np.ndarray:
        """The cached vectors of `texts`, in order, as an in-memory float32 array."""
        if self.dim is None:
            raise MissingEmbedding(
                f"no cached embeddings of {self.model} in {self.directory}: run the embed step first"
            )
        try:
            rows = np.fromiter(
                (self.index[text_hash(t)] for t in texts),
                dtype=np.int64,
                count=len(texts),
            )
        except KeyError as exc:
            raise MissingEmbedding(
                "a text has no cached embedding: run the embed step first"
            ) from exc
        stored = np.memmap(
            self._vectors, dtype=np.float32, mode="r", shape=(len(self.index), self.dim)
        )
        out = np.asarray(stored[rows])
        del stored
        return out


def describe_versions() -> dict[str, Any]:
    import sentence_transformers
    import torch

    return {
        "torch": torch.__version__,
        "sentence_transformers": sentence_transformers.__version__,
    }
