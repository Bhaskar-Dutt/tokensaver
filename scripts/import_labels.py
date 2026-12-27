"""Check the labels made in Colab and store them (add-router-labels).

    uv run python scripts/import_labels.py              # or: make router-import

Reads data/raw/router/router_results.parquet and data/raw/router/parts/. Writes the labels to data/processed/ (test labels
to a sealed file of their own), every response to data/llm_cache/router/, and the reviewer's blind sheet unless it already
holds a verdict. Labels made with a judge prompt that has not passed the trust gate are refused. Nothing about how a test query was judged is printed.
"""

import argparse
import sys
from pathlib import Path

from pydantic import ValidationError

from tokensaver.router.labels import (
    LABELS_FILE,
    TEST_LABELS_FILE,
    import_labels,
    read_sheet,
)
from tokensaver.router.settings import DEFAULT_CONFIG, LabelSettings, load_config

SHEET = Path("evals/datasets/router_human_labels.csv")
GATE = Path("evals/reports/router_judge_gate.json")
TRIAL_SHEET = Path("evals/datasets/router_judge_trial.csv")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--sheet", type=Path, default=SHEET)
    parser.add_argument(
        "--trial-sheet",
        type=Path,
        default=TRIAL_SHEET,
        help="rows the reviewer judged when the judge prompts were compared; they are left out of --sheet",
    )
    parser.add_argument(
        "--gate",
        type=Path,
        default=GATE,
        help="the trust gate's record of the judge prompts",
    )
    args = parser.parse_args(argv)
    raw = args.data_dir / "raw" / "router"
    processed = args.data_dir / "processed"

    try:
        settings = LabelSettings()
    except ValidationError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    try:
        config = load_config(args.config)
        # Rows the reviewer has already seen, with the model names or in the prompt trial, are not judged again.
        seen = set(config.shown_pairs)
        if args.trial_sheet.exists():
            seen |= {r["query_id"] for r in read_sheet(args.trial_sheet)}
        done = import_labels(
            processed / "router_pool.parquet",
            raw / "router_results.parquet",
            raw / "parts",
            settings,
            processed,
            args.data_dir / "llm_cache" / "router",
            args.sheet,
            config.sheet_seed,
            args.gate,
            seen,
        )
    except (ValueError, OSError) as exc:
        print(f"error: {exc}; nothing was imported", file=sys.stderr)
        return 1
    print(
        f"wrote {done.tuning_rows} train and validation labels to {processed / LABELS_FILE} "
        f"({done.tuning_invalid} invalid rows left out)"
    )
    print(f"wrote the sealed test labels to {processed / TEST_LABELS_FILE}")
    print(f"response cache: {done.cached_responses} responses")
    if done.sheet_written:
        print(
            f"wrote {args.sheet}: the reviewer fills in `your_verdict` with A, B or TIE"
        )
    else:
        print(f"kept {args.sheet}: it already holds a verdict")
    return 0


if __name__ == "__main__":
    sys.exit(main())
