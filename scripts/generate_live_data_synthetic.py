"""Generate the synthetic live-data queries (add-live-data-bypass, design decision 15).

    uv run python scripts/generate_live_data_synthetic.py      # or: make data-live-synthetic

Needs Ollama serving LARGE_MODEL, `make data` done (the held-out queries' cached vectors) and `make data-live-vocabulary`
(the English vocabulary of the non-English rule). Stop the gateway first: the 8 GB machine holds the local model and
one embedding model, not two gateways' worth. Every LLM response
is cached under `data/llm_cache/live_data_synthetic/`, so a rerun calls no model and writes the same files.
Writes `data/synthetic/live_data_queries.parquet`, its data card `data/synthetic/README.md`, and
`data/synthetic/spot_check.md` for the reviewer. Nothing trains until the reviewer has spot-checked it.
"""

import argparse
import asyncio
import sys
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import numpy as np
import pyarrow.parquet as pq
from pydantic import ValidationError

from tokensaver.classifier import synthetic
from tokensaver.classifier.hard_cases import DEV_PATH, HardCaseError, load_hard_cases
from tokensaver.classifier.vocabulary import EnglishVocabulary, VocabularyFileError
from tokensaver.data.embed import EmbeddingCache, Encoder, MissingEmbedding, model_slug
from tokensaver.data.memory import DEFAULT_LIMIT_BYTES, peak_bytes
from tokensaver.data.pipeline import Paths
from tokensaver.data.settings import DataSettings
from tokensaver.providers import (
    ChatCompletionRequest,
    ModelLoading,
    Provider,
    build_provider,
)
from tokensaver.providers.guard import ensure_spend_allowed
from tokensaver.settings import Settings

HELD_OUT = ("queries_test", "replay_test")
ATTEMPTS = 3


def completer(
    provider: Provider, model: str, retry_delay_s: float
) -> synthetic.Complete:
    async def complete(prompt: str, params: dict[str, Any]) -> str:
        request = ChatCompletionRequest.model_validate(
            {
                "model": model,
                "messages": [{"role": "user", "content": prompt}],
                **params,
            }
        )
        for attempt in range(1, ATTEMPTS + 1):
            try:
                completion = await provider.chat(request)
                return completion.choices[0].message.content or ""
            except ModelLoading:
                if attempt == ATTEMPTS:
                    raise
                await asyncio.sleep(retry_delay_s)
        raise AssertionError("unreachable")

    return complete


class LazyEmbedder:
    """Vectors from the embedding cache; the encoder loads only if some text is not cached yet."""

    def __init__(self, cache: EmbeddingCache, settings: DataSettings) -> None:
        self.cache = cache
        self.settings = settings
        self._encoder: Encoder | None = None

    def extra_memory(self) -> int:
        """Unified memory mps held, which the OS does not count as resident (0 on the CPU or if never loaded)."""
        extra = getattr(self._encoder, "extra_memory", None)
        return int(extra()) if extra else 0

    def __call__(self, texts: Sequence[str]) -> np.ndarray:
        if self.cache.missing(texts):
            if self._encoder is None:
                from tokensaver.data.embed import SentenceTransformerEncoder

                self._encoder = SentenceTransformerEncoder(
                    self.settings.embedding_model,
                    self.settings.embedding_device,
                    self.settings.embedding_batch_size,
                )
            self.cache.add(texts, self._encoder)
        return self.cache.vectors(texts)


def held_out_vectors(paths: Paths, cache: EmbeddingCache) -> np.ndarray:
    """The cached vectors of every held-out row. Only the `text` column is read, and no text leaves this function."""
    vectors = []
    for stem in HELD_OUT:
        texts = (
            pq.read_table(paths.prepared(stem), columns=["text"])
            .column("text")
            .to_pylist()
        )
        vectors.append(cache.vectors(texts))
    return np.concatenate(vectors)


async def run(args: argparse.Namespace) -> int:
    try:
        settings, data_settings = Settings(), DataSettings()  # type: ignore[call-arg]
    except ValidationError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    started = time.monotonic()
    plan = synthetic.load_plan(args.categories)
    review = synthetic.load_review(args.review)
    try:
        vocabulary = EnglishVocabulary.read(
            args.vocabulary or settings.live_data_vocabulary
        )
    except VocabularyFileError as exc:
        print(f"error: {exc} (run `make data-live-vocabulary`)", file=sys.stderr)
        return 1
    paths = Paths(args.data_dir)
    cache = EmbeddingCache(
        paths.embeddings / model_slug(data_settings.embedding_model),
        data_settings.embedding_model,
    )
    embed = LazyEmbedder(cache, data_settings)
    dev_vectors = embed([case.text for case in load_hard_cases(args.dev_hard_cases)])
    held_out = held_out_vectors(paths, cache)

    provider = build_provider(settings)
    try:
        ensure_spend_allowed(provider, settings)
        llm = synthetic.LlmCache(
            args.llm_cache,
            f"{provider.name}/{settings.large_model}",
            completer(
                provider, settings.large_model, settings.model_loading_retry_delay_s
            ),
        )
        result = await synthetic.build(
            plan,
            args.categories,
            llm,
            settings.max_output_tokens,
            embed,
            dev_vectors,
            held_out,
            vocabulary,
            args.out_dir,
            review,
        )
    finally:
        await provider.aclose()

    q = result.queries
    print(
        f"wrote {args.out_dir / synthetic.QUERIES_FILE}, {synthetic.CARD_FILE} and {synthetic.SPOT_CHECK_FILE}"
    )
    print(f"model calls: {llm.calls} (the rest from {args.llm_cache})")
    print(
        f"generated {result.generated}, kept {len(q)}: "
        + ", ".join(
            f"{label} {n}"
            for label, n in q["label"].value_counts().sort_index().items()
        )
        + "; "
        + ", ".join(
            f"{split} {n}"
            for split, n in q["split"].value_counts().sort_index().items()
        )
    )
    print(
        "dropped: "
        + ", ".join(f"{r} {result.drops.get(r, 0)}" for r in synthetic.DROP_REASONS)
    )
    missing = [
        r.query_id for r in review.removed if r.query_id not in result.removed_found
    ]
    if missing:
        print(
            f"warning: reviewer removals not generated in this run: {', '.join(missing)}",
            file=sys.stderr,
        )
    peak = peak_bytes(embed.extra_memory())
    print(
        f"run time {time.monotonic() - started:.0f} s, peak memory {peak / 2**20:.0f} MiB (with mps)"
    )
    if peak > DEFAULT_LIMIT_BYTES:
        print(
            f"error: peak memory is over the {DEFAULT_LIMIT_BYTES / 2**30:.0f} GiB limit per data step",
            file=sys.stderr,
        )
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--data-dir", type=Path, default=Path("data"))
    parser.add_argument("--categories", type=Path, default=synthetic.DEFAULT_CATEGORIES)
    parser.add_argument("--dev-hard-cases", type=Path, default=DEV_PATH)
    parser.add_argument("--out-dir", type=Path, default=synthetic.OUT_DIR)
    parser.add_argument("--llm-cache", type=Path, default=synthetic.LLM_CACHE_DIR)
    parser.add_argument("--review", type=Path, default=synthetic.DEFAULT_REVIEW)
    parser.add_argument(
        "--vocabulary",
        type=Path,
        default=None,
        help="the English vocabulary (default: LIVE_DATA_VOCABULARY)",
    )
    args = parser.parse_args(argv)
    try:
        return asyncio.run(run(args))
    except (
        synthetic.SyntheticDataError,
        HardCaseError,
        MissingEmbedding,
        FileNotFoundError,
    ) as exc:
        hint = (
            " (run `make data` first)"
            if isinstance(exc, MissingEmbedding | FileNotFoundError)
            else ""
        )
        print(f"error: {exc}{hint}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
