"""Scenario tests on the committed knowledge bundle in `knowledge/` (no dataset or network needed).

The intent list and the dataset revision are read from `knowledge/log.md`; facts are checked against the
committed evidence file `tests/fixtures/bitext_evidence.json`.
"""

import json
import posixpath
import re
import subprocess
import sys
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from tokensaver.okf import Bundle, load_bundle, unsupported_facts
from tokensaver.okf.bundle import split_frontmatter
from tokensaver.okf.facts import cited_intents, claim_text

pytestmark = pytest.mark.usefixtures("no_network")

REPO_ROOT = Path(__file__).resolve().parents[1]
KNOWLEDGE = REPO_ROOT / "knowledge"
EVIDENCE_FILE = REPO_ROOT / "tests" / "fixtures" / "bitext_evidence.json"
VALIDATOR = (
    REPO_ROOT / ".claude" / "skills" / "okf-generate" / "scripts" / "validate.py"
)
DATASET = "bitext/Bitext-customer-support-llm-chatbot-training-dataset"
IST = timedelta(hours=5, minutes=30)
REVIEW_CYCLE = timedelta(days=90)
MIN_SENTENCE_WORDS = 5
MAX_SHARED_WORDS = 0.8

_LINK_RE = re.compile(r"\]\(([^)\s#]+)(?:#[^)\s]*)?\)")
_HASH_RE = re.compile(r"\b[0-9a-f]{40}\b")


@pytest.fixture(scope="module")
def bundle() -> Bundle:
    return load_bundle(KNOWLEDGE)


@pytest.fixture(scope="module")
def creation_entry() -> str:
    """The oldest `## YYYY-MM-DD` entry of log.md (entries are newest first)."""
    log = (KNOWLEDGE / "log.md").read_text(encoding="utf-8")
    entries = re.split(r"^## \d{4}-\d{2}-\d{2}\s*$", log, flags=re.MULTILINE)
    assert len(entries) > 1, "log.md has no dated entry"
    return entries[-1]


@pytest.fixture(scope="module")
def logged_intents(creation_entry: str) -> list[str]:
    match = re.search(
        r"^\* Intents \((\d+)\): (.+?)\.$",
        creation_entry,
        flags=re.MULTILINE | re.DOTALL,
    )
    assert match, "log.md's creation entry does not list the intents"
    intents = re.findall(r"`([a-z_]+)`", match.group(2))
    assert len(intents) == int(match.group(1))
    return intents


@pytest.fixture(scope="module")
def evidence(creation_entry: str) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(EVIDENCE_FILE.read_text(encoding="utf-8"))
    assert data["revision"] in _HASH_RE.findall(creation_entry), (
        "evidence revision differs from log.md"
    )
    return data


def _links(concept_id: str, body: str) -> set[str]:
    """Bundle paths (without `.md`) that a body links to, resolved relative to the concept's folder."""
    found = set()
    for target in _LINK_RE.findall(body):
        if "://" in target or not target.endswith(".md"):
            continue
        found.add(
            posixpath.normpath(
                posixpath.join(posixpath.dirname(concept_id), target)
            ).removesuffix(".md")
        )
    return found


def _sentences(body: str) -> list[tuple[str, frozenset[str]]]:
    """Sentences and list items of a body's claim text, with their sets of lower-case words."""
    parts = re.split(
        r"(?<=[.;:!?])\s+|\n\s*(?:[*-]|\d+[.)])\s+|\n#+ ", claim_text(body)
    )
    out = []
    for part in parts:
        words = re.findall(r"[a-z0-9{}']+", part.lower())
        if len(words) >= MIN_SENTENCE_WORDS:
            out.append((" ".join(part.split()), frozenset(words)))
    return out


def _of_kind(bundle: Bundle, folder: str) -> list[str]:
    return sorted(cid for cid in bundle if cid.startswith(folder + "/"))


def test_root_index_links_every_concept(bundle: Bundle) -> None:
    linked = _links("index", (KNOWLEDGE / "index.md").read_text(encoding="utf-8"))
    assert set(bundle) <= linked, (
        f"not linked from index.md: {sorted(set(bundle) - linked)}"
    )
    assert linked <= set(bundle), (
        f"index.md links to missing concepts: {sorted(linked - set(bundle))}"
    )


def test_bundle_passes_strict_validation() -> None:
    result = subprocess.run(
        [sys.executable, str(VALIDATOR), str(KNOWLEDGE), "--strict"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "0 errors, 0 warnings" in result.stdout, result.stdout


def test_every_intent_is_covered_by_one_procedure_or_a_policy(
    bundle: Bundle, logged_intents: list[str]
) -> None:
    procedures = {
        cid: cited_intents(bundle[cid]) for cid in _of_kind(bundle, "procedures")
    }
    policies = {cid: cited_intents(bundle[cid]) for cid in _of_kind(bundle, "policies")}
    for cid, intents in procedures.items():
        assert bundle[cid].type == "Procedure"
        assert intents == (cid.removeprefix("procedures/").replace("-", "_"),), (
            f"{cid} cites {intents}"
        )
    for cid in policies:
        assert bundle[cid].type == "Policy"
    cited_by_policy = {intent for intents in policies.values() for intent in intents}
    cited = cited_by_policy | {
        intent for intents in procedures.values() for intent in intents
    }
    assert cited <= set(logged_intents), (
        f"cited but not in log.md: {sorted(cited - set(logged_intents))}"
    )
    for intent in logged_intents:
        owners = [cid for cid, intents in procedures.items() if intent in intents]
        assert len(owners) <= 1, (
            f"{intent} is the source of several procedures: {owners}"
        )
        assert owners or intent in cited_by_policy, (
            f"{intent} has no procedure and no policy cites it"
        )


def test_a_rule_is_stated_in_one_concept_only(bundle: Bundle) -> None:
    policies = _of_kind(bundle, "policies")
    procedures = _of_kind(bundle, "procedures")
    assert policies and procedures
    policy_sentences = {cid: _sentences(bundle[cid].body) for cid in policies}
    for proc in procedures:
        for sentence, words in _sentences(bundle[proc].body):
            for pol, sentences in policy_sentences.items():
                for rule, rule_words in sentences:
                    shared = len(words & rule_words) / len(words | rule_words)
                    assert shared < MAX_SHARED_WORDS, (
                        f"{proc} repeats {pol}: {sentence!r} ~ {rule!r}"
                    )
    for pol in policies:
        pol_links = _links(pol, bundle[pol].body)
        for intent in cited_intents(bundle[pol]):
            proc = "procedures/" + intent.replace("_", "-")
            if proc not in bundle:
                continue
            assert pol in _links(proc, bundle[proc].body), (
                f"{proc} does not link to {pol}"
            )
            assert proc in pol_links, f"{pol} does not link back to {proc}"


def test_log_records_the_exact_dataset_revision(
    bundle: Bundle, creation_entry: str, evidence: dict[str, Any]
) -> None:
    revisions = set(_HASH_RE.findall(creation_entry))
    assert revisions == {evidence["revision"]}
    assert DATASET in creation_entry
    for cid in bundle:
        for source in bundle[cid].sources:
            assert source.resource and source.resource.endswith(
                "/" + evidence["revision"]
            ), (cid, source)


def test_bundle_carries_the_dataset_licence_notice() -> None:
    meta, body = split_frontmatter(
        KNOWLEDGE / "index.md", (KNOWLEDGE / "index.md").read_text(encoding="utf-8")
    )
    assert meta and meta.get("license") == "CDLA-Sharing-1.0"
    assert "NOTICE" in _LINK_RE.findall(body)
    notice = (KNOWLEDGE / "NOTICE").read_text(encoding="utf-8")
    assert DATASET in notice and "Bitext" in notice
    assert "CDLA-Sharing-1.0" in notice
    assert "derived from" in notice and "same licence" in notice
    assert f"https://huggingface.co/datasets/{DATASET}" in notice
    assert "https://cdla.dev/sharing-1-0/" in notice


def test_the_bundle_index_explains_the_placeholders(evidence: dict[str, Any]) -> None:
    _, body = split_frontmatter(
        KNOWLEDGE / "index.md", (KNOWLEDGE / "index.md").read_text(encoding="utf-8")
    )
    opening = body.split("\n## ", 1)[0]
    assert "placeholder" in opening and "Bitext" in opening
    known = {p for entry in evidence["intents"].values() for p in entry["placeholders"]}
    examples = set(re.findall(r"\{\{[^{}]*\}\}", opening))
    assert examples & known, (
        f"no example placeholder from the evidence in: {sorted(examples)}"
    )
    assert "store-specific terms" in opening and "no store-specific terms" in opening


def test_every_concept_carries_its_provenance_and_review_date(
    bundle: Bundle, creation_entry: str, logged_intents: list[str]
) -> None:
    logged_models = set(re.findall(r"`(claude-code/[^`\s/]+)`", creation_entry))
    assert logged_models, "log.md's creation entry lists no model"
    seen_models = set()
    for cid in bundle:
        concept = bundle[cid]
        meta, _ = split_frontmatter(
            concept.path, concept.path.read_text(encoding="utf-8")
        )
        assert meta is not None
        assert concept.type in {"Policy", "Procedure"}, cid
        assert isinstance(meta.get("tags"), list) and meta["tags"], cid
        assert concept.description and re.fullmatch(
            r"[^.!?]+[.!?]", concept.description
        ), cid
        assert concept.sources, cid
        for source in concept.sources:
            assert source.id and source.id.startswith("bitext-"), (cid, source)
            assert source.resource and DATASET in source.resource, (cid, source)
            assert source.title and "Bitext" in source.title, (cid, source)
        assert set(cited_intents(concept)) <= set(logged_intents), cid
        assert concept.generated and re.fullmatch(
            r"claude-code/[^\s/]+", concept.generated.by
        ), cid
        seen_models.add(concept.generated.by)
        at = concept.generated.at
        assert at is not None and at.utcoffset() == IST, cid
        assert concept.stale_after == at + REVIEW_CYCLE, cid
    assert seen_models <= logged_models, (
        f"models missing from log.md: {sorted(seen_models - logged_models)}"
    )


def test_only_humans_verify_concepts(bundle: Bundle) -> None:
    for cid in bundle:
        for event in bundle[cid].verified:
            assert event.by.startswith("human:"), f"{cid} verified by {event.by}"


def test_no_concept_states_a_number_absent_from_its_cited_answers(
    bundle: Bundle, evidence: dict[str, Any]
) -> None:
    for cid in bundle:
        findings = unsupported_facts(bundle[cid], evidence)
        assert not findings.unknown_intents, (cid, findings.unknown_intents)
        assert not findings.numbers, (
            f"{cid} states numbers its cited answers lack: {sorted(findings.numbers)}"
        )


def test_placeholders_appear_as_in_the_cited_answers(
    bundle: Bundle, evidence: dict[str, Any]
) -> None:
    for cid in bundle:
        findings = unsupported_facts(bundle[cid], evidence)
        assert not findings.unknown_intents, (cid, findings.unknown_intents)
        assert not findings.placeholders, (
            f"{cid} uses placeholders its answers lack: {sorted(findings.placeholders)}"
        )
