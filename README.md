# TokenSaver

An OpenAI-compatible gateway that sits between a customer-support chatbot and its LLM provider, built to cut LLM
cost without losing answer quality. It runs entirely on local models through Ollama and spends no money. See
`CLAUDE.md` for the project rules and `openspec/` for the specs.

**Current state:** the baseline proxy. Every request goes to the large model (`LARGE_MODEL`). This is the
large-model-only baseline that later savings (caching, routing, compression) are measured against. Every
request is logged with its tokens and its projected cost at Claude list prices.
A support knowledge base (`knowledge/`, see below) is written and reviewed: all 29 concepts are verified. The gateway
does not use it yet.

## Quickstart

Needs Docker, [uv](https://docs.astral.sh/uv/), and Ollama with the models pulled
(`ollama pull llama3.2:3b`, `ollama pull llama3.2:1b`).

```bash
cp .env.example .env                    # no secrets needed
make up                                 # Redis + PostgreSQL
make db-migrate                         # create the tables
uv run tokensaver tenants create dev    # prints the API key once; store it
make run                                # gateway on http://localhost:8000
```

`make run` starts the gateway with `HF_HUB_OFFLINE=1`, so loading the embedding model (`EMBEDDING_MODEL`) makes
no call to the Hugging Face Hub. The model must therefore already be downloaded; `make data` does that, since the
data scripts run without the flag. If it is missing, the gateway still starts, but logs a warning and treats every
request as live data (uncached). Logging for `make run` comes from `config/logging.yaml`.

Point any OpenAI client at it. Only `base_url` and the key change:

```python
from openai import OpenAI

client = OpenAI(base_url="http://localhost:8000/v1", api_key="ts_...")
reply = client.chat.completions.create(
    model="ignored",  # the baseline always uses LARGE_MODEL
    messages=[{"role": "user", "content": "Where is my order?"}],
)
print(reply.choices[0].message.content)
```

Or with curl:

```bash
curl -s localhost:8000/v1/chat/completions \
  -H "Authorization: Bearer ts_..." -H "Content-Type: application/json" \
  -d '{"messages": [{"role": "user", "content": "Hi"}], "stream": true}'
```

## Endpoints

| Endpoint | Auth | What it does |
|---|---|---|
| `POST /v1/chat/completions` | `Authorization: Bearer <key>` | OpenAI chat completions, non-streaming or SSE (`"stream": true`) |
| `GET /v1/usage` | `Authorization: Bearer <key>` | The caller's tokens and projected cost at Claude list prices, per UTC day (see [Usage and projected cost](#usage-and-projected-cost)) |
| `GET /healthz` | none | Checks Redis, PostgreSQL and Ollama. Returns 200 `{"status": "ok", ...}` or 503 `{"status": "degraded", ...}` |

How a chat request is handled:
- **Model:** the client's `model` is replaced by `LARGE_MODEL`. The response's `model` field names the model that
  answered.
- **Output cap:** `max_tokens` (or `max_completion_tokens`) is capped at `MAX_OUTPUT_TOKENS`. A request without
  one gets the cap.
- **Other parameters:** any other OpenAI parameter (`temperature`, `stop`, ...) is forwarded unchanged.
- **Deadline:** each request has `REQUEST_TIMEOUT_S` in total, including the retry and the whole stream.
- **Model loading:** if Ollama reports it is still loading (HTTP 503, or the connection is refused), the gateway
  waits `MODEL_LOADING_RETRY_DELAY_S` and retries once, but only before any output has been sent.
- **Streams:** a streaming response starts only once the first chunk exists, so early failures still get a real
  status code. A failure after that ends the stream with a final `data: {"error": ...}` event and no `[DONE]`.
- **Usage in streams:** as with OpenAI, the final usage-only chunk (empty `choices`) is sent only when the request
  sets `"stream_options": {"include_usage": true}`. The gateway always records usage itself.
- **Request id:** every response carries an `X-Request-ID` header, a new UUID per request. A client-supplied
  `X-Request-ID` is ignored and replaced. The same id is the `request_id` of the request's log row.
- **Spend guard:** every call to a paid provider passes one guard first, the retry included. While
  `MAX_SPEND_USD=0` it refuses with 503 `provider_disabled` before the provider is called, and the request is
  logged with status `refused`. Local Ollama models are never blocked.

## Errors

Every error uses OpenAI's shape, `{"error": {"message", "type", "param", "code"}}`, so OpenAI clients raise their
usual exception types.

| Status | `type` | `code` | When |
|---|---|---|---|
| 400 | `invalid_request_error` | null (`param` names the field) | the request body is invalid, or Ollama rejected it |
| 401 | `invalid_request_error` | `invalid_api_key` | the key is missing, unknown or revoked |
| 403 | `permission_error` | null | `GET /v1/usage?tenant=` names another tenant |
| 404 | `not_found_error` | null | unknown route |
| 500 | `server_error` | null | an unexpected gateway error (the response still has `X-Request-ID`) |
| 502 | `provider_error` | `upstream_<status>` | any other Ollama failure |
| 503 | `model_loading` | null | still loading after the single retry |
| 503 | `provider_disabled` | null | the spend guard refused a paid provider (`MAX_SPEND_USD=0`) |
| 504 | `timeout` | null | no answer within `REQUEST_TIMEOUT_S` |

## Usage and projected cost

This project spends no money: every cost below is a **projected cost at Claude list prices**. Token counts are
priced with `config/prices.yaml`, where each local model is priced as the Claude model it stands in for
(`PRICE_PROFILE`; `llama3.2:3b` stands in for `claude-sonnet-5-5`). The gateway refuses to start if
`LARGE_MODEL` has no stand-in or prices in the profile.

### Request log

Every authenticated chat request writes one row to the PostgreSQL `request_log` table, streamed or not. A request
rejected with 401 is not logged. No column holds message or completion text.

| Field | Meaning |
|---|---|
| `request_id` | the response's `X-Request-ID`; unique, so a request is never logged twice |
| `tenant_id`, `created_at`, `latency_ms` | who, when the request arrived (UTC), and how long it took in total |
| `model`, `stand_in_model`, `price_profile` | the local model, the Claude model it was priced as, and the price profile |
| `input_tokens`, `output_tokens` | the provider's exact token counts (or estimates, see `usage_estimated`) |
| `cached_input_tokens`, `cache_write_input_tokens` | the part of `input_tokens` that the projected Claude prompt cache read or wrote (see [Prompt caching](#prompt-caching)); never more than `input_tokens` together |
| `prefix_hash` | SHA-256 of the request's stable prompt prefix; empty when the request had none |
| `usage_estimated` | `true` when the provider never reported usage (the client disconnected, the stream failed midway, or an answer came without a `usage` object): tokens are then ceil(characters / 3.5) of the messages and of the text the client received |
| `projected_cost_usd` | projected cost at Claude list prices; always 0 for a cache hit |
| `route`, `cache_hit`, `stream` | `large` / `small` / `cache`, whether the cache answered, and whether the client streamed |
| `status`, `error_type` | `ok`, `error`, `cancelled` (client disconnected) or `refused` (spend guard), plus the OpenAI error type the client got |

A failed write never fails the request: it is logged at ERROR level with the request id. A write that takes
longer than `USAGE_WRITE_TIMEOUT_S` is abandoned; its ERROR entry carries the request id and the unsaved usage,
and the `usage_write_timeouts_total` counter rises by one.

Rows written before migration 0003 (2026-12-18) have no `prefix_hash`, 0 `cache_write_input_tokens`, and
`cached_input_tokens` as Ollama reported them for its own memory cache. From migration 0003 on, both cache counts
follow Claude's prompt-caching rules.

### `GET /v1/usage`

```bash
curl -s "localhost:8000/v1/usage?from=2026-12-14&to=2026-12-15" -H "Authorization: Bearer ts_..."
```

| Parameter | Default | Meaning |
|---|---|---|
| `from` | first day of the current UTC month | first UTC day, `YYYY-MM-DD`, inclusive |
| `to` | today (UTC) | last UTC day, inclusive; at most 366 days after `from` |
| `tenant` | the caller | optional; must name the caller's own tenant, otherwise 403 `permission_error` |

```json
{
  "object": "usage_report",
  "tenant": "dev",
  "from": "2026-12-14",
  "to": "2026-12-15",
  "timezone": "UTC",
  "cost_basis": "projected at Claude list prices",
  "currency": "USD",
  "days": [
    {"date": "2026-12-14", "requests": 2, "estimated_requests": 0, "input_tokens": 10,
     "cached_input_tokens": 0, "cache_write_input_tokens": 0, "output_tokens": 3,
     "projected_cost_usd": 5e-05},
    {"date": "2026-12-15", "requests": 0, "estimated_requests": 0, "input_tokens": 0,
     "cached_input_tokens": 0, "cache_write_input_tokens": 0, "output_tokens": 0,
     "projected_cost_usd": 0.0}
  ],
  "total": {"requests": 2, "estimated_requests": 0, "input_tokens": 10, "cached_input_tokens": 0,
            "cache_write_input_tokens": 0, "output_tokens": 3, "projected_cost_usd": 5e-05}
}
```

Every day in the range is listed, with zeros on days without requests. An empty value (`?tenant=&from=&to=`)
counts as absent. A malformed date, `from` after `to`, or a
range over 366 days returns 400 `invalid_request_error` naming the parameter in `param`.

## Prompt caching

Claude bills a repeated prompt prefix at its cache-read price (0.05× input on Sonnet 5.5). The gateway shapes every
prompt so that a provider with prompt caching can reuse it, and projects what Claude's cache would bill. All of it
is a **projected cost at Claude list prices**: Ollama's own memory cache plays no part in the numbers.

**Put fixed instructions first.** The stable prefix is the request's `tools`, then its leading `system` and
`developer` messages (and, from `add-grounded-answers`, the gateway's knowledge context block). Everything after
that is the variable part. The gateway never reorders messages, so a system message after the first user message
is not part of the prefix. Any byte change in the prefix makes it a new prefix: keep timestamps, ids and other
per-request text out of the system prompt.

**What is projected**, per stand-in model and prefix (`prefix_hash` in the request log):

| Situation | Log row | Priced at |
|---|---|---|
| no readable cache entry for the prefix | `cache_write_input_tokens` = the prefix's tokens | `cache_write` (`PROMPT_CACHE_TTL=5m`, 1.25× input) or `cache_write_1h` (`1h`, 2× input) |
| a readable entry exists | `cached_input_tokens` = the prefix's tokens | `cache_read` |
| prefix under 512 tokens (`min_cache_tokens` in `config/prices.yaml`) | both 0 | `input` |

- An entry becomes readable only once the writing request's response starts (its reply arrives, or its stream's
  first chunk). Requests that start before then, such as two simultaneous first requests, are all writes, as
  Claude bills them. A request that fails before its response starts caches nothing.
- An entry lives `PROMPT_CACHE_TTL` from the start of the request that wrote or last read it. Every read restarts
  that lifetime.
- `PROMPT_CACHE_SCOPE=workspace` (the default) shares entries among all tenants, like one Claude workspace that
  serves every tenant. `tenant` keeps them apart. Real Claude caches are isolated per organization and per
  workspace: requests in one workspace never read another's entries.

Worked example (`claude-sonnet-5-5`; a 600-token prefix, 32 more input tokens, 10 output tokens):

| Request | Input / cache write / cache read / output | Projected cost |
|---|---|---|
| first | 32 / 600 / 0 / 10 | $0.001664 |
| one minute later | 32 / 0 / 600 / 10 | $0.000224 |
| either, without prompt caching | 632 / 0 / 0 / 10 | $0.001364 |

**Prefix token counts.** Ollama has no tokenize endpoint, so the first request with a new prefix makes one extra
local call with only the prefix (`max_tokens=1`) to count its tokens exactly. A prefix of tools alone, with no
system message, is not counted and so never cached. The count is kept in Redis for 7 days
after its last use, and that call also warms Ollama's own cache for the real request. Prefixes too short in bytes to
reach 512 tokens are never counted.

**Failures never fail a request.** If Redis does not answer within `PROMPT_CACHE_TIMEOUT_S`, or the prefix count
fails, the request is served uncached (the prefix hash is still logged). A WARNING with the request id is logged
and the in-process counter `prompt_cache_projection_failures_total` rises by one, next to
`usage_write_timeouts_total`. Both are exported in `add-observability`.

## Tenants

```bash
uv run tokensaver tenants create <name>                 # new tenant; prints its key once
uv run tokensaver tenants revoke <name>                 # the key stops working immediately
uv run tokensaver tenants rotate <name>                 # new key, printed once; the old key stops working immediately
uv run tokensaver tenants rotate <name> --reactivate    # the same for a revoked tenant, which becomes active again
```

Keys are `ts_` plus 32 random bytes. Only their SHA-256 digest is stored, in the PostgreSQL `tenants` table.

`rotate` keeps the tenant's id, so its request log and usage report stay attached. A revoked tenant may have been
revoked on purpose, so `rotate` refuses it unless `--reactivate` is given. Without the flag, and for an unknown
tenant, it exits with status 1 and changes nothing. The new key is printed only on standard output, never logged.

Each tenant row records in `key_rotated_at` (UTC) when its current key was issued: `create` sets it to the creation
time and `rotate` to the rotation time; `revoke` leaves it alone. No command shows it yet; read it with SQL, for
example `SELECT name, key_rotated_at FROM tenants;`.

## Knowledge base

`knowledge/` is the support knowledge base: an [OKF 0.3](.claude/skills/okf-generate/SKILL.md) bundle of 4 policies
and 25 procedures written from the answers in the Bitext customer support dataset. The gateway does not read it
yet; `add-grounded-answers` will answer from it.

**Source and licence.** `make data-bitext` downloads `bitext/Bitext-customer-support-llm-chatbot-training-dataset`
with the Hugging Face `datasets` library (a dev dependency) at a pinned revision into `data/raw/bitext/`, which is
not committed: a Parquet file and `REVISION` (the full commit hash, row count, intents, categories and licence).
`uv run python scripts/bitext_digest.py` then writes one digest per intent (`data/raw/bitext/digests/`, the
material the concepts are written from) and the committed evidence file `tests/fixtures/bitext_evidence.json`
(every number and `{{...}}` placeholder in each intent's answers). The dataset is licensed CDLA-Sharing-1.0, and
the concepts derived from it are shared under the same licence, as `knowledge/NOTICE` states. `knowledge/log.md`
records the exact commit hash the bundle was written from.

**Layout.** One `Procedure` in `procedures/` for each intent whose answers give steps, and one `Policy` in
`policies/` for each category whose answers state rules (refunds, payment methods, delivery, customer support).
Each rule is stated in one place, its policy: procedures hold only steps and link to the policy they depend on.
`check_refund_policy` and `contact_customer_service` have no procedure, because their answers are only the rule;
their policies cite them instead.

**Placeholders and the facts check.** Bitext answers give store details as placeholders, such as
`{{Order Number}}` or `{{Customer Support Phone Number}}`. Concepts keep them exactly as the answers spell them
and set no store-specific terms: no fees, time limits, amounts, hours or contact details of their own.
`tokensaver.okf.unsupported_facts(concept, evidence)` reports any number (in digits or words; numbered-list
markers are ignored) or placeholder that the answers of the concept's cited intents do not contain. The bundle
tests run it on every concept.

**Provenance.** Right after writing a concept, its author stamps it:

```bash
uv run python scripts/okf_stamp.py --model <model ID> knowledge/procedures/<name>.md
```

This adds `generated.by` (`claude-code/<model>`), `generated.at` (IST, `+05:30`) and `stale_after`, 90 days
later. `--model` is required and names the model that wrote the concept; the writing session passes its own model
ID. A missing or empty `--model`, or one containing spaces or `/`, is refused and no file changes; so is a file
that already has `generated`, `stale_after` or `verified`.

**Review workflow.** No concept is used until a human has read and verified it:

```bash
uv run tokensaver okf verify procedures/cancel-order --by <your-name>   # after reading the concept
uv run tokensaver okf unverify procedures/cancel-order                  # withdraw, or after a rename or delete
```

- Both commands are interactive: you confirm by typing the concept id. Without a terminal they refuse and change
  nothing. `--bundle` defaults to `knowledge`.
- `verify` adds a `verified` entry by `human:<your-name>` to the concept and records the hash of its body in
  `knowledge/verified.lock`. Commit both.
- A concept is usable (`tokensaver.okf.is_usable(concept, now)`) only if it has a `human:` verification no older
  than its `generated.at`, its body hash equals the locked hash, its `status` is `stable` (no `status` counts as
  stable; `draft` and `deprecated` are not usable), and `now` is before `stale_after`.
- Any edit to a verified concept's body makes it unusable until it is verified again. The hash covers the body
  only, with line endings, trailing spaces and blank lines at either end normalized; frontmatter edits do not
  change it.
- `stale_after` is the 90-day review cycle. After a review, update `stale_after` by hand (a frontmatter edit,
  which keeps the hash), or regenerate and stamp the concept and verify it again.
- Renaming or deleting a verified concept leaves its lock entry behind, and loading the bundle then fails with an
  error that names the concept and the `tokensaver okf unverify` command to run.

**Loader API** (`tokensaver.okf`):

- `load_bundle(root)` returns a `Bundle`, a mapping from concept id (the path without `.md`, such as
  `procedures/cancel-order`) to a frozen `Concept`: `type`, `description`, `tags`, `sources`, `generated`,
  `verified`, `status`, `superseded_by`, `stale_after`, `body`, `content_hash` and `locked_hash`. A file that
  cannot be parsed, or a broken `verified.lock`, raises `BundleError` naming the file.
- `is_usable(concept, now)` applies the rules above; `now` must be timezone-aware.
- `resolve(bundle, concept_id)` follows `superseded_by` from a deprecated concept to its replacement and returns
  `None` for a missing target, a cycle, or a deprecated concept with no replacement.
- `content_hash(body)` is the body hash used by the lock.

## Datasets

`make data` downloads and prepares the evaluation data, then splits it. The data card, `data/README.md`, is
written by the split step. It records the sources, the counts per split, the leakage check and the
SHA-256 fingerprints of every input. Everything under `data/raw/` and `data/processed/` is gitignored. Only the
card and the split manifest are committed.

| Source | Hugging Face dataset | Licence | What is kept |
|---|---|---|---|
| Bitext customer support | `bitext/Bitext-customer-support-llm-chatbot-training-dataset` | cdla-sharing-1.0 | every row: query, intent, category and answer |
| Chatbot Arena | `lmarena-ai/arena-human-preference-55k` | apache-2.0 | English first-turn prompts up to 2,000 characters, plus the multi-turn chats (for compression tests) |
| GLUE QQP | `nyu-mll/glue` (`qqp`) | other | a seeded sample of 40,000 question pairs |

Each download is pinned to the commit recorded in its `REVISION` file. A rerun fetches the same commit.
QQP is used under Quora's dataset terms and is not redistributed; only row ids are committed.

**Steps.** `make data` runs `scripts/download_datasets.py` and then `scripts/prepare_datasets.py`, in separate
processes. The second script runs `prepare`, then `embed`, then `split`. The seed is `SEED ?= 42`. Each step must
peak under 2 GiB of memory, or its output is not recorded as complete. `embed` encodes every distinct text once
with `EMBEDDING_MODEL` (mps, batch size at most 32). It caches the vectors under `data/processed/embeddings/`,
so a rerun encodes only new texts.

**Splits.** Near-duplicates are queries with a cosine of 0.98 or more, joined into connected components. The
card shows the band samples this threshold was chosen from. Clusters are never split. The splits are 70/15/15
within each Bitext intent, and Arena is one stratum. A cluster larger than 15% of its stratum goes to train. The
files in `data/processed/` are:

- `queries_{train,validation,test}.parquet`: Bitext and Arena queries;
- `replay_test.parquet`: the final replay set, 2,000 Bitext and 1,000 Arena queries held out of every other split;
- `chats_{train,validation,test}.parquet`: multi-turn chats, each in its first turn's split;
- `qqp_{train,validation,test}.parquet`: QQP pairs, grouped so that no question cluster spans two splits.

`make final-eval` replays only the 1,000 replay queries marked `in_final_replay` (667 Bitext and 333 Arena).
Tune on validation data only. Test files and `replay_test.parquet` are read only by `make final-eval`, never by
PR or nightly evals. Bitext is templated, so its scores are optimistic, and Arena is the harder test. Results
are reported per source.

**The manifest decides.** `data/splits/manifest.parquet` lists every row's source, id, cluster, split and
`in_final_replay` flag. While it exists, `split` uses it instead of recomputing anything. It first checks that the
manifest and the prepared data match the fingerprints in the card. Any mismatch is an error and nothing is
overwritten. `uv run python scripts/prepare_datasets.py split --verify-rebuild` also recomputes the splits and
fails if they disagree with the manifest.

## Configuration

All settings come from `.env` (see `.env.example`).

| Variable | Default | Meaning |
|---|---|---|
| `DATABASE_URL`, `REDIS_URL` | (required) | PostgreSQL and Redis from `make up` |
| `PROVIDER` | `ollama` | `ollama`, or `claude` (a stub that refuses to start while `MAX_SPEND_USD=0`) |
| `OLLAMA_BASE_URL` | (required) | Ollama's OpenAI-compatible API, e.g. `http://localhost:11434/v1` |
| `OLLAMA_KEEP_ALIVE` | `30m` | how long Ollama keeps the model loaded after each call: whole seconds (`-1` = forever) or a duration such as `1h30m`; replaces any `keep_alive` a client sends |
| `LARGE_MODEL` | (required) | the model every request is sent to |
| `MAX_OUTPUT_TOKENS` | `256` | output token cap |
| `MAX_SPEND_USD` | `0` | paid providers refuse to run while this is 0 |
| `PRICE_PROFILE` | (required) | the price profile in `PRICES_FILE` used for projected cost at Claude list prices |
| `PRICES_FILE` | `config/prices.yaml` | the price table |
| `USAGE_WRITE_TIMEOUT_S` | `2` | limit for one request-log write; must be greater than 0 and at most 5 (2 to 5 recommended) |
| `PROMPT_CACHE_TTL` | `5m` | projected prompt-cache lifetime, `5m` or `1h`; also picks the cache-write price |
| `PROMPT_CACHE_SCOPE` | `workspace` | `workspace` (tenants share projected cache entries) or `tenant` |
| `PROMPT_CACHE_TIMEOUT_S` | `0.5` | limit for one prompt-cache Redis call before the request goes ahead uncached |
| `REQUEST_TIMEOUT_S` | `60` | whole-request deadline |
| `MODEL_LOADING_RETRY_DELAY_S` | `3` | wait before the single model-loading retry |
| `HEALTHZ_TIMEOUT_S` | `2` | per-check limit for `/healthz` |
| `EMBEDDING_MODEL` | (required by `make data`) | sentence-transformers model for query embeddings |
| `EMBEDDING_DEVICE` | `mps` | embedding device for the data scripts; falls back to CPU with a warning when mps is missing |
| `GATEWAY_EMBEDDING_DEVICE` | `cpu` | device for the gateway's one shared embedding encoder; `cpu` is as fast as `mps` for one query and uses about 1 GB less memory |
| `EMBEDDING_BATCH_SIZE` | `32` | embedding batch size, 1 to 32 |

## Development

```bash
make test         # unit + integration tests (needs `make up`; the provider is mocked)
make test-ollama  # smoke test against the real local model
make lint         # ruff check, ruff format --check, mypy
make okf-validate # the knowledge bundle against OKF 0.3, with --strict
make data-bitext  # download the Bitext dataset at its pinned revision into data/raw/bitext/
make data         # all datasets: pinned downloads, prepare, embed, split (SEED ?= 42); see Datasets
make bench-prompt-cache  # 50 streaming requests through the running gateway (`make run`):
                         # projected prompt-cache saving and time to first token
```

The benchmark runs as its own tenant, so its rows never show up in a real tenant's usage. Create the tenant once
with `uv run tokensaver tenants create bench`, and pass its key as `TOKENSAVER_API_KEY`. A key of any other tenant
is refused before anything is sent (`BENCH_TENANT` changes the expected name). Set `TOKENSAVER_BASE_URL` if the
gateway is not at `http://localhost:8000/v1`; `--requests N` changes the count. Its system prompt and questions are synthetic
(`scripts/bench_prompt_cache_inputs/`). It prints the projected cost with and without prompt caching and the
saving, all as projected cost at Claude list prices, plus time to first token for the first request and the
median and p95 of the rest. Keeping the model loaded (`OLLAMA_KEEP_ALIVE`) is what keeps the repeats fast: on
the M2, a cold 3B model took 6.0 s to its first token and a warm one 0.12 s.

Every feature is an OpenSpec change in `openspec/changes/`. Each spec scenario has a test with the same name.

## Known limitations

**Live-data classifier: the synthetic validation gate fails** (`add-live-data-bypass`, `make eval-live-data`). The
classifier decides which requests need one customer's own data and so must never touch a response cache. Training
picks the setting with the best Bitext validation precision at its operating point (C 10, synthetic weight 1). At
its threshold (0.3779, chosen for 99% live recall on Bitext validation), its live recall is 99.0% on Bitext
validation (gate 99%, passes) and 79.6% on synthetic validation (gate 97%, fails). It misses these 20 of 98 live
synthetic validation queries:

| Id | Score | Text |
|---|---|---|
| syn-00066 | 0.3723 | Can you please tell me my delivery address so I can update it? |
| syn-00069 | 0.1363 | Can you please tell me my address so I can provide it to a charity? |
| syn-00098 | 0.1491 | Can I change username? |
| syn-00113 | 0.0063 | Did I also enter my address when I signed up for the service |
| syn-00116 | 0.1852 | I think I have a membership plan, but I'm not sure which one, can you check on that? |
| syn-00158 | 0.3186 | Trial start date |
| syn-00171 | 0.0599 | I'm having trouble logging in to my account, can you please tell me what my login credentials are? |
| syn-00255 | 0.0230 | I want to delete my account on the site |
| syn-00284 | 0.0012 | How do I reset my password and what are the security questions I set |
| syn-00325 | 0.0041 | Why was charged extra fee |
| syn-00368 | 0.3633 | Can you tell me whats my email adress for returns |
| syn-00378 | 0.2915 | What products did I buy |
| syn-00425 | 0.1125 | can i get a replacement for my damaged phone |
| syn-00435 | 0.2789 | Can I still return |
| syn-00439 | 0.0141 | Warranty service still valid |
| syn-00479 | 0.0046 | I subscrided to your newsletter but still geting emails in my inbox |
| syn-00514 | 0.1871 | I'm trying to cancel my partner's subscription, can you please |
| syn-01016 | 0.1521 | Can you tell me if my account is verified and what the verification process is? |
| syn-01029 | 0.2419 | i was trying to make a purchase but the price was higher than my plan allows what plan do i have |
| syn-01038 | 0.0720 | Is my email address verified |

At that threshold it also calls 27.8% of Arena validation prompts and 120 of 2,488 static Bitext validation
queries live (precision 91.0%), which costs cache hits, not safety. No grid setting meets both aims: the one
setting with 97% or more synthetic recall has Bitext precision 0.53 and calls 47.8% of Arena live.

The reason: the classifier is a logistic regression on frozen bge-small embeddings, and those embeddings place a
query by its topic far more than by whose data it is about, so a linear model learns topic more than ownership.
Nothing is cached yet, so a miss has no effect today. The planned change `improve-live-data-classifier` fine-tunes
bge-small or MiniLM with a classification head in Colab, with the same gates plus an Arena live share below 25%;
it comes before the semantic cache (`add-semantic-cache`). Details: `openspec/changes/add-live-data-bypass/design.md`,
"Known limitations".

## Design decision
What went wrong - Streaming responses lost cost data when client disconnects. Recording usage in the stream's cleanup wasn't enough, because Starlette cancelled that cleanup too. I shielded the write with a timeout, forced deterministic generator cleanup, made recording idempotent, and covered both disconnect paths with tests.
When a user closes the connection mid-stream, the web server (Uvicorn) and the framework (Starlette) clean up, and how they do it depends on a version setting (ASGI 2.3 vs 2.4)
