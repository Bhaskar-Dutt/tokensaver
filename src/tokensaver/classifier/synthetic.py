"""Synthetic query-level training data for the live-data classifier (add-live-data-bypass, design decision 15).

Bitext's labels come from its intents, so a model trained on them learns topics, not "is this about the asker's own
data". These queries teach the missing contrast: one local LLM call per (category, style) writes a few support-chat
messages, and every message takes its category's label.

Steps: generate (every response cached under `data/llm_cache/`), filter (format, duplicates, the two rules, static
messages that sound personal, near duplicates of dev hard cases and of held-out queries), split whole near-duplicate clusters 80/20 per category, then
write the Parquet file, its data card and the reviewer's spot-check file. Nothing here reads a label of a held-out
query, and the card names no held-out text.
"""

import hashlib
import json
import re
from collections import Counter
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import yaml

from tokensaver.classifier.intents import LABELS, Label
from tokensaver.classifier.rules import identifier_kind, is_non_english
from tokensaver.classifier.vocabulary import EnglishVocabulary
from tokensaver.data.cluster import THRESHOLD, component_roots
from tokensaver.data.splits import assign_groups

DEFAULT_CATEGORIES = Path("config/live_data_synthetic_categories.yaml")
# The reviewer's spot-check decisions (task 7.3): removed queries, dropped on every run, and notes on kept ones.
DEFAULT_REVIEW = Path("config/live_data_synthetic_review.yaml")
OUT_DIR = Path("data/synthetic")
QUERIES_FILE = "live_data_queries.parquet"
CARD_FILE = "README.md"
SPOT_CHECK_FILE = "spot_check.md"
LLM_CACHE_DIR = Path("data/llm_cache/live_data_synthetic")

PER_CALL = 12
TEMPERATURE = 0.9
SEED = 42
SPLIT_TARGETS = (0.8, 0.2)  # train, validation
SPOT_CHECK_PER_CATEGORY = 5
MIN_CHARS, MAX_CHARS = 3, 300
BLOCK_ROWS = 512

PROMPT_TEMPLATE = """You write test data for the customer-support chat of an online shop.
Write {n} different messages that customers might type into the support chat.
Topic: {description}.
{label_instruction}
Style: {style}
Rules: English only. No order, invoice, account, tracking or phone numbers. No email addresses. No names of real \
companies. Put each message on its own line. No numbering, no quotation marks, no other text."""

LABEL_INSTRUCTIONS: dict[str, str] = {
    "live": "Every message asks about specific personal records, so it can only be answered by looking them up.",
    "static": "Every message is a general question about how the shop works, with the same answer for every "
    "customer. No message is about the writer's own order, parcel, card, payment or account state, or about "
    "anything that already happened to the writer.",
}
TWO_IN_ONE: dict[str, str] = {
    "live": " One of the two questions is about the writer's own records.",
    "static": " Both questions are general questions about how the shop works.",
}

DROP_REASONS = {
    "format": "empty, under 3 or over 300 characters, or not a message (a heading or a list label)",
    "duplicate": "an exact duplicate of an earlier message (case and spacing ignored)",
    "identifier": "the identifier rule fires on it, so the classifier would never see it",
    "non_english": "the non-English rule fires on it, so the classifier would never see it",
    "personal": "static, but matches a personal pattern (see below)",
    "near_dev_hard_case": f"cosine {THRESHOLD} or more to a dev hard case",
    "near_held_out": f"cosine {THRESHOLD} or more to a row of queries_test or replay_test",
    "label_conflict": "static, in a near-duplicate cluster that also holds a live message (the live ones are kept)",
    "reviewer_removed": "removed by the reviewer after the spot-check (listed below)",
}

# Personal patterns (design decision 15): a static message matching one is dropped. "my" followed within three
# words by an order, account or payment noun ("my last order"), or "I" followed within three words by a past event
# ("I placed", "I haven't received", "I was declined").
_PERSONAL_NOUNS = [
    "account",
    "order",
    "purchase",
    "parcel",
    "package",
    "delivery",
    "shipment",
    "payment",
    "card",
    "charge",
    "refund",
    "invoice",
    "bill",
    "receipt",
    "transaction",
    "subscription",
    "membership",
    "balance",
    "return",
]
PERSONAL_NOUNS = frozenset(_PERSONAL_NOUNS + [n + "s" for n in _PERSONAL_NOUNS])
PAST_EVENTS = frozenset(
    {
        "placed",
        "paid",
        "ordered",
        "bought",
        "purchased",
        "returned",
        "received",
        "sent",
        "cancelled",
        "canceled",
        "submitted",
        "requested",
        "tried",
        "charged",
        "overcharged",
        "billed",
        "declined",
        "refunded",
        "got",
        "waiting",
        "never",
        "haven't",
        "havent",
        "hasn't",
        "didn't",
        "didnt",
    }
)
SUBJECT_I = frozenset({"i", "i've", "ive", "i'm", "im", "i'd"})
PERSONAL_WINDOW = 3
# How-to frames: from one of these to the end of its sentence, personal patterns do not count ("How do I delete my
# account?" is a general question). A sentence that also holds a state frame gets no exemption ("Can I see what is
# my order status?" asks about one order).
HOW_TO_FRAMES = (
    ("how", "do", "i"),
    ("how", "can", "i"),
    ("can", "i"),
    ("should", "i"),
    ("where", "do", "i"),
    ("is", "it", "possible", "to"),
)
# A bare "can I" (not "how can I") exempts nothing when "my" and one of these follows in its sentence: "Can I get an
# update on my parcel?" asks about one parcel.
_CAN_I_NOUNS = [
    "order",
    "parcel",
    "delivery",
    "payment",
    "refund",
    "invoice",
    "account",
]
CAN_I_NOUNS = frozenset(_CAN_I_NOUNS + [n + "s" for n in _CAN_I_NOUNS])
STATE_FRAMES = (
    ("do", "i", "have"),
    ("did", "i"),
    ("what", "is", "my"),
    ("what's", "my"),
    ("whats", "my"),
    ("where", "is", "my"),
    ("where's", "my"),
    ("wheres", "my"),
    ("is", "my"),
    ("am", "i"),
)

# Spot-check flags (design decision 15): a first-person word within three words of an account noun, outside a
# question frame.
FIRST_PERSON = frozenset(
    {"i", "me", "my", "mine", "myself", "i'm", "i've", "i'd", "im", "ive"}
)
_ACCOUNT_NOUNS = [
    "account",
    "order",
    "card",
    "payment",
    "charge",
    "refund",
    "invoice",
    "balance",
    "points",
    "subscription",
    "plan",
    "membership",
    "password",
    "email",
    "address",
    "profile",
    "return",
    "parcel",
    "package",
    "delivery",
]
ACCOUNT_NOUNS = frozenset(
    _ACCOUNT_NOUNS
    + [n + "s" for n in _ACCOUNT_NOUNS if not n.endswith("s")]
    + ["addresses"]
)
FLAG_WINDOW = 3
# A question frame: one of these directly before "I" ("how do I", "can I", "should I"). From the frame to the end
# of its sentence, first-person words do not count towards the flag.
QUESTION_FRAME = frozenset(
    {"do", "can", "could", "should", "would", "will", "may", "might", "shall"}
)
_SENTENCE_END = re.compile(r"[.?!;\n]+")

_LIST_MARK = re.compile(r"^\s*(?:\(?\d{1,2}[.)]|[-*•])\s*")
# A speaker label the generator sometimes puts before a message: "Customer 3:", "User:", "Client #2:".
SPEAKER_PREFIX = re.compile(
    r"^(?:customer|user|client|buyer|shopper|speaker)\s*#?\d*\s*:\s*", re.IGNORECASE
)
_WORD = re.compile(r"[a-z']+")


class SyntheticDataError(ValueError):
    """The category list is malformed, or an input the generation needs is missing."""


@dataclass(frozen=True)
class Category:
    name: str
    label: Label
    description: str
    # The styles this category is generated in; None means every style of the plan.
    styles: tuple[str, ...] | None = None


@dataclass(frozen=True)
class Plan:
    categories: tuple[Category, ...]
    styles: dict[str, str]
    sha256: str

    @property
    def calls(self) -> int:
        return sum(
            len(c.styles) if c.styles is not None else len(self.styles)
            for c in self.categories
        )


def load_plan(path: Path = DEFAULT_CATEGORIES) -> Plan:
    """The category list and styles. Raises `SyntheticDataError` naming what is wrong."""
    try:
        raw = path.read_bytes()
        document: Any = yaml.safe_load(raw)
    except (OSError, yaml.YAMLError) as exc:
        raise SyntheticDataError(f"cannot read {path}: {exc}") from exc
    if not isinstance(document, dict) or set(document) != {"styles", "categories"}:
        raise SyntheticDataError(f"{path} must hold exactly `styles` and `categories`")
    styles = document["styles"]
    if (
        not isinstance(styles, dict)
        or not styles
        or not all(
            isinstance(k, str) and isinstance(v, str) and v.strip()
            for k, v in styles.items()
        )
    ):
        raise SyntheticDataError(f"{path}: `styles` must map names to instructions")
    categories = []
    for entry in document["categories"] or []:
        required = {"name", "label", "description"}
        if not isinstance(entry, dict) or not required <= set(entry) <= required | {
            "styles"
        }:
            raise SyntheticDataError(
                f"{path}: every category needs name, label and description, and may list styles (got {entry!r})"
            )
        if entry["label"] not in LABELS:
            raise SyntheticDataError(
                f"{path}: category {entry['name']} has label {entry['label']!r}, not live or static"
            )
        only = entry.get("styles")
        if only is not None and (
            not isinstance(only, list)
            or not only
            or len(set(only)) != len(only)
            or not set(only) <= set(styles)
        ):
            raise SyntheticDataError(
                f"{path}: category {entry['name']} must list distinct styles from `styles` (got {only!r})"
            )
        categories.append(
            Category(
                entry["name"],
                entry["label"],
                entry["description"],
                tuple(s for s in styles if s in only) if only is not None else None,
            )
        )
    names = [c.name for c in categories]
    if duplicated := sorted({n for n in names if names.count(n) > 1}):
        raise SyntheticDataError(
            f"{path}: categories named twice: {', '.join(duplicated)}"
        )
    if {c.label for c in categories} != set(LABELS):
        raise SyntheticDataError(
            f"{path}: needs at least one live and one static category"
        )
    return Plan(tuple(categories), dict(styles), hashlib.sha256(raw).hexdigest())


def build_prompt(
    category: Category, style: str, instruction: str, n: int = PER_CALL
) -> str:
    style_text = instruction + (
        TWO_IN_ONE[category.label] if style == "two_in_one" else ""
    )
    return PROMPT_TEMPLATE.format(
        n=n,
        description=category.description,
        label_instruction=LABEL_INSTRUCTIONS[category.label],
        style=style_text,
    )


def call_seed(category: str, style: str) -> int:
    """A fixed seed per (category, style), independent of the list's order."""
    digest = hashlib.sha256(f"{SEED}/{category}/{style}".encode()).digest()
    return int.from_bytes(digest[:4], "big") % 2**31


# --- The LLM cache ------------------------------------------------------------------------------------------------

type Complete = Callable[[str, dict[str, Any]], Awaitable[str]]


class LlmCache:
    """Responses on disk, keyed by a hash of (model, prompt, params) (CLAUDE.md): a rerun calls nothing."""

    def __init__(self, directory: Path, model: str, complete: Complete) -> None:
        self.directory = directory
        self.model = model
        self._complete = complete
        self.calls = 0

    def key(self, prompt: str, params: dict[str, Any]) -> str:
        blob = json.dumps(
            {"model": self.model, "prompt": prompt, "params": params}, sort_keys=True
        )
        return hashlib.sha256(blob.encode()).hexdigest()

    async def get(self, prompt: str, params: dict[str, Any]) -> str:
        path = self.directory / f"{self.key(prompt, params)}.json"
        if path.exists():
            return str(json.loads(path.read_text(encoding="utf-8"))["response"])
        self.calls += 1
        response = await self._complete(prompt, params)
        self.directory.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(
            json.dumps(
                {
                    "model": self.model,
                    "prompt": prompt,
                    "params": params,
                    "response": response,
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        tmp.replace(path)
        return response


# --- Generation and filtering -------------------------------------------------------------------------------------


@dataclass(frozen=True)
class ReviewEntry:
    query_id: str  # the id the reviewer saw; ids can change on later runs, so matching is by text and label
    label: Label
    text: str
    reason: str


@dataclass(frozen=True)
class Review:
    reviewer: str = ""
    removed: tuple[ReviewEntry, ...] = ()
    # Queries that take another label than their category's; `label` is the new one.
    relabelled: tuple[ReviewEntry, ...] = ()
    kept: tuple[ReviewEntry, ...] = ()
    sha256: str = ""


def load_review(path: Path = DEFAULT_REVIEW) -> Review:
    """The reviewer's decisions, or an empty review when the file does not exist yet. Raises `SyntheticDataError`
    naming what is wrong in a malformed file."""
    if not path.exists():
        return Review()
    try:
        raw = path.read_bytes()
        document: Any = yaml.safe_load(raw)
    except (OSError, yaml.YAMLError) as exc:
        raise SyntheticDataError(f"cannot read {path}: {exc}") from exc
    if not isinstance(document, dict) or not isinstance(document.get("reviewer"), str):
        raise SyntheticDataError(f"{path} must name its `reviewer`")

    def entries(key: str) -> tuple[ReviewEntry, ...]:
        items = document.get(key) or []
        if not isinstance(items, list):
            raise SyntheticDataError(f"{path}: `{key}` must be a list")
        out = []
        for item in items:
            fields = ("id", "label", "text", "reason")
            if (
                not isinstance(item, dict)
                or not all(isinstance(item.get(f), str) and item[f] for f in fields)
                or item["label"] not in LABELS
            ):
                raise SyntheticDataError(
                    f"{path}: every `{key}` entry needs an id, a label (live or static), a text and a reason: {item}"
                )
            out.append(
                ReviewEntry(item["id"], item["label"], item["text"], item["reason"])
            )
        return tuple(out)

    return Review(
        document["reviewer"],
        entries("removed"),
        entries("relabelled"),
        entries("kept"),
        hashlib.sha256(raw).hexdigest(),
    )


@dataclass(frozen=True)
class Candidate:
    text: str
    label: Label
    category: str
    style: str
    generator: str
    prompt_sha256: str


def parse_messages(response: str) -> list[str]:
    """One message per non-blank line, without list marks, speaker labels or wrapping quotes."""
    out = []
    for line in response.splitlines():
        text = _LIST_MARK.sub("", line).strip().strip('"“”').strip()
        text = SPEAKER_PREFIX.sub("", text).strip('"“”').strip()
        if text:
            out.append(text)
    return out


def is_message(text: str) -> bool:
    """Not too short or long, and not a heading such as "Here are 12 messages:"."""
    return MIN_CHARS <= len(text) <= MAX_CHARS and not text.endswith(":")


async def generate(
    plan: Plan, cache: LlmCache, max_tokens: int
) -> tuple[list[Candidate], Counter[str]]:
    """Every (category, style) call, in list order; messages past the first `PER_CALL` of a call are ignored."""
    candidates: list[Candidate] = []
    drops: Counter[str] = Counter()
    for category in plan.categories:
        for style, instruction in plan.styles.items():
            if category.styles is not None and style not in category.styles:
                continue
            prompt = build_prompt(category, style, instruction)
            params = {
                "temperature": TEMPERATURE,
                "max_tokens": max_tokens,
                "seed": call_seed(category.name, style),
            }
            generator = f"{cache.model} temperature={TEMPERATURE} max_tokens={max_tokens} seed={params['seed']}"
            prompt_sha = hashlib.sha256(prompt.encode()).hexdigest()
            kept = 0
            for text in parse_messages(await cache.get(prompt, params)):
                if kept == PER_CALL:
                    break
                if not is_message(text):
                    drops["format"] += 1
                    continue
                kept += 1
                candidates.append(
                    Candidate(
                        text,
                        category.label,
                        category.name,
                        style,
                        generator,
                        prompt_sha,
                    )
                )
    return candidates, drops


def normalised(text: str) -> str:
    return " ".join(text.casefold().split())


def max_cosine(vectors: np.ndarray, others: np.ndarray) -> np.ndarray:
    """For each row of `vectors`, its highest cosine to any row of `others` (both L2-normalised), in blocks."""
    if len(others) == 0 or len(vectors) == 0:
        return np.full(len(vectors), -1.0, dtype=np.float32)
    best = np.full(len(vectors), -1.0, dtype=np.float32)
    x = np.ascontiguousarray(vectors, dtype=np.float32)
    y = np.ascontiguousarray(others, dtype=np.float32)
    for start in range(0, len(y), BLOCK_ROWS):
        np.maximum(best, (x @ y[start : start + BLOCK_ROWS].T).max(axis=1), out=best)
    return best


type Embed = Callable[[Sequence[str]], np.ndarray]


@dataclass
class Result:
    queries: pd.DataFrame
    drops: Counter[str] = field(default_factory=Counter)
    generated: int = 0
    review: Review = field(default_factory=Review)
    # The reviewer's removals and relabels that matched a query in this run.
    removed_found: frozenset[str] = frozenset()
    relabelled_found: frozenset[str] = frozenset()
    # Ids of the queries the account boundary relabelled static.
    boundary: frozenset[str] = frozenset()


def filter_and_split(
    candidates: Sequence[Candidate],
    drops: Counter[str],
    embed: Embed,
    dev_vectors: np.ndarray,
    held_out_vectors: np.ndarray,
    vocabulary: EnglishVocabulary,
    review: Review | None = None,
) -> Result:
    """Apply the reviewer's relabels and the filters of design decision 15, split whole clusters 80/20 per category
    (seed 42), number the queries, then drop the reviewer's removals. They go last, so every other query keeps the
    id it was reviewed under."""
    review = review or Review()
    relabel_of = {normalised(r.text): r for r in review.relabelled}
    boundary_keys: set[str] = set()
    generated = len(candidates) + drops["format"]
    seen: set[str] = set()
    kept: list[Candidate] = []
    for candidate in candidates:
        key = normalised(candidate.text)
        if key in seen:
            drops["duplicate"] += 1
            continue
        seen.add(key)
        # The reviewer's relabel wins over the account boundary, and both are exempt from the personal filter; the
        # reviewer's also from the language filter. The identifier and held-out filters apply to every query.
        entry = relabel_of.get(key)
        if entry is not None:
            candidate = replace(candidate, label=entry.label)
        else:
            label = boundary_label(candidate.category, candidate.label, candidate.text)
            if label != candidate.label:
                candidate = replace(candidate, label=label)
                boundary_keys.add(key)
        if identifier_kind(candidate.text):
            drops["identifier"] += 1
        elif entry is None and is_non_english(candidate.text, vocabulary):
            drops["non_english"] += 1
        elif (
            entry is None
            and key not in boundary_keys
            and candidate.label == "static"
            and matches_personal_pattern(candidate.text)
        ):
            drops["personal"] += 1
        else:
            kept.append(candidate)

    vectors = (
        embed([c.text for c in kept]) if kept else np.zeros((0, 1), dtype=np.float32)
    )
    near_dev = max_cosine(vectors, dev_vectors) >= THRESHOLD
    near_held = max_cosine(vectors, held_out_vectors) >= THRESHOLD
    keep = np.ones(len(kept), dtype=bool)
    for i in range(len(kept)):
        if near_dev[i]:
            drops["near_dev_hard_case"] += 1
            keep[i] = False
        elif near_held[i]:
            drops["near_held_out"] += 1
            keep[i] = False
    kept = [c for c, k in zip(kept, keep, strict=True) if k]
    vectors = vectors[keep]

    frame = pd.DataFrame(
        {
            "text": [c.text for c in kept],
            "label": [c.label for c in kept],
            "category": [c.category for c in kept],
            "style": [c.style for c in kept],
            "generator": [c.generator for c in kept],
            "prompt_sha256": [c.prompt_sha256 for c in kept],
        }
    )
    if len(frame):
        roots = (
            component_roots(vectors) if len(frame) > 1 else np.zeros(1, dtype=np.int64)
        )
        frame["cluster"] = [f"syn-{int(r) + 1:05d}" for r in roots]
        # A cluster with both labels keeps its live messages: a wrong "static" could be cached for one customer.
        mixed = frame.groupby("cluster")["label"].transform("nunique") > 1
        conflicted = mixed & (frame["label"] == "static")
        drops["label_conflict"] += int(conflicted.sum())
        frame = frame[~conflicted].reset_index(drop=True)
    else:
        frame["cluster"] = pd.Series(dtype=str)
    frame["split"] = _split(frame)
    frame = frame.drop(columns="cluster")
    frame.insert(0, "query_id", [f"syn-{i:05d}" for i in range(1, len(frame) + 1)])
    removal_of = {(normalised(r.text), r.label): r.query_id for r in review.removed}
    keys = [
        (normalised(t), lab)
        for t, lab in zip(frame["text"], frame["label"], strict=True)
    ]
    removed = np.asarray([key in removal_of for key in keys], dtype=bool)
    drops["reviewer_removed"] += int(removed.sum())
    found = frozenset(removal_of[k] for k in keys if k in removal_of)
    frame = frame[~removed].reset_index(drop=True)
    final = {
        (normalised(t), lab): qid
        for qid, t, lab in zip(
            frame["query_id"], frame["text"], frame["label"], strict=True
        )
    }
    relabelled = frozenset(
        r.query_id for r in review.relabelled if (normalised(r.text), r.label) in final
    )
    boundary = frozenset(
        qid for (key, lab), qid in final.items() if key in boundary_keys
    )
    return Result(frame, drops, generated, review, found, relabelled, boundary)


def _split(frame: pd.DataFrame) -> list[str]:
    """Whole clusters to train or validation, 80/20 within each cluster's majority category."""
    if not len(frame):
        return []
    rng = np.random.default_rng(SEED)
    majority = (
        frame.groupby("cluster")["category"]
        .agg(lambda s: min(Counter(s).items(), key=lambda kv: (-kv[1], kv[0]))[0])
        .to_dict()
    )
    sizes = frame["cluster"].value_counts().to_dict()
    split_of: dict[str, str] = {}
    for category in sorted(set(majority.values())):
        groups = [
            (c, int(sizes[c])) for c in sorted(majority) if majority[c] == category
        ]
        split_of.update(assign_groups(groups, rng, SPLIT_TARGETS))
    return [split_of[c] for c in frame["cluster"]]


# --- Outputs ------------------------------------------------------------------------------------------------------


def _words(text: str) -> list[str]:
    return _WORD.findall(text.casefold().replace("\u2019", "'"))


def _frame_starts(words: Sequence[str], frames: Sequence[tuple[str, ...]]) -> list[int]:
    return [
        i
        for i in range(len(words))
        for frame in frames
        if tuple(words[i : i + len(frame)]) == frame
    ]


def _my_noun_after(words: Sequence[str], start: int, nouns: frozenset[str]) -> bool:
    """ "my" after `start`, followed within three words by one of `nouns`."""
    return any(
        words[i] == "my" and nouns.intersection(words[i + 1 : i + 1 + PERSONAL_WINDOW])
        for i in range(start, len(words))
    )


# --- The account boundary (design decision 15) ---------------------------------------------------------------------
# Bitext labels account-access troubleshooting (recover_password, registration_problems) and changing a shipping
# address (change_shipping_address) static: the steps are the same for everyone. A live-category message of that kind
# takes the static label, unless it asks about an account's current state or for the asker's own data.
BOUNDARY_EXCLUDED_CATEGORIES = frozenset({"someone_elses_data"})
BOUNDARY_WINDOW = 4
_SIGN_IN = (
    ("sign", "in"),
    ("signin",),
    ("signing", "in"),
    ("log", "in"),
    ("login",),
    ("logging", "in"),
    ("log", "on"),
    ("logon",),
    ("sign", "up"),
    ("signup",),
    ("signing", "up"),
    ("register",),
    ("registering",),
    ("registration",),
    ("access",),
)
SIGN_IN_TROUBLE = frozenset(
    {
        "can't", "cant", "cannot", "unable", "couldn't", "couldnt", "won't", "wont", "not", "don't", "dont",
        "didn't", "didnt", "lost", "trouble", "problem", "problems", "issue", "issues", "error", "errors",
        "fails", "failing", "failed", "keeps", "stuck",
    }
)  # fmt: skip
VERIFY_OBJECTS = frozenset({"email", "account", "code"})
ADDRESS_CHANGES = frozenset(
    {"change", "changing", "update", "updating", "edit", "editing", "modify", "amend", "switch", "add", "adding", "set"}
)  # fmt: skip
ADDRESS_NOT = frozenset({"email", "ip"})
ACCOUNT_STATE_NOUNS = frozenset(
    {"account", "accounts", "profile", "email", "membership"}
)
ACCOUNT_STATES = frozenset(
    {
        "locked", "disabled", "suspended", "blocked", "deactivated", "closed", "banned", "frozen", "restricted",
        "verified", "unverified", "active", "inactive", "flagged", "terminated", "hold", "standing", "pending",
    }
)  # fmt: skip
REQUEST_PROGRESS = (
    ("went", "through"),
    ("gone", "through"),
    ("go", "through"),
    ("been", "processed"),
    ("been", "updated"),
    ("been", "changed"),
)
OWN_DATA_FRAMES = (
    ("confirm", "my"),
    ("tell", "me", "my"),
    ("tell", "me", "what"),
    ("remind", "me"),
    ("i", "set"),
    ("i", "used"),
    ("i", "chose"),
)


def _boundary_words(text: str) -> list[list[str]]:
    """Each sentence's words, with hyphens removed ("sign-in", "e-mail", "re-activate")."""
    return [_words(sentence.replace("-", "")) for sentence in _SENTENCE_END.split(text)]


def _keeps_live(words: Sequence[str]) -> bool:
    """An account's current state ("is my account locked"), a request's progress, or the asker's own data."""
    if _frame_starts(words, REQUEST_PROGRESS) or _frame_starts(words, OWN_DATA_FRAMES):
        return True
    for i, word in enumerate(words):
        near = words[max(0, i - 3) : i + 4]
        if word in ACCOUNT_STATE_NOUNS and ACCOUNT_STATES.intersection(near):
            return True
        if word in ("what", "what's", "whats") and "my" in words[i + 1 : i + 4]:
            return True
    return False


def account_boundary(text: str) -> str | None:
    """The kind of account-access troubleshooting or address change the message is, or None if it is neither or it
    asks about an account's state or the asker's own data: `sign_in`, `password`, `verify`, `reactivate` or
    `address`."""
    sentences = _boundary_words(text)
    if any(_keeps_live(words) for words in sentences):
        return None
    for words in sentences:
        for i in _frame_starts(words, _SIGN_IN):
            if SIGN_IN_TROUBLE.intersection(
                words[max(0, i - BOUNDARY_WINDOW) : i + BOUNDARY_WINDOW + 1]
            ):
                return "sign_in"
        for i, word in enumerate(words):
            near = words[max(0, i - 3) : i + 4]
            if word.startswith("password"):
                return "password"
            if word.startswith("verif") and VERIFY_OBJECTS.intersection(near):
                return "verify"
            if word.startswith("reactivat"):
                return "reactivate"
            if (
                word in ("address", "location")
                and (i == 0 or words[i - 1] not in ADDRESS_NOT)
                and ADDRESS_CHANGES.intersection(words[max(0, i - BOUNDARY_WINDOW) : i])
            ):
                return "address"
    return None


def boundary_label(category: str, label: Label, text: str) -> Label:
    """The label after the account boundary: static for a live message the boundary covers, otherwise unchanged."""
    if (
        label == "live"
        and category not in BOUNDARY_EXCLUDED_CATEGORIES
        and account_boundary(text)
    ):
        return "static"
    return label


def matches_personal_pattern(text: str) -> bool:
    """Within a sentence: "my" then an order, account or payment noun, or "I" then a past event, each within three
    words. From a how-to frame to the end of its sentence, matches do not count, unless the sentence also holds a
    state frame."""
    for sentence in _SENTENCE_END.split(text):
        words = _words(sentence)
        how_to = [
            i
            for i in _frame_starts(words, HOW_TO_FRAMES)
            if not (
                words[i : i + 2] == ["can", "i"] and i > 0 and words[i - 1] == "how"
            )
        ]
        exempt_from = len(words)
        if how_to and not _frame_starts(words, STATE_FRAMES):
            start = min(how_to)
            bare_can_i = words[start : start + 2] == ["can", "i"]
            if not (bare_can_i and _my_noun_after(words, start, CAN_I_NOUNS)):
                exempt_from = start
        for i, word in enumerate(words[:exempt_from]):
            after = words[i + 1 : i + 1 + PERSONAL_WINDOW]
            if word == "my" and PERSONAL_NOUNS.intersection(after):
                return True
            if word in SUBJECT_I and PAST_EVENTS.intersection(after):
                return True
    return False


def sounds_personal(text: str) -> bool:
    """The spot-check flag: within a sentence, a first-person word within three words of an account noun. From a
    question frame ("how do I", "can I") to the end of its sentence, first-person words are ignored."""
    for sentence in _SENTENCE_END.split(text):
        words = _words(sentence)
        end = len(words)
        for i in range(1, len(words)):
            if words[i] == "i" and words[i - 1] in QUESTION_FRAME:
                end = i
                break
        first = [i for i, w in enumerate(words[:end]) if w in FIRST_PERSON]
        nouns = [i for i, w in enumerate(words) if w in ACCOUNT_NOUNS]
        if any(abs(i - j) <= FLAG_WINDOW for i in first for j in nouns):
            return True
    return False


def _cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def spot_check(queries: pd.DataFrame) -> str:
    flagged = queries[
        (queries["label"] == "static") & queries["text"].map(sounds_personal)
    ]
    lines = [
        "# Spot-check: synthetic live-data queries",
        "",
        "Written by `make data-live-synthetic` (add-live-data-bypass, task 7.3). For the reviewer: first every",
        "static query that sounds personal (a first-person word within three words of an account noun; from a",
        'question frame such as "how do I" or "can I" to the end of its sentence, first-person words are ignored),',
        f"then a stratified random sample of {SPOT_CHECK_PER_CATEGORY} queries per category (seed {SEED}). Flags",
        "change nothing. Static queries matching a personal pattern were already dropped (see the data card).",
        "",
        f"## Flagged static queries ({len(flagged)})",
        "",
    ]
    if len(flagged):
        lines += ["| Id | Category | Style | Text |", "|---|---|---|---|"]
        lines += [
            f"| {r.query_id} | {r.category} | {r.style} | {_cell(r.text)} |"
            for r in flagged.itertuples()
        ]
    else:
        lines.append("None.")
    parts = [
        group.sample(min(SPOT_CHECK_PER_CATEGORY, len(group)), random_state=SEED)
        for _, group in sorted(queries.groupby("category"), key=lambda kv: str(kv[0]))
    ]
    sample = (
        pd.concat(parts).sort_values(["label", "category", "query_id"])
        if parts
        else queries.iloc[:0]
    )
    lines += [
        "",
        f"## Sample: {SPOT_CHECK_PER_CATEGORY} per category ({len(sample)})",
        "",
        "| Id | Label | Category | Style | Text |",
        "|---|---|---|---|---|",
    ]
    lines += [
        f"| {r.query_id} | {r.label} | {r.category} | {r.style} | {_cell(r.text)} |"
        for r in sample.itertuples()
    ]
    return "\n".join(lines) + "\n"


def write_queries(queries: pd.DataFrame, path: Path) -> str:
    """Write the Parquet file (no timestamps, so the same rows give the same bytes); return its SHA-256."""
    path.parent.mkdir(parents=True, exist_ok=True)
    table = pa.Table.from_pandas(queries, preserve_index=False)
    pq.write_table(table.replace_schema_metadata(None), path, compression="zstd")
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _count_table(queries: pd.DataFrame, by: str) -> list[str]:
    counts = queries.groupby([by, "split"]).size().unstack(fill_value=0)
    for split in ("train", "validation"):
        if split not in counts:
            counts[split] = 0
    rows = [f"| {by.capitalize()} | Train | Validation | Total |", "|---|---|---|---|"]
    for name, row in counts.sort_index().iterrows():
        rows.append(
            f"| {name} | {row['train']} | {row['validation']} | {row['train'] + row['validation']} |"
        )
    return rows


def _review_section(result: Result) -> list[str]:
    review = result.review
    lines = ["## Reviewer's spot-check", ""]
    if not review.reviewer:
        return lines + ["Not reviewed yet: no review file.", ""]
    lines += [
        f"Reviewed by {review.reviewer} (`{DEFAULT_REVIEW}`, SHA-256 `{review.sha256}`). Removed queries are matched",
        "by text and label, so they stay removed on later runs even if ids change; the id is the one reviewed.",
        "",
        "Removed:",
        "",
        "| Id | Label | Text | Reason | In this run |",
        "|---|---|---|---|---|",
    ]
    lines += [
        f"| {r.query_id} | {r.label} | {_cell(r.text)} | {_cell(r.reason)} | "
        f"{'removed' if r.query_id in result.removed_found else 'not generated'} |"
        for r in review.removed
    ]
    if review.relabelled:
        lines += [
            "",
            "Relabelled (they take the new label, not their category's; matched by text). The personal and language",
            "filters never drop them:",
            "",
            "| Id | New label | Text | Reason | In this run |",
            "|---|---|---|---|---|",
        ]
        lines += [
            f"| {r.query_id} | {r.label} | {_cell(r.text)} | {_cell(r.reason)} | "
            f"{'relabelled' if r.query_id in result.relabelled_found else 'not in this run'} |"
            for r in review.relabelled
        ]
    if review.kept:
        lines += [
            "",
            "Kept after review:",
            "",
            "| Id | Label | Text | Reason |",
            "|---|---|---|---|",
        ]
        lines += [
            f"| {r.query_id} | {r.label} | {_cell(r.text)} | {_cell(r.reason)} |"
            for r in review.kept
        ]
    return lines + [""]


def _boundary_section(result: Result) -> list[str]:
    rows = result.queries[result.queries["query_id"].isin(result.boundary)]
    excluded = ", ".join(f"`{c}`" for c in sorted(BOUNDARY_EXCLUDED_CATEGORIES))
    lines = [
        "## Account boundary",
        "",
        "Bitext labels account-access troubleshooting (`recover_password`, `registration_problems`) and changing a",
        f"shipping address (`change_shipping_address`) static. A message in a live category other than {excluded}",
        "takes the static label when it is about signing in or signing up going wrong, a password, verifying an email,",
        "account or code, reactivating an account, or changing or adding an address or delivery location, unless any sentence asks about an account's current state (an account, profile,",
        "email or membership near "
        + ", ".join(f"`{w}`" for w in sorted(ACCOUNT_STATES))
        + "), a request's progress ("
        + ", ".join(f'"{" ".join(f)}"' for f in REQUEST_PROGRESS)
        + ') or the asker\'s own data ("what" or "what\'s" followed within three words by "my", '
        + ", ".join(f'"{" ".join(f)}"' for f in OWN_DATA_FRAMES)
        + "). The personal filter does not drop these messages. A reviewer's relabel wins over this rule.",
        "",
        f"Relabelled static by the boundary in this run ({len(rows)}):",
        "",
        "| Id | Category | Kind | Text |",
        "|---|---|---|---|",
    ]
    lines += [
        f"| {r.query_id} | {r.category} | {account_boundary(r.text)} | {_cell(r.text)} |"
        for r in rows.itertuples()
    ]
    return lines + [""]


def card(
    result: Result,
    plan: Plan,
    plan_path: Path,
    queries_sha256: str,
    model: str,
    max_tokens: int,
) -> str:
    q = result.queries
    lines = [
        "# Data card: synthetic live-data queries",
        "",
        "Written by `scripts/generate_live_data_synthetic.py` (`make data-live-synthetic`, add-live-data-bypass,",
        "design decision 15). Do not edit by hand. Training reads only the `train` and `validation` rows.",
        "",
        "## What and why",
        "",
        "Short customer-support messages for training the live-data classifier. Bitext's labels come from its",
        "intents, so a model trained on them alone learns topics, not whether a question is about the asker's own",
        "data. These queries teach that contrast: each takes its category's label, `live` for questions about the",
        "asker's (or another named person's) records, `static` for general questions on the same topics. Labels are",
        "per category, not per query; the reviewer spot-checks a sample (`spot_check.md`) before training.",
        "",
        "## How they were made",
        "",
        f"- Generator: `{model}` through the gateway's Ollama provider, temperature {TEMPERATURE},",
        f"  max_tokens {max_tokens}, {PER_CALL} messages asked per call, one fixed seed per category and style.",
        (
            f"- {len(plan.categories)} categories, each in every one of {len(plan.styles)} styles unless it lists"
            f" fewer: {plan.calls} calls, every response cached in `{LLM_CACHE_DIR}` (keyed by model, prompt and"
            " parameters)."
        ),
        f"- Category list: `{plan_path}` (SHA-256 `{plan.sha256}`).",
        "- Prompt template (`{label_instruction}` and the two-in-one note follow the category's label):",
        "",
        "```text",
        PROMPT_TEMPLATE,
        "```",
        "",
        "Label instructions:",
        "",
    ]
    lines += [f"- `{label}`: {text}" for label, text in LABEL_INSTRUCTIONS.items()]
    lines += [
        "",
        "## Filters",
        "",
        f"{result.generated} messages were generated; {len(q)} are kept. Dropped, by reason (each message counted",
        "once, at the first filter it fails):",
        "",
        "| Reason | Dropped | Meaning |",
        "|---|---|---|",
    ]
    lines += [
        f"| {reason} | {result.drops.get(reason, 0)} | {meaning} |"
        for reason, meaning in DROP_REASONS.items()
    ]
    lines += [
        "",
        'Personal patterns (static messages only): "my" followed within three words by one of '
        + ", ".join(f"`{n}`" for n in _PERSONAL_NOUNS)
        + ' (or its plural); or "I" ('
        + ", ".join(f"`{w}`" for w in sorted(SUBJECT_I))
        + ") followed within three words by one of "
        + ", ".join(f"`{w}`" for w in sorted(PAST_EVENTS))
        + ". Each within a sentence. From a how-to frame ("
        + ", ".join(f'"{" ".join(f)}"' for f in HOW_TO_FRAMES)
        + ") to the end of its sentence, matches do not count, unless the sentence also holds a state frame ("
        + ", ".join(f'"{" ".join(f)}"' for f in STATE_FRAMES)
        + '), or the frame is a bare "can I" followed in its sentence by "my" and one of '
        + ", ".join(f"`{n}`" for n in _CAN_I_NOUNS)
        + " (or its plural).",
        "",
        "The held-out check looks up the cached vectors of every row of `queries_test` and `replay_test` (Bitext and",
        "Arena). This card records only how many synthetic messages it dropped, never a held-out text: the one",
        'exception to "test splits are read only by `make final-eval`", asked for by the reviewer.',
        "",
        *_review_section(result),
        *_boundary_section(result),
        "## Split",
        "",
        f"Near-duplicates (cosine {THRESHOLD} or more) form clusters, and whole clusters go to train or validation",
        f"80/20 within each cluster's majority category (seed {SEED}). The committed manifest is not involved.",
        "",
        "## Counts",
        "",
    ]
    lines += (
        _count_table(q, "label")
        + [""]
        + _count_table(q, "category")
        + [""]
        + _count_table(q, "style")
    )
    lines += [
        "",
        "## Fingerprint (SHA-256)",
        "",
        f"- `{QUERIES_FILE}`: `{queries_sha256}`",
    ]
    return "\n".join(lines) + "\n"


async def build(
    plan: Plan,
    plan_path: Path,
    cache: LlmCache,
    max_tokens: int,
    embed: Embed,
    dev_vectors: np.ndarray,
    held_out_vectors: np.ndarray,
    vocabulary: EnglishVocabulary,
    out_dir: Path = OUT_DIR,
    review: Review | None = None,
) -> Result:
    """Generate, filter and split; write the queries, the data card and the spot-check file into `out_dir`."""
    candidates, drops = await generate(plan, cache, max_tokens)
    result = filter_and_split(
        candidates, drops, embed, dev_vectors, held_out_vectors, vocabulary, review
    )
    if not len(result.queries):
        raise SyntheticDataError(
            "every generated message was dropped; nothing to write"
        )
    sha = write_queries(result.queries, out_dir / QUERIES_FILE)
    (out_dir / CARD_FILE).write_text(
        card(result, plan, plan_path, sha, cache.model, max_tokens), encoding="utf-8"
    )
    (out_dir / SPOT_CHECK_FILE).write_text(spot_check(result.queries), encoding="utf-8")
    return result
