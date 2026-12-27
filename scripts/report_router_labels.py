"""Report on the router's train and validation labels (add-router-labels).

    uv run python scripts/report_router_labels.py       # or: make router-label-report

Writes evals/reports/router_labels.md: label shares, position bias and agreement with the reviewer's verdicts.
"""

import argparse
import sys
from pathlib import Path

from tokensaver.router.labels import build_report
from tokensaver.router.settings import DEFAULT_CONFIG, load_config

SHEET = Path("evals/datasets/router_human_labels.csv")
REPORT = Path("evals/reports/router_labels.md")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--sheet", type=Path, default=SHEET)
    parser.add_argument("--out", type=Path, default=REPORT)
    args = parser.parse_args(argv)
    try:
        seed = load_config(args.config).sheet_seed
        report = build_report(args.data_dir / "processed", args.sheet, seed)
    except (ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(report, encoding="utf-8")
    print(report)
    return 0


if __name__ == "__main__":
    sys.exit(main())
