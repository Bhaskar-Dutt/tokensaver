"""Compare the judges on the same 120 trial answers and put them through the trust gate (add-router-labels).

    export       uv run python scripts/compare_judge_prompts.py export        # 30 blind pairs for the reference
    human-sheet  uv run python scripts/compare_judge_prompts.py human-sheet   # 50 other blind pairs for the reviewer
    score        uv run python scripts/compare_judge_prompts.py score
    final        uv run python scripts/compare_judge_prompts.py final --reviewed

The 30 reference verdicts were made by Claude, so agreement with them is always called "agreement with a Claude
reference". `score` uses them only to choose between the candidates in the config; it never opens the reviewer's sheet.
`final` compares the chosen judge, and no other, with the reviewer's own 50 verdicts, once. `--reviewed` says that the
reviewer has confirmed them; without it nothing is read. The counts go to evals/reports/router_judge_gate.json, which the
import reads. Both exit with 1 when there is no judge to go on with.

Pairs that the reviewer has seen with their model names are in neither sheet, and no pair is in both. Test rows are dropped
before any reply is read: no figure here is computed over them.
"""

import argparse
import json
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pyarrow.parquet as pq

from tokensaver.router.gate import (
    HUMAN_ROWS,
    SHEET_ROWS,
    TRIAL_ROWS,
    Baseline,
    GateError,
    GateRecord,
    check_chosen,
    choose,
    describe,
    describe_baseline,
    describe_human,
    human_result,
    prompt_result,
    read_record,
    write_record,
)
from tokensaver.router.judging import read_judgement, same_grades, verdict_winner
from tokensaver.router.labels import (
    RESULTS_METADATA,
    LabelError,
    a_is_small,
    read_sheet,
    same_text,
    write_sheet,
)
from tokensaver.router.pool import read_settings
from tokensaver.router.settings import DEFAULT_CONFIG, load_config

TRIAL_DIR = Path("data/raw/router/trial")
POOL = Path("data/processed/router_pool.parquet")
SHEET = Path("evals/datasets/router_judge_trial.csv")
HUMAN_SHEET = Path("evals/datasets/router_human_labels.csv")
GATE = Path("evals/reports/router_judge_gate.json")


def judged(
    pool_path: Path, results_path: Path, judge: Mapping[str, Any]
) -> list[dict[str, Any]]:
    """The train and validation rows of one results file, with the label and what the gate counts."""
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
        replies = result["verdict_1"], result["verdict_2"]
        read = read_judgement(judge, *replies, result["small_first"])
        again = result.get("repeat_1"), result.get("repeat_2")
        identical = None
        if None not in again:
            identical = all(map(same_grades, replies, again))
        found = {"w1": read.first, "w2": read.second, "label": read.label}
        rows.append({**row, **result, **found, "identical": identical})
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


NO_MORE_JUDGES = (
    "Stop here: do not start the full run, and try no other judge. Next, propose training the router on the human votes "
    "of Arena 55k (design decision 12)."
)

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
        rows = judged(pool, path, judge)
        these = [(r["small_answer"], r["large_answer"]) for r in rows]
        if answers is not None and these != answers:
            raise LabelError(f"{path}: the prompts judged different answers")
        answers = these
        out[version] = (judge, rows)
    return out


def print_shares(method: str, rows: Sequence[Mapping[str, Any]]) -> None:
    n = len(rows)
    invalid = sum(r["label"] is None for r in rows) / n
    label_1 = sum(r["label"] == 1 for r in rows) / n
    print(f"  invalid rows {invalid:.1%}, label 1 {label_1:.1%}", end="")
    if method != "rubric":
        ties = sum(w == "tie" for r in rows for w in (r["w1"], r["w2"])) / (2 * n)
        print(f", ties {ties:.1%}", end="")
    print()


def sheet_verdicts(
    sheet: Path, seed: int, rows: Sequence[Mapping[str, Any]]
) -> dict[str, int]:
    """Each judged row's "the small answer is as good", from the sheet's A, B or TIE."""
    if not sheet.exists():
        return {}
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


def check_unused(gate: Path) -> None:
    """The reviewer's verdicts are used once, so nothing may be scored after them."""
    if gate.exists() and read_record(gate).human is not None:
        raise GateError(
            f"{gate} already holds the comparison with the reviewer's verdicts, which happens only once"
        )


def score(
    trial: Trial, candidates: Sequence[str], sheet: Path, seed: int, gate: Path
) -> int:
    """Record every judge's trial and choose between the candidates."""
    check_unused(gate)
    _, any_rows = next(iter(trial.values()))
    reference = sheet_verdicts(sheet, seed, any_rows)
    if len(reference) != SHEET_ROWS:
        raise LabelError(
            f"the trial needs all {SHEET_ROWS} reference verdicts, not {len(reference)}; nothing was recorded"
        )
    baseline = Baseline(judged=SHEET_ROWS, small_as_good=sum(reference.values()))
    print(f"Best constant answer on the reference, {describe_baseline(baseline)}.\n")
    results = []
    for judge, rows in trial.values():
        twice = {r["query_id"] for r in rows if r["identical"] is not None}
        if judge.get("method") == "rubric" and twice != set(reference):
            raise LabelError(
                f"{judge['version']} did not grade the sheet's {SHEET_ROWS} rows twice; nothing was recorded"
            )
        result = prompt_result(judge, rows, reference)
        results.append(result)
        status = "candidate" if result.version in candidates else "failed earlier"
        print(f"{result.version} ({judge['model']}): {status}")
        print(f"  {describe(result)}")
        if not result.stable:
            print("  NOT stable")
        if result.agreed < baseline.agreed:
            print("  below the best constant answer")
        print_shares(result.method, rows)

    chosen = choose(results, candidates)
    record = GateRecord(
        reference_baseline=baseline,
        candidates=list(candidates),
        prompts=results,
        chosen=chosen,
    )
    write_record(record, gate)
    print(f"\nrecorded in {gate}")
    if missing := [c for c in candidates if c not in trial]:
        print(f"Pending: no results yet of {', '.join(missing)}. No judge is chosen.")
        return 0
    if chosen is None:
        print(f"No candidate is stable. {NO_MORE_JUDGES}")
        return 1
    print(
        f"Chosen for the final gate: {chosen}. The reference only chooses; it does not show that the judge is good."
    )
    print(
        f"Do not start the full run yet. Once the reviewer has confirmed the {HUMAN_ROWS} verdicts: "
        "make router-judge-final-gate REVIEWED=yes"
    )
    return 0


def final(pool: Path, trial: Path, human_sheet: Path, seed: int, gate: Path) -> int:
    """The chosen judge against the reviewer's verdicts: once, and no other judge."""
    check_unused(gate)
    record = read_record(gate)
    if record.chosen is None:
        raise GateError("no judge has been chosen by the trial")
    judge, rows = results_of(pool, trial, [record.chosen])[record.chosen]
    check_chosen(judge, record)
    verdicts = sheet_verdicts(human_sheet, seed, rows)
    if len(verdicts) != HUMAN_ROWS:
        raise LabelError(
            f"the final gate needs all {HUMAN_ROWS} verdicts of the reviewer, not {len(verdicts)}; nothing was compared"
        )
    human = human_result(rows, verdicts)
    write_record(record.model_copy(update={"human": human}), gate)
    print(f"{record.chosen}: {describe_human(human)}")
    print(f"recorded in {gate}")
    if not human.passed:
        print(f"{record.chosen} failed the final gate. {NO_MORE_JUDGES}")
        return 1
    print(
        f"{record.chosen} passed. Set `judge_prompt` to it in config/router_labelling.yaml, then run `make router-pool`."
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("action", choices=("export", "human-sheet", "score", "final"))
    parser.add_argument("--trial", type=Path, default=TRIAL_DIR)
    parser.add_argument("--pool", type=Path, default=POOL)
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--sheet", type=Path, default=SHEET)
    parser.add_argument("--human-sheet", type=Path, default=HUMAN_SHEET)
    parser.add_argument("--gate", type=Path, default=GATE)
    parser.add_argument("--versions", nargs="+", help="default: every judge in config")
    parser.add_argument("--candidates", nargs="+", help="default: those in config")
    parser.add_argument(
        "--reviewed",
        action="store_true",
        help="final: the reviewer has confirmed the 50 verdicts",
    )
    args = parser.parse_args(argv)

    try:
        config = load_config(args.config)
        seed = config.trial_sheet_seed
        versions = args.versions or list(config.judges)
        candidates = args.candidates or config.candidates
        if args.action == "final":
            if not args.reviewed:
                raise GateError(
                    f"the reviewer has not confirmed the {HUMAN_ROWS} verdicts (--reviewed); nothing was read"
                )
            return final(
                args.pool, args.trial, args.human_sheet, config.sheet_seed, args.gate
            )
        if args.action == "score":
            # Candidates are judged last; without their results the earlier judges are still recorded.
            there = [
                v
                for v in versions
                if v not in candidates or (args.trial / f"results_{v}.parquet").exists()
            ]
            trial = results_of(args.pool, args.trial, there)
            if not trial:
                raise LabelError(f"no results in {args.trial}")
            return score(trial, candidates, args.sheet, seed, args.gate)
        # The sheets show answers only, and every judge saw the same ones.
        _, rows = results_of(args.pool, args.trial, versions[:1])[versions[0]]
        if args.action == "export":
            out, count, seen = args.sheet, SHEET_ROWS, set(config.shown_pairs)
        else:
            out, count, seed = args.human_sheet, HUMAN_ROWS, config.sheet_seed
            reference = {r["query_id"] for r in read_sheet(args.sheet)}
            seen = set(config.shown_pairs) | reference
        if write_sheet(rows, seed, out, count, seen):
            print(f"wrote {count} blind pairs to {out}")
            print("Fill in `your_verdict` with A, B or TIE for every row.")
        else:
            print(f"kept {out}: it already holds a verdict")
        return 0
    except (ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
