"""Live or static: does a chat completion need one customer's own data? (add-live-data-bypass)

Two rules decide first (`tokensaver.classifier.rules`): an identifier, or a language other than
English, makes the request live without scoring it. Otherwise the classifier scores every user
message. A live request never reaches a response cache (`tokensaver.cache.CacheGate`). Whenever the
decision cannot be made, the request is live with no score: a wrong "live" costs a cache hit, a
wrong "static" could show one customer another customer's answer.
"""

import asyncio
import logging
import time
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Literal, Protocol

import anyio

from tokensaver.classifier.model import LiveDataModel, ModelFileError
from tokensaver.classifier.rules import Rule, fired_rule
from tokensaver.classifier.vocabulary import EnglishVocabulary, VocabularyFileError
from tokensaver.embeddings import SharedEncoder
from tokensaver.providers import ChatCompletionRequest
from tokensaver.settings import Settings

log = logging.getLogger("tokensaver.live_data")

type DecisionReason = Literal[
    "classified",
    # A rule decided, before any scoring.
    "identifier",
    "non_english",
    # From startup: the classifier never became available.
    "no_embedding_model",
    "encoder_error",
    "model_missing",
    "model_invalid",
    "embedding_mismatch",
    "vocabulary_missing",
    "vocabulary_invalid",
    # Per request.
    "no_user_text",
    "error",
    "timeout",
]


@dataclass(frozen=True)
class LiveDecision:
    live: bool
    score: float | None  # None when a rule or the fail-safe rule decided
    reason: DecisionReason


@dataclass
class LiveDataMetrics:
    """Counters; `add-observability` exports them under the same names."""

    live_data_fail_safe_total: int = 0
    # Fired rules, by rule name.
    live_data_rule_total: Counter[str] = field(default_factory=Counter)


PER_REQUEST_WARNINGS: dict[str, str] = {
    "no_user_text": "the request has no user text",
    "error": "scoring failed",
    "timeout": "scoring took longer than LIVE_DATA_TIMEOUT_S",
}


def fail_safe_decision(
    metrics: LiveDataMetrics, reason: DecisionReason, detail: str | None = None
) -> LiveDecision:
    """A live decision with no score, counted. Per-request causes are warned about each time;
    startup causes were warned about once, at startup."""
    metrics.live_data_fail_safe_total += 1
    if reason in PER_REQUEST_WARNINGS:
        log.warning(
            "live-data decision failed safe (%s): %s%s; treated as live",
            reason,
            PER_REQUEST_WARNINGS[reason],
            f" ({detail})" if detail else "",
            exc_info=reason == "error",
        )
    return LiveDecision(live=True, score=None, reason=reason)


# Startup scores this one request through the request path, so the first real request finds the
# worker thread, the encoder lock and the model warm (a cold first encode can outlast
# LIVE_DATA_TIMEOUT_S). It may take this long; a slower warm-up is only a warning.
WARM_UP_REQUEST = ChatCompletionRequest.model_validate(
    {
        "messages": [
            {"role": "user", "content": "Where is my order? It has not arrived yet."}
        ]
    }
)
WARM_UP_TIMEOUT_S = 30.0


class Classifier(Protocol):
    async def decide(self, request: ChatCompletionRequest) -> LiveDecision: ...


def user_texts(request: ChatCompletionRequest) -> list[str]:
    """The text of every user message (text parts only), skipping empty ones."""
    texts = []
    for message in request.messages:
        if message.role != "user":
            continue
        if isinstance(message.content, str):
            text = message.content
        elif isinstance(message.content, list):
            text = "\n".join(
                str(part.get("text", ""))
                for part in message.content
                if part.get("type") == "text"
            )
        else:
            text = ""
        if text.strip():
            texts.append(text)
    return texts


class FailSafeClassifier:
    """Every request is live: the classifier could not be set up (the reason says why)."""

    def __init__(
        self, reason: DecisionReason, metrics: LiveDataMetrics | None = None
    ) -> None:
        self.reason = reason
        self.metrics = metrics or LiveDataMetrics()

    async def decide(self, request: ChatCompletionRequest) -> LiveDecision:
        return fail_safe_decision(self.metrics, self.reason)


class LiveDataClassifier:
    def __init__(
        self,
        model: LiveDataModel,
        encoder: SharedEncoder,
        threshold: float,
        timeout_s: float,
        vocabulary: EnglishVocabulary,
        metrics: LiveDataMetrics | None = None,
    ) -> None:
        self.model = model
        self.vocabulary = vocabulary
        self.encoder = encoder
        self.threshold = threshold
        self.timeout_s = timeout_s
        self.metrics = metrics or LiveDataMetrics()

    def _classify_blocking(
        self, texts: Sequence[str], wait_s: float
    ) -> tuple[Rule, None] | tuple[None, float]:
        """The rule that fires on `texts`, or else their highest score: the encode is one batch,
        under the shared encoder's lock, which it waits at most `wait_s` for."""
        rule = fired_rule(texts, self.vocabulary)
        if rule is not None:
            return rule, None
        vectors = self.encoder.encode_blocking(texts, wait_s)
        return None, float(self.model.scores(vectors).max())

    async def _classify(
        self, texts: Sequence[str], timeout_s: float
    ) -> tuple[Rule, None] | tuple[None, float]:
        """`_classify_blocking` in a worker thread (langdetect and the encode would block the event
        loop), all within `timeout_s`. A cancelled caller stops waiting at once."""
        async with asyncio.timeout(timeout_s):
            return await anyio.to_thread.run_sync(
                self._classify_blocking, texts, timeout_s, abandon_on_cancel=True
            )

    async def decide(self, request: ChatCompletionRequest) -> LiveDecision:
        texts = user_texts(request)
        if not texts:
            return fail_safe_decision(self.metrics, "no_user_text")
        try:
            rule, score = await self._classify(texts, self.timeout_s)
        except TimeoutError:
            detail = f"LIVE_DATA_TIMEOUT_S={self.timeout_s}"
            return fail_safe_decision(self.metrics, "timeout", detail)
        except Exception:  # noqa: BLE001 - an undecidable request is live (fail safe)
            return fail_safe_decision(self.metrics, "error")
        if rule is not None:
            self.metrics.live_data_rule_total[rule] += 1
            log.debug("live-data rule fired: %s; treated as live", rule)
            return LiveDecision(live=True, score=None, reason=rule)
        assert score is not None
        return LiveDecision(
            live=score >= self.threshold, score=score, reason="classified"
        )

    async def warm_up(self, timeout_s: float = WARM_UP_TIMEOUT_S) -> None:
        """Decide `WARM_UP_REQUEST` the way `decide` does (same texts, rules, worker thread, lock
        and model), with a longer limit. That also loads langdetect's language profiles. Not
        counted as a decision; a failure is a warning and the gateway keeps the classifier."""
        started = time.perf_counter()
        try:
            rule, score = await self._classify(user_texts(WARM_UP_REQUEST), timeout_s)
        except Exception as exc:  # noqa: BLE001 - startup goes on; requests still fail safe
            log.warning(
                "live-data classifier warm-up failed (%s: %s); the first requests may time "
                "out and be treated as live",
                type(exc).__name__,
                exc,
            )
            return
        log.info(
            "live-data classifier warmed up in %.0f ms (%s)",
            (time.perf_counter() - started) * 1000,
            f"rule {rule}" if rule is not None else f"score {score:.4f}",
        )


async def warm_up(classifier: Classifier) -> None:
    """Warm up a real classifier; fakes and the fail-safe classifier need none."""
    if isinstance(classifier, LiveDataClassifier):
        await classifier.warm_up()


def build_classifier(
    settings: Settings,
    encoder: SharedEncoder | None,
    encoder_error: str | None = None,
    metrics: LiveDataMetrics | None = None,
) -> Classifier:
    """The classifier for this gateway, or a fail-safe one with a warning naming the cause."""
    metrics = metrics or LiveDataMetrics()

    def fail_safe(reason: DecisionReason, why: str) -> FailSafeClassifier:
        log.warning(
            "live-data classifier unavailable (%s): %s; every request is treated as live",
            reason,
            why,
        )
        return FailSafeClassifier(reason, metrics)

    if settings.embedding_model is None:
        return fail_safe("no_embedding_model", "EMBEDDING_MODEL is not set")
    path = settings.live_data_model
    try:
        model = LiveDataModel.read(path)
    except ModelFileError as exc:
        missing = isinstance(exc.__cause__, FileNotFoundError)
        return fail_safe("model_missing" if missing else "model_invalid", str(exc))
    if model.embedding_model != settings.embedding_model:
        return fail_safe(
            "embedding_mismatch",
            f"{path} was trained on embedding model {model.embedding_model}, "
            f"but EMBEDDING_MODEL is {settings.embedding_model}",
        )
    try:
        vocabulary = EnglishVocabulary.read(settings.live_data_vocabulary)
    except VocabularyFileError as exc:
        missing = isinstance(exc.__cause__, FileNotFoundError)
        return fail_safe(
            "vocabulary_missing" if missing else "vocabulary_invalid", str(exc)
        )
    if encoder is None:
        return fail_safe(
            "encoder_error", f"the embedding encoder did not load: {encoder_error}"
        )
    if encoder.dim != model.dim:
        return fail_safe(
            "model_invalid",
            f"{path} expects {model.dim}-dimensional embeddings, the encoder gives {encoder.dim}",
        )
    if settings.live_data_threshold is not None:
        threshold, source = settings.live_data_threshold, "LIVE_DATA_THRESHOLD"
    else:
        threshold, source = model.threshold, str(path)
    log.info(
        "live-data classifier: model %s, threshold %.4f (from %s; the model's own is %.4f), "
        "English vocabulary %s (%d words)",
        path,
        threshold,
        source,
        model.threshold,
        settings.live_data_vocabulary,
        len(vocabulary.words),
    )
    return LiveDataClassifier(
        model, encoder, threshold, settings.live_data_timeout_s, vocabulary, metrics
    )
