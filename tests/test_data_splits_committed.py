"""The eval for add-datasets-and-splits: checks on the committed split record.

It reads only the committed `data/splits/manifest.parquet` and `data/README.md` (no network, no query text), so
it runs on a fresh clone. When the prepared files are present too, the balance check is also run exactly, from
their id and stratum columns. Everything skips with a reason until `make data` has written the manifest.
"""

from __future__ import annotations

import re
from pathlib import Path

import pandas as pd
import pyarrow.parquet as pq
import pytest

from tokensaver.data import card, revisions, splits

DATA = Path(__file__).resolve().parents[1] / "data"
MANIFEST = DATA / "splits" / "manifest.parquet"
CARD = DATA / "README.md"
PROCESSED = DATA / "processed"
QUERY_SOURCES = ("bitext", "arena")

pytestmark = pytest.mark.skipif(
    not MANIFEST.exists(),
    reason="no committed manifest yet: run `make data` to write data/splits/manifest.parquet",
)


@pytest.fixture(scope="module")
def manifest() -> pd.DataFrame:
    return pq.read_table(MANIFEST).to_pandas()


@pytest.fixture(scope="module")
def card_text() -> str:
    return CARD.read_text(encoding="utf-8")


def _table(text: str, heading: str) -> list[list[str]]:
    """The body rows of the first Markdown table under `heading`."""
    section = text.split(heading, 1)[1]
    rows = []
    for line in section.splitlines():
        if line.startswith("## "):
            break
        if line.startswith("|") and not line.startswith("|---"):
            rows.append([cell.strip() for cell in line.strip("|").split("|")])
    return rows[1:]


def _number(cell: str) -> int:
    return int(cell.replace(",", ""))


def _percent(cell: str) -> float:
    return float(re.match(r"([\d.]+)%", cell).group(1)) / 100  # type: ignore[union-attr]


def test_the_manifest_fingerprint_matches_the_card(card_text: str) -> None:
    assert card.parse_fingerprints(card_text)["manifest"] == revisions.sha256_file(
        MANIFEST
    )


def test_no_cluster_appears_in_two_splits_of_the_committed_manifest(
    manifest: pd.DataFrame,
) -> None:
    assert not manifest.duplicated(["source", "row_id"]).any()
    assert set(manifest["split"]) <= {*splits.SPLITS, splits.REPLAY}
    # Queries and chats share cluster ids (a chat carries its first turn's); QQP ids are pair groups.
    for name, rows in (
        ("queries and chats", manifest[manifest["source"] != "qqp"]),
        ("qqp", manifest[manifest["source"] == "qqp"]),
    ):
        spread = rows.groupby("cluster_id")["split"].nunique()
        assert (spread == 1).all(), f"{name}: {list(spread[spread > 1].index[:5])}"
    assert not (
        manifest["source"].isin(["arena_chat", "qqp"])
        & (manifest["split"] == splits.REPLAY)
    ).any()


def test_the_committed_replay_set_has_2000_bitext_and_1000_arena_queries(
    manifest: pd.DataFrame,
) -> None:
    replay = manifest[manifest["split"] == splits.REPLAY]
    assert replay.groupby("source").size().to_dict() == {
        "arena": splits.REPLAY_ARENA,
        "bitext": splits.REPLAY_BITEXT,
    }
    final = manifest[manifest["in_final_replay"]]
    assert (final["split"] == splits.REPLAY).all()
    assert final.groupby("source").size().to_dict() == {
        "arena": splits.FINAL_ARENA,
        "bitext": splits.FINAL_BITEXT,
    }


def test_the_card_counts_equal_the_manifest(
    manifest: pd.DataFrame, card_text: str
) -> None:
    counts = manifest.groupby(["source", "split"]).size()
    finals = manifest[manifest["in_final_replay"]].groupby("source").size()
    rows = _table(card_text, "## Rows per split")
    assert {row[0] for row in rows} == set(manifest["source"])
    for source, train, validation, test, replay, final in rows:
        listed = [_number(c) for c in (train, validation, test, replay, final)]
        expected = [
            int(counts.get((source, s), 0)) for s in (*splits.SPLITS, splits.REPLAY)
        ]
        assert listed == [*expected, int(finals.get(source, 0))], source

    balance = _table(card_text, "## Split balance per stratum")
    queries = manifest[
        manifest["source"].isin(QUERY_SOURCES) & (manifest["split"] != splits.REPLAY)
    ]
    assert sum(_number(row[1]) for row in balance) == len(queries)


def test_the_committed_splits_pass_the_balance_check(card_text: str) -> None:
    """The rules of decision 6, on the card's per-stratum table (shares rounded to 0.1 points)."""
    problems = []
    for stratum, _rows, largest, train, validation, test in _table(
        card_text, "## Split balance per stratum"
    ):
        big, shares = (
            _percent(largest),
            [_percent(train), _percent(validation), _percent(test)],
        )
        if big > splits.TARGETS[0]:
            problems.append(f"{stratum}: largest cluster does not fit in train")
        if min(shares[1:]) < splits.MIN_EVAL_SHARE:
            problems.append(f"{stratum}: validation or test below 10%")
        if big <= splits.BIG_CLUSTER_SHARE and any(
            abs(s - t) > splits.STRATUM_TOLERANCE + 0.0005
            for s, t in zip(shares, splits.TARGETS, strict=True)
        ):
            problems.append(f"{stratum}: more than 2 points from 70/15/15")
    assert not problems


def test_the_balance_check_passes_exactly_on_the_prepared_strata(
    manifest: pd.DataFrame,
) -> None:
    files = {s: PROCESSED / f"{s}_queries.parquet" for s in QUERY_SOURCES}
    if not all(f.exists() for f in files.values()):
        pytest.skip(
            "prepared files not present (run `make data`); the card-table check covers this"
        )
    strata = pd.concat(
        pq.read_table(f, columns=["query_id", "stratum"]).to_pandas()
        for f in files.values()
    )
    listed = manifest[
        manifest["source"].isin(QUERY_SOURCES) & (manifest["split"] != splits.REPLAY)
    ]
    queries = listed.rename(
        columns={"row_id": "query_id", "cluster_id": "cluster"}
    ).merge(strata, on="query_id", how="left", validate="one_to_one")
    assert queries["stratum"].notna().all()
    splits.check_balance(queries, queries.set_index("query_id")["split"])
