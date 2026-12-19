"""SHA-256 fingerprints recorded in the data card (design decision 10).

Raw files are hashed over their bytes. Prepared datasets are hashed over a canonical form of their content (rows
sorted by id, each row as UTF-8 JSON with sorted keys, one per line), so a newer pyarrow writing different Parquet
bytes does not change the fingerprint.
"""

import hashlib
import json
from pathlib import Path

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from tokensaver.data.revisions import sha256_file

__all__ = [
    "content_fingerprint",
    "parquet_fingerprint",
    "sha256_file",
    "vectors_fingerprint",
]


def content_fingerprint(
    table: pa.Table, id_column: str, batch_rows: int = 10_000
) -> str:
    ordered = table.take(pc.sort_indices(table, sort_keys=[(id_column, "ascending")]))
    digest = hashlib.sha256()
    for batch in ordered.to_batches(max_chunksize=batch_rows):
        for row in batch.to_pylist():
            line = json.dumps(
                row, sort_keys=True, ensure_ascii=False, separators=(",", ":")
            )
            digest.update(line.encode("utf-8"))
            digest.update(b"\n")
    return digest.hexdigest()


def parquet_fingerprint(path: Path, id_column: str) -> str:
    return content_fingerprint(pq.read_table(path), id_column)


def vectors_fingerprint(vectors: np.ndarray) -> str:
    """The float32 vectors in the given (id) order, hashed block by block."""
    digest = hashlib.sha256()
    for start in range(0, len(vectors), 4096):
        digest.update(
            np.ascontiguousarray(
                vectors[start : start + 4096], dtype=np.float32
            ).tobytes()
        )
    return digest.hexdigest()
