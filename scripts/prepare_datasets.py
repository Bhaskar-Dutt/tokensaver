"""Prepare the datasets and build leakage-safe splits, one step per process: `make data`.

    prepare   data/raw/{bitext,arena,qqp} -> data/processed/{bitext_queries,arena_queries,arena_chats,qqp_pairs}.parquet
    embed     prepared queries and QQP questions -> data/processed/embeddings/ (cached by text)
    split     prepared data + embeddings -> split files; data/splits/manifest.parquet and data/README.md only
              when no manifest exists (an existing manifest decides the splits)

Each step measures its peak memory and fails over `--max-memory-mb` (default 2048) without recording itself as
complete in data/processed/.steps/<step>.json.
"""

import argparse
import sys
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from tokensaver.data import card, embed, leakage, pipeline, split_step, splits
from tokensaver.data.memory import DEFAULT_LIMIT_BYTES, run_step_cli
from tokensaver.data.settings import DataSettings

# A failed check: report it, write nothing, and do not record the step as complete.
SPLIT_ERRORS = (
    split_step.ManifestMismatch,
    split_step.InputsChanged,
    leakage.LeakError,
    splits.SplitToleranceError,
    splits.ReplayQuotaError,
    card.CardError,
    embed.MissingEmbedding,
    FileNotFoundError,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__.splitlines()[0] if __doc__ else None
    )
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    parser.add_argument("--seed", type=int, default=pipeline.DEFAULT_SEED)
    parser.add_argument(
        "--max-memory-mb",
        type=int,
        default=DEFAULT_LIMIT_BYTES // 1024**2,
        help="peak memory limit per step",
    )
    steps = parser.add_subparsers(dest="step", required=True)
    steps.add_parser("prepare", help="write the prepared datasets")
    steps.add_parser("embed", help="embed every text not yet cached")
    split_parser = steps.add_parser(
        "split", help="build the splits, or take them from the committed manifest"
    )
    split_parser.add_argument(
        "--verify-rebuild",
        action="store_true",
        help="with a manifest: also rebuild in memory and fail on any difference",
    )
    args = parser.parse_args(argv)

    paths = pipeline.Paths(args.data_dir)
    limit = args.max_memory_mb * 1024**2
    if args.step == "prepare":
        return run_step_cli(
            "prepare",
            lambda: pipeline.prepare(paths, args.seed),
            steps_dir=paths.steps,
            limit=limit,
        )
    if args.step == "embed":
        try:
            settings = DataSettings()  # type: ignore[call-arg]
        except ValidationError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        mps = _MpsMemory()
        return run_step_cli(
            "embed",
            lambda: mps.watch(pipeline.embed(paths, settings)),
            steps_dir=paths.steps,
            limit=limit,
            extra_memory=mps.peak,
        )
    if args.step == "split":
        try:
            settings = DataSettings()  # type: ignore[call-arg]
        except ValidationError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        try:
            return run_step_cli(
                "split",
                lambda: split_step.split(
                    paths, args.seed, settings, verify_rebuild=args.verify_rebuild
                ),
                steps_dir=paths.steps,
                limit=limit,
            )
        except SPLIT_ERRORS as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
    raise AssertionError(args.step)


class _MpsMemory:
    """The mps memory the embed step reported, added to its resident peak for the limit check."""

    def __init__(self) -> None:
        self.bytes = 0

    def watch(self, record: dict[str, Any]) -> dict[str, Any]:
        self.bytes = int(record.get("mps_bytes", 0))
        return record

    def peak(self) -> int:
        return self.bytes


if __name__ == "__main__":
    sys.exit(main())
