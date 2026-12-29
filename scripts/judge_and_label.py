"""Answer the router's query pool with both Ollama models, then judge the answers blind (add-router-labels).

Runs in Colab, started by notebooks/judge_and_label.ipynb:

    python judge_and_label.py --pool router_pool.parquet --out <Google Drive folder>

This file stands alone: it imports nothing from the repository, so Colab needs only it and the pool. The models, their
digests, the prompts and the seeds all come from the pool file.

Every response is a record keyed by a hash of (model, version, prompt, params). Records are saved in part files of 200, so
a disconnect loses at most 200 responses, and a new run generates only what is missing. The parts are also the response
cache that `make router-import` copies into data/llm_cache/.

The judge's `method` in the pool decides what it sees: a pair in both orders (`verdict`, `probabilities`), or one answer
at a time (`rubric`). It saves the raw replies; `make router-import` derives the labels from them.
It prints progress only, never an answer or a verdict: some rows are test queries.
"""

import argparse
import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any, Protocol

import pyarrow as pa
import pyarrow.parquet as pq

CHECKPOINT_EVERY = 200
POOL_METADATA = b"router_labelling"
RESULTS_METADATA = b"router_results"
RESULTS_FILE = "router_results.parquet"
PARTS_DIR = "parts"

Messages = list[dict[str, Any]]


class LabellingError(RuntimeError):
    """Labelling cannot go on; finished responses are kept."""


# --- Responses and their checkpoints ------------------------------------------------------


@dataclass(frozen=True)
class Reply:
    text: str
    input_tokens: int
    output_tokens: int


class Generator(Protocol):
    model: str
    version: str  # the Ollama digest or the Hugging Face commit
    batch_size: int

    def generate(
        self, prompts: Sequence[Messages], params: Mapping[str, Any]
    ) -> list[Reply]: ...


@dataclass(frozen=True)
class Record:
    key: str
    model: str
    version: str
    messages: str  # JSON
    params: str  # JSON
    response: str
    input_tokens: int
    output_tokens: int


RECORD_SCHEMA = pa.schema(
    [
        *(
            pa.field(name, pa.string(), nullable=False)
            for name in ("key", "model", "version", "messages", "params", "response")
        ),
        pa.field("input_tokens", pa.int64(), nullable=False),
        pa.field("output_tokens", pa.int64(), nullable=False),
    ]
)


def response_key(
    model: str, version: str, messages: Messages, params: Mapping[str, Any]
) -> str:
    blob = json.dumps(
        {
            "model": model,
            "version": version,
            "prompt": messages,
            "params": dict(params),
        },
        sort_keys=True,
    )
    return hashlib.sha256(blob.encode()).hexdigest()


def write_atomic(table: pa.Table, path: Path) -> None:
    """Written under another name first, so a disconnect never leaves half a file under `path`."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    pq.write_table(table, tmp, compression="zstd")
    os.replace(tmp, path)


class Store:
    """The records on disk: part files of at most `CHECKPOINT_EVERY`, all read back at the start."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.records: dict[str, Record] = {}
        self._unsaved: list[Record] = []
        self._next = 0
        for path in sorted(directory.glob("part-*.parquet")):
            self._next = max(self._next, int(path.stem.removeprefix("part-")) + 1)
            try:
                rows = pq.read_table(path).to_pylist()
                records = [Record(**row) for row in rows]
            except (pa.ArrowException, OSError, TypeError) as exc:
                print(
                    f"warning: {path.name} is unreadable ({type(exc).__name__}); its responses are generated again"
                )
                continue
            self.records.update((r.key, r) for r in records)

    def add(self, record: Record) -> None:
        self.records[record.key] = record
        self._unsaved.append(record)
        if len(self._unsaved) >= CHECKPOINT_EVERY:
            self.save()

    def save(self) -> None:
        if not self._unsaved:
            return
        table = pa.Table.from_pylist(
            [asdict(r) for r in self._unsaved], schema=RECORD_SCHEMA
        )
        write_atomic(table, self.directory / f"part-{self._next:05d}.parquet")
        self._next += 1
        self._unsaved = []


@dataclass(frozen=True)
class Model:
    """Who answers, and with which parameters. The generator is started only if something is missing."""

    name: str
    version: str
    params: Mapping[str, Any]
    start: Callable[[], Generator]

    def key(self, messages: Messages) -> str:
        return response_key(self.name, self.version, messages, self.params)


class Running:
    """The one model in use. It serves every stage in a row that needs it, so the judge is loaded once."""

    def __init__(self) -> None:
        self._name: str | None = None
        self._generator: Generator | None = None

    def get(self, model: Model) -> Generator:
        if self._generator is None or self._name != model.name:
            self._generator = None  # let go of the old model before starting the next
            self._generator = model.start()
            self._name = model.name
        return self._generator


def generate_missing(
    stage: str,
    model: Model,
    prompts: Iterable[Messages],
    store: Store,
    running: Running,
) -> None:
    """Generate and save every response not in `store` yet, in the order of `prompts`."""
    todo: dict[str, Messages] = {}
    total = 0
    for messages in prompts:
        total += 1
        key = model.key(messages)
        if key not in store.records:
            todo.setdefault(key, messages)
    print(f"{stage}: {total} responses, {len(todo)} to generate", flush=True)
    if not todo:
        return
    generator = running.get(model)
    if (generator.model, generator.version) != (model.name, model.version):
        raise LabellingError(
            f"{model.name}: expected version {model.version}, but the running model is "
            f"{generator.model} {generator.version}"
        )
    items = list(todo.items())
    started = time.monotonic()
    params = json.dumps(dict(model.params), sort_keys=True)
    for at in range(0, len(items), generator.batch_size):
        batch = items[at : at + generator.batch_size]
        replies = generator.generate([m for _, m in batch], model.params)
        for (key, messages), reply in zip(batch, replies, strict=True):
            store.add(
                Record(
                    key,
                    model.name,
                    model.version,
                    json.dumps(messages, ensure_ascii=False),
                    params,
                    reply.text,
                    reply.input_tokens,
                    reply.output_tokens,
                )
            )
        done = at + len(batch)
        if done // CHECKPOINT_EVERY > at // CHECKPOINT_EVERY or done == len(items):
            print(
                f"{stage}: {done} of {len(items)} in {time.monotonic() - started:.0f} s",
                flush=True,
            )
    store.save()


# --- Judging ------------------------------------------------------------------------------


def small_goes_first(seed: int, query_id: str) -> bool:
    """Whether the small answer is A in the first judgement. The second has the answers swapped."""
    return hashlib.sha256(f"{seed}/{query_id}".encode()).digest()[0] % 2 == 0


def conversation_text(messages: Messages) -> str:
    return "\n\n".join(f"[{m['role']}]\n{m['content']}" for m in messages)


def fill(template: str, values: Mapping[str, str]) -> str:
    """One pass, so a placeholder inside a value is left as it is."""
    names = "|".join(values)
    return re.sub(rf"\{{({names})\}}", lambda match: values[match[1]], template)


def judge_messages(
    judge: Mapping[str, Any], messages: Messages, answer_a: str, answer_b: str
) -> Messages:
    values = {
        "conversation": conversation_text(messages),
        "answer_a": answer_a,
        "answer_b": answer_b,
    }
    return [
        {"role": "system", "content": judge["system_prompt"]},
        {"role": "user", "content": fill(judge["user_prompt"], values)},
    ]


def grade_messages(
    judge: Mapping[str, Any], messages: Messages, answer: str, reference: str | None
) -> Messages:
    """The rubric prompt for one answer. It does not say that there is another answer."""
    shown = ""
    if reference:
        shown = fill(judge["reference_prompt"], {"reference": reference}) + "\n\n"
    values = {
        "conversation": conversation_text(messages),
        "reference": shown,
        "answer": answer,
    }
    return [
        {"role": "system", "content": judge["system_prompt"]},
        {"role": "user", "content": fill(judge["user_prompt"], values)},
    ]


# --- The whole run ------------------------------------------------------------------------

RESULT_SCHEMA = pa.schema(
    [
        *(
            pa.field(name, pa.string(), nullable=False)
            for name in ("query_id", "small_answer", "large_answer")
        ),
        *(
            pa.field(name, pa.int64(), nullable=False)
            for name in (
                "small_input_tokens",
                "small_output_tokens",
                "large_input_tokens",
                "large_output_tokens",
            )
        ),
        pa.field("small_first", pa.bool_(), nullable=False),
        pa.field("verdict_1", pa.string(), nullable=False),
        pa.field("verdict_2", pa.string(), nullable=False),
        pa.field("order_seed", pa.int64(), nullable=False),
        pa.field("generation_seed", pa.int64(), nullable=False),
        *(
            pa.field(name, pa.string(), nullable=False)
            for name in ("small_key", "large_key", "verdict_1_key", "verdict_2_key")
        ),
        # Method `rubric` only, for the pool's `repeat_rows`: the second grades of both answers.
        *(
            pa.field(name, pa.string())
            for name in ("repeat_1", "repeat_2", "repeat_1_key", "repeat_2_key")
        ),
    ]
)


class Backend(Protocol):
    """Starts the models. Each call may assume that the earlier model is no longer needed."""

    def answerer(self, model: str) -> Generator: ...

    def judge(self, model: str, revision: str) -> Generator: ...


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read_pool(path: Path) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    table = pq.read_table(path)
    metadata = table.schema.metadata or {}
    if POOL_METADATA not in metadata:
        raise LabellingError(f"{path} holds no labelling settings")
    return table.to_pylist(), json.loads(metadata[POOL_METADATA])


def label_pool(
    pool_path: Path,
    out_dir: Path,
    backend: Backend,
    limit: int | None = None,
    judge_prompt: str | None = None,
) -> Path:
    """Answer, judge and write the results. Only missing responses are generated.

    `judge_prompt` judges with another of the pool's judge prompts, to compare them on the same answers.
    """
    rows, settings = read_pool(pool_path)
    rows = rows[:limit]
    prompts: list[Messages] = [json.loads(row["messages"]) for row in rows]
    store = Store(out_dir / PARTS_DIR)
    judge = settings["judge"]
    if judge_prompt is not None and judge_prompt != judge["version"]:
        other = settings.get("other_judges", {}).get(judge_prompt)
        if other is None:
            known = sorted({judge["version"], *settings.get("other_judges", {})})
            raise LabellingError(
                f"judge prompt {judge_prompt!r} is not in the pool; it has {', '.join(known)}"
            )
        judge = other
        # The results say which prompt made them; the import takes only the pool's own.
        settings = {**settings, "judge": judge}
    print(f"judge prompt: {judge['version']}", flush=True)
    rubric = judge.get("method") == "rubric"
    repeat_rows = set(settings.get("repeat_rows", ())) if rubric else set()
    running = Running()

    def answer_model(size: str) -> Model:
        name = settings[size]["model"]
        return Model(
            name,
            settings[size]["digest"],
            settings["answer_params"],
            lambda: backend.answerer(name),
        )

    small, large = answer_model("small"), answer_model("large")
    judging = Model(
        judge["model"],
        judge["revision"],
        judge["params"],
        lambda: backend.judge(judge["model"], judge["revision"]),
    )
    # Same judge, but a key of its own, so the second grade is not read back from the first.
    judging_again = replace(judging, params={**judge["params"], "repeat": 2})
    try:
        generate_missing("small answers", small, prompts, store, running)
        generate_missing("large answers", large, prompts, store, running)
        pairs = []
        for row, messages in zip(rows, prompts, strict=True):
            small_text = store.records[small.key(messages)].response
            large_text = store.records[large.key(messages)].response
            small_first = small_goes_first(settings["order_seed"], row["query_id"])
            if rubric:
                # The replies are the grades of the small and the large answer; no order is involved.
                one, two = (
                    grade_messages(judge, messages, text, row.get("reference"))
                    for text in (small_text, large_text)
                )
                pairs.append((small_first, one, two))
                continue
            a_b = judge_messages(judge, messages, small_text, large_text)
            b_a = judge_messages(judge, messages, large_text, small_text)
            pairs.append((small_first, *((a_b, b_a) if small_first else (b_a, a_b))))
        first, swapped = [p[1] for p in pairs], [p[2] for p in pairs]
        stages = ("small", "large") if rubric else ("first", "swapped")
        generate_missing(f"{stages[0]} judgements", judging, first, store, running)
        generate_missing(f"{stages[1]} judgements", judging, swapped, store, running)
        # Backwards, so that each prompt shares its batch with other prompts than the first time.
        again = [
            messages
            for row, pair in zip(rows, pairs, strict=True)
            if row["query_id"] in repeat_rows
            for messages in pair[1:]
        ][::-1]
        if again:
            generate_missing("repeated grades", judging_again, again, store, running)
    finally:
        # A stop on purpose keeps even the responses since the last part file.
        store.save()

    results = []
    for row, messages, (small_first, one, two) in zip(
        rows, prompts, pairs, strict=True
    ):
        answers = [store.records[m.key(messages)] for m in (small, large)]
        verdicts = [store.records[judging.key(m)] for m in (one, two)]
        repeats = [
            store.records[judging_again.key(m)]
            if row["query_id"] in repeat_rows
            else None
            for m in (one, two)
        ]
        results.append(
            {
                "query_id": row["query_id"],
                "small_answer": answers[0].response,
                "large_answer": answers[1].response,
                "small_input_tokens": answers[0].input_tokens,
                "small_output_tokens": answers[0].output_tokens,
                "large_input_tokens": answers[1].input_tokens,
                "large_output_tokens": answers[1].output_tokens,
                "small_first": small_first,
                "verdict_1": verdicts[0].response,
                "verdict_2": verdicts[1].response,
                "order_seed": settings["order_seed"],
                "generation_seed": settings["answer_params"]["seed"],
                "small_key": answers[0].key,
                "large_key": answers[1].key,
                "verdict_1_key": verdicts[0].key,
                "verdict_2_key": verdicts[1].key,
                "repeat_1": repeats[0] and repeats[0].response,
                "repeat_2": repeats[1] and repeats[1].response,
                "repeat_1_key": repeats[0] and repeats[0].key,
                "repeat_2_key": repeats[1] and repeats[1].key,
            }
        )
    metadata = {
        RESULTS_METADATA: json.dumps(
            {"pool_sha256": sha256_file(pool_path), "settings": settings},
            sort_keys=True,
        ).encode()
    }
    out = out_dir / RESULTS_FILE
    write_atomic(
        pa.Table.from_pylist(results, schema=RESULT_SCHEMA.with_metadata(metadata)), out
    )
    print(f"{len(results)} rows finished: {out}")
    return out


# --- Ollama -------------------------------------------------------------------------------

Fetch = Callable[[str, dict[str, Any] | None], dict[str, Any]]


def http_json(url: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(url, data, {"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=600) as response:
        result: dict[str, Any] = json.load(response)
        return result


class OllamaGenerator:
    """The endpoint the gateway calls, so the token counts are the ones it would log."""

    def __init__(
        self, model: str, version: str, base_url: str, parallel: int, fetch: Fetch
    ) -> None:
        self.model = model
        self.version = version
        self.batch_size = parallel
        self._url = f"{base_url}/v1/chat/completions"
        self._fetch = fetch

    def _one(self, messages: Messages, params: Mapping[str, Any]) -> Reply:
        body = {"model": self.model, "messages": messages, **params}
        for attempt in range(3):
            try:
                answer = self._fetch(self._url, body)
                break
            except (urllib.error.URLError, TimeoutError) as exc:
                if attempt == 2:
                    raise LabellingError(f"Ollama failed three times: {exc}") from exc
                time.sleep(5)
        usage = answer["usage"]
        return Reply(
            answer["choices"][0]["message"]["content"] or "",
            usage["prompt_tokens"],
            usage["completion_tokens"],
        )

    def generate(
        self, prompts: Sequence[Messages], params: Mapping[str, Any]
    ) -> list[Reply]:
        with ThreadPoolExecutor(self.batch_size) as threads:
            return list(threads.map(lambda m: self._one(m, params), prompts))


def check_digests(
    settings: Mapping[str, Any], base_url: str, fetch: Fetch = http_json
) -> dict[str, str]:
    """The digest of both pulled models, after checking that they are the gateway's own."""
    pulled = {
        m["name"]: m["digest"] for m in fetch(f"{base_url}/api/tags", None)["models"]
    }
    for size in ("small", "large"):
        name, digest = settings[size]["model"], settings[size]["digest"]
        if pulled.get(name) != digest:
            raise LabellingError(
                f"{name} is not the gateway's model: the pool has digest {digest}, this Ollama has "
                f"{pulled.get(name, 'no such model')}"
            )
    return pulled


def unload_ollama(
    base_url: str, fetch: Fetch = http_json, wait_s: float = 60.0
) -> None:
    """Unload every Ollama model and wait until none is left, so that the judge has the GPU to itself."""
    deadline = time.monotonic() + wait_s
    while loaded := [m["name"] for m in fetch(f"{base_url}/api/ps", None)["models"]]:
        if time.monotonic() > deadline:
            raise LabellingError(f"Ollama did not unload {', '.join(loaded)}")
        for name in loaded:
            fetch(f"{base_url}/api/generate", {"model": name, "keep_alive": 0})
        time.sleep(1)
    print("Ollama models unloaded", flush=True)


# --- The judge ----------------------------------------------------------------------------


def in_halves(
    run: Callable[[Sequence[Messages]], list[Reply]],
    prompts: Sequence[Messages],
    out_of_memory: type[Exception],
    free: Callable[[], None],
) -> list[Reply]:
    """`run(prompts)`; a batch that does not fit on the GPU is split until it does."""
    try:
        return run(prompts)
    except out_of_memory as exc:
        if len(prompts) == 1:
            raise LabellingError("one prompt alone does not fit on the GPU") from exc
    free()
    half = len(prompts) // 2
    return [
        reply
        for part in (prompts[:half], prompts[half:])
        for reply in in_halves(run, part, out_of_memory, free)
    ]


class TransformersJudge:
    """The judge in 4-bit, answering greedily. Needs a CUDA GPU.

    A model that is published in 4-bit is loaded as it is (AWQ needs gptqmodel); any other is quantised while loading
    (bitsandbytes).
    """

    # The 14B judge leaves about 5 GiB of a T4 free. A batch that still does not fit is split.
    batch_size = 4

    def __init__(self, model: str, revision: str) -> None:
        import torch
        import transformers

        self.model = model
        self.version = revision
        self._torch: Any = torch
        hf: Any = transformers
        self._tokenizer = hf.AutoTokenizer.from_pretrained(
            model, revision=revision, padding_side="left"
        )
        config = hf.AutoConfig.from_pretrained(model, revision=revision)
        how: dict[str, Any] = {"dtype": torch.float16}  # the T4 has no bfloat16
        if getattr(config, "quantization_config", None) is None:
            how = {
                "quantization_config": hf.BitsAndBytesConfig(
                    load_in_4bit=True,
                    bnb_4bit_quant_type="nf4",
                    bnb_4bit_compute_dtype=torch.float16,
                )
            }
        self._model = hf.AutoModelForCausalLM.from_pretrained(
            model, revision=revision, device_map={"": 0}, **how
        )
        print(
            f"judge loaded: {model}, {torch.cuda.memory_allocated() / 2**30:.1f} GiB on the GPU",
            flush=True,
        )

    def generate(
        self, prompts: Sequence[Messages], params: Mapping[str, Any]
    ) -> list[Reply]:
        cuda = self._torch.cuda
        return in_halves(
            lambda part: self._generate(part, params),
            prompts,
            cuda.OutOfMemoryError,
            cuda.empty_cache,
        )

    def _generate(
        self, prompts: Sequence[Messages], params: Mapping[str, Any]
    ) -> list[Reply]:
        texts = [
            self._tokenizer.apply_chat_template(
                m, tokenize=False, add_generation_prompt=True
            )
            for m in prompts
        ]
        inputs = self._tokenizer(
            texts, return_tensors="pt", padding=True, add_special_tokens=False
        ).to("cuda")
        words = params.get("read")
        extra: dict[str, Any] = {}
        if "repetition_penalty" in params:
            extra["repetition_penalty"] = params["repetition_penalty"]
        with self._torch.inference_mode():
            made = self._model.generate(
                **inputs,
                do_sample=False,
                temperature=None,
                top_p=None,
                top_k=None,
                max_new_tokens=params["max_tokens"],
                pad_token_id=self._tokenizer.pad_token_id,
                return_dict_in_generate=True,
                output_logits=bool(words),
                **extra,
            )
        lengths = [int(mask.sum()) for mask in inputs["attention_mask"]]
        if words:
            # Each word is known by its first token: "A", "B" and the "T" of "TIE".
            ids = [
                self._tokenizer.encode(w, add_special_tokens=False)[0] for w in words
            ]
            if len(set(ids)) != len(words):
                raise LabellingError(f"{words} do not start with different tokens")
            chances = made.logits[0].float().softmax(-1)[:, ids].tolist()
            return [
                Reply(json.dumps(dict(zip(words, row, strict=True))), length, 1)
                for row, length in zip(chances, lengths, strict=True)
            ]
        new = made.sequences[:, inputs["input_ids"].shape[1] :]
        replies = self._tokenizer.batch_decode(new, skip_special_tokens=True)
        pad = self._tokenizer.pad_token_id
        return [
            Reply(text, length, int((row != pad).sum()))
            for text, length, row in zip(replies, lengths, new, strict=True)
        ]


class ColabBackend:
    def __init__(self, settings: Mapping[str, Any], base_url: str, parallel: int):
        self._base_url = base_url
        self._parallel = parallel
        self._digests = check_digests(settings, base_url)

    def answerer(self, model: str) -> Generator:
        return OllamaGenerator(
            model, self._digests[model], self._base_url, self._parallel, http_json
        )

    def judge(self, model: str, revision: str) -> Generator:
        unload_ollama(self._base_url)
        return TransformersJudge(model, revision)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Answer and judge the router's query pool."
    )
    parser.add_argument("--pool", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--ollama", default="http://localhost:11434")
    parser.add_argument(
        "--parallel", type=int, default=4, help="Ollama requests at a time"
    )
    parser.add_argument("--limit", type=int, help="only the first N rows (a trial)")
    parser.add_argument(
        "--judge-prompt",
        help="judge with another of the pool's judge prompts (a trial)",
    )
    args = parser.parse_args(argv)
    try:
        _, settings = read_pool(args.pool)
        backend = ColabBackend(settings, args.ollama, args.parallel)
        label_pool(args.pool, args.out, backend, args.limit, args.judge_prompt)
    except LabellingError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
