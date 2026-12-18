"""Per-intent digests of the Bitext answers, and the evidence file for the facts check.

Reads the Parquet file named in `data/raw/bitext/REVISION` and writes:
- `data/raw/bitext/digests/<intent>.md`: what the knowledge-bundle concepts are written from. Each
  digest has the intent's category and row count, the most frequent answer openings, a fixed-seed
  sample of answers, and every placeholder and number the answers use, with how many answers use it.
  Digests are working material: they stay in `data/raw/` (ignored by git) and can be rebuilt.
- `tests/fixtures/bitext_evidence.json` (committed): for each intent, every number and placeholder
  that appears in any of its answers, with the dataset revision. The bundle tests check the
  concepts against it without needing the dataset.

Run: `uv run python scripts/bitext_digest.py` after `make data-bitext`.
"""

import argparse
import json
import random
import sys
from collections import Counter
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from tokensaver.okf.facts import numbers_in, placeholders_in

DEFAULT_RAW = Path("data/raw/bitext")
DEFAULT_EVIDENCE = Path("tests/fixtures/bitext_evidence.json")
SAMPLE_SIZE = 12
OPENINGS = 5
OPENING_WORDS = 8
SEED = 42

Row = Mapping[str, Any]


def _opening(answer: str) -> str:
    return " ".join(answer.lower().split()[:OPENING_WORDS])


def _counted(values_per_answer: Iterable[set[str]]) -> Counter[str]:
    counts: Counter[str] = Counter()
    for values in values_per_answer:
        counts.update(values)
    return counts


def _number_key(value: str) -> tuple[float, str]:
    return (float(value), value)


def build_digest(rows: Iterable[Row], intent: str, seed: int = SEED) -> str:
    """A Markdown digest of one intent's answers. The same rows and seed give the same digest."""
    selected = [row for row in rows if row["intent"] == intent]
    if not selected:
        raise ValueError(f"no rows for intent {intent!r}")
    answers = [str(row["response"]) for row in selected]
    categories = sorted({str(row["category"]) for row in selected})
    placeholders = _counted(placeholders_in(answer) for answer in answers)
    numbers = _counted(numbers_in(answer) for answer in answers)
    openings = Counter(_opening(answer) for answer in answers).most_common(OPENINGS)
    sample = random.Random(seed).sample(
        range(len(answers)), min(SAMPLE_SIZE, len(answers))
    )

    lines = [
        f"# Digest: {intent}",
        "",
        f"- Category: {', '.join(categories)}",
        f"- Answers: {len(answers)}",
        "",
        "## Most frequent openings",
        "",
        *[f"- ({count}) {text}" for text, count in openings],
        "",
        "## Placeholders (answers using each)",
        "",
        *(
            [f"- `{name}`: {count}" for name, count in sorted(placeholders.items())]
            or ["- none"]
        ),
        "",
        "## Numbers (answers stating each)",
        "",
        *(
            [
                f"- {value}: {numbers[value]}"
                for value in sorted(numbers, key=_number_key)
            ]
            or ["- none"]
        ),
        "",
        f"## Sample answers (seed {seed})",
        "",
    ]
    for position, index in enumerate(sample, start=1):
        lines += [f"### {position}", "", answers[index].strip(), ""]
    return "\n".join(lines)


def build_evidence(rows: Iterable[Row], dataset: str, revision: str) -> dict[str, Any]:
    """Every number and placeholder in each intent's answers: all answers, not a sample."""
    numbers: dict[str, set[str]] = {}
    placeholders: dict[str, set[str]] = {}
    for row in rows:
        intent = str(row["intent"])
        answer = str(row["response"])
        numbers.setdefault(intent, set()).update(numbers_in(answer))
        placeholders.setdefault(intent, set()).update(placeholders_in(answer))
    return {
        "dataset": dataset,
        "revision": revision,
        "intents": {
            intent: {
                "numbers": sorted(numbers[intent], key=_number_key),
                "placeholders": sorted(placeholders[intent]),
            }
            for intent in sorted(numbers)
        },
    }


def _read_rows(parquet: Path) -> list[dict[str, Any]]:
    import pyarrow.parquet as pq

    table = pq.read_table(parquet, columns=["intent", "category", "response"])
    rows: list[dict[str, Any]] = table.to_pylist()
    return rows


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Write the Bitext digests and the evidence file."
    )
    parser.add_argument("--raw", type=Path, default=DEFAULT_RAW)
    parser.add_argument("--evidence", type=Path, default=DEFAULT_EVIDENCE)
    args = parser.parse_args(argv)

    record = json.loads((args.raw / "REVISION").read_text(encoding="utf-8"))
    rows = _read_rows(args.raw / record["parquet"])
    digests = args.raw / "digests"
    digests.mkdir(parents=True, exist_ok=True)
    for intent in record["intents"]:
        (digests / f"{intent}.md").write_text(
            build_digest(rows, intent), encoding="utf-8"
        )

    evidence = build_evidence(rows, record["dataset"], record["revision"])
    args.evidence.parent.mkdir(parents=True, exist_ok=True)
    args.evidence.write_text(
        json.dumps(evidence, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(
        f"{len(record['intents'])} digests in {digests}; evidence for {len(evidence['intents'])} intents in {args.evidence}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
