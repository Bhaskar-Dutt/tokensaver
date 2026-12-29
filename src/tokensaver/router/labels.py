"""Checking and storing the labels that come back from Colab, and reporting on them (add-router-labels).

Labels are derived here, and only here, from the raw verdicts and the answer order, so a changed label rule needs no new
Colab run. Test labels go to a file of their
own; nothing here prints or summarises them, and `build_report` never opens that file.
"""

import csv
import hashlib
import json
import os
import re
from collections import Counter
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq

from tokensaver.data.pipeline import write_parquet_atomic
from tokensaver.data.revisions import sha256_file
from tokensaver.router.gate import (
    HUMAN_ROWS,
    REVIEWER_AGREEMENT,
    check_gate,
    cohen_kappa,
)
from tokensaver.router.judging import (
    CHECKS,
    read_grade,
    read_judgement,
    verdict_winner,
)
from tokensaver.router.pool import read_settings
from tokensaver.router.settings import LabelSettings

LABELS_FILE = "router_labels.parquet"
TEST_LABELS_FILE = "router_labels_test.parquet"
CACHE_FILE = "responses.parquet"
RESULTS_METADATA = b"router_results"
LABELS_METADATA = b"router_labels"
MAX_INVALID_SHARE = 0.05
TUNING_SPLITS = ("train", "validation")
SHEET_COLUMNS = ["query_id", "prompt", "answer_a", "answer_b", "your_verdict"]

TEXT, INTEGER, BOOLEAN = pa.string(), pa.int64(), pa.bool_()
RESULT_COLUMNS: dict[str, pa.DataType] = {
    "query_id": TEXT,
    "small_answer": TEXT,
    "large_answer": TEXT,
    "small_input_tokens": INTEGER,
    "small_output_tokens": INTEGER,
    "large_input_tokens": INTEGER,
    "large_output_tokens": INTEGER,
    "small_first": BOOLEAN,
    "verdict_1": TEXT,
    "verdict_2": TEXT,
    "order_seed": INTEGER,
    "generation_seed": INTEGER,
    "small_key": TEXT,
    "large_key": TEXT,
    "verdict_1_key": TEXT,
    "verdict_2_key": TEXT,
    # Null except for rows that the rubric judge graded twice.
    "repeat_1": TEXT,
    "repeat_2": TEXT,
    "repeat_1_key": TEXT,
    "repeat_2_key": TEXT,
}
RESPONSES = {
    "small_key": "small_answer",
    "large_key": "large_answer",
    "verdict_1_key": "verdict_1",
    "verdict_2_key": "verdict_2",
    "repeat_1_key": "repeat_1",
    "repeat_2_key": "repeat_2",
}
RECORD_COLUMNS: dict[str, pa.DataType] = {
    **dict.fromkeys(
        ("key", "model", "version", "messages", "params", "response"), TEXT
    ),
    "input_tokens": INTEGER,
    "output_tokens": INTEGER,
}
LABEL_SCHEMA = pa.schema(
    [
        ("query_id", TEXT),
        ("split", TEXT),
        ("source", TEXT),
        ("intent", TEXT),
        ("live", BOOLEAN),
        ("messages", TEXT),
        ("small_answer", TEXT),
        ("large_answer", TEXT),
        ("small_input_tokens", INTEGER),
        ("small_output_tokens", INTEGER),
        ("large_input_tokens", INTEGER),
        ("large_output_tokens", INTEGER),
        ("small_first", BOOLEAN),
        # The judge's raw replies. For the rubric judge: the grades of the small and the large answer.
        ("verdict_1", TEXT),
        ("verdict_2", TEXT),
        # The winner in each order; null for the rubric judge, which compares no pair.
        ("winner_1", TEXT),
        ("winner_2", TEXT),
        ("label", INTEGER),
    ]
)


class LabelError(ValueError):
    """A check failed. The message starts with the check's name; nothing was written."""


# --- Validation ---------------------------------------------------------------------------


def _read(path: Path, columns: Mapping[str, pa.DataType], check: str) -> pa.Table:
    try:
        table = pq.read_table(path)
    except (OSError, pa.ArrowException) as exc:
        raise LabelError(f"{check}: cannot read {path}: {exc}") from exc
    missing = [name for name in columns if name not in table.column_names]
    if missing:
        raise LabelError(f"columns: {path.name} has no column {', '.join(missing)}")
    for name, expected in columns.items():
        actual = table.schema.field(name).type
        if actual != expected:
            raise LabelError(
                f"types: {path.name} column {name} is {actual}, expected {expected}"
            )
    return table.select(list(columns))


def check_results(
    pool_path: Path, results_path: Path, settings: LabelSettings
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    """The pool rows, their results in the same order, and the labelling settings, all checked."""
    table = _read(results_path, RESULT_COLUMNS, "results")
    raw = (pq.read_schema(results_path).metadata or {}).get(RESULTS_METADATA)
    if raw is None:
        raise LabelError(f"metadata: {results_path.name} does not say how it was made")
    recorded = json.loads(raw)
    wanted = read_settings(pool_path)

    fingerprint = sha256_file(pool_path)
    if recorded["pool_sha256"] != fingerprint:
        raise LabelError(
            f"pool fingerprint: the results were made from pool {recorded['pool_sha256']}, not {fingerprint}"
        )
    for name in ("small", "large", "judge"):
        if recorded["settings"][name] != wanted[name]:
            keys = [
                k
                for k, v in wanted[name].items()
                if recorded["settings"][name].get(k) != v
            ]
            raise LabelError(
                f"models: the results' {name} model differs from the pool's in {', '.join(keys) or 'its fields'}"
            )
    if recorded["settings"] != wanted:
        raise LabelError(
            "settings: the results' labelling settings differ from the pool's"
        )
    for name, model in (
        ("small", settings.small_model),
        ("large", settings.large_model),
    ):
        if wanted[name]["model"] != model:
            raise LabelError(
                f"models: labelled with {name} model {wanted[name]['model']}, but .env names {model}"
            )

    pool = pq.read_table(pool_path).to_pylist()
    results = table.to_pylist()
    counts = Counter(r["query_id"] for r in results)
    known = {r["query_id"] for r in pool}
    for check, ids in (
        ("missing queries", known - set(counts)),
        ("unknown queries", set(counts) - known),
        ("repeated queries", {q for q, n in counts.items() if n > 1}),
    ):
        if ids:
            raise LabelError(f"{check}: {len(ids)}, for example {min(ids)}")
    by_id = {r["query_id"]: r for r in results}
    ordered = [by_id[row["query_id"]] for row in pool]

    for result in ordered:
        judged = read_judgement(
            wanted["judge"],
            result["verdict_1"],
            result["verdict_2"],
            result["small_first"],
        )
        result.update(
            winner_1=judged.first,
            winner_2=judged.second,
            label=judged.label,
            invalid=judged.label is None,
        )

    # Checked apart, so that the message about test rows can stay silent on how they were judged.
    for name, splits in (("train and validation", TUNING_SPLITS), ("test", ("test",))):
        bad = [
            r["invalid"]
            for row, r in zip(pool, ordered, strict=True)
            if row["split"] in splits
        ]
        if bad and sum(bad) / len(bad) > MAX_INVALID_SHARE:
            detail = "" if name == "test" else f" ({sum(bad)} of {len(bad)})"
            raise LabelError(
                f"invalid verdicts: over {MAX_INVALID_SHARE:.0%} of the {name} rows{detail}"
            )
    return pool, ordered, wanted


def record_key(record: Mapping[str, Any]) -> str:
    blob = json.dumps(
        {
            "model": record["model"],
            "version": record["version"],
            "prompt": json.loads(record["messages"]),
            "params": json.loads(record["params"]),
        },
        sort_keys=True,
    )
    return hashlib.sha256(blob.encode()).hexdigest()


def check_records(
    parts: Path, results: Sequence[Mapping[str, Any]]
) -> dict[str, dict[str, Any]]:
    """The saved response behind every answer and verdict, checked against its key and the results."""
    files = sorted(parts.glob("part-*.parquet"))
    if not files:
        raise LabelError(f"responses: no part files in {parts}")
    found: dict[str, dict[str, Any]] = {}
    for path in files:
        try:
            rows = _read(path, RECORD_COLUMNS, "responses").to_pylist()
        except LabelError:
            continue  # cut off by a disconnect; its responses were generated again
        found.update((r["key"], r) for r in rows)
    used: dict[str, dict[str, Any]] = {}
    for result in results:
        for key_column, text_column in RESPONSES.items():
            key = result[key_column]
            if key is None:  # not graded twice
                continue
            record = found.get(key)
            if record is None:
                raise LabelError(
                    f"responses: no saved response for the {text_column} of {result['query_id']}"
                )
            if key not in used and record_key(record) != key:
                raise LabelError(
                    f"responses: a saved response does not match its key {key}"
                )
            if record["response"] != result[text_column]:
                raise LabelError(
                    f"responses: the {text_column} of {result['query_id']} differs from its saved response"
                )
            used[key] = record
    return used


# --- Storing ------------------------------------------------------------------------------


def store_responses(records: Mapping[str, Mapping[str, Any]], cache_dir: Path) -> int:
    """Merge the responses into the cache, one row per key; how many it now holds."""
    path = cache_dir / CACHE_FILE
    merged: dict[str, Mapping[str, Any]] = {}
    if path.exists():
        merged = {
            r["key"]: r
            for r in _read(path, RECORD_COLUMNS, "response cache").to_pylist()
        }
    merged.update(records)
    schema = pa.schema(list(RECORD_COLUMNS.items()))
    rows = [dict(merged[k]) for k in sorted(merged)]
    write_parquet_atomic(pa.Table.from_pylist(rows, schema=schema), path)
    return len(merged)


def a_is_small(seed: int, query_id: str) -> bool:
    """Which answer is A on the reviewer's sheet: drawn apart from the judge's order."""
    return hashlib.sha256(f"sheet/{seed}/{query_id}".encode()).digest()[0] % 2 == 0


def read_sheet(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def blind_rows(
    labels: Sequence[Mapping[str, Any]],
    seed: int,
    count: int,
    exclude: Collection[str] = (),
) -> list[dict[str, Any]]:
    """`count` train and validation rows in a seeded order, without the ones the reviewer has already seen."""
    rows = [
        dict(r)
        for r in labels
        if r["split"] in TUNING_SPLITS and r["query_id"] not in exclude
    ]
    rows.sort(
        key=lambda r: hashlib.sha256(f"{seed}/{r['query_id']}".encode()).hexdigest()
    )
    return rows[:count]


def sheet_row(row: Mapping[str, Any], seed: int) -> dict[str, str]:
    """One blind row: the prompt and both answers, with the small answer as A or B by the seed."""
    answers = [row["small_answer"], row["large_answer"]]
    if not a_is_small(seed, row["query_id"]):
        answers.reverse()
    messages = json.loads(row["messages"])
    return {
        "query_id": row["query_id"],
        "prompt": "\n\n".join(f"[{m['role']}] {m['content']}" for m in messages),
        "answer_a": answers[0],
        "answer_b": answers[1],
        "your_verdict": "",
    }


def write_rows(rows: Sequence[Mapping[str, str]], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    with tmp.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, SHEET_COLUMNS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    os.replace(tmp, path)


def has_verdict(path: Path) -> bool:
    return path.exists() and any(
        (r.get("your_verdict") or "").strip() for r in read_sheet(path)
    )


def write_sheet(
    labels: Sequence[Mapping[str, Any]],
    seed: int,
    path: Path,
    count: int,
    exclude: Collection[str] = (),
) -> bool:
    """A new blind sheet of `count` train and validation rows; False when the sheet holds a verdict already."""
    if has_verdict(path):
        return False
    rows = blind_rows(labels, seed, count, exclude)
    if len(rows) < count:
        raise LabelError(f"sheet: only {len(rows)} rows are left for {count}")
    write_rows([sheet_row(r, seed) for r in rows], path)
    return True


@dataclass(frozen=True)
class Imported:
    tuning_rows: int
    tuning_invalid: int
    cached_responses: int


def import_labels(
    pool_path: Path,
    results_path: Path,
    parts: Path,
    settings: LabelSettings,
    processed: Path,
    cache_dir: Path,
    gate: Path,
) -> Imported:
    """Check everything first, then store the responses and both labels files."""
    pool, results, labelling = check_results(pool_path, results_path, settings)
    check_gate(labelling["judge"], gate)
    records = check_records(parts, results)

    labels = [
        {name: row.get(name, result.get(name)) for name in LABEL_SCHEMA.names}
        for row, result in zip(pool, results, strict=True)
        if not result["invalid"]
    ]
    invalid = Counter(
        row["split"]
        for row, result in zip(pool, results, strict=True)
        if result["invalid"]
    )
    cached = store_responses(records, cache_dir)
    for name, splits in ((LABELS_FILE, TUNING_SPLITS), (TEST_LABELS_FILE, ("test",))):
        metadata = {
            "pool_sha256": sha256_file(pool_path),
            "results_sha256": sha256_file(results_path),
            "settings": labelling,
            "invalid": {s: invalid[s] for s in splits},
        }
        schema = LABEL_SCHEMA.with_metadata(
            {LABELS_METADATA: json.dumps(metadata, sort_keys=True).encode()}
        )
        rows = [r for r in labels if r["split"] in splits]
        write_parquet_atomic(
            pa.Table.from_pylist(rows, schema=schema), processed / name
        )
    tuning = sum(r["split"] in TUNING_SPLITS for r in labels)
    return Imported(tuning, sum(invalid[s] for s in TUNING_SPLITS), cached)


# --- The report ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Agreement:
    done: int
    rows: int
    agreed: int = 0
    kappa: float | None = None


def _squeezed(text: str) -> str:
    """Spreadsheet programs may change line ends, so texts are compared without white space."""
    return re.sub(r"\s+", "", text)


def same_text(one: str, other: str) -> bool:
    return _squeezed(one) == _squeezed(other)


def human_agreement(
    labels: Sequence[Mapping[str, Any]], sheet: Path, seed: int
) -> Agreement:
    """How often the reviewer's verdict and the judge's label agree on "the small answer is as good"."""
    if not sheet.exists():
        return Agreement(0, HUMAN_ROWS)
    rows = read_sheet(sheet)
    by_id = {r["query_id"]: r for r in labels}
    pairs: list[tuple[int, int]] = []
    for row in rows:
        verdict = (row.get("your_verdict") or "").strip()
        if not verdict:
            continue
        label = by_id.get(row["query_id"])
        small_is_a = a_is_small(seed, row["query_id"])
        shown = row["answer_a"] if small_is_a else row["answer_b"]
        if label is not None and not same_text(shown, label["small_answer"]):
            raise LabelError(
                f"sheet: row {row['query_id']} was judged on other answers than the current labels"
            )
        who = verdict_winner(verdict, small_is_a)
        if who is None:
            raise LabelError(
                f"sheet: the verdict of {row['query_id']} is {verdict!r}, not A, B or TIE"
            )
        human = int(who != "large")
        # A row left out as invalid has no label; it counts as a disagreement.
        pairs.append((human, 1 - human if label is None else label["label"]))
    if len(pairs) < len(rows) or not rows:
        return Agreement(len(pairs), max(len(rows), 1))
    agreed = sum(human == judge for human, judge in pairs)
    n = len(pairs)
    kappa = cohen_kappa(n, agreed, sum(h for h, _ in pairs), sum(j for _, j in pairs))
    return Agreement(n, len(rows), agreed, None if kappa is None else float(kappa))


def _share(part: int, whole: int) -> str:
    return f"{part / whole:.1%} ({part} of {whole})" if whole else "no rows"


RULES = {
    "verdict": [
        "Every pair is judged twice, with the answer order swapped. Label 0 only when both judgements prefer the large",
        "answer. A pair the two judgements disagree about is one the judge cannot separate: it counts as a tie, so label 1.",
    ],
    "rubric": [
        "Each answer is graded on its own, pass or fail on four checks. Label 1 when the small answer passes every check",
        "that the large one passes, else label 0.",
    ],
    "probabilities": [
        "The judge's probabilities of A, B and tie are averaged over both answer orders. Label 0 only when the preference",
        "for the large answer is above the margin.",
    ],
}


def _method_lines(
    judge: Mapping[str, Any], rows: Sequence[Mapping[str, Any]]
) -> list[str]:
    """What there is to say about the judge itself: pass rates, or the effect of the answer order."""
    n = len(rows)
    if judge.get("method") == "rubric":
        lines = [
            "## Checks passed",
            "",
            "| Check | Small model | Large model |",
            "|---|---|---|",
        ]
        grades = [
            (read_grade(r["verdict_1"]) or {}, read_grade(r["verdict_2"]) or {})
            for r in rows
        ]
        for check in CHECKS:
            small, large = (sum(g[i].get(check, False) for g in grades) for i in (0, 1))
            lines.append(f"| {check} | {_share(small, n)} | {_share(large, n)} |")
        return lines

    kinds = Counter(
        frozenset((r["winner_1"], r["winner_2"]))
        for r in rows
        if r["winner_1"] != r["winner_2"]
    )
    same_place = [
        r for r in rows if {r["winner_1"], r["winner_2"]} == {"small", "large"}
    ]
    first = sum((r["winner_1"] == "small") == r["small_first"] for r in same_place)
    if judge.get("method") == "probabilities":
        note = f"The label uses the average of both, with margin {judge['margin']}."
        same = ""
    else:
        note = "All of these count as a tie, so label 1."
        zeros = sum(r["label"] == 0 for r in rows)
        same = f"; of those, both large {_share(zeros, n)}, which is every label 0"
    return [
        "## Position bias",
        "",
        f"- **The two judgements differ: {_share(kinds.total(), n)}.** {note}",
        (
            f"- Small once and large once, so the same place was picked both times: {_share(len(same_place), n)}; "
            f"the first answer {first} times, the second {len(same_place) - first}."
        ),
        f"- Small once and tie once: {_share(kinds[frozenset(('small', 'tie'))], n)}.",
        f"- Large once and tie once: {_share(kinds[frozenset(('large', 'tie'))], n)}.",
        f"- Both judgements the same: {_share(n - kinds.total(), n)}{same}.",
    ]


def build_report(processed: Path, sheet: Path, sheet_seed: int) -> str:
    """The label report, from the train and validation labels only."""
    path = processed / LABELS_FILE
    table = _read(
        path, dict(zip(LABEL_SCHEMA.names, LABEL_SCHEMA.types, strict=True)), "labels"
    )
    metadata = json.loads(pq.read_schema(path).metadata[LABELS_METADATA])
    rows = table.to_pylist()
    made = metadata["settings"]
    invalid = metadata["invalid"]

    lines = [
        "# Router labels",
        "",
        "Written by `make router-label-report` (add-router-labels). Train and validation rows only: test labels are sealed",
        "until the router report of `add-model-router`. No cost is involved: free Colab and local tools only.",
        "",
        *RULES[made["judge"].get("method", "verdict")],
        "",
        f"- Small model: `{made['small']['model']}` (Ollama digest `{made['small']['digest']}`)",
        f"- Large model: `{made['large']['model']}` (Ollama digest `{made['large']['digest']}`)",
        f"- Judge: `{made['judge']['model']}`, 4-bit, commit `{made['judge']['revision']}`",
        f"- Pool: `{metadata['pool_sha256']}`; one labelling run, greedy answers, seed {made['answer_params']['seed']}",
        "",
        "## Label shares",
        "",
        "| Rows | Label 1 (small is as good) |",
        "|---|---|",
    ]

    def add(name: str, chosen: Sequence[Mapping[str, Any]]) -> None:
        lines.append(
            f"| {name} | {_share(sum(r['label'] for r in chosen), len(chosen))} |"
        )

    add("all", rows)
    for split in TUNING_SPLITS:
        add(split, [r for r in rows if r["split"] == split])
        for source in ("bitext", "arena"):
            for live in (True, False):
                chosen = [
                    r
                    for r in rows
                    if (r["split"], r["source"], r["live"]) == (split, source, live)
                ]
                add(
                    f"{split}, {source}, classified {'live' if live else 'static'}",
                    chosen,
                )

    lines += [
        "",
        *_method_lines(made["judge"], rows),
        "",
        "## Invalid judgements",
        "",
        "Rows with a reply that cannot be read are left out: "
        + ", ".join(f"{s} {invalid[s]}" for s in TUNING_SPLITS)
        + f" (limit {MAX_INVALID_SHARE:.0%}).",
        "",
        "## Judge vs reviewer (model-assisted)",
        "",
        "ChatGPT, Gemini and DeepSeek gave first-pass verdicts; the reviewer decided the disputed rows and reviewed the",
        "rest. These are not blind human labels.",
        "",
    ]
    human = human_agreement(rows, sheet, sheet_seed)
    if human.done < human.rows:
        lines.append(
            f"**Pending: {human.done} of {human.rows} rows judged by the reviewer.**"
        )
    else:
        kappa = (
            "undefined (one side gave a single answer)"
            if human.kappa is None
            else f"{human.kappa:.2f}"
        )
        lines.append(
            f'{REVIEWER_AGREEMENT.capitalize()} on "the small answer is as good": {_share(human.agreed, human.rows)}; Cohen\'s kappa {kappa}.'
        )
    return "\n".join(lines) + "\n"
