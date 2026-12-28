"""Fakes for add-router-labels: a small pool, and models that answer by rule."""

import json
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from scripts import judge_and_label as jl
from tokensaver.router.judging import CHECKS
from tokensaver.router.pool import Pool, write_pool

SETTINGS: dict[str, Any] = {
    "small": {"model": "test:small", "digest": "a" * 64},
    "large": {"model": "test:large", "digest": "b" * 64},
    "ollama_version": "0.40.22",
    "answer_params": {"temperature": 0, "seed": 42, "max_tokens": 256},
    "judge": {
        "version": "v1",
        "model": "test/judge",
        "revision": "c" * 40,
        "system_prompt": "Compare two answers.",
        "user_prompt": "{conversation}\n<a>{answer_a}</a>\n<b>{answer_b}</b>",
        "params": {"temperature": 0, "max_tokens": 5},
    },
    "other_judges": {
        "v2": {
            "version": "v2",
            "model": "test/judge",
            "revision": "c" * 40,
            "system_prompt": "Compare two answers. A tie is a normal answer.",
            "user_prompt": "{conversation}\n[a]{answer_a}[/a]\n[b]{answer_b}[/b]",
            "params": {"temperature": 0, "max_tokens": 5},
        },
        "rubric": {
            "version": "rubric",
            "method": "rubric",
            "model": "test/judge",
            "revision": "c" * 40,
            "system_prompt": "Grade one answer.",
            "reference_prompt": "<reference>{reference}</reference>",
            "user_prompt": "{conversation}\n{reference}<answer>{answer}</answer>",
            "params": {"temperature": 0, "max_tokens": 40, "repetition_penalty": 1.0},
        },
        "probabilities": {
            "version": "probabilities",
            "method": "probabilities",
            "margin": 0.5,
            "model": "test/judge",
            "revision": "c" * 40,
            "system_prompt": "Compare two answers.",
            "user_prompt": "{conversation}\n<a>{answer_a}</a>\n<b>{answer_b}</b>",
            "params": {"temperature": 0, "max_tokens": 1, "read": ["A", "B", "TIE"]},
        },
    },
    # The 120-row trial's reference rows, as `blind_rows` draws them; set by the tests that need them.
    "repeat_rows": [],
    "pool_seed": 42,
    "order_seed": 43,
    "built_from": {},
}

type Judge = Callable[[str], str]  # the judge's whole user prompt -> its reply


def pool_rows(
    n: int, split: Callable[[int], str] = lambda i: "train"
) -> list[dict[str, Any]]:
    return [
        {
            "query_id": f"q-{i:04d}",
            "split": split(i),
            "source": "arena" if i % 3 == 0 else "bitext",
            "intent": None if i % 3 == 0 else "review",
            "cluster_id": f"q-{i:04d}",
            "live": i % 2 == 0,
            "messages": json.dumps([{"role": "user", "content": f"question {i:04d}"}]),
            "reference": None if i % 3 == 0 else f"reference {i:04d}",
        }
        for i in range(n)
    ]


def make_pool(
    path: Path, rows: list[dict[str, Any]], settings: Mapping[str, Any] = SETTINGS
) -> Path:
    write_pool(Pool(rows), settings, path)
    return path


class FakeGenerator:
    batch_size = 1

    def __init__(self, backend: "FakeBackend", model: str, version: str) -> None:
        self.backend, self.model, self.version = backend, model, version

    def generate(
        self, prompts: Sequence[jl.Messages], params: Mapping[str, Any]
    ) -> list[jl.Reply]:
        out = []
        for messages in prompts:
            if self.backend.stop_after == len(self.backend.prompts):
                raise KeyboardInterrupt  # the session is gone: nothing more runs, not even `finally`
            self.backend.prompts.append((self.model, messages))
            text = messages[-1]["content"]
            if self.model == "test/judge":
                out.append(jl.Reply(self.backend.judge_reply(text), 50, 1))
            else:
                size = self.model.removeprefix("test:")
                out.append(
                    jl.Reply(
                        f"{size} answer to {text}", 10, 20 if size == "small" else 30
                    )
                )
        return out


class FakeBackend:
    def __init__(
        self, judge: Judge = lambda prompt: "TIE", stop_after: int | None = None
    ) -> None:
        self.judge_reply = judge
        self.stop_after = stop_after
        self.prompts: list[tuple[str, jl.Messages]] = []
        self.started: list[str] = []

    def answerer(self, model: str) -> FakeGenerator:
        self.started.append(model)
        size = model.removeprefix("test:")
        return FakeGenerator(self, model, SETTINGS[size]["digest"])

    def judge(self, model: str, revision: str) -> FakeGenerator:
        self.started.append(model)
        return FakeGenerator(self, model, revision)


def prefer(size: str) -> Judge:
    """A judge that always finds the answer of `size` better, wherever it is shown."""

    def judge(prompt: str) -> str:
        for opener in ("<a>", "[a]"):  # either judge prompt
            if f"{opener}{size} answer" in prompt:
                return "A"
        return "B"

    return judge


def grade(**failed: bool) -> str:
    """A rubric reply that passes every check except the named ones."""
    return "\n".join(
        f"{check}: {'fail' if failed.get(check) else 'pass'}" for check in CHECKS
    )


def fails(size: str, *checks: str) -> Judge:
    """A rubric judge that fails the answers of `size` on `checks` and passes everything else."""

    def judge(prompt: str) -> str:
        bad = f"<answer>{size} answer" in prompt
        return grade(**dict.fromkeys(checks, bad))

    return judge


def leans(size: str, first: float = 0.0) -> Judge:
    """A probabilities judge: 0.9 for the answer of `size`, less `first`, which goes to answer A."""

    def judge(prompt: str) -> str:
        chances = {"A": 0.05 + first, "B": 0.05, "TIE": 0.0}
        chances["A" if f"<a>{size} answer" in prompt else "B"] += 0.9 - first
        return json.dumps(chances)

    return judge
