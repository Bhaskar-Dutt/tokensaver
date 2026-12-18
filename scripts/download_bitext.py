"""Download the Bitext customer support dataset at a pinned revision: `make data-bitext`.

Looks up the dataset's current commit on the Hugging Face Hub, loads the train split at exactly
that commit with the `datasets` library, and writes:
- `data/raw/bitext/bitext-<sha[:12]>.parquet`: the rows;
- `data/raw/bitext/REVISION`: JSON with the dataset id, the full commit hash, the row count, the
  sorted intent and category names, and the licence from the dataset card.

`data/raw/` is ignored by git. Running the script again at the same commit rewrites the same files.
Pass `--revision <sha>` to download a specific commit instead of the current one.
"""

import argparse
import json
import sys
from pathlib import Path
from typing import Any

DATASET_ID = "bitext/Bitext-customer-support-llm-chatbot-training-dataset"
DEFAULT_OUT = Path("data/raw/bitext")


def revision_record(
    dataset_id: str, sha: str, license_id: str | None, rows: list[dict[str, Any]]
) -> dict[str, Any]:
    """Describe a downloaded revision: what later steps need to check they read the same data."""
    return {
        "dataset": dataset_id,
        "revision": sha,
        "rows": len(rows),
        "intents": sorted({str(row["intent"]) for row in rows}),
        "categories": sorted({str(row["category"]) for row in rows}),
        "license": license_id,
    }


def download(dataset_id: str, out_dir: Path, revision: str | None) -> dict[str, Any]:
    from datasets import load_dataset
    from huggingface_hub import HfApi

    info = HfApi().dataset_info(dataset_id, revision=revision)
    sha = info.sha
    if not sha:
        raise RuntimeError(f"the Hub returned no commit hash for {dataset_id}")
    card = info.card_data
    license_id = card.get("license") if card is not None else None
    if isinstance(license_id, list):
        license_id = ",".join(str(item) for item in license_id)

    split = load_dataset(dataset_id, revision=sha, split="train")
    out_dir.mkdir(parents=True, exist_ok=True)
    parquet = out_dir / f"bitext-{sha[:12]}.parquet"
    split.to_parquet(str(parquet))

    columns = split.select_columns(["intent", "category"]).to_list()
    record = revision_record(dataset_id, sha, license_id, columns)
    record["parquet"] = parquet.name
    (out_dir / "REVISION").write_text(
        json.dumps(record, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return record


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__.splitlines()[0] if __doc__ else None
    )
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument(
        "--revision", default=None, help="a commit hash; default: the current commit"
    )
    args = parser.parse_args(argv)
    record = download(DATASET_ID, args.out, args.revision)
    print(
        f"{record['dataset']} at {record['revision']}: {record['rows']} rows, "
        f"{len(record['intents'])} intents in {len(record['categories'])} categories, "
        f"licence {record['license']} -> {args.out / record['parquet']}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
