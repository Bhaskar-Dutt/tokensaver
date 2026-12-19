"""The leakage check, run on every assignment before anything is written (design decision 7).

1. clusters found in more than one split (replay included);
2. replay query ids, and replay texts after normalisation, found in train, validation or test;
3. the highest cosine between any replay vector and any train/validation vector, and separately test: it must be
   below the clustering threshold (plus a float32 rounding margin).

Checks 2 and 3 are redundant with 1 by construction; they test the data, not the code that built it.
"""

import re
import unicodedata
from dataclasses import asdict, dataclass
from typing import Any

import numpy as np
import pandas as pd

from tokensaver.data.cluster import FLOAT_MARGIN, THRESHOLD, max_cross_similarity

REPLAY = "replay"
EVAL_SPLITS = ("train", "validation", "test")


class LeakError(RuntimeError):
    pass


def normalise(text: str) -> str:
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", text)).strip().lower()


@dataclass(frozen=True)
class LeakageReport:
    shared_clusters: int
    replay_ids_elsewhere: int
    replay_texts_elsewhere: int
    max_replay_cosine_train_validation: float
    max_replay_cosine_test: float
    closest_train_validation_pair: tuple[str, str]
    closest_test_pair: tuple[str, str]
    qqp_shared_groups: int
    threshold: float

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def shared_clusters(clusters: pd.Series, splits: pd.Series) -> pd.Series:
    """cluster id -> sorted splits, for clusters found in more than one split."""
    per = pd.DataFrame({"cluster": clusters.to_numpy(), "split": splits.to_numpy()})
    spread = per.groupby("cluster")["split"].agg(lambda s: tuple(sorted(set(s))))
    return spread[spread.map(len) > 1]


def check(
    queries: pd.DataFrame,
    vectors: np.ndarray,
    qqp: pd.DataFrame | None = None,
    threshold: float = THRESHOLD,
) -> LeakageReport:
    """Raise `LeakError` on any leak; otherwise return the numbers for the data card.

    `queries` has `query_id`, `text`, `cluster` and `split` (train, validation, test or replay), row-aligned with
    `vectors`. `qqp` (optional) has `qqp_id`, `group` and `split`.
    """
    problems: list[str] = []

    spread = shared_clusters(queries["cluster"], queries["split"])
    if len(spread):
        examples = "; ".join(
            f"cluster {c} in {' and '.join(s)}" for c, s in list(spread.items())[:10]
        )
        problems.append(
            f"{len(spread)} clusters appear in more than one split: {examples}"
        )

    is_replay = (queries["split"] == REPLAY).to_numpy()
    replay, others = queries[is_replay], queries[~is_replay]
    ids_elsewhere = sorted(set(replay["query_id"]) & set(others["query_id"]))
    if ids_elsewhere:
        problems.append(
            f"{len(ids_elsewhere)} replay query ids are also in another split: {ids_elsewhere[:10]}"
        )
    replay_texts = set(replay["text"].map(normalise))
    texts_elsewhere = others[others["text"].map(normalise).isin(replay_texts)]
    if len(texts_elsewhere):
        problems.append(
            f"{len(texts_elsewhere)} queries in train, validation or test repeat a replay text: "
            f"{list(texts_elsewhere['query_id'][:10])}"
        )

    limit = threshold + FLOAT_MARGIN
    closest: dict[str, tuple[float, tuple[str, str]]] = {}
    for name, wanted in (
        ("train_validation", ("train", "validation")),
        ("test", ("test",)),
    ):
        mask = queries["split"].isin(wanted).to_numpy()
        best, i, j = max_cross_similarity(vectors[is_replay], vectors[mask])
        pair = (
            (
                str(replay["query_id"].iloc[i]),
                str(queries.loc[mask, "query_id"].iloc[j]),
            )
            if i >= 0
            else ("", "")
        )
        closest[name] = (best, pair)
        if best >= limit:
            problems.append(
                f"replay query {pair[0]} has cosine {best:.4f} with {name} query {pair[1]}"
            )

    qqp_shared = 0
    if qqp is not None:
        qspread = shared_clusters(qqp["group"], qqp["split"])
        qqp_shared = len(qspread)
        if qqp_shared:
            examples = "; ".join(
                f"group {g} in {' and '.join(s)}" for g, s in list(qspread.items())[:10]
            )
            problems.append(
                f"{qqp_shared} QQP question groups appear in more than one split: {examples}"
            )

    if problems:
        raise LeakError("leakage check failed:\n" + "\n".join(problems))
    return LeakageReport(
        shared_clusters=0,
        replay_ids_elsewhere=0,
        replay_texts_elsewhere=0,
        max_replay_cosine_train_validation=round(closest["train_validation"][0], 6),
        max_replay_cosine_test=round(closest["test"][0], 6),
        closest_train_validation_pair=closest["train_validation"][1],
        closest_test_pair=closest["test"][1],
        qqp_shared_groups=0,
        threshold=threshold,
    )
