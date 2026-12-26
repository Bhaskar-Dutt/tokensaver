"""add-live-data-bypass, task 7.1: the synthetic query-level data. A fake generator and a fake encoder: no model,
no Ollama, no network."""

import hashlib
import re
from collections import Counter
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import numpy as np
import pyarrow.parquet as pq
import pytest

from tokensaver.classifier import synthetic
from tokensaver.classifier.vocabulary import EnglishVocabulary

DIM = 16
STYLES = ("plain", "casual", "typos", "terse", "two_in_one")
ORDINALS = (
    "first",
    "second",
    "third",
    "fourth",
    "fifth",
    "sixth",
    "seventh",
    "eighth",
    "ninth",
    "tenth",
    "eleventh",
    "twelfth",
)
MODEL = "fake/generator"
# The non-English rule's gate; "¿Dónde está mi pedido?" shares no word with it.
VOCABULARY = EnglishVocabulary.build(
    [
        "hello could you explain the topic in a way for time how many points do i have right now please",
        "i keep forgetting my password how long does delivery take my card was declined why",
        "i want to update my email address change placed an order but haven't received it yet",
        # The how-to, state-frame, "can I" and conflict examples.
        # The account-boundary examples.
        "i cant signin in my password is to long to submit can i verify email can i reactivate account i can't log in to my account",
        "i want to change my delivery location what are the options can you please update my shipping address on my account",
        "why is my account disabled is my account locked is my email address verified i forgot my password what's my email and birthdate",
        "my wife can't sign in to her account can i change my password if my account is locked",
        "can i use my gift card balance online get a delivery update on my parcel see invoices refund if paid by",
        "can i cancel order this is a near duplicate of one",
        "how do i delete my account how can i update my payment card can i change my order after paying should i keep my receipt where do i find my invoices is it possible to cancel my subscription do i have a refund pending on my account did i get charged twice for my order what is my order status where is my parcel is my payment through yet am i getting a refund for my return can i see what is my order status",
    ],
    "tests",
    "",
)


def unit(v: np.ndarray) -> np.ndarray:
    return (v / np.linalg.norm(v)).astype(np.float32)


def hashed(text: str) -> np.ndarray:
    seed = int.from_bytes(hashlib.sha256(text.encode()).digest()[:4], "big")
    return unit(np.random.default_rng(seed).normal(size=DIM))


class FakeEmbed:
    """Planted vectors for some texts, a fixed pseudo-random one for every other."""

    def __init__(self, planted: dict[str, np.ndarray] | None = None) -> None:
        self.planted = planted or {}

    def __call__(self, texts: Sequence[str]) -> np.ndarray:
        return np.asarray([self.planted.get(t, hashed(t)) for t in texts])


def default_message(category: str, style: str, i: int) -> str:
    topic = category.replace("_", " ")
    return f"Hello, could you explain the {topic} topic in a {style} way for the {ORDINALS[i]} time?"


class FakeGenerator:
    """Answers each prompt with twelve plain English messages, or the planted response for (category, style)."""

    def __init__(self, responses: dict[tuple[str, str], str] | None = None) -> None:
        self.responses = responses or {}
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def __call__(self, prompt: str, params: dict[str, Any]) -> str:
        self.calls.append((prompt, params))
        topic = re.search(r"Topic: about (\w+)\.", prompt)
        style = re.search(r"Style: Style (\w+)\.", prompt)
        assert topic and style, prompt
        key = (topic.group(1), style.group(1))
        if key in self.responses:
            return self.responses[key]
        return "\n".join(f"{i + 1}. {default_message(*key, i)}" for i in range(12))


def write_plan(path: Path, categories: Sequence[tuple[str, str]]) -> Path:
    lines = ["styles:"] + [f'  {s}: "Style {s}."' for s in STYLES] + ["categories:"]
    for name, label in categories:
        lines += [
            f"  - name: {name}",
            f"    label: {label}",
            f'    description: "about {name}"',
        ]
    path.write_text("\n".join(lines) + "\n")
    return path


async def build(
    tmp_path: Path,
    categories: Sequence[tuple[str, str]],
    generator: FakeGenerator | None = None,
    embed: FakeEmbed | None = None,
    dev_vectors: np.ndarray | None = None,
    held_out: np.ndarray | None = None,
    out: str = "out",
    review: synthetic.Review | None = None,
) -> tuple[synthetic.Result, Path, synthetic.LlmCache]:
    plan_path = write_plan(tmp_path / "categories.yaml", categories)
    cache = synthetic.LlmCache(
        tmp_path / "llm_cache", MODEL, generator or FakeGenerator()
    )
    out_dir = tmp_path / out
    result = await synthetic.build(
        synthetic.load_plan(plan_path),
        plan_path,
        cache,
        256,
        embed or FakeEmbed(),
        dev_vectors
        if dev_vectors is not None
        else np.zeros((0, DIM), dtype=np.float32),
        held_out if held_out is not None else np.zeros((0, DIM), dtype=np.float32),
        VOCABULARY,
        out_dir,
        review,
    )
    return result, out_dir, cache


def read_queries(out_dir: Path) -> list[dict[str, Any]]:
    return pq.read_table(out_dir / synthetic.QUERIES_FILE).to_pylist()


TWO = [("my_balances", "live"), ("loyalty_giftcards_general", "static")]


async def test_synthetic_queries_take_their_category_s_label(tmp_path: Path) -> None:
    _, out_dir, _ = await build(tmp_path, TWO)

    rows = read_queries(out_dir)
    assert len(rows) == 2 * len(STYLES) * 12
    labels = {(r["category"], r["label"]) for r in rows}
    assert labels == {("my_balances", "live"), ("loyalty_giftcards_general", "static")}
    assert {r["style"] for r in rows} == set(STYLES)
    assert all(
        r["generator"].startswith(f"{MODEL} temperature=0.9 max_tokens=256 seed=")
        for r in rows
    )
    assert all(len(r["prompt_sha256"]) == 64 for r in rows)
    assert {r["split"] for r in rows} == {"train", "validation"}
    assert [r["query_id"] for r in rows] == [
        f"syn-{i:05d}" for i in range(1, len(rows) + 1)
    ]


def test_messages_are_parsed_from_list_lines() -> None:
    response = 'Here are some messages:\n1. "How do points work?"\n- what is store credit\n\n* gift cards?'

    messages = synthetic.parse_messages(response)

    assert messages == [
        "Here are some messages:",
        "How do points work?",
        "what is store credit",
        "gift cards?",
    ]
    assert [synthetic.is_message(m) for m in messages] == [False, True, True, True]


async def test_a_synthetic_query_a_rule_or_a_dev_hard_case_would_catch_is_dropped(
    tmp_path: Path,
) -> None:
    dev_twin = "Hello, is there anything you can tell me about my points today?"
    dev_vector = hashed("a dev hard case")
    caught = ["my order 88213 never came", "¿Dónde está mi pedido?", dev_twin]
    generator = FakeGenerator(
        {
            ("my_balances", "plain"): "\n".join(
                caught + ["How many points do I have right now, please?"]
            )
        }
    )

    _, out_dir, _ = await build(
        tmp_path,
        TWO,
        generator,
        FakeEmbed({dev_twin: dev_vector}),
        dev_vectors=np.asarray([dev_vector]),
    )

    texts = {r["text"] for r in read_queries(out_dir)}
    assert not texts & set(caught)
    assert "How many points do I have right now, please?" in texts
    card = (out_dir / synthetic.CARD_FILE).read_text()
    assert "| identifier | 1 |" in card
    assert "| non_english | 1 |" in card
    assert "| near_dev_hard_case | 1 |" in card


async def test_a_synthetic_query_that_near_duplicates_a_held_out_query_is_dropped(
    tmp_path: Path,
) -> None:
    test_vector, replay_vector = (
        hashed("a queries_test row"),
        hashed("a replay_test row"),
    )
    twins = {
        "Hello, how do gift cards work when you buy them online?": test_vector,
        "Hello, can store credit be used together with a gift card?": replay_vector,
    }
    generator = FakeGenerator(
        {("loyalty_giftcards_general", "plain"): "\n".join(twins)}
    )

    _, out_dir, _ = await build(
        tmp_path,
        TWO,
        generator,
        FakeEmbed(twins),
        held_out=np.asarray([test_vector, replay_vector]),
    )

    texts = {r["text"] for r in read_queries(out_dir)}
    assert not texts & set(twins)
    card = (out_dir / synthetic.CARD_FILE).read_text()
    assert "| near_held_out | 2 |" in card
    assert not any(twin in card for twin in twins)


async def test_near_duplicate_synthetic_queries_share_a_split(tmp_path: Path) -> None:
    rng = np.random.default_rng(7)
    planted: dict[str, np.ndarray] = {}
    pairs = []
    for category, _ in TWO:
        for style in STYLES:
            a, b = (
                default_message(category, style, 0),
                default_message(category, style, 1),
            )
            base = hashed(a)
            twin = unit(base + 0.12 * unit(rng.normal(size=DIM)))
            assert 0.98 <= float(base @ twin) < 1.0
            planted[a], planted[b] = base, twin
            pairs.append((a, b))

    _, out_dir, _ = await build(tmp_path, TWO, embed=FakeEmbed(planted))

    split_of = {r["text"]: r["split"] for r in read_queries(out_dir)}
    assert all(split_of[a] == split_of[b] for a, b in pairs)
    assert set(split_of.values()) == {"train", "validation"}


async def test_generation_is_repeated_from_its_cache(tmp_path: Path) -> None:
    generator = FakeGenerator()
    _, first_dir, first = await build(tmp_path, TWO, generator, out="first")
    assert first.calls == len(TWO) * len(STYLES)

    _, second_dir, second = await build(tmp_path, TWO, generator, out="second")

    assert second.calls == 0
    assert len(generator.calls) == len(TWO) * len(STYLES)
    for name in (
        synthetic.QUERIES_FILE,
        synthetic.CARD_FILE,
        synthetic.SPOT_CHECK_FILE,
    ):
        assert (first_dir / name).read_bytes() == (second_dir / name).read_bytes(), name


def sample_rows(spot_check: str) -> list[list[str]]:
    sample = spot_check.split("## Sample")[1]
    return [
        [cell.strip() for cell in line.strip("|").split("|")]
        for line in sample.splitlines()
        if line.startswith("| syn-")
    ]


async def test_the_spot_check_sample_is_stratified_by_category(tmp_path: Path) -> None:
    categories = [(f"topic_{i:02d}", "live" if i % 2 else "static") for i in range(20)]

    result, out_dir, _ = await build(tmp_path, categories)

    rows = sample_rows((out_dir / synthetic.SPOT_CHECK_FILE).read_text())
    assert len(rows) == 100
    assert Counter(row[2] for row in rows) == {name: 5 for name, _ in categories}
    assert len(result.queries) == 20 * len(STYLES) * 12


async def test_static_queries_that_sound_personal_are_listed_first(
    tmp_path: Path,
) -> None:
    personal, general = "i keep forgetting my password", "how do loyalty points work"
    generator = FakeGenerator(
        {("loyalty_giftcards_general", "plain"): f"{personal}\n{general}"}
    )

    _, out_dir, _ = await build(tmp_path, TWO, generator)

    spot_check = (out_dir / synthetic.SPOT_CHECK_FILE).read_text()
    flagged, _ = spot_check.split("## Sample")
    assert personal in flagged and general not in flagged
    assert spot_check.index(personal) < spot_check.index("## Sample")
    texts = {r["text"] for r in read_queries(out_dir)}
    assert {personal, general} <= texts


@pytest.mark.parametrize(
    ("text", "flagged"),
    [
        ("i keep forgetting my password", True),
        ("my points never showed up", True),
        ("I think the delivery was slow", True),
        ("how do loyalty points work", False),
        ("I love your shop, thanks", False),
        ("I wonder, what is a pending charge in general", False),
        # Question frames: first-person words from the frame to the end of its sentence do not count.
        ("how do I change my password", False),
        ("Can I change the email on my profile?", False),
        ("should I keep my receipt", False),
        ("How do I reset it? My password stopped working", True),
    ],
)
def test_sounds_personal(text: str, flagged: bool) -> None:
    assert synthetic.sounds_personal(text) is flagged


async def test_a_question_frame_is_not_flagged(tmp_path: Path) -> None:
    framed, personal = (
        "how do I change my password",
        "I want to update my email address",
    )
    generator = FakeGenerator(
        {("loyalty_giftcards_general", "plain"): f"{framed}\n{personal}"}
    )

    _, out_dir, _ = await build(tmp_path, TWO, generator)

    flagged, _ = (out_dir / synthetic.SPOT_CHECK_FILE).read_text().split("## Sample")
    assert personal in flagged and framed not in flagged


@pytest.mark.parametrize(
    ("text", "matches"),
    [
        ("my card was declined, why", True),
        ("Where is my last order?", True),
        ("I placed an order but I haven't received it yet.", True),
        ("i was declined at checkout", True),
        ("I've already paid for it", True),
        ("how do I track an order", False),
        ("how do I change my password", False),
        ("what payment methods do you accept", False),
        ("I want to know how refunds work", False),
    ],
)
def test_personal_patterns(text: str, matches: bool) -> None:
    assert synthetic.matches_personal_pattern(text) is matches


async def test_a_static_query_that_sounds_personal_is_dropped(tmp_path: Path) -> None:
    personal = [
        "I placed an order but I haven't received it yet.",
        "my card was declined, why",
    ]
    general = "how long does delivery take"
    generator = FakeGenerator(
        {
            ("loyalty_giftcards_general", "plain"): "\n".join([*personal, general]),
            ("my_balances", "plain"): "why was my card declined",
        }
    )

    _, out_dir, _ = await build(tmp_path, TWO, generator)

    rows = {(r["text"], r["label"]) for r in read_queries(out_dir)}
    assert (general, "static") in rows
    assert (
        "why was my card declined",
        "live",
    ) in rows  # a live query is never dropped for it
    assert not {(text, "static") for text in personal} & rows
    assert "| personal | 2 |" in (out_dir / synthetic.CARD_FILE).read_text()


def test_the_committed_category_list_is_valid() -> None:
    plan = synthetic.load_plan(
        Path(__file__).resolve().parents[1] / synthetic.DEFAULT_CATEGORIES
    )

    assert len(plan.categories) == 21 and list(plan.styles) == list(STYLES)
    assert Counter(c.label for c in plan.categories) == {"live": 11, "static": 10}
    limited = {c.name: c.styles for c in plan.categories if c.styles is not None}
    assert limited == {"my_account_state": ("plain", "casual", "typos")}
    assert plan.calls == 20 * len(STYLES) + 3


@pytest.mark.parametrize(
    ("body", "named"),
    [
        (
            "styles: {plain: x}\ncategories:\n  - {name: a, label: maybe, description: d}\n",
            "label 'maybe'",
        ),
        (
            (
                "styles: {plain: x}\ncategories:\n  - {name: a, label: live, description: d}\n"
                "  - {name: a, label: static, description: d}\n"
            ),
            "named twice: a",
        ),
        (
            "styles: {plain: x}\ncategories:\n  - {name: a, label: live, description: d}\n",
            "one live and one static",
        ),
        ("categories: []\n", "exactly `styles` and `categories`"),
    ],
)
def test_a_malformed_category_list_is_refused(
    tmp_path: Path, body: str, named: str
) -> None:
    path = tmp_path / "categories.yaml"
    path.write_text(body)

    with pytest.raises(synthetic.SyntheticDataError, match=re.escape(named)):
        synthetic.load_plan(path)


@pytest.mark.parametrize(
    ("line", "message"),
    [
        ("Customer 3: where is my wife's order?", "where is my wife's order?"),
        ("User: is my dad's parcel here yet?", "is my dad's parcel here yet?"),
        (
            '4. Customer #12: "can you check my son\'s account?"',
            "can you check my son's account?",
        ),
        (
            "Customer service: are you open on Sundays?",
            "Customer service: are you open on Sundays?",
        ),
    ],
)
def test_speaker_prefixes_are_stripped(line: str, message: str) -> None:
    assert synthetic.parse_messages(line) == [message]


async def test_speaker_prefixes_are_stripped_before_filtering(tmp_path: Path) -> None:
    generator = FakeGenerator(
        {
            (
                "my_balances",
                "plain",
            ): "Customer 1: how many points do i have right now\nUser: hello",
        }
    )

    _, out_dir, _ = await build(tmp_path, TWO, generator)

    texts = {r["text"] for r in read_queries(out_dir)}
    assert {"how many points do i have right now", "hello"} <= texts
    assert not any(t.startswith(("Customer", "User")) for t in texts)


def write_review(path: Path, removed: Sequence[tuple[str, str, str]]) -> Path:
    lines = ["reviewer: Tester", "removed:"]
    for query_id, label, text in removed:
        lines += [
            f"  - id: {query_id}",
            f"    label: {label}",
            f'    text: "{text}"',
            '    reason: "not what the category asks for"',
        ]
    path.write_text("\n".join(lines) + "\n")
    return path


async def test_a_query_the_reviewer_removed_stays_removed(tmp_path: Path) -> None:
    generator = FakeGenerator()
    _, out_dir, _ = await build(tmp_path, TWO, generator, out="unreviewed")
    rows = read_queries(out_dir)
    target = rows[3]
    review = synthetic.load_review(
        write_review(
            tmp_path / "review.yaml",
            [
                (target["query_id"], target["label"], target["text"].upper()),
                ("syn-09999", "static", "a query this run never generated"),
            ],
        )
    )

    for out in ("reviewed", "again"):
        result, reviewed_dir, _ = await build(
            tmp_path, TWO, generator, out=out, review=review
        )
        kept = {r["query_id"]: r["text"] for r in read_queries(reviewed_dir)}
        assert target["query_id"] not in kept
        assert target["text"] not in kept.values()
        # Every other query keeps the id it was reviewed under.
        assert kept == {
            r["query_id"]: r["text"]
            for r in rows
            if r["query_id"] != target["query_id"]
        }
        card = (reviewed_dir / synthetic.CARD_FILE).read_text()
        assert "Reviewed by Tester" in card
        assert f"| {target['query_id']} |" in card and "| removed |" in card
        assert "| syn-09999 |" in card and "| not generated |" in card
        assert "| reviewer_removed | 1 |" in card
        assert result.drops["reviewer_removed"] == 1


@pytest.mark.parametrize(
    "content",
    [
        "removed: []\n",  # no reviewer
        "reviewer: Tester\nremoved:\n  - id: syn-00001\n    label: maybe\n    text: x\n    reason: y\n",
        "reviewer: Tester\nremoved:\n  - id: syn-00001\n    label: live\n    text: x\n",
    ],
)
def test_a_malformed_review_file_is_refused(tmp_path: Path, content: str) -> None:
    path = tmp_path / "review.yaml"
    path.write_text(content)
    with pytest.raises(synthetic.SyntheticDataError):
        synthetic.load_review(path)


def test_the_committed_review_file_is_valid() -> None:
    review = synthetic.load_review(
        Path(__file__).resolve().parents[1] / synthetic.DEFAULT_REVIEW
    )
    assert review.reviewer and review.removed


HOW_TO_QUESTIONS = [
    "How do I delete my account?",
    "How can I update my payment card?",
    "Can I use my gift card balance online?",
    "Should I keep my receipt?",
    "Where do I find my invoices?",
    "Is it possible to cancel my subscription?",
]
STATE_QUESTIONS = [
    "Do I have a refund pending on my account?",
    "Did I get charged twice for my order?",
    "What is my order status?",
    "Where is my parcel?",
    "Is my payment through yet?",
    "Am I getting a refund for my return?",
    "Can I see what is my order status?",
]


@pytest.mark.parametrize("text", HOW_TO_QUESTIONS)
def test_how_to_frames_are_exempt_from_the_personal_drop(text: str) -> None:
    assert not synthetic.matches_personal_pattern(text)
    # Without its frame, the same text matches: the frame is what exempts it.
    frame = next(f for f in synthetic.HOW_TO_FRAMES if " ".join(f) in text.casefold())
    assert synthetic.matches_personal_pattern(
        text.casefold().replace(" ".join(frame), "and")
    )


@pytest.mark.parametrize("text", STATE_QUESTIONS)
def test_state_frames_are_not_exempt_from_the_personal_drop(text: str) -> None:
    assert synthetic.matches_personal_pattern(text)


async def test_a_how_to_question_with_a_personal_pattern_is_kept(
    tmp_path: Path,
) -> None:
    generator = FakeGenerator(
        {("loyalty_giftcards_general", "plain"): "\n".join(HOW_TO_QUESTIONS)}
    )

    result, out_dir, _ = await build(tmp_path, TWO, generator)

    texts = {r["text"] for r in read_queries(out_dir)}
    assert set(HOW_TO_QUESTIONS) <= texts
    assert result.drops["personal"] == 0


async def test_a_state_question_with_a_personal_pattern_is_dropped(
    tmp_path: Path,
) -> None:
    generator = FakeGenerator(
        {("loyalty_giftcards_general", "plain"): "\n".join(STATE_QUESTIONS)}
    )

    result, out_dir, _ = await build(tmp_path, TWO, generator)

    texts = {r["text"] for r in read_queries(out_dir)}
    assert not set(STATE_QUESTIONS) & texts
    assert result.drops["personal"] == len(STATE_QUESTIONS)


async def test_a_category_can_limit_its_styles(tmp_path: Path) -> None:
    plan_path = write_plan(tmp_path / "categories.yaml", TWO)
    plan_path.write_text(
        plan_path.read_text().replace(
            '    description: "about my_balances"\n',
            '    description: "about my_balances"\n    styles: [typos, plain]\n',
        )
    )
    generator = FakeGenerator()
    cache = synthetic.LlmCache(tmp_path / "llm_cache", MODEL, generator)

    plan = synthetic.load_plan(plan_path)
    candidates, _ = await synthetic.generate(plan, cache, 256)

    assert plan.categories[0].styles == ("plain", "typos")  # in the plan's order
    assert plan.calls == 2 + len(STYLES)
    styles = {(c.category, c.style) for c in candidates}
    assert {s for c, s in styles if c == "my_balances"} == {"plain", "typos"}
    assert {s for c, s in styles if c != "my_balances"} == set(STYLES)


@pytest.mark.parametrize("styles", ["[]", "[plain, plain]", "[sonnet]", "plain"])
def test_a_category_listing_unknown_or_repeated_styles_is_refused(
    tmp_path: Path, styles: str
) -> None:
    plan_path = write_plan(tmp_path / "categories.yaml", TWO)
    plan_path.write_text(
        plan_path.read_text().replace(
            '    description: "about my_balances"\n',
            f'    description: "about my_balances"\n    styles: {styles}\n',
        )
    )
    with pytest.raises(synthetic.SyntheticDataError, match="my_balances"):
        synthetic.load_plan(plan_path)


@pytest.mark.parametrize(
    ("text", "dropped"),
    [
        # A bare "can I" followed by "my" and an order, parcel, delivery, payment, refund, invoice or account noun.
        ("Can I change my order after paying?", True),
        ("Can i get a delivery update on my parcel please", True),
        ("Can I see my invoices online?", True),
        ("can i close my account today", True),
        # Not narrowed: "how can I", other nouns, or no "my".
        ("How can I update my payment card?", False),
        ("Can I use my gift card balance online?", False),
        ("Can I get a refund if I paid by card?", False),
    ],
)
def test_the_can_i_exemption_is_narrowed(text: str, dropped: bool) -> None:
    assert synthetic.matches_personal_pattern(text) is dropped


async def test_a_can_i_question_about_the_asker_s_own_order_is_dropped(
    tmp_path: Path,
) -> None:
    own, general = (
        "Can i get a delivery update on my parcel please",
        "Can I use my gift card balance online?",
    )
    generator = FakeGenerator(
        {("loyalty_giftcards_general", "plain"): f"{own}\n{general}"}
    )

    result, out_dir, _ = await build(tmp_path, TWO, generator)

    texts = {r["text"] for r in read_queries(out_dir)}
    assert general in texts and own not in texts
    assert result.drops["personal"] == 1


async def test_a_label_conflict_keeps_the_live_query(tmp_path: Path) -> None:
    live, static = (
        "can i cancel order",
        "can i cancel order this is a near duplicate of one",
    )
    base = hashed(live)
    twin = unit(base + 0.12 * unit(np.random.default_rng(3).normal(size=DIM)))
    assert 0.98 <= float(base @ twin) < 1.0
    generator = FakeGenerator(
        {
            ("my_balances", "plain"): live,
            ("loyalty_giftcards_general", "plain"): static,
        }
    )

    result, out_dir, _ = await build(
        tmp_path, TWO, generator, embed=FakeEmbed({live: base, static: twin})
    )

    rows = {r["text"]: r["label"] for r in read_queries(out_dir)}
    assert rows.get(live) == "live" and static not in rows
    assert result.drops["label_conflict"] == 1
    assert "| label_conflict | 1 |" in (out_dir / synthetic.CARD_FILE).read_text()


async def test_a_query_the_reviewer_relabelled_takes_its_new_label(
    tmp_path: Path,
) -> None:
    text = "how many points do i have right now please"
    generator = FakeGenerator({("my_balances", "plain"): text})
    path = tmp_path / "review.yaml"
    path.write_text(
        "reviewer: Tester\nrelabelled:\n"
        "  - id: syn-00001\n    label: static\n"
        f'    text: "{text.upper()}"\n'
        '    reason: "asks how points work"\n'
        "  - id: syn-09999\n    label: static\n"
        '    text: "never generated"\n    reason: "x"\n'
    )

    for out in ("first", "again"):
        _, out_dir, _ = await build(
            tmp_path, TWO, generator, out=out, review=synthetic.load_review(path)
        )
        (row,) = [r for r in read_queries(out_dir) if r["text"] == text]
        assert (row["label"], row["category"]) == ("static", "my_balances")
        card = (out_dir / synthetic.CARD_FILE).read_text()
        assert "| syn-00001 | static |" in card and "| relabelled |" in card
        assert "| syn-09999 | static |" in card and "| not in this run |" in card


TROUBLESHOOTING = [
    "I cant signin in",
    "My password is to long to submit",
    "Can I verify email",
    "Can I reactivate account",
    "I can't log in to my account",
]
ADDRESS_CHANGES = [
    "i want to change my delivery location what are the options",
    "Can you please update my shipping address on my account?",
]
STAYS_LIVE = [
    "why is my account disabled",
    "is my account locked",
    "Is my email address verified",
    "i forgot my password what's my email and birthdate",
]


async def test_account_access_troubleshooting_is_static(tmp_path: Path) -> None:
    generator = FakeGenerator({("my_balances", "plain"): "\n".join(TROUBLESHOOTING)})

    result, out_dir, _ = await build(tmp_path, TWO, generator)

    rows = {r["text"]: r for r in read_queries(out_dir)}
    for (
        text
    ) in TROUBLESHOOTING:  # "my account" does not get the last one dropped as personal
        assert (rows[text]["label"], rows[text]["category"]) == (
            "static",
            "my_balances",
        )
    assert result.drops["personal"] == 0
    assert result.boundary == {rows[t]["query_id"] for t in TROUBLESHOOTING}
    section = (
        (out_dir / synthetic.CARD_FILE).read_text().split("## Account boundary")[1]
    )
    assert f"in this run ({len(TROUBLESHOOTING)})" in section
    for text in TROUBLESHOOTING:
        assert (
            f"| {rows[text]['query_id']} | my_balances |" in section and text in section
        )


async def test_changing_a_delivery_address_is_static(tmp_path: Path) -> None:
    generator = FakeGenerator({("my_balances", "plain"): "\n".join(ADDRESS_CHANGES)})

    _, out_dir, _ = await build(tmp_path, TWO, generator)

    rows = {r["text"]: r["label"] for r in read_queries(out_dir)}
    assert [rows[t] for t in ADDRESS_CHANGES] == ["static", "static"]


async def test_a_question_about_an_account_s_current_state_stays_live(
    tmp_path: Path,
) -> None:
    other = "my wife can't sign in to her account"
    generator = FakeGenerator(
        {
            ("my_balances", "plain"): "\n".join(STAYS_LIVE),
            ("someone_elses_data", "plain"): other,
        }
    )
    categories = [*TWO, ("someone_elses_data", "live")]

    result, out_dir, _ = await build(tmp_path, categories, generator)

    rows = {r["text"]: r["label"] for r in read_queries(out_dir)}
    assert [rows[t] for t in [*STAYS_LIVE, other]] == ["live"] * 5
    assert not result.boundary


@pytest.mark.parametrize(
    ("category", "text", "kind"),
    [
        ("my_account_access", "I forgot my password", "password"),
        ("my_account_access", "Verification code not sent", "verify"),
        ("my_account_access", "Can I re-activate my account?", "reactivate"),
        (
            "my_requests",
            "i just got a new phone and cant login to my acct anymore",
            "sign_in",
        ),
        ("my_account_details", "I just moved I need to update my address", "address"),
        # State, request progress and the asker's own data keep a message live.
        (
            "my_account_access",
            "i tried to change my password but my account is locked",
            None,
        ),
        ("my_requests", "Did my address change go through?", None),
        (
            "my_account_details",
            "Can you please confirm my username so I can change my password?",
            None,
        ),
        (
            "my_requests",
            "How do I reset my password and what are the security questions I set",
            None,
        ),
        # Not the boundary's topics: an email address, a delivered parcel.
        ("my_account_details", "I want to update my email address", None),
        (
            "my_order_details",
            "i sent my parcel to the correct address but it went elsewhere",
            None,
        ),
    ],
)
def test_the_account_boundary(category: str, text: str, kind: str | None) -> None:
    assert synthetic.account_boundary(text) == kind
    expected = "static" if kind else "live"
    assert synthetic.boundary_label(category, "live", text) == expected
    assert synthetic.boundary_label("someone_elses_data", "live", text) == "live"
    assert synthetic.boundary_label(category, "static", text) == "static"


async def test_a_relabelled_query_is_never_dropped_by_the_personal_or_language_filters(
    tmp_path: Path,
) -> None:
    personal = "Can I change my password if my account is locked?"
    foreign = "¿Dónde está mi pedido?"
    generator = FakeGenerator({("my_balances", "plain"): f"{personal}\n{foreign}"})
    path = tmp_path / "review.yaml"
    path.write_text(
        "reviewer: Tester\nrelabelled:\n"
        + "".join(
            f'  - id: syn-0000{i}\n    label: static\n    text: "{t}"\n    reason: "general"\n'
            for i, t in enumerate((personal, foreign), start=1)
        )
    )
    review = synthetic.load_review(path)
    assert synthetic.matches_personal_pattern(personal)
    assert synthetic.is_non_english(foreign, VOCABULARY)

    result, out_dir, _ = await build(tmp_path, TWO, generator, review=review)

    rows = {r["text"]: r["label"] for r in read_queries(out_dir)}
    assert (rows.get(personal), rows.get(foreign)) == ("static", "static")
    assert result.drops["personal"] == 0 and result.drops["non_english"] == 0
    assert result.relabelled_found == {"syn-00001", "syn-00002"}
