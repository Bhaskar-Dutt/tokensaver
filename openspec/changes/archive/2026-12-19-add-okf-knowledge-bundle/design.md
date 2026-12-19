# Design: add-okf-knowledge-bundle

## Context

See proposal.md, Why. The current state that shapes the approach:

- `knowledge/` has a root `index.md` with `okf_version: "0.3"`, a title and a description, and empty `policies/`
  and `procedures/` folders. `src/tokensaver/okf/` is an empty package.
- `make okf-validate` runs `.claude/skills/okf-generate/scripts/validate.py knowledge --strict`, which fails on
  any warning. Its checks that matter here: tags as a YAML list (W110), quoted timestamps (W117), `generated` and
  `verified` shapes (W102, W104, W122), sources with a `resource` and unique `id` (W106, W107), footnotes whose
  label is a source `id` (W108), links that resolve inside the bundle (W115), actors (W103), timestamps (W101),
  path fields with a leading `/` (W119), and `log.md` dates newest first (W118). It walks only `*.md` files
  (skipping dot-paths). Any other Markdown file without frontmatter or `type` raises W120 ("not a concept"),
  so a `NOTICE.md` would fail `--strict`. Files with other extensions are assets and are not checked. The root
  `index.md`'s `license` must be an SPDX expression or a file in the bundle (W116).
- The okf-generate skill sets the writing rules this change follows:
  - only what a source supports;
  - each claim footnoted to its source;
  - `generated.by` as `<tool>/<model>`;
  - never `verified` on generated content;
  - the planned tree shown to the user before writing more than 10 files.
- OKF trust: a verification is current when its `at` is not older than `generated.at`. Only a `human:` actor gives
  the human-reviewed tier. `status` is `draft`, `stable` (the default) or `deprecated`; any other value is not
  current. A `stale_after` that does not parse counts as stale.
- `pyyaml` is already a dependency (the price table uses it). `data/raw/*` is ignored by git.
- Tests run with a `no_network` fixture available, and must not need the dataset, the network or Ollama.

## Goals / Non-Goals

**Goals:**
- A bundle that a reviewer can read and verify concept by concept, with every claim traceable to a Bitext intent.
- One loader and one trust rule, so every later change decides "may this concept be used" the same way.
- A content hash that changes exactly when the text an answer could cite changes.

**Non-Goals:**
- Chunking or indexing concepts for retrieval (`add-grounded-answers`).
- Writing or checking `verified` (the reviewer does it).

## Decisions

### 1. Download: `datasets` at a pinned revision, saved as Parquet

- `scripts/download_bitext.py`:
  1. looks up the dataset's current commit with `huggingface_hub.HfApi().dataset_info(...).sha` (a dependency of
     `datasets`);
  2. loads `bitext/Bitext-customer-support-llm-chatbot-training-dataset` with
     `load_dataset(..., revision=<sha>, split="train")`;
  3. writes `data/raw/bitext/bitext-<sha[:12]>.parquet` and `data/raw/bitext/REVISION` (the full sha, the row
     count, the sorted intent and category lists and the dataset's license from its card).

  `make data-bitext` runs it. Running it again with the same revision rewrites the same files.
- **Memory and time on the 8 GB Mac:** about 27,000 short rows, a download of roughly 20 MB and some tens of MB in
  memory as Arrow. It takes seconds. No model is loaded, so the Ollama one-model rule is not touched.
- **Dependency:** `datasets` goes in the `dev` group, because only scripts and notebooks use it. The gateway's
  runtime dependencies do not change.

Alternatives considered:
- `huggingface_hub.hf_hub_download` of the raw data file: lighter, but the request names `datasets`, and
  `add-datasets-and-splits` needs `datasets` anyway for Arena and QQP, with their splits and streaming.
- `httpx` against the dataset's resolve URL: no new dependency, but it hard-codes the repository's file layout,
  which the dataset owner can change.

### 2. Digests: what Claude Code writes from

- `scripts/bitext_digest.py` reads the Parquet file and writes one Markdown digest per intent to
  `data/raw/bitext/digests/<intent>.md`. Each digest holds:
  - the category and the row count;
  - the five most frequent normalized answer openings;
  - 12 answers sampled with a fixed seed (42), so the digests are reproducible from the revision;
  - the distinct `{{...}}` placeholders the answers use;
  - every number the answers state (by `numbers_in`, decision 7), with how many answers state it, so the writer
    sees which specifics the answers actually give.
- The core, `build_digest(rows, intent, seed)`, takes rows in memory, so its test needs no Parquet file.
- Digests are working material, not part of the bundle. They stay in `data/raw/` and are not committed;
  they can be rebuilt from `REVISION`.
- **Evidence file.** The same script writes `tests/fixtures/bitext_evidence.json`, which is committed:
  `{"dataset", "revision", "intents": {<intent>: {"numbers": [...], "placeholders": [...]}}}`, built from
  **all** answers of each intent, not only the sample. It is a few KB, and it lets the bundle tests check facts
  without the dataset. The tests check that its revision matches the one in `log.md`.

### 3. Writing the concepts (Claude Code, during apply)

- **The tree.** Before writing, the planned tree goes to the reviewer and waits for approval (the skill's rule for
  more than 10 files):
  - one `policies/<topic>.md` per category whose answers state rules; a category whose answers state no rule
    gets no policy;
  - one `procedures/<intent-with-dashes>.md` per intent whose answers give steps once the rules are taken out.
    An intent whose answers are only the rule gets no procedure, and the policy cites it instead.
  - Approved at the checkpoint: 4 policies (`refunds`, `payment-methods`, `delivery`, `customer-support`) and
    25 procedures; `check_refund_policy` and `contact_customer_service` have no procedure.
- **Each rule in one place.** A rule (refund eligibility, accepted payment methods, delivery methods and times,
  support channels and hours) is written only in its policy. A procedure holds steps and, where a step depends on
  a rule, links to the policy ("see [Refund eligibility](../policies/refunds.md)") instead of restating it, so
  a later edit to a rule changes one concept and one content hash. A policy cites the intents whose answers state
  its rule; every procedure of such an intent links to the policy and the policy links back. Other procedures
  that touch the rule (for example a "contact support" step) link to it too. The bundle test compares sentences:
  each concept's claim text (decision 7) is lower-cased, stripped of punctuation and split into sentences and
  list items; a procedure sentence of five or more words fails if it equals a policy sentence or shares at least
  80% of its distinct words with one (Jaccard).
- **Frontmatter** (quoted timestamps, as the validator wants):

  ```yaml
  ---
  type: Procedure
  description: How a customer cancels an order they have placed.
  tags: [orders, cancellation]
  sources:
    - id: bitext-cancel-order
      title: Bitext customer support dataset, intent cancel_order
      resource: https://huggingface.co/datasets/bitext/Bitext-customer-support-llm-chatbot-training-dataset/tree/<sha>
  generated:
    by: "claude-code/<model passed with --model>"
    at: "2026-12-19T10:30:00+05:30"
  stale_after: "2027-03-19T10:30:00+05:30"
  ---
  ```

  The writer writes everything above `generated`. `scripts/okf_stamp.py` then adds `generated` and
  `stale_after` (decision 6), in the same turn, right after the concept is written. A policy lists one source
  per intent whose answers state its rule. `stale_after` is exactly 90 days after `generated.at`, at the same
  time and offset. This is the reviewer's review cycle, which is what the okf-generate skill asks for before
  setting `stale_after`.
- **Body.**
  - One to three paragraphs on what the concept covers, then the steps (for a procedure) or the rules (for a
    policy).
  - Each claim gets a footnote whose label is the source `id`, for example `[^bitext-cancel-order]`.
  - Links to related concepts are relative, for example `../policies/refunds.md`.
- **What may be claimed.** Only what most of an intent's sampled answers agree on. Bitext answers rarely state
  concrete rules: they give values through placeholders such as `{{Order Number}}`, `{{Website URL}}` or
  `{{Customer Support Phone Number}}`. Those placeholders are kept exactly as the answers spell them, so the
  concept says what the answers say (the support policy says "call {{Customer Support Phone Number}}"). The concept never replaces them
  with a value, a fictional store's terms, or a paraphrase that implies a value. Where the answers give no
  specific, the concept states none: no days, fees, amounts, hours or contact details. Any number it does state
  must appear in the cited answers (decision 7).
- **No fictional store.** Defining a demo store with its own policies was considered: it would give answers
  concrete content, but every rule in it would be invented and could not be traced to a source. It is not used.
- **`verified` is never written.** `status` is omitted (stable); none is deprecated.
- **Index and log:**
  - the root `index.md` keeps its frontmatter and gets `## Policies` and `## Procedures`, each entry written as
    `* [Title](path) - description`. Its body opens with a short paragraph:
    - the concepts come from the Bitext answers;
    - values in double braces, such as `{{Order Number}}`, are placeholders taken from the Bitext dataset's
      answers and stand for values the support team supplies;
    - the bundle sets no store-specific terms (that exact phrase, which the test looks for);
  - `policies/index.md` and `procedures/index.md` have no frontmatter and list their own concepts;
  - `log.md` gets a `## 2026-12-…` entry. It names:
    - the dataset id and its exact revision, written as the full 40-character commit hash, which is the same
      hash as in `REVISION`, the evidence file and every source URL;
    - the 27 intent names;
    - the models that wrote the concepts (as `generated.by` records them);
    - the 90-day review cycle.
- Licence: decision 9.

### 4. Loader: `src/tokensaver/okf/`

- **`bundle.py`:**
  - frozen dataclasses `Source(id, resource, title)`, `Event(by, at)` and `Concept`; actors are kept as plain
    strings in `Event.by`, exactly as written. `Concept` holds:
    - `id` (path without `.md`, using `/`) and `path`;
    - `type`, `description` and `tags` (a tuple);
    - `sources`, `generated: Event | None` and `verified: tuple[Event, ...]`;
    - `status` (the raw string, default `stable`), `superseded_by` (a concept id or `None`) and
      `stale_after: datetime | None`;
    - `stale_after_invalid: bool`, `body` and `content_hash`;
    - `locked_hash: str | None`, from `verified.lock` (decision 8).
  - `Bundle`: a mapping from concept id to concept, with `root`.
  - `load_bundle(root: Path) -> Bundle`:
    - walks `*.md` files in sorted order and skips `index.md` and `log.md` at any level;
    - splits the frontmatter on the first line `---` and the next `---`, and parses it with `yaml.safe_load`;
    - skips files without frontmatter or without a non-empty `type`;
    - raises `BundleError(path, reason)` when the frontmatter does not parse or is not a mapping;
    - reads `verified.lock` if it exists, and raises `BundleError` naming it when it does not parse or does not
      have the shape of decision 8;
    - raises `BundleError` for a lock entry whose concept id is not in the bundle. A lock entry left behind by a
      renamed or deleted concept is an error, not something to ignore silently, and the error says how to fix it:
      `verified.lock has an entry for procedures/gone, which is not in the bundle. If the concept was renamed or
      deleted, run: tokensaver okf unverify procedures/gone` (then verify the renamed concept, if any).
- **Timestamps:** strings in RFC 3339 with an offset, or a date meaning 00:00 UTC. YAML may also give `datetime`
  or `date` objects when a value is unquoted, and those are accepted too. A naive time is rejected as
  unparseable.
- **Paths:** `superseded_by` with a leading `/` resolves from the bundle root; without one, from the concept's
  folder (OKF section 6.2). Either way it is stored as a concept id.
- **`content_hash`:** SHA-256 hex of the body after CRLF and CR become LF, trailing whitespace is stripped from
  each line, and leading and trailing blank lines are stripped.

### 5. Trust rules: `src/tokensaver/okf/trust.py`

- `is_usable(concept, now)` takes an aware `now`; there is no hidden clock, so tests pass fixed times. It
  returns true only when all of these hold:
  - some `verified` event has an actor starting with `human:` and `at >= generated.at` (any event counts when
    `generated` is absent);
  - `locked_hash` is not `None` and equals `content_hash`;
  - `status` is `stable` (the default when absent). `draft`, `deprecated` and any unknown value are not usable;
  - `stale_after` parsed and `now < stale_after`.

  The `verified` entry says who reviewed the concept and when. The lock says what text they reviewed. Both are
  needed: an edit to the body after review breaks the hash match, while frontmatter edits do not, because the hash
  covers the body only.
- `resolve(bundle, concept_id) -> Concept | None`:
  - a concept that is not deprecated resolves to itself;
  - a deprecated one follows `superseded_by` through the bundle, remembering what it has visited;
  - a missing target, a cycle, or a deprecated concept without `superseded_by` gives `None`.

  It does not check usability; callers check `is_usable` on the result. That keeps the two rules separate and
  each testable.

### 6. Provenance stamp: `scripts/okf_stamp.py`

- **The model.**
  - `--model` is required. Claude Code passes the exact model ID its own session states, for example
    `uv run python scripts/okf_stamp.py --model <model ID> procedures/cancel-order.md`. It is never typed from
    memory, and no model name is written in code, config or the Makefile.
  - The value is stripped. If it is missing or empty, the script exits 1 saying `--model` must name the model that
    wrote the concept, and writes nothing. A value that contains whitespace or `/` is refused the same way,
    because it would not form a valid `<tool>/<model>` actor (validator W103).
  - If the session's model changes (for example with `/model`), concepts written after that pass the new name,
    so each concept records the model that wrote it.
- **Writing.**
  - `stamp(path, model, now)` inserts the lines
    `generated:`, `  by: "claude-code/<model>"`, `  at: "<now in +05:30, to the second>"` and
    `stale_after: "<at + 90 days>"` before the closing `---`. The rest of the file is left byte for byte.
  - It refuses (exit 1, no file changed) a file that has no frontmatter, or that already has `generated`,
    `stale_after` or `verified`. It never writes or edits `verified`.
  - The command takes one or more concept paths. It checks the model and all paths before writing any.
- **Alternatives considered:**
  - Reading the model from Claude Code's session transcript (via `CLAUDE_CODE_SESSION_ID`): no argument to get
    wrong, but it depends on the format of Claude Code's internal transcript files and reads local session data.
    Rejected in review.
  - An env var such as `ANTHROPIC_MODEL`: not set by Claude Code for the model in use.

### 7. Facts check: `src/tokensaver/okf/facts.py`

- **`numbers_in(text) -> set[str]`** returns the canonical value of every number:
  - digit runs, with thousands separators removed and an optional decimal part (`1,000` → `1000`, `$10.50` →
    `10.50`, `24/7` → `24` and `7`);
  - the number words `two` through `nineteen`, `twenty` through `ninety`, `hundred`, `thousand` and `million`,
    mapped to digits (`fourteen` → `14`, `thirty` → `30`);
  - `one` only when the next word is a unit: minute, hour, day, week, month, year, business, working, dollar or
    percent. Everyday "one of" is not a stated number.
  - It ignores the inside of placeholders and ordered-list markers at the start of a line (`1. `), in the
    answers and in concepts alike. In the Bitext answers almost every "1" to "10" is a step number, so counting
    them would let a concept state any small number unchecked.
- **`placeholders_in(text) -> set[str]`** returns every `{{...}}` exactly as written.
- **What is checked in a concept.** The body only, after removing:
  - footnote definition lines (`[^id]: ...`), which hold citations, not claims;
  - Markdown link targets;
  - ordered-list markers at the start of a line;
  - the inside of placeholders.
- **`unsupported_facts(concept, evidence) -> Findings`**:
  - takes the union of numbers and placeholders over the intents the concept's sources cite (the intent is read
    from each source's `id`, `bitext-<intent-with-dashes>`);
  - reports what the concept states beyond it, or a cited intent missing from the evidence.
- The same `numbers_in` builds the evidence file (decision 2), so both sides count numbers the same way.
- Limits: ordinals, "a week" and other spelled-out durations without a number word are not caught. The reviewer
  reads every concept, and the groundedness evals check truth.

### 8. Verification lock and `tokensaver okf verify`

- **`knowledge/verified.lock`** is JSON, written with sorted keys, two-space indent and a final newline, so each
  verification is a small, reviewable diff:

  ```json
  {
    "concepts": {
      "procedures/cancel-order": {"at": "2026-12-20T11:02:13+05:30", "by": "human:asha", "hash": "<sha256 hex>"}
    },
    "version": 1
  }
  ```

  It is not a `.md` file, so the validator treats it as an asset. It does not exist until the reviewer verifies
  the first concept.
- **`tokensaver okf verify <concept> --by <name> [--bundle knowledge]`** is a new `okf` group in
  `src/tokensaver/cli.py`. The logic lives in `src/tokensaver/okf/verify.py`.
  - `<concept>` is a concept id or a path to the file. `--by` is required: the actor written is `human:<name>`.
    The name is never inferred from git or the OS user.
  - **Steps:**
    1. Load the bundle; an unknown concept fails.
    2. Print the concept's id, description and content hash.
    3. Ask the reviewer to type the concept id to confirm.
    4. Append `- by: "human:<name>"` and `at: "<now, +05:30, to the second>"` to the frontmatter's `verified`
       list, creating the list if needed. Only that text is inserted; the body is untouched, so the hash does
       not change.
    5. Write the lock entry (hash, by, at), replacing an earlier one for the concept. The lock is written to a
       temporary file in the same folder and renamed into place.
  - **Order of writes.** The concept file is written before the lock. If the lock write fails, the concept has
    an entry with no matching lock, so it stays unusable: the command fails closed.
  - **Interactive only.** When standard input is not a terminal, the command refuses before step 2, and there is
    no `--yes` flag. That makes the CLAUDE.md rule hold mechanically: Claude Code's shell and scripts cannot add
    a verification; only the reviewer at a terminal can.
  - **Tests.** They call `verify_concept(bundle_root, concept, by, now, confirm)` with an injected `confirm`. The
    refusal for a missing terminal is tested through the CLI with standard input that is not a terminal.
  - **Re-verifying** after an edit appends a new entry and replaces the lock's hash. Older entries stay as
    history.
- **`tokensaver okf unverify <concept> [--bundle knowledge]`** is in the same `okf` group and the same module
  (`unverify_concept(bundle_root, concept, confirm)`).
  - It reads `verified.lock` directly, not through `load_bundle`, because its main use is a lock that
    `load_bundle` rejects: an entry for a concept that was renamed or deleted.
  - **Steps:**
    1. Refuse without a terminal, as `verify` does.
    2. Refuse if the lock has no entry for the concept id.
    3. Print the entry (id, hash, by, at) and whether the concept still exists.
    4. Ask the reviewer to type the concept id to confirm.
    5. Write the lock without that entry, through a temporary file and a rename. A lock with no entries left is
       kept as `{"concepts": {}, "version": 1}`.
  - It changes no concept file. For a concept that still exists, the `verified` entries in its frontmatter stay
    as history, but without a lock entry it is not usable. Removing a lock entry is how a reviewer withdraws a
    verification.
  - `<concept>` is an id (a path is accepted for an existing concept). There is no `--yes` flag.
- **Alternatives considered:**
  - Storing the hash in the concept's frontmatter, for example `verified[].hash`: it keeps everything in one
    file, but it adds a field OKF 0.3 does not define. The request asks for a lock file.
  - Hashing the whole file: then adding the `verified` entry itself would change the hash it records.

### 9. Licence notice

- Task 1.3 reads the licence from the dataset card's metadata (`license:`). Hugging Face writes it in lower case,
  so it is compared case-insensitively. It is recorded in `REVISION`.
- **If it is `CDLA-Sharing-1.0`:**
  - the root `index.md` frontmatter gets `license: CDLA-Sharing-1.0`, a valid SPDX identifier, so W116 passes;
  - a plain-text **`knowledge/NOTICE`** says that the concepts in the bundle are derived from the Bitext
    customer support dataset (named, at its commit hash) and are shared under the same licence,
    CDLA-Sharing-1.0. It links to the dataset page and to the licence text (https://cdla.dev/sharing-1-0/);
  - the root `index.md` body links to `NOTICE`.
- **Why `NOTICE`, not `NOTICE.md`:** the validator checks every `*.md` file, and a Markdown file without
  frontmatter or `type` raises W120, which fails `--strict`. Making the notice a concept is wrong too: it would
  be indexed and retrieved as support content. A file without the `.md` extension is an asset, which the
  validator leaves alone. The name follows the common convention for attribution notices.
- **Any other licence:** apply stops at task 1.3 and asks the reviewer. Nothing is written to `knowledge/`
  before that.

### 10. Tests

| Spec scenario | Test | Data |
|---|---|---|
| Root index links every concept | `test_root_index_links_every_concept` | `knowledge/` |
| Bundle passes strict validation | `test_bundle_passes_strict_validation` | `knowledge/`, runs the validator script |
| Every intent is covered by one procedure or a policy | `test_every_intent_is_covered_by_one_procedure_or_a_policy` | `knowledge/`, intent list from `knowledge/log.md`'s recorded revision (see below) |
| A rule is stated in one concept only | `test_a_rule_is_stated_in_one_concept_only` | `knowledge/`: sentence comparison and links (decision 3) |
| Log records the exact dataset revision | `test_log_records_the_exact_dataset_revision` | `knowledge/` + evidence file |
| Bundle carries the dataset licence notice | `test_bundle_carries_the_dataset_licence_notice` | `knowledge/index.md`, `knowledge/NOTICE` |
| The bundle index explains the placeholders | `test_the_bundle_index_explains_the_placeholders` | `knowledge/index.md` body + evidence file: mentions Bitext and "placeholder", has a `{{...}}` example found in the evidence, and contains "store-specific terms" |
| Every concept carries its provenance and review date | `test_every_concept_carries_its_provenance_and_review_date` | `knowledge/` |
| Only humans verify concepts | `test_only_humans_verify_concepts` | `knowledge/` |
| Provenance names the model of the writing session | `test_provenance_names_the_model_of_the_writing_session` | fixture concept in `tmp_path`, `--model model-b`, fixed `now` |
| Stamping without a session model changes nothing | `test_stamping_without_a_session_model_changes_nothing` | fixture concept; script run without `--model`, with `""` and with spaces |
| No concept states a number absent from its cited answers | `test_no_concept_states_a_number_absent_from_its_cited_answers` | `knowledge/` + `tests/fixtures/bitext_evidence.json` |
| Placeholders appear as in the cited answers | `test_placeholders_appear_as_in_the_cited_answers` | `knowledge/` + evidence file |
| An invented number or placeholder is reported | `test_an_invented_number_or_placeholder_is_reported` | fixture concept and evidence |
| Bundle loads into typed concepts | `test_bundle_loads_into_typed_concepts` | fixture bundle in `tmp_path` |
| Unparseable frontmatter names the file | `test_unparseable_frontmatter_names_the_file` | fixture |
| Broken verification lock fails loading | `test_broken_verification_lock_fails_loading` | fixture; checks the error text names the concept and the `unverify` command |
| Unverified concept not usable | `test_unverified_concept_not_usable` | fixture |
| Stale concept not usable | `test_stale_concept_not_usable` | fixture |
| Verified, current concept is usable | `test_verified_current_concept_is_usable` | fixture |
| A verified draft is not usable | `test_a_verified_draft_is_not_usable` | fixture |
| Outdated or machine verification does not count | `test_outdated_or_machine_verification_does_not_count` | fixture |
| Editing a verified concept's body by hand makes it unusable until re-verified | `test_editing_a_verified_concepts_body_by_hand_makes_it_unusable_until_re_verified` | fixture bundle, `verify_concept` with an injected confirmation |
| Verify records the reviewer and the content hash | `test_verify_records_the_reviewer_and_the_content_hash` | fixture, fixed `now` |
| Verify or unverify refuses without an interactive confirmation | `test_verify_or_unverify_refuses_without_an_interactive_confirmation` | fixture; both commands through the CLI with standard input that is not a terminal, a declined confirmation, an unknown id |
| Unverify removes the lock entry of a deleted concept so the bundle loads again | `test_unverify_removes_the_lock_entry_of_a_deleted_concept_so_the_bundle_loads_again` | fixture bundle, `unverify_concept` with an injected confirmation |
| Deprecated concept resolves to its replacement | `test_deprecated_concept_resolves_to_its_replacement` | fixture |
| Broken replacement chain resolves to nothing | `test_broken_replacement_chain_resolves_to_nothing` | fixture |
| Hash changes when the body changes | `test_hash_changes_when_the_body_changes` | fixture |
| Hash ignores frontmatter and whitespace-only edits | `test_hash_ignores_frontmatter_and_whitespace_only_edits` | fixture |

- **The intent list in git.** The intent list must be checkable without the dataset, which is not committed.
  `knowledge/log.md`'s creation entry lists the dataset revision and its 27 intent names. The test reads them
  from there and checks them against the procedures' and policies' sources.
- The digest script's core gets its own test (`test_digest_is_reproducible_and_lists_placeholders`).
- Every fixture test uses `tmp_path` and the `no_network` fixture.

## Risks / Trade-offs

- [Bitext answers are synthetic and sometimes contradict each other] → Only claims most sampled answers agree on
  are written. Values behind placeholders are never stated, and the reviewer reads each concept before
  verifying it.
- [Placeholders will reach answers built from the bundle] → Out of scope here. `add-grounded-answers` decides
  whether to fill them from tenant settings or to answer "I don't know" for them. The loader returns the text as
  written.
- [The facts check misses a spelled-out specific, or flags a harmless number] → It is a guard, not proof. A
  number it flags is removed or reworded, never added to the evidence file by hand; the file is only rebuilt
  by the script.
- [The reviewer fixes a typo in a verified concept and forgets to re-verify] → The concept silently stops
  being used. That is the intended fail-closed behaviour. `tokensaver okf verify` shows the new hash, and the
  README documents re-verifying after any body edit. A later change can add a report of verified concepts whose
  hash no longer matches.
- [Two reviewers verify concepts on different branches] → The lock is one JSON file with one line per concept
  and sorted keys, so merge conflicts are rare and easy to read.
- [The writer passes a wrong model name] → The name is the exact model ID the session states, copied, not
  recalled. `log.md` and the task 4.6 report list every model recorded, so the reviewer sees them before
  verifying anything.
- [Deleting or renaming a verified concept breaks loading] → That is deliberate, so a stale verification is never
  carried over silently. The error names the concept and the exact `tokensaver okf unverify` command to run.
- [29 concepts is a lot to review] → The reviewer approves the tree first. Concepts are short, every claim has
  a footnote, and none is usable until verified, so nothing reaches an answer unreviewed.
- [`stale_after` makes every concept unusable 90 days after writing] → That is the intended review cycle. The
  validator's info message I201 and `is_usable` both show it. Re-verifying after a review sets a new date only if
  the content is regenerated; otherwise the reviewer updates `stale_after` by hand.
- [The dataset changes upstream] → The revision is pinned in `REVISION`, in every source URL and in `log.md`.
- [The dataset's license limits reuse of derived text] → Its license is read from the card at download and
  recorded in README. If it forbids the use, apply stops and asks the reviewer.
- [`datasets` pulls in large dependencies such as pyarrow] → They are only in the `dev` group.

## Migration Plan

- No database or gateway change. `uv sync` installs `datasets` for development.
- `make data-bitext` downloads the data. The bundle is committed and needs nothing at runtime.
- Rollback: delete the concept files, `log.md`, `NOTICE`, `verified.lock` and the folder indexes, restore the
  original root `index.md`, and remove the `okf` CLI group. The loader has no callers yet.

## Open Questions

- Settled at the task 2.1 checkpoint: the reviewer approved 4 policies and 25 procedures, with each rule stated
  only in its policy (decision 3). The category names in the data are ACCOUNT, CANCEL, CONTACT, DELIVERY,
  FEEDBACK, INVOICE, ORDER, PAYMENT, REFUND, SHIPPING and SUBSCRIPTION.
