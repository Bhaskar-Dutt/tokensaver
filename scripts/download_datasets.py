"""Download Arena and GLUE QQP at pinned revisions: `scripts/download_datasets.py arena|qqp`.

Fetches exact files at a commit (no `load_dataset`, so no second Arrow copy and no full parse of the 184 MB
Arena CSV) into `data/raw/<source>/`, and writes `data/raw/<source>/REVISION` (JSON): dataset id, full commit
hash, licence from the dataset card, total rows, and per file its rows, bytes and SHA-256.

A rerun downloads the commit recorded in `REVISION`; pass `--revision <sha>` to take another one.
`data/raw/` is ignored by git.
"""

import argparse
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from tokensaver.data.revisions import (
    fetch_files,
    resolve,
    revision_to_fetch,
    sha256_file,
    write_revision,
)


def count_csv_rows(path: Path) -> int:
    """Rows of a CSV whose quoted fields may hold newlines, counted in chunks (never the whole file in memory)."""
    import pandas as pd

    return sum(len(chunk) for chunk in pd.read_csv(path, usecols=[0], chunksize=50_000))


def count_parquet_rows(path: Path) -> int:
    import pyarrow.parquet as pq

    return int(pq.ParquetFile(path).metadata.num_rows)


SOURCES: dict[str, dict[str, Any]] = {
    "arena": {
        "dataset": "lmarena-ai/arena-human-preference-55k",
        "files": ["train.csv"],
        "count": count_csv_rows,
    },
    "qqp": {
        "dataset": "nyu-mll/glue",
        "files": [
            "qqp/train-00000-of-00001.parquet",
            "qqp/validation-00000-of-00001.parquet",
        ],
        "count": count_parquet_rows,
    },
}


def download(source: str, out_dir: Path, revision: str | None) -> dict[str, Any]:
    spec = SOURCES[source]
    sha, license_id = resolve(spec["dataset"], revision_to_fetch(out_dir, revision))
    paths = fetch_files(spec["dataset"], sha, spec["files"], out_dir)
    count: Callable[[Path], int] = spec["count"]
    files: dict[str, dict[str, Any]] = {
        name: {
            "rows": count(path),
            "bytes": path.stat().st_size,
            "sha256": sha256_file(path),
        }
        for name, path in zip(spec["files"], paths, strict=True)
    }
    record = {
        "dataset": spec["dataset"],
        "revision": sha,
        "license": license_id,
        "rows": sum(f["rows"] for f in files.values()),
        "files": files,
    }
    write_revision(out_dir, record)
    return record


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__.splitlines()[0] if __doc__ else None
    )
    parser.add_argument("source", choices=sorted(SOURCES))
    parser.add_argument(
        "--out", type=Path, default=None, help="default: data/raw/<source>"
    )
    parser.add_argument(
        "--revision",
        default=None,
        help="a commit hash; default: the pinned one, else the newest",
    )
    args = parser.parse_args(argv)
    out = args.out or Path("data/raw") / args.source
    record = download(args.source, out, args.revision)
    per_file = ", ".join(
        f"{name}: {f['rows']} rows" for name, f in record["files"].items()
    )
    print(
        f"{record['dataset']} at {record['revision']} (licence {record['license']}): {per_file} -> {out}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
