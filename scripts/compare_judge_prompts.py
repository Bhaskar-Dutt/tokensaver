"""Compare two judge prompts on the same answers, with the reviewer as the standard (add-router-labels, task 2.7).

    export  uv run python scripts/compare_judge_prompts.py export
    score   uv run python scripts/compare_judge_prompts.py score

`export` writes a blind sheet of 30 train or validation pairs for the reviewer; `score` reports, for each prompt, how
often it agrees with those verdicts. Rows whose answers the reviewer has already seen with their model names are left
out. The import later keeps these 30 rows out of the label report's own sheet.

Test rows are dropped before any verdict is read: no figure here is computed over them.
"""

import argparse
import json
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pyarrow.parquet as pq

from tokensaver.router.labels import (
    RESULTS_METADATA,
    LabelError,
    a_is_small,
    blind_rows,
    has_verdict,
    label_of,
    read_sheet,
    sheet_row,
    verdict_winner,
    write_rows,
)
from tokensaver.router.settings import DEFAULT_CONFIG, load_config

TRIAL_DIR = Path("data/raw/router/trial")
POOL = Path("data/processed/router_pool.parquet")
SHEET = Path("evals/datasets/router_judge_trial.csv")
TRIAL_ROWS = 30


def judged(pool_path: Path, results_path: Path) -> list[dict[str, Any]]:
    """The train and validation rows of one results file, with both winners and the label."""
    pool = {r["query_id"]: r for r in pq.read_table(pool_path).to_pylist()}
    results = pq.read_table(results_path).to_pylist()
    rows = []
    for result in results:
        row = pool.get(result["query_id"])
        if row is None:
            raise LabelError(f"{results_path}: {result['query_id']} is not in the pool")
        if row["split"] == "test":
            continue  # sealed: not even counted
        first = verdict_winner(result["verdict_1"], result["small_first"])
        second = verdict_winner(result["verdict_2"], not result["small_first"])
        rows.append(
            {
                **row,
                **result,
                "w1": first,
                "w2": second,
                "label": label_of(first, second),
            }
        )
    return rows


def read_version(results_path: Path) -> str:
    """Which judge prompt made these results."""
    metadata = (pq.read_schema(results_path).metadata or {}).get(RESULTS_METADATA)
    if metadata is None:
        raise LabelError(f"{results_path} does not say how it was made")
    settings: dict[str, Any] = json.loads(metadata)["settings"]
    version: str = settings["judge"]["version"]
    return version


def results_of(
    pool: Path, trial: Path, versions: Sequence[str]
) -> dict[str, list[dict[str, Any]]]:
    out = {}
    for version in versions:
        path = trial / f"results_{version}.parquet"
        if not path.exists():
            raise LabelError(f"no results for judge prompt {version} at {path}")
        named = read_version(path)
        if named != version:
            raise LabelError(f"{path} was judged with prompt {named}, not {version}")
        out[version] = judged(pool, path)
    return out


def stats(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    n = len(rows)
    verdicts = [w for r in rows for w in (r["w1"], r["w2"])]
    return {
        "rows": n,
        "ties": sum(w == "tie" for w in verdicts) / (2 * n),
        "invalid": sum(w is None for w in verdicts) / (2 * n),
        "inconsistent": sum(r["w1"] != r["w2"] for r in rows) / n,
        "label_1": sum(r["label"] == 1 for r in rows) / n,
    }


def agreement(
    rows: Sequence[Mapping[str, Any]], human: Mapping[str, int]
) -> tuple[int, int]:
    by_id = {r["query_id"]: r for r in rows}
    pairs = [
        (verdict, by_id[q]["label"])
        for q, verdict in human.items()
        if q in by_id and by_id[q]["label"] is not None
    ]
    return sum(a == b for a, b in pairs), len(pairs)


def human_verdicts(sheet: Path, seed: int) -> dict[str, int]:
    """Each judged row's "the small answer is as good", from the reviewer's A, B or TIE."""
    out = {}
    for row in read_sheet(sheet):
        text = (row.get("your_verdict") or "").strip()
        if not text:
            continue
        who = verdict_winner(text, a_is_small(seed, row["query_id"]))
        if who is None:
            raise LabelError(
                f"sheet: the verdict of {row['query_id']} is {text!r}, not A, B or TIE"
            )
        out[row["query_id"]] = int(who != "large")
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("action", choices=("export", "score"))
    parser.add_argument("--trial", type=Path, default=TRIAL_DIR)
    parser.add_argument("--pool", type=Path, default=POOL)
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--sheet", type=Path, default=SHEET)
    parser.add_argument("--versions", nargs="+", default=("v1", "v2"))
    args = parser.parse_args(argv)

    try:
        config = load_config(args.config)
        seed = config.trial_sheet_seed
        by_version = results_of(args.pool, args.trial, args.versions)
        if args.action == "export":
            if has_verdict(args.sheet):
                print(f"kept {args.sheet}: it already holds a verdict")
                return 0
            first = by_version[args.versions[0]]
            rows = blind_rows(first, seed, TRIAL_ROWS, config.shown_pairs)
            write_rows([sheet_row(r, seed) for r in rows], args.sheet)
            print(f"wrote {len(rows)} blind pairs to {args.sheet}")
            print(
                "Fill in `your_verdict` with A, B or TIE for every row, then run `score`."
            )
            return 0

        human = human_verdicts(args.sheet, seed)
        print(f"{len(human)} of {TRIAL_ROWS} rows judged by the reviewer")
        print(
            f"The reviewer called the small answer as good in {sum(human.values())} of {len(human)}.\n"
        )
        print(
            "prompt  rows  ties  invalid  inconsistent  label 1  agrees with the reviewer"
        )
        for version, rows in by_version.items():
            s = stats(rows)
            agreed, judged_rows = agreement(rows, human)
            share = (
                f"{agreed / judged_rows:.0%} ({agreed} of {judged_rows})"
                if judged_rows
                else "none judged"
            )
            print(
                f"{version:<7} {s['rows']:>4}  {s['ties']:>4.0%}  {s['invalid']:>6.0%}  "
                f"{s['inconsistent']:>11.0%}  {s['label_1']:>6.0%}  {share}"
            )
        print(
            "\nSet `judge_prompt` in config/router_labelling.yaml to the one that agrees more, then rebuild the pool."
        )
    except (ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
