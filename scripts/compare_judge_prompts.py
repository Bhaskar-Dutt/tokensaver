"""Compare two judge prompts on the same answers, with the reviewer as the standard (add-router-labels, task 2.8).

    export  uv run python scripts/compare_judge_prompts.py export
    score   uv run python scripts/compare_judge_prompts.py score

`export` writes a blind sheet of 30 train or validation pairs for the reviewer. `score` puts each prompt through the
trust gate (`tokensaver.router.gate`), names the usable prompt that agrees most with the reviewer, and records the result
in evals/reports/router_judge_gate.json, which the import reads. It exits with 1 if no prompt is usable. Rows whose answers the reviewer has already seen with their model names are left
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

from tokensaver.router.gate import (
    SHEET_ROWS,
    TRIAL_ROWS,
    describe,
    prompt_result,
    write_record,
)
from tokensaver.router.labels import (
    RESULTS_METADATA,
    LabelError,
    a_is_small,
    blind_rows,
    has_verdict,
    label_of,
    read_sheet,
    same_text,
    sheet_row,
    verdict_winner,
    write_rows,
)
from tokensaver.router.pool import read_settings
from tokensaver.router.settings import DEFAULT_CONFIG, load_config

TRIAL_DIR = Path("data/raw/router/trial")
POOL = Path("data/processed/router_pool.parquet")
SHEET = Path("evals/datasets/router_judge_trial.csv")
GATE = Path("evals/reports/router_judge_gate.json")


def judged(pool_path: Path, results_path: Path) -> list[dict[str, Any]]:
    """The train and validation rows of one results file, with both winners and the label."""
    pool = pq.read_table(pool_path).to_pylist()[:TRIAL_ROWS]
    results = pq.read_table(results_path).to_pylist()
    if [r["query_id"] for r in results] != [r["query_id"] for r in pool]:
        raise LabelError(
            f"{results_path} does not hold the pool's first {TRIAL_ROWS} rows"
        )
    rows = []
    for row, result in zip(pool, results, strict=True):
        if row["split"] == "test":
            continue  # sealed: not even counted
        first = verdict_winner(result["verdict_1"], result["small_first"])
        second = verdict_winner(result["verdict_2"], not result["small_first"])
        winners = {"w1": first, "w2": second, "label": label_of(first, second)}
        rows.append({**row, **result, **winners})
    return rows


def read_judge(
    results_path: Path, version: str, wanted: Mapping[str, Any]
) -> dict[str, Any]:
    """The judge that made these results, which must be the pool's `version`; `wanted` are the pool's settings."""
    metadata = (pq.read_schema(results_path).metadata or {}).get(RESULTS_METADATA)
    if metadata is None:
        raise LabelError(f"{results_path} does not say how it was made")
    made: dict[str, Any] = json.loads(metadata)["settings"]
    judge: dict[str, Any] = made["judge"]
    judges = {wanted["judge"]["version"]: wanted["judge"], **wanted["other_judges"]}
    if judge.get("version") != version:
        raise LabelError(
            f"{results_path} was judged with prompt {judge.get('version')}, not {version}"
        )
    if judge != judges.get(version):
        raise LabelError(f"{results_path}: prompt {version} differs from the pool's")
    for name in ("small", "large", "answer_params", "order_seed"):
        if made[name] != wanted[name]:
            raise LabelError(f"{results_path}: {name} differs from the pool's")
    return judge


Trial = dict[str, tuple[dict[str, Any], list[dict[str, Any]]]]


def results_of(pool: Path, trial: Path, versions: Sequence[str]) -> Trial:
    """Each prompt's judge settings and rows. All prompts must have judged the same answers."""
    wanted = read_settings(pool)
    out: Trial = {}
    answers: list[tuple[str, str]] | None = None
    for version in versions:
        path = trial / f"results_{version}.parquet"
        if not path.exists():
            raise LabelError(f"no results for judge prompt {version} at {path}")
        judge = read_judge(path, version, wanted)
        rows = judged(pool, path)
        these = [(r["small_answer"], r["large_answer"]) for r in rows]
        if answers is not None and these != answers:
            raise LabelError(f"{path}: the prompts judged different answers")
        answers = these
        out[version] = (judge, rows)
    return out


def stats(rows: Sequence[Mapping[str, Any]]) -> dict[str, float]:
    n = len(rows)
    verdicts = [w for r in rows for w in (r["w1"], r["w2"])]
    return {
        "ties": sum(w == "tie" for w in verdicts) / (2 * n),
        "invalid": sum(w is None for w in verdicts) / (2 * n),
        "label_1": sum(r["label"] == 1 for r in rows) / n,
    }


def human_verdicts(
    sheet: Path, seed: int, rows: Sequence[Mapping[str, Any]]
) -> dict[str, int]:
    """Each judged row's "the small answer is as good", from the reviewer's A, B or TIE."""
    by_id = {r["query_id"]: r for r in rows}
    out = {}
    for row in read_sheet(sheet):
        text = (row.get("your_verdict") or "").strip()
        if not text:
            continue
        query_id = row["query_id"]
        small_is_a = a_is_small(seed, query_id)
        shown = row["answer_a"] if small_is_a else row["answer_b"]
        if query_id not in by_id or not same_text(
            shown, by_id[query_id]["small_answer"]
        ):
            raise LabelError(
                f"sheet: row {query_id} was judged on other answers than the trial's"
            )
        who = verdict_winner(text, small_is_a)
        if who is None:
            raise LabelError(
                f"sheet: the verdict of {query_id} is {text!r}, not A, B or TIE"
            )
        out[query_id] = int(who != "large")
    return out


def score(trial: Trial, sheet: Path, seed: int, gate: Path) -> int:
    _, any_rows = next(iter(trial.values()))
    human = human_verdicts(sheet, seed, any_rows)
    print(f"{len(human)} of {SHEET_ROWS} rows judged by the reviewer")
    if len(human) != SHEET_ROWS:
        raise LabelError("the trust gate needs every row judged; nothing was recorded")
    print(f"The reviewer called the small answer as good in {sum(human.values())}.\n")

    record = write_record(
        [prompt_result(judge, rows, human) for judge, rows in trial.values()], gate
    )
    for result in record.prompts:
        s = stats(trial[result.version][1])
        print(f"{result.version}: {'usable' if result.usable else 'NOT usable'}")
        print(f"  {describe(result)}")
        print(
            f"  ties {s['ties']:.1%}, invalid {s['invalid']:.1%}, label 1 {s['label_1']:.1%}"
        )
    print(f"\nrecorded in {gate}")
    if record.chosen is None:
        print(
            "No judge prompt passed the trust gate. Stop here: do not start the full run."
        )
        return 1
    print(
        f"Chosen: {record.chosen}. Set `judge_prompt` to it in config/router_labelling.yaml, then run `make router-pool`."
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("action", choices=("export", "score"))
    parser.add_argument("--trial", type=Path, default=TRIAL_DIR)
    parser.add_argument("--pool", type=Path, default=POOL)
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--sheet", type=Path, default=SHEET)
    parser.add_argument("--gate", type=Path, default=GATE)
    parser.add_argument("--versions", nargs="+", default=("v1", "v2"))
    args = parser.parse_args(argv)

    try:
        config = load_config(args.config)
        seed = config.trial_sheet_seed
        trial = results_of(args.pool, args.trial, args.versions)
        if args.action == "export":
            if has_verdict(args.sheet):
                print(f"kept {args.sheet}: it already holds a verdict")
                return 0
            _, first = trial[args.versions[0]]
            rows = blind_rows(first, seed, SHEET_ROWS, config.shown_pairs)
            write_rows([sheet_row(r, seed) for r in rows], args.sheet)
            print(f"wrote {len(rows)} blind pairs to {args.sheet}")
            print(
                "Fill in `your_verdict` with A, B or TIE for every row, then run `score`."
            )
            return 0

        return score(trial, args.sheet, seed, args.gate)
    except (ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
