"""Export the 2,000 queries that Colab answers and judges (add-router-labels).

    uv run python scripts/export_router_pool.py         # or: make router-pool

Needs `make data` and a running Ollama with SMALL_MODEL and LARGE_MODEL pulled: only their digests are read, no model is
loaded. Writes data/processed/router_pool.parquet.
"""

import argparse
import sys
from pathlib import Path

from pydantic import ValidationError

from tokensaver.data.embed import MissingEmbedding
from tokensaver.data.revisions import sha256_file
from tokensaver.router.labels import read_sheet
from tokensaver.router.pool import SPLITS, count_by, export, read_ollama
from tokensaver.router.settings import DEFAULT_CONFIG, LabelSettings, load_config

TRIAL_SHEET = Path("evals/datasets/router_judge_trial.csv")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--out", type=Path)
    parser.add_argument(
        "--trial-sheet",
        type=Path,
        default=TRIAL_SHEET,
        help="its rows are graded twice by the rubric judge",
    )
    args = parser.parse_args(argv)
    out = args.out or args.data_dir / "processed" / "router_pool.parquet"

    try:
        settings = LabelSettings()
    except ValidationError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    try:
        config = load_config(args.config)
        ollama = read_ollama(settings.ollama_base_url)
        repeat = (
            [r["query_id"] for r in read_sheet(args.trial_sheet)]
            if args.trial_sheet.exists()
            else []
        )
        pool = export(args.data_dir, settings, config, ollama, out, repeat_rows=repeat)
    except (ValueError, MissingEmbedding, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    print(f"wrote {len(pool.rows)} rows to {out} (sha256 {sha256_file(out)})")
    for model in (settings.small_model, settings.large_model):
        print(f"{model}: digest {ollama.digests[model]} (Ollama {ollama.version})")
    print("split       source   rows   live")
    live = count_by((r for r in pool.rows if r["live"]), "split", "source")
    for (split, source), n in sorted(
        count_by(pool.rows, "split", "source").items(),
        key=lambda item: (SPLITS.index(item[0][0]), item[0][1]),
    ):
        print(f"{split:<11} {source:<7} {n:>5}  {live[(split, source)]:>5}")
    print(
        "left out, answered by the gateway itself: "
        + ", ".join(f"{s} {pool.fixed_answers[s]}" for s in SPLITS)
    )
    intents = count_by(
        (r for r in pool.rows if r["source"] == "bitext"), "intent", "split"
    )
    print("Bitext intent (train / validation / test):")
    for name in sorted({intent for intent, _ in intents}):
        print(f"  {name:<26}" + " / ".join(str(intents[(name, s)]) for s in SPLITS))
    return 0


if __name__ == "__main__":
    sys.exit(main())
