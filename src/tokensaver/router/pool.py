"""The query pool the router's labels are made from (add-router-labels, design decisions 1 and 2).

Each row holds the messages the gateway would send for that question without a signed-in customer, built by the gateway's
own code: the live-data rules and classifier, `plan_live_answer` and `build_layout`. A question the gateway answers itself
(a named id, "please sign in") is left out.

Reads `queries_train`, `queries_validation` and `queries_test` (never their reference answers), the manifest and the cached
embeddings. It never opens the replay set, and test queries are only copied, never measured.
"""

import asyncio
import hashlib
import json
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from tokensaver.accounts import MockAccountService
from tokensaver.accounts.context import AccountMetrics, FixedAnswer, plan_live_answer
from tokensaver.accounts.selection import RecordKeywords, load_record_keywords
from tokensaver.classifier.live_data import LiveDecision
from tokensaver.classifier.model import LiveDataModel
from tokensaver.classifier.rules import fired_rule
from tokensaver.classifier.vocabulary import EnglishVocabulary
from tokensaver.data.embed import EmbeddingCache, model_slug
from tokensaver.data.pipeline import Paths
from tokensaver.data.revisions import sha256_file
from tokensaver.prompting import build_layout
from tokensaver.providers import ChatCompletionRequest
from tokensaver.router.settings import JudgeConfig, LabellingConfig, LabelSettings

SPLITS = ("train", "validation", "test")
# Rows per split and source: 2,000 in all, two thirds Bitext as in the replay set.
QUOTAS: dict[str, dict[str, int]] = {
    "train": {"bitext": 933, "arena": 467},
    "validation": {"bitext": 200, "arena": 100},
    "test": {"bitext": 200, "arena": 100},
}
COLUMNS = ["query_id", "text", "intent", "source", "cluster_id", "response"]
METADATA_KEY = b"router_labelling"
POOL_SCHEMA = pa.schema(
    [
        pa.field("query_id", pa.string(), nullable=False),
        pa.field("split", pa.string(), nullable=False),
        pa.field("source", pa.string(), nullable=False),
        pa.field("intent", pa.string()),
        pa.field("cluster_id", pa.string(), nullable=False),
        pa.field("live", pa.bool_(), nullable=False),
        # The chat messages as JSON, exactly as the gateway would send them.
        pa.field("messages", pa.string(), nullable=False),
        # The dataset's own answer, for the rubric judge. Arena rows have none.
        pa.field("reference", pa.string()),
    ]
)


class PoolError(ValueError):
    """The pool cannot be built as specified; nothing is written."""


@dataclass(frozen=True)
class OllamaModels:
    version: str
    digests: Mapping[str, str]  # model tag -> digest


def read_ollama(base_url: str, client: httpx.Client | None = None) -> OllamaModels:
    """The local Ollama's version and pulled models. Loads no model."""
    root = base_url.rstrip("/").removesuffix("/v1")
    http = client or httpx.Client(timeout=10.0)
    try:
        version = http.get(f"{root}/api/version").raise_for_status().json()["version"]
        tags = http.get(f"{root}/api/tags").raise_for_status().json()["models"]
    except (httpx.HTTPError, KeyError, ValueError) as exc:
        raise PoolError(f"cannot read the models of Ollama at {root}: {exc}") from exc
    finally:
        if client is None:
            http.close()
    return OllamaModels(str(version), {str(m["name"]): str(m["digest"]) for m in tags})


def judge_settings(model: str, version: str, judge: JudgeConfig) -> dict[str, Any]:
    out: dict[str, Any] = {
        "version": version,
        "model": model,
        "revision": judge.revision,
        "system_prompt": judge.system_prompt,
        "user_prompt": judge.user_prompt,
        "params": {"temperature": 0, "max_tokens": judge.max_tokens},
    }
    if judge.method == "rubric":
        # The model's own default of 1.05 would make every further "pass" less likely.
        out["params"]["repetition_penalty"] = 1.0
        out |= {"method": "rubric", "reference_prompt": judge.reference_prompt}
    elif judge.method == "probabilities":
        out["params"]["read"] = ["A", "B", "TIE"]
        out |= {"method": "probabilities", "margin": judge.margin}
    return out


def labelling_settings(
    settings: LabelSettings,
    config: LabellingConfig,
    ollama: OllamaModels,
    sources: Mapping[str, str],
    repeat_rows: Sequence[str] = (),
) -> dict[str, Any]:
    """Everything the labelling step needs, for the pool's metadata."""

    def pulled(model: str) -> dict[str, str]:
        if model not in ollama.digests:
            raise PoolError(f"model {model} is not pulled (run `ollama pull {model}`)")
        return {"model": model, "digest": ollama.digests[model]}

    return {
        "small": pulled(settings.small_model),
        "large": pulled(settings.large_model),
        "ollama_version": ollama.version,
        "answer_params": {
            "temperature": config.answer.temperature,
            "seed": config.answer.seed,
            "max_tokens": settings.max_output_tokens,
        },
        "judge": judge_settings(
            settings.judge_model, config.judge_prompt, config.judge
        ),
        # The other prompts, for `--judge-prompt` in a trial. They label nothing.
        "other_judges": {
            version: judge_settings(settings.judge_model, version, judge)
            for version, judge in config.judges.items()
            if version != config.judge_prompt
        },
        # Method `rubric` grades these rows twice, to see whether it repeats itself.
        "repeat_rows": sorted(repeat_rows),
        "pool_seed": config.pool_seed,
        "order_seed": config.order_seed,
        "built_from": dict(sources),
    }


class GatewayPrompts:
    """What the gateway would send for one question without a signed-in customer."""

    def __init__(
        self,
        model: LiveDataModel,
        threshold: float,
        vocabulary: EnglishVocabulary,
        keywords: RecordKeywords,
        cache: EmbeddingCache,
        bitext_system_prompt: str,
    ) -> None:
        self.model = model
        self.threshold = threshold
        self.vocabulary = vocabulary
        self.keywords = keywords
        self.cache = cache
        self.bitext_system_prompt = bitext_system_prompt
        # Never asked: without a customer, no record is looked up.
        self._accounts = MockAccountService(0, customers=1)
        self._metrics = AccountMetrics()

    def decisions(self, texts: Sequence[str]) -> list[LiveDecision]:
        """The gateway's live decision for each text, from the cached vectors."""
        if not texts:
            return []
        out = []
        for text, score in zip(
            texts, self.model.scores(self.cache.vectors(texts)), strict=True
        ):
            rule = fired_rule([text], self.vocabulary)
            if rule is not None:
                out.append(LiveDecision(live=True, score=None, reason=rule))
            else:
                live = float(score) >= self.threshold
                out.append(LiveDecision(live, float(score), "classified"))
        return out

    async def messages(
        self, text: str, source: str, decision: LiveDecision
    ) -> list[dict[str, Any]] | None:
        """The provider's messages, or None when the gateway answers with a fixed text."""
        messages = [{"role": "user", "content": text}]
        if source == "bitext":
            messages.insert(0, {"role": "system", "content": self.bitext_system_prompt})
        request = ChatCompletionRequest.model_validate({"messages": messages})
        plan = await plan_live_answer(
            decision, None, request, self._accounts, self.keywords, self._metrics, 1.0
        )
        if isinstance(plan, FixedAnswer):
            return None
        layout = build_layout(request, customer_block=plan.block if plan else None)
        return layout.request.message_dicts()


@dataclass
class Pool:
    rows: list[dict[str, Any]]
    # Questions looked at and left out because the gateway answers them itself, per split.
    fixed_answers: Counter[str] = field(default_factory=Counter)


def rank(seed: int, query_id: str) -> str:
    """A seeded order that does not depend on the order of the files."""
    return hashlib.sha256(f"{seed}/{query_id}".encode()).hexdigest()


def spread(
    capacity: Mapping[str, int], total: int, order: Sequence[str]
) -> dict[str, int]:
    """`total` shared out one at a time, so counts differ by at most one except where an intent runs out."""
    if sum(capacity.values()) < total:
        raise PoolError(
            f"only {sum(capacity.values())} usable clusters for {total} rows"
        )
    counts = dict.fromkeys(order, 0)
    left = total
    while left:
        for name in order:
            if left and counts[name] < capacity[name]:
                counts[name] += 1
                left -= 1
    return counts


def read_split(paths: Paths, split: str) -> pd.DataFrame:
    return pq.read_table(
        paths.prepared(f"queries_{split}"), columns=COLUMNS
    ).to_pandas()


def check_manifest(frames: Mapping[str, pd.DataFrame], manifest_path: Path) -> None:
    """Every row must be listed in the manifest under the split whose file holds it."""
    manifest = pq.read_table(
        manifest_path, columns=["source", "row_id", "split"]
    ).to_pandas()
    listed = manifest.set_index(["source", "row_id"])["split"]
    for split, frame in frames.items():
        found = listed.reindex(
            pd.MultiIndex.from_frame(frame[["source", "query_id"]])
        ).to_numpy()
        wrong = found != split  # an unlisted row compares unequal too
        if wrong.any():
            query_id = frame["query_id"].to_numpy()[wrong][0]
            where = found[wrong][0]
            raise PoolError(
                f"{int(wrong.sum())} rows of queries_{split} are not in that split in the manifest; the first is "
                f"{query_id} ({where if isinstance(where, str) else 'not listed'})"
            )


def build_pool(
    paths: Paths,
    prompts: GatewayPrompts,
    seed: int,
    quotas: Mapping[str, Mapping[str, int]] = QUOTAS,
) -> Pool:
    frames = {split: read_split(paths, split) for split in SPLITS}
    check_manifest(frames, paths.manifest)
    return asyncio.run(_build(frames, prompts, seed, quotas))


async def _build(
    frames: Mapping[str, pd.DataFrame],
    prompts: GatewayPrompts,
    seed: int,
    quotas: Mapping[str, Mapping[str, int]],
) -> Pool:
    pool = Pool([])

    async def usable(
        frame: pd.DataFrame, split: str, limit: int | None
    ) -> list[dict[str, Any]]:
        """In seeded order, the first usable row of each cluster, up to `limit` of them."""
        out: list[dict[str, Any]] = []
        clusters: set[str] = set()
        rows = frame.to_dict("records")
        for start in range(0, len(rows), 512):
            chunk = rows[start : start + 512]
            decided = prompts.decisions([str(r["text"]) for r in chunk])
            for row, decision in zip(chunk, decided, strict=True):
                if row["cluster_id"] in clusters:
                    continue
                messages = await prompts.messages(row["text"], row["source"], decision)
                if messages is None:
                    pool.fixed_answers[split] += 1
                    continue
                clusters.add(row["cluster_id"])
                out.append(
                    {
                        "query_id": row["query_id"],
                        "split": split,
                        "source": row["source"],
                        "intent": row["intent"] if row["source"] == "bitext" else None,
                        "cluster_id": row["cluster_id"],
                        "live": decision.live,
                        "messages": json.dumps(messages, ensure_ascii=False),
                        # Only the judge sees it; the models answer `messages`.
                        "reference": row["response"]
                        if row["source"] == "bitext"
                        else None,
                    }
                )
                if limit is not None and len(out) == limit:
                    return out
        return out

    for split, frame in frames.items():
        ranked = frame.assign(rank=[rank(seed, str(q)) for q in frame["query_id"]])
        ranked = ranked.sort_values("rank", kind="stable")
        want = quotas[split]
        arena = await usable(ranked[ranked["source"] == "arena"], split, want["arena"])
        if len(arena) < want["arena"]:
            raise PoolError(
                f"{split}: only {len(arena)} usable Arena rows for {want['arena']}"
            )
        by_intent: dict[str, list[dict[str, Any]]] = {}
        for row in await usable(ranked[ranked["source"] == "bitext"], split, None):
            by_intent.setdefault(str(row["intent"]), []).append(row)
        order = sorted(by_intent, key=lambda name: rank(seed, f"{split}/{name}"))
        try:
            counts = spread(
                {k: len(v) for k, v in by_intent.items()}, want["bitext"], order
            )
        except PoolError as exc:
            raise PoolError(f"{split}, Bitext: {exc}") from exc
        pool.rows += arena
        for name in order:
            pool.rows += by_intent[name][: counts[name]]
    # A seeded shuffle that keeps each split and source spread evenly, so that the first N rows of a trial hold the
    # same mix as the whole pool.
    pool.rows = interleave(pool.rows, seed)
    return pool


def interleave(rows: Sequence[dict[str, Any]], seed: int) -> list[dict[str, Any]]:
    """`rows` shuffled, then dealt out so that every group's rows are spread evenly over the result."""
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for row in sorted(rows, key=lambda r: rank(seed, str(r["query_id"]))):
        groups.setdefault((row["split"], row["source"]), []).append(row)
    # Each row's place is (its position in its group + half a step) / group size, so that groups of any size interleave.
    placed = [
        ((i + 0.5) / len(group), key, row)
        for key, group in groups.items()
        for i, row in enumerate(group)
    ]
    placed.sort(key=lambda p: (p[0], p[1]))
    return [row for _, _, row in placed]


def write_pool(pool: Pool, settings: Mapping[str, Any], path: Path) -> None:
    from tokensaver.data.pipeline import write_parquet_atomic

    metadata = {METADATA_KEY: json.dumps(settings, sort_keys=True).encode()}
    table = pa.Table.from_pylist(pool.rows, schema=POOL_SCHEMA.with_metadata(metadata))
    write_parquet_atomic(table, path)


def read_settings(path: Path) -> dict[str, Any]:
    metadata = pq.read_schema(path).metadata or {}
    if METADATA_KEY not in metadata:
        raise PoolError(f"{path} holds no labelling settings")
    settings: dict[str, Any] = json.loads(metadata[METADATA_KEY])
    return settings


def export(
    data_root: Path,
    settings: LabelSettings,
    config: LabellingConfig,
    ollama: OllamaModels,
    out: Path,
    quotas: Mapping[str, Mapping[str, int]] = QUOTAS,
    repeat_rows: Sequence[str] = (),
) -> Pool:
    """Build the pool and write it with its labelling settings."""
    paths = Paths(data_root)
    model = LiveDataModel.read(settings.live_data_model)
    if model.embedding_model != settings.embedding_model:
        raise PoolError(
            f"{settings.live_data_model} was trained on {model.embedding_model}, but EMBEDDING_MODEL is "
            f"{settings.embedding_model}"
        )
    metadata = labelling_settings(
        settings,
        config,
        ollama,
        {
            "manifest_sha256": sha256_file(paths.manifest),
            "live_data_model_sha256": sha256_file(settings.live_data_model),
        },
        repeat_rows,
    )
    threshold = settings.live_data_threshold
    prompts = GatewayPrompts(
        model,
        model.threshold if threshold is None else threshold,
        EnglishVocabulary.read(settings.live_data_vocabulary),
        load_record_keywords(settings.live_account_records_file),
        EmbeddingCache(
            paths.embeddings / model_slug(settings.embedding_model),
            settings.embedding_model,
        ),
        config.bitext_system_prompt,
    )
    pool = build_pool(paths, prompts, config.pool_seed, quotas)
    write_pool(pool, metadata, out)
    return pool


def count_by(rows: Iterable[Mapping[str, Any]], *keys: str) -> Counter[tuple[Any, ...]]:
    return Counter(tuple(row[k] for k in keys) for row in rows)
