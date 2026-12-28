"""Check the labels made in Colab and store them (add-router-labels).

    uv run python scripts/import_labels.py              # or: make router-import

Reads data/raw/router/router_results.parquet and data/raw/router/parts/. Writes the labels to data/processed/ (test labels
to a sealed file of their own) and every response to data/llm_cache/router/. Labels made by a judge that has not passed both
stages of the trust gate are refused. Nothing about how a test query was judged is printed.
"""

import argparse
import sys
from pathlib import Path

from pydantic import ValidationError

from tokensaver.router.labels import (
    LABELS_FILE,
    TEST_LABELS_FILE,
    import_labels,
)
from tokensaver.router.settings import LabelSettings

GATE = Path("evals/reports/router_judge_gate.json")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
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
        done = import_labels(
            processed / "router_pool.parquet",
            raw / "router_results.parquet",
            raw / "parts",
            settings,
            processed,
            args.data_dir / "llm_cache" / "router",
            args.gate,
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
    return 0


if __name__ == "__main__":
    sys.exit(main())
