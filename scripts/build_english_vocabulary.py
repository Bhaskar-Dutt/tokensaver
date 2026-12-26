"""Build the English vocabulary of the non-English rule (add-live-data-bypass, design decision 14).

    uv run python scripts/build_english_vocabulary.py      # or: make data-live-vocabulary

Needs `make data`. Reads only `queries_train.parquet` (checked against the committed manifest) and writes to
`models/live_data/english_vocabulary.json` every word of its Bitext rows, plus the words found in 20 or more of its
Arena rows that langdetect calls English. The same splits give the same file. Takes about a minute (langdetect on
36,000 Arena prompts).
"""

import argparse
import sys
from pathlib import Path

from tokensaver.classifier.training import TrainingDataError, build_vocabulary
from tokensaver.classifier.vocabulary import DEFAULT_PATH, VocabularyFileError


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    parser.add_argument("--out", type=Path, default=DEFAULT_PATH)
    args = parser.parse_args(argv)
    try:
        vocabulary = build_vocabulary(args.data_dir)
    except (TrainingDataError, VocabularyFileError, FileNotFoundError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    vocabulary.write(args.out)
    print(f"wrote {args.out}: {len(vocabulary.words)} words; {vocabulary.built_from}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
