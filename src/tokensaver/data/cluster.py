"""Near-duplicate clusters: connected components of the "cosine of 0.98 or more" graph (design decision 5).

The threshold was chosen from samples of same-intent Bitext pairs per cosine band: at 0.98 and above pairs are
trivial variants (casing, punctuation, polite openings, small typos), below it real rephrasings.

Two queries at or above the threshold are always in the same cluster, which is what makes the leakage guarantee hold by
construction. Similarities are computed in row blocks against all later rows, so memory is one block of
`block_rows x n` floats, never `n x n`. Pairs are merged with a vectorised union-find (pointer jumping plus
`np.minimum.at`), so millions of pairs from Bitext's templated paraphrases cost no Python loop per pair.
"""

from collections.abc import Iterator, Sequence

import numpy as np
import pandas as pd

THRESHOLD = 0.98
# float32 dot products of one pair can differ in the last bits between block shapes; the leakage check only
# reports a pair at THRESHOLD + FLOAT_MARGIN or more, so rounding alone is never a leak.
FLOAT_MARGIN = 1e-5
BLOCK_ROWS = 512


def _compress(parent: np.ndarray) -> None:
    """Point every node straight at its root (roots satisfy parent[i] == i, and parent[i] <= i always)."""
    while True:
        grand = parent[parent]
        if np.array_equal(grand, parent):
            return
        parent[:] = grand


def _union(parent: np.ndarray, a: np.ndarray, b: np.ndarray) -> None:
    """Merge the components of every pair (a[k], b[k]); the smaller index becomes the root."""
    while a.size:
        _compress(parent)
        ra, rb = parent[a], parent[b]
        differ = ra != rb
        if not differ.any():
            return
        ra, rb = ra[differ], rb[differ]
        np.minimum.at(parent, np.maximum(ra, rb), np.minimum(ra, rb))
        a, b = a[differ], b[differ]


def similar_pairs(
    vectors: np.ndarray, threshold: float = THRESHOLD, block_rows: int = BLOCK_ROWS
) -> Iterator[tuple[np.ndarray, np.ndarray]]:
    """Index pairs (i < j) with cosine `threshold` or more, block by block. `vectors` must be L2-normalised."""
    x = np.ascontiguousarray(vectors, dtype=np.float32)
    n = len(x)
    for start in range(0, n, block_rows):
        stop = min(start + block_rows, n)
        sims = x[start:stop] @ x[start:].T
        rows, cols = np.nonzero(sims >= threshold)
        i, j = rows + start, cols + start
        keep = j > i
        if keep.any():
            yield i[keep].astype(np.int64), j[keep].astype(np.int64)


def component_roots(
    vectors: np.ndarray, threshold: float = THRESHOLD, block_rows: int = BLOCK_ROWS
) -> np.ndarray:
    """For each row, the smallest row index of its connected component."""
    parent = np.arange(len(vectors), dtype=np.int64)
    for a, b in similar_pairs(vectors, threshold, block_rows):
        _union(parent, a, b)
    _compress(parent)
    return parent


def cluster_ids(
    ids: Sequence[str],
    vectors: np.ndarray,
    threshold: float = THRESHOLD,
    block_rows: int = BLOCK_ROWS,
) -> list[str]:
    """Each row's cluster id: the smallest id (as a string) among its component's members."""
    if len(ids) != len(vectors):
        raise ValueError(f"{len(ids)} ids for {len(vectors)} vectors")
    roots = component_roots(vectors, threshold, block_rows)
    frame = pd.DataFrame({"id": list(ids), "root": roots})
    return list(frame.groupby("root")["id"].transform("min"))


def max_cross_similarity(
    a: np.ndarray, b: np.ndarray, block_rows: int = BLOCK_ROWS
) -> tuple[float, int, int]:
    """The highest cosine between any row of `a` and any row of `b`, and the pair's row indices."""
    best, best_i, best_j = -1.0, -1, -1
    if len(a) == 0 or len(b) == 0:
        return best, best_i, best_j
    xb = np.ascontiguousarray(b, dtype=np.float32)
    for start in range(0, len(a), block_rows):
        sims = (
            np.ascontiguousarray(a[start : start + block_rows], dtype=np.float32) @ xb.T
        )
        flat = int(np.argmax(sims))
        r, c = divmod(flat, sims.shape[1])
        if sims[r, c] > best:
            best, best_i, best_j = float(sims[r, c]), start + r, c
    return best, best_i, best_j
