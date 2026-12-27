"""The minimal eval runner (spec eval-runner, add-live-account-context).

    uv run python -m tokensaver.evals.run --suite pr      # make eval-fast

Only the `pr` suite exists: the mocked live-account eval on the dev split, which needs no Ollama,
PostgreSQL or Redis. It writes evals/reports/live_account.md and exits 1 when a gate fails. The other
suites, and verdict import, belong to `add-eval-harness` and exit 2 here without running anything.

The runner never opens the live-account test cases or the recorded test-gate result.
"""

import argparse
import asyncio
import sys
from collections.abc import Sequence
from pathlib import Path

from tokensaver.evals.live_account import (
    REPORT_FILE,
    EchoAccountProvider,
    report_markdown,
    run_dev,
    write_report,
)
from tokensaver.settings import Settings

SUITES = ("pr", "nightly", "final")
NOT_YET = 2
EVAL_ID = "live_answers_state_the_customers_own_facts"


def run_pr(settings: Settings | None = None, report: Path = REPORT_FILE) -> int:
    run = asyncio.run(run_dev(EchoAccountProvider(), settings))
    write_report([report_markdown(run, facts_gate=True)], report)
    failures = run.failures(facts_gate=True)
    status = "FAIL" if failures else "PASS"
    print(
        f"{EVAL_ID}: {status}: {len(run.leak_ids)} leaks, facts correct "
        f"{run.facts_correct} of {len(run.results)} ({run.facts_rate:.0%}) on dev, "
        f"mocked provider, {run.seconds:.1f} s; report {report}"
    )
    for failure in failures:
        print(f"  gate failure: {failure}", file=sys.stderr)
    return 1 if failures else 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run an eval suite.")
    parser.add_argument("--suite", choices=SUITES)
    parser.add_argument("--confirm", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--import-verdicts", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.import_verdicts is not None or args.suite != "pr":
        what = f"suite {args.suite!r}" if args.suite else "verdict import"
        print(
            f"error: the {what} is not implemented yet; it comes with the add-eval-harness "
            "change. Only --suite pr runs today.",
            file=sys.stderr,
        )
        return NOT_YET
    return run_pr()


if __name__ == "__main__":
    sys.exit(main())
