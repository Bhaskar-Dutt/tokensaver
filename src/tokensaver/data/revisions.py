"""Pinned dataset downloads: the commit to fetch, the licence, and the `REVISION` file.

Rule for every downloader: when `data/raw/<source>/REVISION` exists and no `--revision` is given, download the
commit it records, never the newest one. A new commit is only taken when asked for by name.
"""

import hashlib
import json
from pathlib import Path
from typing import Any

from huggingface_hub import HfApi, hf_hub_download

from tokensaver.data.memory import write_json_atomic

REVISION_FILE = "REVISION"


def recorded_revision(out_dir: Path) -> str | None:
    path = out_dir / REVISION_FILE
    if not path.exists():
        return None
    sha = json.loads(path.read_text(encoding="utf-8")).get("revision")
    return str(sha) if sha else None


def revision_to_fetch(out_dir: Path, requested: str | None) -> str | None:
    """The commit to download: the one asked for, else the one already pinned, else None (the newest)."""
    return requested or recorded_revision(out_dir)


def resolve(dataset_id: str, revision: str | None) -> tuple[str, str | None]:
    """The full commit hash and the licence from the dataset card, at `revision` (None: the newest commit)."""
    info = HfApi().dataset_info(dataset_id, revision=revision)
    sha = info.sha
    if not sha:
        raise RuntimeError(f"the Hub returned no commit hash for {dataset_id}")
    card = info.card_data
    license_id = card.get("license") if card is not None else None
    if isinstance(license_id, list):
        license_id = ",".join(str(item) for item in license_id)
    return sha, (str(license_id) if license_id is not None else None)


def sha256_file(path: Path, chunk: int = 1 << 20) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        while block := f.read(chunk):
            digest.update(block)
    return digest.hexdigest()


def fetch_files(
    dataset_id: str, sha: str, files: list[str], out_dir: Path
) -> list[Path]:
    """Download exactly `files` at commit `sha` into `out_dir` (keeping their paths in the repository)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    return [
        Path(
            hf_hub_download(
                dataset_id, name, repo_type="dataset", revision=sha, local_dir=out_dir
            )
        )
        for name in files
    ]


def write_revision(out_dir: Path, record: dict[str, Any]) -> None:
    write_json_atomic(out_dir / REVISION_FILE, record)
