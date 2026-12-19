"""Turning the raw downloads into prepared rows: Bitext queries, Arena queries and chats, the QQP sample.

Ids are stable across runs: `bitext-<row index at the pinned commit>`, `arena-<Arena id>` (a chat shares the id of
its first turn), and `qqp-<glue split>-<idx>`.
"""

import json
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

ARENA_CHUNK_ROWS = 5_000
MAX_QUERY_CHARS = 2_000
LANGUAGE_SAMPLE_CHARS = 500
QQP_SAMPLE_SIZE = 40_000
ARENA_STRATUM = "arena"

# The reasons an Arena row is not kept as a query, in the order they are checked.
DROP_REASONS = ("unparseable", "empty", "not_english", "too_long")


# --- Bitext -----------------------------------------------------------------------------------------------


def bitext_queries(rows: pd.DataFrame) -> pd.DataFrame:
    """One query per Bitext row, in row order, with its instruction, intent, category and answer."""
    return pd.DataFrame(
        {
            "query_id": [f"bitext-{i}" for i in range(len(rows))],
            "text": rows["instruction"].astype(str).to_numpy(),
            "intent": rows["intent"].astype(str).to_numpy(),
            "category": rows["category"].astype(str).to_numpy(),
            "response": rows["response"].astype(str).to_numpy(),
            "stratum": rows["intent"].astype(str).to_numpy(),
        }
    )


# --- Arena ------------------------------------------------------------------------------------------------


def is_english(text: str) -> bool:
    """`langdetect` on the first characters, seeded so the same text always gets the same answer."""
    from langdetect import DetectorFactory, LangDetectException, detect

    DetectorFactory.seed = 0
    try:
        return bool(detect(text[:LANGUAGE_SAMPLE_CHARS]) == "en")
    except LangDetectException:  # no letters to go on
        return False


def parse_turns(raw: object) -> list[str] | None:
    """A JSON list of strings, or None when the value is not one."""
    if not isinstance(raw, str):
        return None
    try:
        value = json.loads(raw)
    except ValueError:
        return None
    if (
        not isinstance(value, list)
        or not value
        or not all(isinstance(item, str) for item in value)
    ):
        return None
    return value


def _responses(raw: object, n: int) -> list[str | None]:
    """Response A's turns, padded or cut to the number of user turns; a turn that is not text becomes None."""
    try:
        value = json.loads(raw) if isinstance(raw, str) else None
    except ValueError:
        value = None
    items = value if isinstance(value, list) else []
    out = [item if isinstance(item, str) else None for item in items[:n]]
    return out + [None] * (n - len(out))


@dataclass
class ArenaPrepared:
    queries: list[dict[str, Any]] = field(default_factory=list)
    chats: list[dict[str, Any]] = field(default_factory=list)
    dropped: Counter[str] = field(default_factory=Counter)
    rows: int = 0


def prepare_arena(
    chunks: Iterable[pd.DataFrame], detect: Callable[[str], bool] = is_english
) -> ArenaPrepared:
    """Arena queries (English first turns of 1 to 2,000 characters) and chats (English, two or more user turns).

    Every row not kept as a query is counted under one reason in `DROP_REASONS`. Chats are decided separately:
    an English conversation of two or more turns is a chat even when its first turn is too long to be a query.
    """
    out = ArenaPrepared()
    for chunk in chunks:
        for arena_id, prompt, response_a in zip(
            chunk["id"], chunk["prompt"], chunk["response_a"], strict=True
        ):
            out.rows += 1
            turns = parse_turns(prompt)
            if turns is None:
                out.dropped["unparseable"] += 1
                continue
            first = turns[0].strip()
            if not first:
                out.dropped["empty"] += 1
                continue
            if not detect(first):
                out.dropped["not_english"] += 1
                continue
            query_id = f"arena-{int(arena_id)}"
            if len(turns) >= 2:
                responses = _responses(response_a, len(turns))
                out.chats.append(
                    {
                        "chat_id": query_id,
                        "arena_id": int(arena_id),
                        "n_turns": len(turns),
                        "turns": [
                            {"user": user, "assistant": assistant}
                            for user, assistant in zip(turns, responses, strict=True)
                        ],
                    }
                )
            if len(first) > MAX_QUERY_CHARS:
                out.dropped["too_long"] += 1
                continue
            out.queries.append(
                {
                    "query_id": query_id,
                    "text": first,
                    "arena_id": int(arena_id),
                    "stratum": ARENA_STRATUM,
                }
            )
    return out


def read_arena_chunks(
    path: Path, chunk_rows: int = ARENA_CHUNK_ROWS
) -> Iterator[pd.DataFrame]:
    """The Arena CSV in chunks, with only the columns needed (never the whole 184 MB file in memory)."""
    yield from pd.read_csv(
        path,
        usecols=["id", "prompt", "response_a"],
        dtype={"prompt": str, "response_a": str},
        chunksize=chunk_rows,
    )


# --- QQP --------------------------------------------------------------------------------------------------


def qqp_pairs(frames: dict[str, pd.DataFrame]) -> pd.DataFrame:
    """Pool GLUE QQP splits (name -> frame with question1, question2, label, idx), sorted by `qqp_id`."""
    parts = [
        pd.DataFrame(
            {
                "qqp_id": [f"qqp-{name}-{int(i)}" for i in frame["idx"]],
                "question1": frame["question1"].astype(str).to_numpy(),
                "question2": frame["question2"].astype(str).to_numpy(),
                "label": frame["label"].astype(int).to_numpy(),
            }
        )
        for name, frame in frames.items()
    ]
    pooled = pd.concat(parts, ignore_index=True)
    return pooled.sort_values("qqp_id", kind="stable").reset_index(drop=True)


def sample_qqp(
    pairs: pd.DataFrame, seed: int, size: int = QQP_SAMPLE_SIZE
) -> pd.DataFrame:
    """A seeded sample of `size` pairs without replacement, drawn over rows sorted by `qqp_id`."""
    if size > len(pairs):
        raise ValueError(f"cannot sample {size} QQP pairs from {len(pairs)}")
    ordered = pairs.sort_values("qqp_id", kind="stable").reset_index(drop=True)
    picked = np.random.default_rng(seed).choice(len(ordered), size=size, replace=False)
    return ordered.iloc[np.sort(picked)].reset_index(drop=True)
