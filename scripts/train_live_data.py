"""Train the live-data classifier and save it with its threshold (add-live-data-bypass).

    uv run python scripts/train_live_data.py            # or: make train-live-data

Needs `make data` and `make data-live-synthetic` first: it reads the committed splits, the synthetic queries and the
cached embeddings, and loads no model.
"""

import argparse
import sys
from pathlib import Path

from pydantic import ValidationError

from tokensaver.classifier.intents import DEFAULT_PATH, IntentLabelError
from tokensaver.classifier.model import ModelFileError
from tokensaver.classifier.synthetic import DEFAULT_CATEGORIES, DEFAULT_REVIEW
from tokensaver.classifier.training import TrainingDataError, train
from tokensaver.data.embed import MissingEmbedding
from tokensaver.data.settings import DataSettings

DEFAULT_OUT = Path("models/live_data/classifier.json")
ERRORS = (
    IntentLabelError,
    TrainingDataError,
    MissingEmbedding,
    ModelFileError,
    FileNotFoundError,
    ValueError,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    parser.add_argument("--intents", type=Path, default=DEFAULT_PATH)
    parser.add_argument("--categories", type=Path, default=DEFAULT_CATEGORIES)
    parser.add_argument("--review", type=Path, default=DEFAULT_REVIEW)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args(argv)

    try:
        settings = DataSettings()
    except ValidationError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    try:
        result = train(
            args.data_dir,
            args.intents,
            settings.embedding_model,
            args.categories,
            review_path=args.review,
        )
    except ERRORS as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    result.model.write(args.out)

    metrics = result.model.metrics
    print(f"wrote {args.out}")
    print(
        f"C {result.model.c}, synthetic weight {metrics['synthetic_weight']}, "
        f"threshold {result.model.threshold:.6f} (99% live recall on Bitext validation)"
    )
    for part, v in metrics["validation"].items():
        print(
            f"{part} validation: live recall {v['recall']:.4f}, precision {v['precision']:.4f} "
            f"({v['live']} live, {v['static']} static; {v['static_flagged']} static flagged live; "
            f"part threshold {v['part_threshold']:.6f})"
        )
    print(
        "grid (each setting at its own 99%-recall threshold on Bitext validation; among settings passing every "
        "recall gate, the highest Bitext precision, ties within 0.005 by lower weight):"
    )
    print(
        "  setting            mean AP  threshold  Bitext prec  synth recall  Arena live  gates"
    )
    for name, g in metrics["grid"].items():
        arena = (
            "n/a" if g["arena_live_share"] is None else f"{g['arena_live_share']:.2%}"
        )
        mark = "*" if name == metrics["chosen"] else " "
        gates = "pass" if g["passes_gates"] else "fail"
        print(
            f"{mark} {name:<17} {g['average_precision']['mean']:.4f}   {g['threshold']:.4f}     "
            f"{g['bitext_precision']:.4f}       {g['synthetic_recall']:.4f}        {arena:<10}  {gates}"
        )
    if not metrics["chosen_passes_gates"]:
        print(
            "warning: no setting passes every recall gate on validation; chose the highest synthetic recall"
        )
    misses = metrics["synthetic_validation_misses"]
    print(
        f"synthetic validation live queries missed ({len(misses)}): {', '.join(misses) or 'none'}"
    )
    if result.arena_live_share is not None:
        print(f"Arena validation prompts called live: {result.arena_live_share:.2%}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
