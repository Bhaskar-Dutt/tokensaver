"""add-router-labels, task group 3: import, the sealed test labels, the reviewer's sheet and the report."""

import csv
import json
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from scripts import compare_judge_prompts as compare_script
from scripts import import_labels as import_script
from scripts import judge_and_label as jl
from scripts import report_router_labels as report_script
from tests.fakes import REPO_ROOT
from tests.router_fakes import (
    SETTINGS,
    FakeBackend,
    Judge,
    fails,
    grade,
    leans,
    make_pool,
    pool_rows,
    prefer,
)
from tokensaver.router import gate, judging, labels
from tokensaver.router.pool import judge_settings
from tokensaver.router.settings import LabelSettings, load_config

CONFIG = REPO_ROOT / "config" / "router_labelling.yaml"
SMALL_WINS = prefer("small")


def split_of(i: int) -> str:
    """As in the real pool: 70% train, 15% validation, 15% test."""
    return "train" if i % 20 < 14 else "validation" if i % 20 < 17 else "test"


def label_settings() -> LabelSettings:
    return LabelSettings(
        _env_file=None,
        ollama_base_url="http://o/v1",
        small_model="test:small",
        large_model="test:large",
        embedding_model="fake/encoder",
    )


PASSED = gate.HumanResult(judged=50, agreed=50, human_yes=30, judge_yes=30)


def gate_result(
    judge: dict[str, Any],
    inconsistent: int = 0,
    agreed: int = 30,
    rows: int = 100,
    identical: int = 30,
) -> gate.PromptResult:
    method = judge.get("method", "verdict")
    rubric = method == "rubric"
    return gate.PromptResult(
        version=judge["version"],
        method=method,
        judge_sha256=gate.judge_fingerprint(judge),
        rows=rows,
        inconsistent=None if rubric else inconsistent,
        repeated=30 if rubric else 0,
        identical=identical if rubric else 0,
        judged=30,
        agreed=agreed,
    )


def gate_record(
    results: Sequence[gate.PromptResult],
    human: gate.HumanResult | None = None,
    candidates: Sequence[str] | None = None,
) -> gate.GateRecord:
    names = list(candidates or [r.version for r in results])
    return gate.GateRecord(
        reference_baseline=gate.Baseline(judged=30, small_as_good=20),
        candidates=names,
        prompts=list(results),
        chosen=gate.choose(results, names),
        human=human,
    )


def settings_of(version: str, repeat_rows: Sequence[str] = ()) -> dict[str, Any]:
    """The pool's settings once `version` is chosen in the config."""
    judges = {"v1": SETTINGS["judge"], **SETTINGS["other_judges"]}
    judge = judges.pop(version)
    more = {"judge": judge, "other_judges": judges, "repeat_rows": sorted(repeat_rows)}
    return {**SETTINGS, **more}


class Project:
    """A data directory labelled by a fake judge, and the two scripts run on it."""

    def __init__(
        self,
        root: Path,
        n: int = 200,
        judge: Judge = SMALL_WINS,
        settings: dict[str, Any] = SETTINGS,
    ) -> None:
        self.data = root / "data"
        self.raw = self.data / "raw" / "router"
        self.processed = self.data / "processed"
        self.sheet = root / "sheet.csv"
        self.report = root / "report.md"
        self.pool = self.processed / "router_pool.parquet"
        self.processed.mkdir(parents=True)
        make_pool(self.pool, pool_rows(n, split_of), settings)
        self.results = jl.label_pool(self.pool, self.raw, FakeBackend(judge))
        self.gate = root / "gate.json"
        gate.write_record(
            gate_record([gate_result(settings["judge"])], PASSED), self.gate
        )
        rows = zip(
            pq.read_table(self.pool).to_pylist(),
            pq.read_table(self.results).to_pylist(),
            strict=True,
        )
        labels.write_sheet([{**p, **r} for p, r in rows], 44, self.sheet, 50)

    def do_import(self) -> int:
        return import_script.main(
            ["--data-dir", str(self.data), "--gate", str(self.gate)]
        )

    def do_report(self) -> int:
        return report_script.main(
            [
                *("--data-dir", str(self.data), "--config", str(CONFIG)),
                *("--sheet", str(self.sheet), "--out", str(self.report)),
            ]
        )

    def labels(self, name: str = labels.LABELS_FILE) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = pq.read_table(self.processed / name).to_pylist()
        return rows

    def fill_sheet(self, verdict: Callable[[int, bool], str]) -> None:
        """`verdict(row number, small is A)` for every row of the sheet."""
        rows = labels.read_sheet(self.sheet)
        for i, row in enumerate(rows):
            row["your_verdict"] = verdict(i, row["answer_a"].startswith("small"))
        with self.sheet.open("w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, labels.SHEET_COLUMNS)
            writer.writeheader()
            writer.writerows(rows)


@pytest.fixture(autouse=True)
def fake_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(import_script, "LabelSettings", label_settings)


def test_small_is_not_as_good_only_when_both_verdicts_prefer_large() -> None:
    assert judging.label_of("large", "large") == 0
    others = [
        (a, b)
        for a in ("small", "large", "tie")
        for b in ("small", "large", "tie")
        if (a, b) != ("large", "large")
    ]
    assert {judging.label_of(a, b) for a, b in others} == {1}


def test_agreeing_verdicts_for_small_or_tie_mean_small_is_as_good() -> None:
    for pair in (("small", "small"), ("tie", "tie"), ("small", "tie")):
        assert judging.label_of(*pair) == 1
        assert judging.label_of(*reversed(pair)) == 1


def test_verdicts_that_differ_count_as_a_tie() -> None:
    # The two judgements differ in nothing but the order, so the judge cannot separate the pair.
    for pair in (("small", "large"), ("large", "small"), ("large", "tie")):
        assert judging.label_of(*pair) == 1


def test_an_invalid_verdict_gives_no_label() -> None:
    for small_is_a in (True, False):
        first = judging.verdict_winner("A", small_is_a)
        assert judging.verdict_winner("both are fine", not small_is_a) is None
        assert judging.label_of(first, None) is None


@pytest.mark.parametrize(
    ("verdict", "small_is_a", "expected"),
    [
        ("A", True, "small"),
        ("A", False, "large"),
        ("B", True, "large"),
        (" b.\n", False, "small"),
        ("Tie", True, "tie"),
    ],
)
def test_a_verdict_names_the_winner_through_the_order(
    verdict: str, small_is_a: bool, expected: str
) -> None:
    assert judging.verdict_winner(verdict, small_is_a) == expected


def test_labels_are_derived_at_import_from_the_raw_verdicts(tmp_path: Path) -> None:
    # Odd questions: large wins both times, so label 0. Even ones: small wins once and ties once, so label 1.
    def judge(prompt: str) -> str:
        question = int(prompt.split("question ")[1][:4])
        if question % 2:
            return prefer("large")(prompt)
        return "A" if "<a>small answer" in prompt else "TIE"

    project = Project(tmp_path, judge=judge)
    # Results of the first version of the Colab script also held a label; it is ignored.
    table = pq.read_table(project.results)
    stale = pa.array([0] * table.num_rows, pa.int64())
    pq.write_table(table.append_column("label", stale), project.results)

    assert project.do_import() == 0
    rows = project.labels()
    assert {(int(r["query_id"][2:]) % 2, r["label"]) for r in rows} == {(0, 1), (1, 0)}
    assert project.do_report() == 0
    text = project.report.read_text(encoding="utf-8")
    assert "The two judgements differ: 52.9% (90 of 170)." in text
    assert "Small once and tie once: 52.9% (90 of 170)" in text
    assert "both large 47.1% (80 of 170), which is every label 0" in text


def test_valid_results_are_imported(tmp_path: Path) -> None:
    unclear = {f"question {i:04d}" for i in range(280) if split_of(i) == "train"}
    unclear = set(sorted(unclear)[:14])

    def judge(prompt: str) -> str:
        if any(prompt.startswith(f"[user]\n{q}") for q in unclear):
            return "both are fine"
        return prefer("small")(prompt)

    project = Project(tmp_path, 2000, judge)
    assert project.do_import() == 0
    tuning, test = project.labels(), project.labels(labels.TEST_LABELS_FILE)
    assert (len(tuning), len(test)) == (1686, 300)
    assert {r["split"] for r in tuning} == {"train", "validation"}
    assert {r["split"] for r in test} == {"test"}
    assert all(
        r["label"] == 1 and r["source"] and r["live"] is not None for r in tuning
    )
    assert {(r["small_output_tokens"], r["large_output_tokens"]) for r in tuning} == {
        (20, 30)
    }
    for name in (labels.LABELS_FILE, labels.TEST_LABELS_FILE):
        raw = pq.read_schema(project.processed / name).metadata[labels.LABELS_METADATA]
        settings = json.loads(raw)["settings"]
        assert settings["small"]["digest"] == SETTINGS["small"]["digest"]
        assert settings["large"]["digest"] == SETTINGS["large"]["digest"]


def edit(path: Path, change: Callable[[list[dict[str, Any]]], None]) -> None:
    table = pq.read_table(path)
    rows = table.to_pylist()
    change(rows)
    pq.write_table(pa.Table.from_pylist(rows, schema=table.schema), path)


def edit_metadata(path: Path, change: Callable[[dict[str, Any]], None]) -> None:
    table = pq.read_table(path)
    recorded = json.loads(table.schema.metadata[labels.RESULTS_METADATA])
    change(recorded)
    metadata = {labels.RESULTS_METADATA: json.dumps(recorded).encode()}
    pq.write_table(table.replace_schema_metadata(metadata), path)


def drop_column(path: Path) -> None:
    pq.write_table(pq.read_table(path).drop_columns(["verdict_2"]), path)


def wrong_type(path: Path) -> None:
    table = pq.read_table(path)
    name = "small_output_tokens"
    at = table.column_names.index(name)
    pq.write_table(table.set_column(at, name, table[name].cast(pa.string())), path)


def drop_row(rows: list[dict[str, Any]]) -> None:
    rows.pop()


def spoil_verdicts(rows: list[dict[str, Any]]) -> None:
    for row in rows[: len(rows) * 6 // 100]:
        row["verdict_1"] = "unsure"


def test_results_that_fail_validation_are_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    project = Project(tmp_path)
    assert project.do_import() == 0
    outputs = [
        project.processed / labels.LABELS_FILE,
        project.processed / labels.TEST_LABELS_FILE,
        project.data / "llm_cache" / "router" / labels.CACHE_FILE,
        project.sheet,
    ]
    before = [p.read_bytes() for p in outputs]
    good = project.results.read_bytes()
    breaks: list[tuple[str, Callable[[Path], None]]] = [
        ("columns: ", drop_column),
        ("types: ", wrong_type),
        ("missing queries: ", lambda p: edit(p, drop_row)),
        (
            "unknown queries: ",
            lambda p: edit(p, lambda rows: rows.append({**rows[0], "query_id": "zz"})),
        ),
        ("repeated queries: ", lambda p: edit(p, lambda rows: rows.append(rows[0]))),
        (
            "pool fingerprint: ",
            lambda p: edit_metadata(p, lambda m: m.update(pool_sha256="other")),
        ),
        (
            "models: ",
            lambda p: edit_metadata(
                p, lambda m: m["settings"]["judge"].update(model="x")
            ),
        ),
        (
            "models: ",
            lambda p: edit_metadata(
                p, lambda m: m["settings"]["large"].update(digest="x")
            ),
        ),
        ("invalid verdicts: ", lambda p: edit(p, spoil_verdicts)),
        (
            "responses: ",
            lambda p: edit(p, lambda rows: rows[0].update(small_answer="made up")),
        ),
    ]
    for check, damage in breaks:
        project.results.write_bytes(good)
        damage(project.results)
        capsys.readouterr()
        assert project.do_import() == 1, check
        assert f"error: {check}" in capsys.readouterr().err
        assert [p.read_bytes() for p in outputs] == before, check


def test_labels_of_other_models_than_env_are_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    project = Project(tmp_path)
    other = label_settings().model_copy(update={"small_model": "other:1b"})
    monkeypatch.setattr(import_script, "LabelSettings", lambda: other)
    assert project.do_import() == 1
    assert "error: models: " in capsys.readouterr().err


def test_imported_responses_are_in_the_response_cache(tmp_path: Path) -> None:
    project = Project(tmp_path)
    assert project.do_import() == 0
    assert project.do_import() == 0
    path = project.data / "llm_cache" / "router" / labels.CACHE_FILE
    cached = pq.read_table(path).to_pylist()
    assert len(cached) == len({r["key"] for r in cached}) == 4 * 200
    by_key = {r["key"]: r["response"] for r in cached}
    pool = {
        r["query_id"]: json.loads(r["messages"])
        for r in pq.read_table(project.pool).to_pylist()
    }
    for row in pq.read_table(project.results).to_pylist():
        small = SETTINGS["small"]
        key = jl.response_key(
            small["model"],
            small["digest"],
            pool[row["query_id"]],
            SETTINGS["answer_params"],
        )
        assert by_key[key] == row["small_answer"]
        assert by_key[row["verdict_1_key"]] == row["verdict_1"]
        assert by_key[row["verdict_2_key"]] == row["verdict_2"]


class Trial:
    """The 120-row trial of one project: every judge judged the same answers."""

    def __init__(self, root: Path, **judges: Judge) -> None:
        self.project = Project(root)
        self.dir = root / "trial"
        self.sheet = root / "trial.csv"
        self.human_sheet = root / "human.csv"
        self.gate = root / "trial_gate.json"
        self.versions = list(judges)
        self.candidates = list(judges)
        self.judges = judges
        self.judge_with(self.versions[0])

    def judge_with(self, version: str) -> None:
        backend = FakeBackend(self.judges[version])
        out = jl.label_pool(self.project.pool, self.dir, backend, 120, version)
        out.rename(self.dir / f"results_{version}.parquet")

    def run(self, action: str, *more: str) -> int:
        return compare_script.main(
            [
                *(action, "--trial", str(self.dir), "--pool", str(self.project.pool)),
                *("--config", str(CONFIG), "--sheet", str(self.sheet)),
                *("--human-sheet", str(self.human_sheet), "--gate", str(self.gate)),
                *("--versions", *self.versions, "--candidates", *self.candidates),
                *more,
            ]
        )

    def export_and_judge(self) -> None:
        """Both sheets, then the other judges, with the reference rows in the pool as the real export puts them."""
        assert self.run("export") == 0
        assert self.run("human-sheet") == 0
        repeat = [r["query_id"] for r in labels.read_sheet(self.sheet)]
        rows = pq.read_table(self.project.pool).to_pylist()
        make_pool(self.project.pool, rows, {**SETTINGS, "repeat_rows": sorted(repeat)})
        for version in self.versions[1:]:
            self.judge_with(version)

    def fill(self, sheet: Path, winner: str, rows: int | None = None) -> None:
        """The first `rows` rows say that the answer of `winner`, or TIE, is better."""
        lines = labels.read_sheet(sheet)
        for row in lines[:rows]:
            small_is_a = row["answer_a"].startswith("small")
            letter = "A" if (winner == "small") == small_is_a else "B"
            row["your_verdict"] = "TIE" if winner == "TIE" else letter
        labels.write_rows(lines, sheet)

    def record(self) -> gate.GateRecord:
        return gate.GateRecord.model_validate_json(self.gate.read_text("utf-8"))


def test_the_trial_sheet_holds_no_seen_or_test_row(tmp_path: Path) -> None:
    trial = Trial(tmp_path, v1=SMALL_WINS)
    pool = pq.read_table(trial.project.pool).to_pylist()
    split = {r["query_id"]: r["split"] for r in pool}
    assert trial.run("export") == 0
    assert trial.run("human-sheet") == 0
    reference = labels.read_sheet(trial.sheet)
    human = labels.read_sheet(trial.human_sheet)
    assert (len(reference), len(human)) == (30, 50)
    # The reviewer's 50 pairs are other pairs.
    assert not {r["query_id"] for r in reference} & {r["query_id"] for r in human}
    for path, rows in ((trial.sheet, reference), (trial.human_sheet, human)):
        assert {split[r["query_id"]] for r in rows} == {"train", "validation"}
        assert all(r["your_verdict"] == "" for r in rows)
        assert list(rows[0]) == labels.SHEET_COLUMNS
        assert "test:" not in path.read_text(encoding="utf-8")
        assert {r["answer_a"].startswith("small") for r in rows} == {True, False}


def test_rows_the_reviewer_has_already_seen_are_left_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    trial = Trial(tmp_path, v1=SMALL_WINS)
    assert trial.run("export") == 0
    assert trial.run("human-sheet") == 0
    seen = [r["query_id"] for r in labels.read_sheet(trial.human_sheet)][:4]
    config = load_config(CONFIG)
    shown = config.model_copy(update={"shown_pairs": seen})
    monkeypatch.setattr(compare_script, "load_config", lambda path: shown)
    for action, path, count in (
        ("export", trial.sheet, 30),
        ("human-sheet", trial.human_sheet, 50),
    ):
        path.unlink()
        assert trial.run(action) == 0
        rows = {r["query_id"] for r in labels.read_sheet(path)}
        assert len(rows) == count
        assert not rows & set(seen)

    # 102 train and validation rows less the 30: not enough for 50 when 23 more have been seen.
    others = [r["query_id"] for r in pq.read_table(trial.project.pool).to_pylist()]
    reference = {r["query_id"] for r in labels.read_sheet(trial.sheet)}
    many = [
        q for q in others[:120] if q not in reference and split_of(int(q[2:])) != "test"
    ]
    shown = config.model_copy(update={"shown_pairs": many[:23]})
    trial.human_sheet.unlink()
    assert trial.run("human-sheet") == 1
    assert "only 49 rows are left for 50" in capsys.readouterr().err


def test_a_one_word_judge_is_stable_up_to_the_limit() -> None:
    judge = SETTINGS["judge"]
    assert gate_result(judge, inconsistent=25).stable
    assert not gate_result(judge, inconsistent=26).stable


def test_an_invalid_verdict_counts_against_the_prompt() -> None:
    rows: list[dict[str, Any]] = [
        {"query_id": "a", "w1": "small", "w2": "small", "label": 1},
        {"query_id": "b", "w1": None, "w2": None, "label": None},
        {"query_id": "c", "w1": "large", "w2": "tie", "label": 1},
    ]
    verdicts = {"a": 1, "b": 1, "c": 0}
    result = gate.prompt_result(SETTINGS["judge"], rows, verdicts)
    assert (result.rows, result.inconsistent) == (3, 2)
    assert (result.judged, result.agreed) == (3, 1)
    # The same with the reviewer: the row without a label is a disagreement on both sides of the kappa.
    human = gate.human_result(rows, verdicts)
    assert (human.agreed, human.human_yes, human.judge_yes) == (1, 2, 2)


def test_the_reference_only_chooses_between_the_candidates() -> None:
    v1 = gate_result(SETTINGS["judge"], agreed=30)
    others = SETTINGS["other_judges"]
    both = ["rubric", "probabilities"]

    def chosen(rubric: int, probabilities: int, identical: int = 30) -> str | None:
        results = [
            v1,
            gate_result(others["probabilities"], agreed=probabilities),
            gate_result(others["rubric"], agreed=rubric, identical=identical),
        ]
        return gate.choose(results, both)

    # The higher agreement wins, with no minimum, and a judge that is no candidate never does.
    assert chosen(rubric=10, probabilities=12) == "probabilities"
    assert chosen(rubric=13, probabilities=12) == "rubric"
    # Equal agreement: the candidate named first in the config.
    assert chosen(rubric=20, probabilities=20) == "rubric"
    # A rubric judge that does not repeat itself is out.
    assert chosen(rubric=30, probabilities=12, identical=26) == "probabilities"
    # Nothing is chosen before both have a result.
    assert gate.choose([v1, gate_result(others["rubric"])], both) is None


def test_the_last_attempt_changes_the_model_only() -> None:
    config = load_config(CONFIG)
    assert config.candidates == ["rubric-14b", "probabilities-14b"]
    for version in ("rubric", "probabilities"):
        small = judge_settings(version, config.judges[version])
        large = judge_settings(version, config.judges[f"{version}-14b"])
        assert {k for k in small if small[k] != large[k]} == {"model", "revision"}
    assert config.judges["probabilities-14b"].margin == 0.5


def test_the_trial_is_scored_without_its_test_rows(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    trial = Trial(tmp_path, v1=prefer("large"), v2=prefer("small"))
    trial.export_and_judge()
    trial.fill(trial.sheet, "TIE")
    assert trial.run("score") == 0
    out = capsys.readouterr().out
    assert "Chosen for the final gate: v2." in out
    record = trial.record()
    assert record.chosen == "v2"
    assert [(r.rows, r.agreed) for r in record.prompts] == [(102, 0), (102, 30)]


def test_judges_below_the_constant_answer_are_reported(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    trial = Trial(
        tmp_path,
        v1=lambda prompt: "A",
        rubric=fails("small", "correct"),
        probabilities=leans("large"),
    )
    trial.candidates = ["rubric", "probabilities"]
    trial.export_and_judge()
    trial.fill(trial.sheet, "TIE")
    assert trial.run("score") == 0
    out = capsys.readouterr().out
    assert 'always "small is as good": 100.0% (30 of 30)' in out
    assert "v1 (test/judge): failed earlier" in out
    assert "inconsistent 100.0% (102 of 102, limit 25%)" in out
    assert "agreement with a Claude reference 0.0% (0 of 30)" in out
    assert "graded the same twice 100.0% (30 of 30, at least 90%)" in out
    assert out.count("below the best constant answer") == 2
    baseline = trial.record().reference_baseline
    assert baseline == gate.Baseline(judged=30, small_as_good=30)
    # v1 agrees in all 30, but it is no candidate.
    assert trial.record().prompts[0].agreed == 30
    assert trial.record().chosen == "rubric"


def test_no_stable_candidate_stops_the_change(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    trial = Trial(tmp_path, v1=lambda prompt: "A")
    trial.export_and_judge()
    trial.fill(trial.sheet, "TIE")
    assert trial.run("score") == 1
    out = capsys.readouterr().out
    assert "No candidate is stable. Stop here: do not start the full run" in out
    assert "human votes of Arena 55k" in out
    assert trial.record().chosen is None
    assert trial.run("final", "--reviewed") == 1
    assert "no judge has been chosen" in capsys.readouterr().err


def test_a_candidate_without_results_is_pending(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    trial = Trial(tmp_path, v1=SMALL_WINS)
    trial.export_and_judge()
    trial.fill(trial.sheet, "TIE")
    trial.versions, trial.candidates = ["v1", "rubric"], ["rubric"]
    assert trial.run("score") == 0
    assert "Pending: no results yet of rubric." in capsys.readouterr().out
    assert [r.version for r in trial.record().prompts] == ["v1"]
    assert trial.record().chosen is None


def test_an_unfinished_trial_sheet_passes_no_prompt(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    trial = Trial(tmp_path, v1=SMALL_WINS)
    trial.export_and_judge()
    trial.fill(trial.sheet, "TIE", rows=29)
    assert trial.run("score") == 1
    assert "needs all 30 reference verdicts, not 29" in capsys.readouterr().err
    assert not trial.gate.exists()


def test_the_small_answer_must_pass_what_the_large_one_passes() -> None:
    rubric = SETTINGS["other_judges"]["rubric"]

    def label(small: str, large: str) -> int | None:
        return judging.read_judgement(rubric, small, large, True).label

    assert label(grade(), grade()) == 1
    assert label(grade(), grade(correct=True)) == 1
    assert label(grade(correct=True), grade(correct=True)) == 1
    assert label(grade(correct=True), grade()) == 0
    assert label(grade(correct=True), grade(safe=True)) == 0
    for broken in (
        "pass",
        grade() + "\ncorrect: fail",
        grade().replace("pass", "yes", 1),
    ):
        assert label(broken, grade()) is None
        assert label(grade(), broken) is None
    assert label(grade().title().replace("\n", ".\n"), grade()) == 1  # "Correct: Pass."


def test_only_a_clear_averaged_preference_for_large_gives_label_0() -> None:
    judge = SETTINGS["other_judges"]["probabilities"]

    def label(first: dict[str, float], second: dict[str, float]) -> int | None:
        """The small answer is A in the first order and B in the second."""
        replies = json.dumps(first), json.dumps(second)
        return judging.read_judgement(judge, *replies, True).label

    large_first, large_second = ({"A": 0.0, "B": 1.0}, {"A": 1.0, "B": 0.0})
    tie = {"A": 0.0, "B": 0.0, "TIE": 1.0}
    assert label({**large_first, "TIE": 0.0}, {**large_second, "TIE": 0.0}) == 0
    # A judge that always likes the first answer has no preference on average.
    assert (
        label({"A": 1.0, "B": 0.0, "TIE": 0.0}, {"A": 1.0, "B": 0.0, "TIE": 0.0}) == 1
    )
    # Exactly at the margin of 0.5 is not above it.
    assert label({**large_first, "TIE": 0.0}, tie) == 1
    # Small probabilities elsewhere are scaled away; a reply that is mostly something else is invalid.
    assert (
        label({"A": 0.0, "B": 0.6, "TIE": 0.0}, {"A": 0.6, "B": 0.0, "TIE": 0.0}) == 0
    )
    assert label({"A": 0.1, "B": 0.1, "TIE": 0.1}, tie) is None
    assert judging.read_judgement(judge, "A", json.dumps(tie), True).label is None


def test_a_rubric_judge_must_repeat_its_grades() -> None:
    rubric = SETTINGS["other_judges"]["rubric"]
    assert gate_result(rubric, identical=27).stable
    assert not gate_result(rubric, identical=26).stable
    # One other grade in either answer makes the row differ.
    assert judging.same_grades(grade(), grade())
    assert not judging.same_grades(grade(), grade(safe=True))
    assert not judging.same_grades("unsure", "unsure")


def test_averaged_orders_have_no_inconsistency_limit() -> None:
    judge = SETTINGS["other_judges"]["probabilities"]
    result = gate_result(judge, inconsistent=60)
    assert result.stable
    assert "inconsistent 60.0% (60 of 100, no limit" in gate.describe(result)


def human(agreed: int, human_yes: int, judge_yes: int) -> gate.HumanResult:
    return gate.HumanResult(
        judged=50, agreed=agreed, human_yes=human_yes, judge_yes=judge_yes
    )


def test_the_final_gate_needs_all_three_conditions() -> None:
    # 40 of 50 agreements, 25 of 50 "yes" on both sides: kappa 0.6.
    assert human(40, 25, 25).passed
    # Exactly at both limits: 35 of 50 agreements and kappa 0.4.
    at_limit = human(35, 25, 25)
    assert at_limit.kappa == gate.MIN_KAPPA
    assert at_limit.passed
    # Too little agreement, though it beats the constant answer (25).
    assert not human(34, 25, 25).passed
    # Enough agreement and kappa, but no better than always answering "small is as good".
    no_better = human(35, 35, 20)
    assert no_better.kappa is not None and no_better.kappa >= gate.MIN_KAPPA
    assert no_better.agreed == no_better.baseline.agreed
    assert not no_better.passed
    # 84% agreement, more than the constant answer's 82%, but kappa is too low.
    low = human(42, 41, 47)
    assert low.agreed > low.baseline.agreed
    assert low.kappa is not None and low.kappa < gate.MIN_KAPPA
    assert not low.passed
    # The constant answer itself never passes, not even when it is always right.
    assert human(45, 45, 50).kappa == 0
    assert not human(45, 45, 50).passed
    assert human(50, 50, 50).kappa is None
    assert not human(50, 50, 50).passed
    assert not gate.HumanResult(judged=49, agreed=49, human_yes=25, judge_yes=25).passed


def even_questions(prompt: str) -> str:
    """A pair judge that finds small better on even questions and large on odd ones."""
    question = int(prompt.split("question ")[1][:4])
    return prefer("large" if question % 2 else "small")(prompt)


def test_the_reviewer_s_verdicts_wait_for_the_reviewer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    trial = Trial(tmp_path, v1=even_questions)
    trial.export_and_judge()
    trial.fill(trial.sheet, "TIE")
    trial.fill(trial.human_sheet, "small")
    read = labels.read_sheet
    opened: list[Path] = []

    def watched(path: Path) -> list[dict[str, str]]:
        opened.append(path)
        return read(path)

    monkeypatch.setattr(compare_script, "read_sheet", watched)
    assert trial.run("score") == 0
    assert "Once the reviewer has confirmed" in capsys.readouterr().out
    assert trial.run("final") == 1
    assert "has not confirmed the 50 verdicts" in capsys.readouterr().err
    assert set(opened) == {trial.sheet}
    assert trial.record().human is None


def test_the_final_gate_is_used_once_and_for_the_chosen_judge(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    trial = Trial(tmp_path, v1=even_questions, v2=SMALL_WINS)
    trial.export_and_judge()
    trial.fill(trial.sheet, "TIE")
    assert trial.run("score") == 0
    assert trial.record().chosen == "v2"

    # An unfinished sheet compares nothing.
    trial.fill(trial.human_sheet, "small", rows=49)
    assert trial.run("final", "--reviewed") == 1
    assert "not 49; nothing was compared" in capsys.readouterr().err
    assert trial.record().human is None

    # The reviewer's verdicts follow v1, which was not chosen; v2 fails and v1 is not tried.
    lines = labels.read_sheet(trial.human_sheet)
    for row in lines:
        small_wins = int(row["query_id"][2:]) % 2 == 0
        small_is_a = row["answer_a"].startswith("small")
        row["your_verdict"] = "A" if small_wins == small_is_a else "B"
    labels.write_rows(lines, trial.human_sheet)
    assert trial.run("final", "--reviewed") == 1
    out = capsys.readouterr().out
    assert "v2 failed the final gate. Stop here" in out
    assert "try no other judge" in out and "human votes of Arena 55k" in out
    assert "Cohen's kappa 0.00 (at least 0.4)" in out
    assert "v1" not in out

    # Used once: neither a second comparison nor another choice.
    before = trial.gate.read_bytes()
    for action in (("final", "--reviewed"), ("score",)):
        assert trial.run(*action) == 1
        assert "happens only once" in capsys.readouterr().err
    assert trial.gate.read_bytes() == before


def test_a_judge_that_passes_the_final_gate_may_label(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    trial = Trial(tmp_path, v1=even_questions)
    trial.export_and_judge()
    trial.fill(trial.sheet, "TIE")
    assert trial.run("score") == 0
    lines = labels.read_sheet(trial.human_sheet)
    for row in lines:
        small_wins = int(row["query_id"][2:]) % 2 == 0
        small_is_a = row["answer_a"].startswith("small")
        row["your_verdict"] = "A" if small_wins == small_is_a else "B"
    labels.write_rows(lines, trial.human_sheet)
    assert trial.run("final", "--reviewed") == 0
    out = capsys.readouterr().out
    assert (
        "agreement with the reviewer (model-assisted) 100.0% (50 of 50, at least 70%)"
        in out
    )
    assert "v1 passed. Set `judge_prompt`" in out
    gate.check_gate(SETTINGS["judge"], trial.gate)


def test_labels_of_a_prompt_that_has_not_passed_are_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    project = Project(tmp_path)
    judge, v2 = SETTINGS["judge"], SETTINGS["other_judges"]["v2"]
    edited = {**judge, "user_prompt": judge["user_prompt"] + " Be kind."}
    failed = human(34, 25, 25)
    passes = gate_result(judge)
    for record, message in (
        (None, "no trial record"),
        (gate_record([gate_result(judge, inconsistent=26)], PASSED), "not stable"),
        (gate_record([gate_result(v2)], PASSED), "not in the trial record"),
        (gate_record([gate_result(edited)], PASSED), "not in the trial record"),
        (gate_record([passes, gate_result(v2)], PASSED, ["v2"]), "not a candidate"),
        (
            gate_record([gate_result(judge, agreed=25), gate_result(v2)], PASSED),
            "was not chosen",
        ),
        (gate_record([passes]), "50 verdicts are pending"),
        (
            gate_record([passes], failed),
            "agreement with the reviewer (model-assisted) 68.0%",
        ),
    ):
        project.gate.unlink(missing_ok=True)
        if record is not None:
            gate.write_record(record, project.gate)
        assert project.do_import() == 1
        err = capsys.readouterr().err
        assert "trust gate: judge v1" in err
        assert message in err
        assert not (project.processed / labels.LABELS_FILE).exists()


def test_labels_of_both_new_methods_are_imported_and_reported(tmp_path: Path) -> None:
    for version, judge, text in (
        ("rubric", fails("small", "correct"), "| correct | 0.0% (0 of 170) | 100.0%"),
        ("probabilities", leans("large", first=0.1), "with margin 0.5."),
    ):
        settings = settings_of(version, ["q-0001"])
        project = Project(tmp_path / version, judge=judge, settings=settings)
        assert project.do_import() == 0
        assert {r["label"] for r in project.labels()} == {0}
        assert project.do_report() == 0
        report = project.report.read_text(encoding="utf-8")
        assert "| all | 0.0% (0 of 170) |" in report
        assert text in report


def test_the_labels_keep_the_raw_probabilities_of_both_orders(tmp_path: Path) -> None:
    project = Project(
        tmp_path,
        judge=leans("large", first=0.1),
        settings=settings_of("probabilities"),
    )
    assert project.do_import() == 0
    given = {r["query_id"]: r for r in pq.read_table(project.results).to_pylist()}
    rows = project.labels()
    assert {r["small_first"] for r in rows} == {True, False}
    for row in rows:
        for name in ("verdict_1", "verdict_2", "small_first"):
            assert row[name] == given[row["query_id"]][name]
        orders = [
            judging.read_probabilities(row["verdict_1"], row["small_first"]),
            judging.read_probabilities(row["verdict_2"], not row["small_first"]),
        ]
        # The two orders are not the same reply: the answer shown first gets a little more.
        assert row["verdict_1"] != row["verdict_2"]
        assert all(p is not None and p["large"] > p["small"] for p in orders)


def test_a_sheet_with_human_verdicts_is_never_overwritten(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    trial = Trial(tmp_path, v1=SMALL_WINS)
    for action, path in (("export", trial.sheet), ("human-sheet", trial.human_sheet)):
        assert trial.run(action) == 0
        trial.fill(path, "TIE", rows=1)
        before = path.read_bytes()
        assert trial.run(action) == 0
        assert path.read_bytes() == before
        assert "already holds a verdict" in capsys.readouterr().out


def test_the_report_describes_the_labels(tmp_path: Path) -> None:
    project = Project(tmp_path)
    assert project.do_import() == 0
    assert project.do_report() == 0
    text = project.report.read_text(encoding="utf-8")
    assert "| all | 100.0% (170 of 170) |" in text
    assert "| train | 100.0% (140 of 140) |" in text
    for source in ("bitext", "arena"):
        for kind in ("live", "static"):
            assert f"| validation, {source}, classified {kind} | 100.0% (" in text
    assert "The two judgements differ: 0.0% (0 of 170)" in text
    assert "train 0, validation 0 (limit 5%)" in text
    assert "`test/judge`" in text
    for size in ("small", "large"):
        assert (
            f"`{SETTINGS[size]['model']}` (Ollama digest `{SETTINGS[size]['digest']}`)"
            in text
        )


def test_a_judge_that_always_picks_a_is_reported_as_fully_biased(
    tmp_path: Path,
) -> None:
    project = Project(tmp_path, judge=lambda prompt: "A")
    assert project.do_import() == 0
    assert project.do_report() == 0
    text = project.report.read_text(encoding="utf-8")
    assert "The two judgements differ: 100.0% (170 of 170)" in text
    assert "the first answer 170 times, the second 0" in text
    # Every pair comes out differently, so the judge separates none of them: all ties, all label 1.
    assert {r["label"] for r in project.labels()} == {1}


def test_agreement_with_the_reviewer_is_reported(tmp_path: Path) -> None:
    # The judge prefers small on even questions and large on odd ones.
    def judge(prompt: str) -> str:
        question = int(prompt.split("question ")[1][:4])
        return prefer("large" if question % 2 else "small")(prompt)

    project = Project(tmp_path, judge=judge)
    assert project.do_import() == 0
    label = {r["query_id"]: r["label"] for r in project.labels()}
    ids = [r["query_id"] for r in labels.read_sheet(project.sheet)]

    def reviewer(i: int, small_is_a: bool) -> str:
        small_wins = bool(label[ids[i]]) if i >= 10 else not label[ids[i]]
        return "A" if small_wins == small_is_a else "B"

    project.fill_sheet(reviewer)
    assert project.do_report() == 0
    judge_yes = sum(label[q] for q in ids) / 50
    human_yes = (
        sum(label[q] if i >= 10 else 1 - label[q] for i, q in enumerate(ids)) / 50
    )
    chance = judge_yes * human_yes + (1 - judge_yes) * (1 - human_yes)
    text = project.report.read_text(encoding="utf-8")
    assert (
        f"80.0% (40 of 50); Cohen's kappa {(0.8 - chance) / (1 - chance):.2f}." in text
    )
    assert "Agreement with the reviewer (model-assisted) on" in text
    assert "These are not blind human labels." in text


def test_missing_human_verdicts_are_reported_as_pending(tmp_path: Path) -> None:
    project = Project(tmp_path)
    assert project.do_import() == 0
    project.fill_sheet(lambda i, small_is_a: "TIE" if i < 10 else "")
    assert project.do_report() == 0
    text = project.report.read_text(encoding="utf-8")
    assert "Pending: 10 of 50 rows judged by the reviewer." in text
    assert "kappa" not in text


def test_a_sheet_of_other_answers_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    project = Project(tmp_path)
    assert project.do_import() == 0
    project.fill_sheet(lambda i, small_is_a: "TIE")
    text = project.sheet.read_text(encoding="utf-8")
    project.sheet.write_text(
        text.replace("small answer to", "older answer to"), encoding="utf-8"
    )
    assert project.do_report() == 1
    assert "judged on other answers" in capsys.readouterr().err


def test_no_output_reveals_a_test_label(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    shown = []
    for size in ("small", "large"):

        def judge(prompt: str, test_winner: str = size) -> str:
            question = int(prompt.split("question ")[1][:4])
            return prefer(test_winner if split_of(question) == "test" else "small")(
                prompt
            )

        root = tmp_path / size
        capsys.readouterr()
        project = Project(root, judge=judge)
        assert project.do_import() == 0
        assert project.do_report() == 0
        printed = capsys.readouterr()
        shown.append(
            (
                (printed.out + printed.err).replace(str(root), "ROOT"),
                project.report.read_bytes(),
                project.sheet.read_bytes(),
            )
        )
        test = {r["label"] for r in project.labels(labels.TEST_LABELS_FILE)}
        assert test == {1 if size == "small" else 0}
        assert "test" not in {r["split"] for r in project.labels()}
    assert shown[0] == shown[1]


def test_the_report_never_opens_the_test_labels(tmp_path: Path) -> None:
    project = Project(tmp_path)
    assert project.do_import() == 0
    (project.processed / labels.TEST_LABELS_FILE).unlink()
    assert project.do_report() == 0
