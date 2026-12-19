# Proposal: add-okf-knowledge-bundle

## Why

Grounded answers, retrieval, citation checks and cache invalidation (`add-grounded-answers`, `add-reranking`,
`add-citation-verification`, `add-okf-cache-invalidation`) all need a knowledge base to read from, and a single
rule for which parts of it may be used. Today `knowledge/` holds only an empty root `index.md`. This change writes
the support knowledge base from the Bitext answers as an OKF 0.3 bundle, and adds the loader that every later
change uses to read it, decide whether a concept may be used, follow replacements and detect content changes.

## What Changes

- **Dataset download.** `scripts/download_bitext.py` (with `make data-bitext`) downloads the Bitext customer
  support dataset with the Hugging Face `datasets` library, at a pinned revision, into `data/raw/bitext/` as
  Parquet. It also writes per-intent digests (row counts and sample answers) that the concepts are written from,
  and a small committed evidence file, `tests/fixtures/bitext_evidence.json`: for each intent, every number and
  every `{{...}}` placeholder that appears in any of its answers, with the dataset revision.
- **The bundle,** `knowledge/`, 29 concepts as approved at the planning checkpoint:
  - a `Procedure` under `procedures/` for each Bitext intent whose answers give steps (25 of the 27), for
    example `procedures/cancel-order.md`;
  - a `Policy` under `policies/` for each category whose answers state rules (4: refunds, payment methods,
    delivery, customer support), for example `policies/refunds.md`;
  - each rule is stated in one place, its policy. A procedure holds only steps and links to the policy; an
    intent whose answers are only the rule (`check_refund_policy`, `contact_customer_service`) gets no procedure
    and is cited by its policy;
  - the final list is checked against the downloaded intents and shown to the reviewer before any concept is
    written.
- **Concept metadata.** Each concept has `type` (`Policy` or `Procedure`), a one-sentence `description`, `tags`
  as a list, `sources` naming the dataset (at its pinned revision) and the intent, `generated` with `by` and `at`,
  and `stale_after` 90 days after `generated.at`.
- **Provenance from the writing model.** `generated.by` records the model that actually wrote the concept, as
  `claude-code/<model>`; no model name is hard-coded in code or config. A stamping script,
  `scripts/okf_stamp.py`, run right after each concept is written, takes the model name in a required `--model`
  argument and writes `generated.by`, `generated.at` (now, with a `+05:30` offset) and `stale_after`.
  Claude Code passes its own model name, the exact model ID its session states. A missing or empty `--model` is
  refused and changes nothing. `log.md` lists the models that wrote the bundle.
- **Facts only from the answers.** Claude Code writes the concepts during apply from the digests and cites each
  claim with a footnote to its source. Bitext answers rarely state concrete rules, so concepts state no specifics
  the answers do not give: no invented days, fees, amounts or contact details. Placeholders such as
  `{{Order Number}}` and `{{Website URL}}` are kept exactly as they appear in the answers; no fictional store or
  invented values replace them, and the root `index.md` says so. A check, `tokensaver.okf.facts`, finds every
  number (digits and number words) and placeholder in a concept and reports any that does not appear in the
  answers of the intents it cites; the bundle tests run it against the evidence file.
- **Verification is tied to content.** A new command, `tokensaver okf verify <concept> --by <name>`, is run by
  the human reviewer after reading a concept. It adds a `human:<name>` entry to the concept's `verified` list and
  records the concept's current body hash in `knowledge/verified.lock`. It needs an interactive confirmation, so
  scripts and Claude Code cannot run it. `tokensaver okf unverify <concept>`, interactive in the same way, removes
  a concept's lock entry. That is the fix when a verified concept is renamed or deleted: loading fails on a lock
  entry for a concept that no longer exists, with an error that names the concept and gives this command. A verified concept whose body is later edited by hand no longer matches
  its locked hash and is unusable until it is verified again. This change writes no `verified` entry and no lock
  entry: until the reviewer verifies them, no concept is usable for answers.
- **Index, log and licence.**
  - The root `index.md` keeps its frontmatter and links every concept, grouped under Policies and Procedures.
  - `policies/index.md` and `procedures/index.md` list their own concepts.
  - `log.md` records the creation, including the dataset's exact revision (its full commit hash).
  - Task 1.3 reads the dataset card's licence. If it is `CDLA-Sharing-1.0`:
    - the root `index.md` declares `license: CDLA-Sharing-1.0`;
    - a plain-text `knowledge/NOTICE` states that the concepts are derived from the Bitext dataset and are shared
      under the same licence, with links to the dataset and the licence text.

    Any other licence stops apply and is put to the reviewer.
  - `make okf-validate` (the validator with `--strict`) passes.
- **Loader,** `src/tokensaver/okf/`:
  - parses the bundle into typed, immutable `Concept` objects and ignores files that are not concepts;
  - computes a content hash per concept: SHA-256 of the normalized body, so frontmatter edits such as adding
    `verified` do not change it;
  - reads `knowledge/verified.lock` and gives each concept its locked hash; a lock entry for a missing concept
    fails loading with an error that names the concept and says to run `tokensaver okf unverify <concept>`;
  - `is_usable(concept, now)`: true only when the concept has a current `human:` verification and its locked
    hash equals its current body hash, its status is not `draft` or `deprecated` (nor an unknown value), and it is
    not past `stale_after`;
  - `resolve(bundle, concept_id)`: follows `superseded_by` from a deprecated concept to its replacement, and
    returns nothing for a missing target or a cycle.

## Capabilities

### New Capabilities

- `knowledge-bundle`: the support knowledge base in `knowledge/`, its required metadata, and the rules for
  loading it, deciding whether a concept is usable, resolving replacements and hashing content.

### Modified Capabilities

None.

## Impact

- Code: `src/tokensaver/okf/` (new modules in the existing empty package, including `facts.py` and
  `verify.py`), the `okf verify` and `okf unverify` subcommands in `src/tokensaver/cli.py`, `scripts/download_bitext.py`,
  `scripts/bitext_digest.py`, `scripts/okf_stamp.py`.
- Content: `knowledge/` (concepts, root and folder indexes, `log.md`, `NOTICE`; `verified.lock` appears when the
  reviewer verifies the first concept); `tests/fixtures/bitext_evidence.json` (committed, a few KB).
- Tests: loader and trust rules on small fixture bundles under `tmp_path`; conformance of the real bundle,
  including a run of the strict validator and the facts check against the evidence file; the digest script on an
  in-memory fixture; the stamping script on fixture concepts. No test needs the network, the dataset, a Claude
  Code session or Ollama.
- Make: new target `make data-bitext`. `make okf-validate` is unchanged and must pass.
- Docs: README (knowledge base, data download, licence, stamping, the facts check, the review workflow with
  `okf verify` and `okf unverify`), CLAUDE.md (Commands, OKF and RAG rules), `.env.example` unchanged.
- New dependency: `datasets` (Hugging Face), in the `dev` dependency group, because only the scripts use it; the
  gateway never loads it.
- New folders: `data/raw/bitext/` (ignored by git, like the rest of `data/raw/`), and the concept files in the
  existing `knowledge/policies/` and `knowledge/procedures/`.
- New env vars: none. The loader takes the bundle path as an argument; `add-grounded-answers` adds the setting
  that points the gateway at it.
- Dependencies on earlier changes: `add-proxy-baseline` (archived) for the package, settings and test layout.
  The changes listed under Why depend on this one. `add-datasets-and-splits` reuses `data/raw/bitext/` instead of
  downloading again.
- Cost: none. Concepts are written by Claude Code in the session; no paid API is called, and Ollama is not used.
- Machine: the dataset is about 27,000 rows (tens of MB in memory), well within the 8 GB Mac.

## Out of scope

- Verifying concepts. The reviewer runs `tokensaver okf verify` after reading each one. This change adds the
  command, and `okf unverify`, and tests them on fixture bundles, but never runs them on `knowledge/`.
- Retrieval, chunking, embeddings, BM25 and reranking (`add-grounded-answers`, `add-reranking`).
- Cache invalidation from content hashes (`add-okf-cache-invalidation`); this change only computes the hashes.
- Splitting the dataset into train, validation and test (`add-datasets-and-splits`), and the other datasets
  (Arena, QQP).
- Deciding which intents need live account data (`add-live-data-bypass`). Those intents still get a Procedure,
  which describes how a customer does the task, never a customer's own data.
- A gateway setting or endpoint that reads the bundle.
- Filling placeholders with a store's real values, or defining a fictional demo store. How answers show
  placeholders to customers is decided in `add-grounded-answers`.
- Checking claims other than numbers and placeholders (for example "within a week" or ordinals). The reviewer
  reads every concept, and the groundedness evals check truth.
- Deprecated or superseded concepts in the real bundle: none exist yet. The resolution rule is tested on fixture
  bundles.
