"""Peak-memory limit for each pipeline step, and the step files that record a step as complete.

Each step runs in its own process (`scripts/prepare_datasets.py <step>`), because a process's peak resident size
never goes down: measured in one process, every step would report the largest step's peak.
"""

import json
import os
import resource
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

DEFAULT_LIMIT_BYTES = 2 * 1024**3
STEPS_DIR = Path("data/processed/.steps")


class MemoryLimitExceeded(RuntimeError):
    def __init__(self, step: str, limit: int, peak: int) -> None:
        self.step, self.limit, self.peak = step, limit, peak
        super().__init__(
            f"step {step!r} peaked at {_mib(peak)} MiB, over the memory limit of {_mib(limit)} MiB; "
            "its output is not recorded as complete"
        )


def _mib(n: int) -> str:
    return f"{n / 1024**2:,.1f}"


def peak_bytes(extra: int = 0) -> int:
    """This process's peak resident size in bytes, plus `extra` (memory the OS does not count as resident)."""
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    # macOS reports bytes, Linux kilobytes.
    if sys.platform != "darwin":
        peak *= 1024
    return int(peak) + extra


def check_peak(step: str, limit: int, extra: int = 0) -> int:
    """Return the step's peak, or raise `MemoryLimitExceeded` when it is over `limit`."""
    peak = peak_bytes(extra)
    if peak > limit:
        raise MemoryLimitExceeded(step, limit, peak)
    return peak


def write_json_atomic(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def read_step(steps_dir: Path, step: str) -> dict[str, Any]:
    path = steps_dir / f"{step}.json"
    if not path.exists():
        raise FileNotFoundError(
            f"step {step!r} has not completed: run `scripts/prepare_datasets.py {step}` first"
        )
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return data


def run_step(
    step: str,
    body: Callable[[], dict[str, Any]],
    *,
    steps_dir: Path = STEPS_DIR,
    limit: int = DEFAULT_LIMIT_BYTES,
    extra_memory: Callable[[], int] | None = None,
) -> dict[str, Any]:
    """Run `body`, check the peak, and only then write `<steps_dir>/<step>.json` with the body's record."""
    started = time.monotonic()
    record = body()
    seconds = time.monotonic() - started
    peak = check_peak(step, limit, extra_memory() if extra_memory else 0)
    full = {
        **record,
        "step": step,
        "peak_bytes": peak,
        "limit_bytes": limit,
        "seconds": round(seconds, 1),
    }
    write_json_atomic(steps_dir / f"{step}.json", full)
    return full


def run_step_cli(
    step: str,
    body: Callable[[], dict[str, Any]],
    *,
    steps_dir: Path = STEPS_DIR,
    limit: int = DEFAULT_LIMIT_BYTES,
    extra_memory: Callable[[], int] | None = None,
) -> int:
    """`run_step` for a command line: 0 on success, 1 with the error on stderr when over the limit."""
    try:
        record = run_step(
            step, body, steps_dir=steps_dir, limit=limit, extra_memory=extra_memory
        )
    except MemoryLimitExceeded as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(
        f"{step}: done in {record['seconds']} s, peak {_mib(record['peak_bytes'])} MiB"
    )
    return 0
