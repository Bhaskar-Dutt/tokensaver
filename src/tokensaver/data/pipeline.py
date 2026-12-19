"""The pipeline's steps (`scripts/prepare_datasets.py prepare|embed|split`), each run in its own process."""

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from tokensaver.data import sources
from tokensaver.data.fingerprints import content_fingerprint, sha256_file
from tokensaver.data.revisions import REVISION_FILE

if TYPE_CHECKING:
    from tokensaver.data.embed import Encoder
    from tokensaver.data.settings import DataSettings

DEFAULT_SEED = 42

# Prepared datasets: file stem -> id column.
PREPARED = {
    "bitext_queries": "query_id",
    "arena_queries": "query_id",
    "arena_chats": "chat_id",
    "qqp_pairs": "qqp_id",
}


@dataclass(frozen=True)
class Paths:
    """Where the pipeline reads and writes, all under one data directory (`data/` by default)."""

    root: Path = Path("data")

    @property
    def raw(self) -> Path:
        return self.root / "raw"

    @property
    def processed(self) -> Path:
        return self.root / "processed"

    @property
    def steps(self) -> Path:
        return self.processed / ".steps"

    @property
    def embeddings(self) -> Path:
        return self.processed / "embeddings"

    @property
    def manifest(self) -> Path:
        return self.root / "splits" / "manifest.parquet"

    @property
    def card(self) -> Path:
        return self.root / "README.md"

    def prepared(self, stem: str) -> Path:
        return self.processed / f"{stem}.parquet"


def write_parquet_atomic(table: pa.Table, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    pq.write_table(table, tmp, compression="zstd")
    os.replace(tmp, path)


def _revision(source_dir: Path) -> dict[str, Any]:
    path = source_dir / REVISION_FILE
    if not path.exists():
        raise FileNotFoundError(
            f"{path} is missing: download the dataset first (`make data`)"
        )
    record: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return record


def raw_files(paths: Paths) -> dict[str, Path]:
    """Every raw input file, keyed by its path under `data/raw/`."""
    bitext = _revision(paths.raw / "bitext")
    files = {f"bitext/{bitext['parquet']}": paths.raw / "bitext" / bitext["parquet"]}
    for source in ("arena", "qqp"):
        for name in _revision(paths.raw / source)["files"]:
            files[f"{source}/{name}"] = paths.raw / source / name
    return files


def sources_info(paths: Paths) -> dict[str, dict[str, Any]]:
    """Dataset id, commit, licence and row count of each source, from the `REVISION` files."""
    out = {}
    for source in ("bitext", "arena", "qqp"):
        rev = _revision(paths.raw / source)
        out[source] = {
            k: rev.get(k) for k in ("dataset", "revision", "license", "rows")
        }
    return out


def raw_fingerprints(paths: Paths) -> dict[str, str]:
    return {name: sha256_file(path) for name, path in sorted(raw_files(paths).items())}


def prepare(paths: Paths, seed: int) -> dict[str, Any]:
    """Write the four prepared datasets; return the step record (counts, drops, fingerprints)."""
    files = raw_files(paths)
    bitext_path = next(
        path for name, path in files.items() if name.startswith("bitext/")
    )
    bitext = pa.Table.from_pandas(
        sources.bitext_queries(pd.read_parquet(bitext_path)), preserve_index=False
    )

    arena = sources.prepare_arena(
        sources.read_arena_chunks(paths.raw / "arena" / "train.csv")
    )
    arena_queries = pa.Table.from_pylist(arena.queries)
    arena_chats = pa.Table.from_pylist(arena.chats)
    arena_rows, arena_dropped = (
        arena.rows,
        {r: arena.dropped.get(r, 0) for r in sources.DROP_REASONS},
    )
    del arena

    qqp_frames = {
        name.split("/")[-1].split("-")[0]: pd.read_parquet(path)
        for name, path in files.items()
        if name.startswith("qqp/")
    }
    qqp = pa.Table.from_pandas(
        sources.sample_qqp(sources.qqp_pairs(qqp_frames), seed=seed),
        preserve_index=False,
    )
    del qqp_frames

    tables = {
        "bitext_queries": bitext,
        "arena_queries": arena_queries,
        "arena_chats": arena_chats,
        "qqp_pairs": qqp,
    }
    for stem, table in tables.items():
        write_parquet_atomic(table, paths.prepared(stem))

    return {
        "seed": seed,
        "rows": {stem: table.num_rows for stem, table in tables.items()},
        "arena_rows": arena_rows,
        "arena_dropped": arena_dropped,
        "raw_fingerprints": {
            name: sha256_file(path) for name, path in sorted(files.items())
        },
        "prepared_fingerprints": {
            stem: content_fingerprint(table, PREPARED[stem])
            for stem, table in tables.items()
        },
        "sources": sources_info(paths),
    }


def embedding_texts(paths: Paths) -> list[str]:
    """Every text the split step needs a vector for: Bitext and Arena queries, and both QQP questions."""
    texts: list[str] = []
    for stem in ("bitext_queries", "arena_queries"):
        texts.extend(
            pq.read_table(paths.prepared(stem), columns=["text"])["text"].to_pylist()
        )
    qqp = pq.read_table(paths.prepared("qqp_pairs"), columns=["question1", "question2"])
    texts.extend(qqp["question1"].to_pylist())
    texts.extend(qqp["question2"].to_pylist())
    return texts


def embed(
    paths: Paths, settings: "DataSettings", encoder: "Encoder | None" = None
) -> dict[str, Any]:
    """Embed every text not yet in the cache; return the step record."""
    from tokensaver.data.embed import (
        EmbeddingCache,
        SentenceTransformerEncoder,
        describe_versions,
        model_slug,
    )

    texts = embedding_texts(paths)
    cache = EmbeddingCache(
        paths.embeddings / model_slug(settings.embedding_model),
        settings.embedding_model,
    )
    todo = cache.missing(texts)
    device = None
    if todo and encoder is None:
        encoder = SentenceTransformerEncoder(
            settings.embedding_model,
            settings.embedding_device,
            settings.embedding_batch_size,
        )
    if encoder is not None:
        device = getattr(encoder, "device", None)
    embedded = cache.add(todo, encoder) if todo and encoder is not None else 0
    record: dict[str, Any] = {
        "model": settings.embedding_model,
        "device": device,
        "batch_size": settings.embedding_batch_size,
        "texts": len(texts),
        "distinct_texts": len(cache),
        "embedded": embedded,
    }
    if encoder is not None and hasattr(encoder, "extra_memory"):
        record["mps_bytes"] = int(encoder.extra_memory())
    if embedded and isinstance(encoder, SentenceTransformerEncoder):
        record["versions"] = describe_versions()
    if not embedded:
        # Nothing new: keep the numbers of the run that did the embedding, for the data card.
        previous = paths.steps / "embed.json"
        if previous.exists():
            last = json.loads(previous.read_text(encoding="utf-8"))
            record["last_embedding_run"] = last.get("last_embedding_run") or {
                k: last.get(k)
                for k in (
                    "device",
                    "embedded",
                    "seconds",
                    "peak_bytes",
                    "mps_bytes",
                    "versions",
                    "batch_size",
                )
            }
    return record
