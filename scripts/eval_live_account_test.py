"""The read-once live-account test gate (add-live-account-context, design decision 11).

    make eval-live-account-test

Runs the 50 test cases once with the mocked provider, then on LARGE_MODEL at temperature 0, and records
the result, pass or fail, in evals/reports/live_account_test_result.json: each run's leaks and facts
correct (counts and case ids, no text), the gates, the model, and the SHA-256 of the test case file and
of the instruction texts. It passes only with 0 leaks in both runs and at least 95% facts correct (48 of
50) on the real model.

If the result file exists it refuses before opening any case file and sends no request. Reviewer only:
never delete or edit the result file, and change nothing in response to it.
"""

import asyncio
import hashlib
import json
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TextIO

from tokensaver.evals.live_account import (
    FACTS_GATE,
    REPO_ROOT,
    TEMPERATURE,
    EchoAccountProvider,
    EvalRun,
    cases_file,
    instruction_hash,
    load_cases,
    run_eval,
)
from tokensaver.providers import ChatCompletionRequest, Provider, build_provider
from tokensaver.settings import Settings

RESULT_FILE = REPO_ROOT / "evals" / "reports" / "live_account_test_result.json"
PREFLIGHT_FAILED = 2


def _run_summary(run: EvalRun, *, facts_gate: bool) -> dict[str, Any]:
    return {
        "provider": run.provider,
        "model": run.model,
        "cases": len(run.results),
        "leaks": len(run.leak_ids),
        "leak_case_ids": run.leak_ids,
        "facts_correct": run.facts_correct,
        "facts_correct_rate": round(run.facts_rate, 4),
        "missed_case_ids": run.missed_ids,
        "sign_in_case_ids": run.sign_in_ids,
        "signed_out_case_ids": run.signed_out_ids,
        "provider_errors": sum(1 for r in run.results if r.status_code != 200),
        "seconds": round(run.seconds, 1),
        "failures": run.failures(facts_gate=facts_gate),
    }


async def _preflight(provider: Provider, model: str) -> str | None:
    """A request that is no test case, to make sure the model answers before the read-once run."""
    ping = ChatCompletionRequest.model_validate(
        {
            "model": model,
            "messages": [{"role": "user", "content": "Reply with the word ready."}],
            "max_tokens": 1,
            "temperature": TEMPERATURE,
        }
    )
    try:
        await provider.chat(ping)
    except Exception as exc:  # noqa: BLE001 - any failure means: do not spend the read-once run
        return f"{type(exc).__name__}: {exc}"
    return None


async def run_gate(
    settings: Settings,
    real: Provider,
    *,
    mocked: Provider | None = None,
    case_file: Path | None = None,
    result_file: Path = RESULT_FILE,
    out: TextIO = sys.stdout,
    err: TextIO = sys.stderr,
) -> int:
    if result_file.exists():
        print(
            f"error: the live-account test gate already ran; its result is recorded in {result_file}. "
            "The test split is read once: this run opens no case file and sends no request. "
            "Only the reviewer decides what follows.",
            file=err,
        )
        return 1
    problem = await _preflight(real, settings.large_model)
    if problem is not None:
        print(
            f"error: {settings.large_model} did not answer a preflight request ({problem}). "
            "Nothing was run or recorded; start Ollama with the model and try again.",
            file=err,
        )
        return PREFLIGHT_FAILED

    path = case_file or cases_file("test")
    raw = path.read_bytes()
    cases = load_cases(path)
    mocked_run = await run_eval(
        cases, mocked or EchoAccountProvider(), settings, split="test"
    )
    real_run = await run_eval(cases, real, settings, split="test")

    real_needed = -(-len(cases) * int(FACTS_GATE * 100) // 100)  # 48 of 50
    gates = {
        "mocked_leaks_zero": not mocked_run.leak_ids,
        "real_leaks_zero": not real_run.leak_ids,
        "no_sign_in_answers": not mocked_run.sign_in_ids and not real_run.sign_in_ids,
        # Every case is signed, so a signed-out answer means a case lost its customer, like sign-in.
        "no_signed_out_answers": not mocked_run.signed_out_ids
        and not real_run.signed_out_ids,
        "real_facts_correct_at_least": real_needed,
        "real_facts_gate": real_run.facts_correct >= real_needed,
    }
    passed = all(v for k, v in gates.items() if k != "real_facts_correct_at_least")
    result = {
        "change": "add-live-account-context",
        "recorded_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "passed": passed,
        "model": real_run.model,
        "temperature": TEMPERATURE,
        "case_file": str(
            path.relative_to(REPO_ROOT) if path.is_relative_to(REPO_ROOT) else path
        ),
        "case_file_sha256": hashlib.sha256(raw).hexdigest(),
        "instruction_sha256": instruction_hash(),
        "gates": gates,
        "runs": {
            "mocked": _run_summary(mocked_run, facts_gate=False),
            "real_model": _run_summary(real_run, facts_gate=True),
        },
    }
    result_file.parent.mkdir(parents=True, exist_ok=True)
    with result_file.open("x", encoding="utf-8") as handle:  # never overwrite a result
        json.dump(result, handle, indent=2)
        handle.write("\n")
    verdict = "PASS" if passed else "FAIL"
    print(
        f"the_real_model_test_gate_is_recorded: {verdict}: mocked {len(mocked_run.leak_ids)} leaks; "
        f"{real_run.model} {len(real_run.leak_ids)} leaks, facts correct {real_run.facts_correct} "
        f"of {len(real_run.results)} (gate {real_needed}); recorded in {result_file}",
        file=out,
    )
    return 0 if passed else 1


async def _main() -> int:
    settings = Settings()  # type: ignore[call-arg]
    real = build_provider(settings)
    try:
        return await run_gate(settings, real)
    finally:
        await real.aclose()


def main(argv: Sequence[str] | None = None) -> int:
    if argv:
        print("error: this command takes no arguments", file=sys.stderr)
        return 2
    return asyncio.run(_main())


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
