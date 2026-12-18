# Tasks: add-okf-knowledge-bundle

## 1. Dataset download and digests

- [x] 1.1 Add `datasets` to the `dev` dependency group (`uv add --dev datasets`) and check with `uv run python -c
  "import datasets"` that it imports; check with `uv tree --no-dev` that the runtime dependencies are unchanged.
- [x] 1.2 Write `scripts/download_bitext.py` and the `make data-bitext` target (design decision 1): pin the current
  dataset commit, load the train split at that revision, write `data/raw/bitext/bitext-<sha12>.parquet` and
  `data/raw/bitext/REVISION` (full sha, row count, sorted intents and categories, license). Run it and check that
  `REVISION` lists 27 intents in 11 categories (or report the actual counts before going on), that the row count
  matches the Parquet file, and that `git status` shows nothing under `data/raw/`.
- [x] 1.3 Read the licence in the Bitext dataset card's metadata (recorded in `REVISION`; design decision 9). If
  it is `CDLA-Sharing-1.0` (compared case-insensitively), go on; the notice is written in task 4.3. If it is
  anything else, stop and ask the reviewer before writing anything to `knowledge/`.
- [x] 1.4 Write `src/tokensaver/okf/facts.py` with `numbers_in` and `placeholders_in` (design decision 7), which
  the digest script needs; its scenario test comes with `unsupported_facts` in task 3.6. Check `numbers_in` on
  `"within fourteen days, 24/7, $1,000.50, one of the options, one business day"` (expect `14`, `24`, `7`,
  `1000.50`, `1`).
- [x] 1.5 Write `scripts/bitext_digest.py` with `build_digest(rows, intent, seed)` (design decision 2) and a
  command that writes `data/raw/bitext/digests/<intent>.md` for every intent and the evidence file
  `tests/fixtures/bitext_evidence.json` from all answers. Add `test_digest_is_reproducible_and_lists_placeholders`
  on an in-memory fixture (same seed gives the same digest; every `{{...}}` placeholder and number in the rows is
  listed) and check it passes. Run the command and check there is one digest and one evidence entry per intent in
  `REVISION`, and that the evidence revision matches `REVISION`.

## 2. Plan the bundle (checkpoint)

- [x] 2.1 From `REVISION` and the digests, draw the planned tree: one `procedures/<intent-with-dashes>.md` per
  intent and one `policies/<topic>.md` per category whose answers state rules, each with its title, type,
  one-sentence description, tags and source intents. Show it to the reviewer and wait for approval before
  writing any concept (okf-generate rule for more than 10 files). Record the approved list in this task when
  ticking it.
  - Approved (2026-12-18), with each rule stated only in its policy: 29 concepts.
  - Policies (4): `refunds` (cites check_refund_policy), `payment-methods` (check_payment_methods), `delivery`
    (delivery_options), `customer-support` (contact_customer_service, contact_human_agent).
  - Procedures (25), one per remaining intent: cancel-order, change-order, place-order, track-order,
    create-account, delete-account, edit-account, recover-password, registration-problems, switch-account,
    check-cancellation-fee, contact-human-agent, delivery-options, delivery-period, complaint, review,
    check-invoice, get-invoice, check-payment-methods, payment-issue, get-refund, track-refund,
    change-shipping-address, set-up-shipping-address, newsletter-subscription.
  - No procedure: check_refund_policy and contact_customer_service (their answers are only the rule).

## 3. Loader and trust rules (`src/tokensaver/okf/`)

- [x] 3.1 Write `bundle.py` (design decision 4): the frozen dataclasses, `BundleError`, timestamp parsing (strings
  with an offset, dates, and YAML's own `datetime`/`date` values; naive times rejected), `superseded_by` path
  resolution to a concept id, the body normalization and `content_hash`, reading `verified.lock` into
  `locked_hash` (design decision 8), and `load_bundle(root)`. Export the public names from `tokensaver.okf`. Add
  and pass `test_bundle_loads_into_typed_concepts`, `test_unparseable_frontmatter_names_the_file` and
  `test_broken_verification_lock_fails_loading` (which also checks that the error for a lock entry of a missing
  concept names it and gives the `tokensaver okf unverify <concept>` command) on fixture bundles in `tmp_path`
  with `no_network`.
- [x] 3.2 Add and pass `test_hash_changes_when_the_body_changes` and
  `test_hash_ignores_frontmatter_and_whitespace_only_edits` (adds a `verified` entry, changes `stale_after`, and
  converts line endings to CRLF).
- [x] 3.3 Write `trust.py` with `is_usable(concept, now)` (design decision 5): a current `human:` verification,
  a locked hash equal to the content hash, status `stable` (absent counts as `stable`; `draft`, `deprecated` and
  unknown values do not), and `now` before a parsed `stale_after`. Add and pass
  `test_unverified_concept_not_usable`, `test_stale_concept_not_usable`,
  `test_verified_current_concept_is_usable`, `test_a_verified_draft_is_not_usable` and
  `test_outdated_or_machine_verification_does_not_count`, each with a fixed aware `now`.
- [x] 3.4 Add `resolve(bundle, concept_id)` to `trust.py`. Add and pass
  `test_deprecated_concept_resolves_to_its_replacement` and
  `test_broken_replacement_chain_resolves_to_nothing` (a missing target and a two-concept cycle).
- [x] 3.5 Write `src/tokensaver/okf/verify.py` with `verify_concept(bundle_root, concept, by, now, confirm)` and
  `unverify_concept(bundle_root, concept, confirm)`, and the `tokensaver okf verify <concept> --by <name>` and
  `tokensaver okf unverify <concept>` subcommands (both with `--bundle`, default `knowledge`) in
  `src/tokensaver/cli.py` (design decision 8): interactive only (refuse when standard input is not a terminal),
  confirmation by typing the concept id, the `verified` entry appended as text, the concept file written before
  the lock, `unverify` reading the lock directly and changing no concept file, and the lock written through a
  temporary file and a rename. Leave the `tenants` commands unchanged. Add and pass
  `test_verify_records_the_reviewer_and_the_content_hash`,
  `test_verify_or_unverify_refuses_without_an_interactive_confirmation`,
  `test_editing_a_verified_concepts_body_by_hand_makes_it_unusable_until_re_verified` and
  `test_unverify_removes_the_lock_entry_of_a_deleted_concept_so_the_bundle_loads_again`, all on fixture bundles
  in `tmp_path`. Never run either command on `knowledge/`.
- [x] 3.6 Add `unsupported_facts(concept, evidence)` to `facts.py` (design decision 7). Add and pass
  `test_an_invented_number_or_placeholder_is_reported` on a fixture concept and evidence.
- [x] 3.7 Write `scripts/okf_stamp.py` (design decision 6): a required `--model` (stripped; missing, empty, or
  containing whitespace or `/` is refused), `stamp(path, model, now)`, and the model and all paths checked before
  any file is written. Add and pass `test_provenance_names_the_model_of_the_writing_session` and
  `test_stamping_without_a_session_model_changes_nothing` on fixture concepts in `tmp_path`. Then run it by hand
  on a scratch concept in the scratchpad (never in `knowledge/`) with `--model` set to the model ID this session
  states, check the recorded `generated.by`, and delete the scratch file.
- [x] 3.8 Check that each new test fails when its rule is broken on purpose (for example, counting any
  verification, ignoring the locked hash, counting `draft` as usable, ignoring `stale_after`, returning the
  deprecated concept, hashing the whole file, letting `okf verify` or `okf unverify` run without a terminal,
  making `unverify` load the bundle first, accepting an empty `--model`, ignoring number words), then restore the
  code and check `make test` passes.

## 4. Write the bundle (`knowledge/`)

- [x] 4.1 Write the 25 procedures approved in task 2.1 from their digests only (design decision 3):
  type `Procedure`, one-sentence description, tags as a list, a source with `id`, title and the dataset URL at
  the pinned revision, no `verified`, no `status`. Right after writing each concept, in the same turn, run
  `uv run python scripts/okf_stamp.py --model <model ID> <file>` to add `generated` and `stale_after`, with the
  exact model ID this session states for the model writing the concept; if it refuses, stop and report it. Never
  write `generated` into the file by hand. Every claim has a footnote to its source; placeholders are kept
  exactly as the answers spell them, and no day, fee, amount or contact detail is stated that the answers do not
  give. Run `unsupported_facts` on each concept as it is written and fix what it reports. A procedure holds
  steps only: where a step depends on a rule, it links to the policy instead of restating it (design decision 3).
- [x] 4.2 Write and stamp the 4 approved policies the same way, each citing the intents whose answers state its
  rule, and link each policy and its procedures to one another with relative Markdown links.
- [x] 4.3 Update the root `index.md` (keep its frontmatter; open the body with the paragraph of design
  decision 3 on the source, placeholders and the absence of store-specific terms; add `## Policies` and
  `## Procedures` entries as `* [Title](path) - description`), write `policies/index.md` and
  `procedures/index.md` without frontmatter, and write `log.md` with the creation entry: date, dataset id and
  its exact revision as the full 40-character commit hash (copied by script from `REVISION`), the 27 intent
  names, the models in the concepts' `generated.by` (collected by script, not typed), and the 90-day review
  cycle. With the licence confirmed in task 1.3 (design decision 9), add `license: CDLA-Sharing-1.0` to the root
  `index.md` frontmatter, write `knowledge/NOTICE` (plain text: derived from the Bitext dataset at its commit
  hash, shared under the same licence, with links to the dataset and to https://cdla.dev/sharing-1-0/), and link
  to it from the root `index.md` body.
- [x] 4.4 Run `make okf-validate` (the validator with `--strict`) and check that it passes with no errors and no
  warnings. Fix any finding in the concepts, never by weakening the validator.
- [x] 4.5 Add `tests/test_knowledge_bundle.py` with `test_root_index_links_every_concept`,
  `test_bundle_passes_strict_validation` (runs the validator script with `--strict` in a subprocess),
  `test_every_intent_is_covered_by_one_procedure_or_a_policy` (intent names read from `log.md`),
  `test_a_rule_is_stated_in_one_concept_only`,
  `test_log_records_the_exact_dataset_revision`, `test_bundle_carries_the_dataset_licence_notice`,
  `test_the_bundle_index_explains_the_placeholders`,
  `test_every_concept_carries_its_provenance_and_review_date`, `test_only_humans_verify_concepts`,
  `test_no_concept_states_a_number_absent_from_its_cited_answers` and
  `test_placeholders_appear_as_in_the_cited_answers` (both against `tests/fixtures/bitext_evidence.json`, after
  checking its revision matches `log.md`), and check they pass.
- [x] 4.6 Check by script that no concept file contains `verified`, that `knowledge/verified.lock` does not exist,
  that every footnote label matches a source id of its file, and that the models in `generated.by` are exactly
  those listed in `log.md`. Report to the reviewer the concept counts by type, the models recorded, and the
  numbers stated per concept.

## 5. Done

- [x] 5.1 Tests pass: run `make test` and check that every test passes, including the new loader, trust, facts,
  stamp, digest and bundle tests.
- [x] 5.2 `make lint` passes (ruff and mypy clean on `src/tokensaver/okf/`, the scripts and the tests).
- [x] 5.3 The evals for this change pass: `make okf-validate` passes with `--strict`, and every scenario of the
  `knowledge-bundle` spec maps to a passing test of the same name (checked by script).
- [x] 5.4 Docs updated: README.md (the knowledge base, `make data-bitext`, the dataset's source and license, the
  loader's API, placeholders kept as in the answers and the facts check, `scripts/okf_stamp.py` and where
  `generated.by` comes from, the licence and `NOTICE`, and the review workflow: no concept is usable until the
  reviewer runs `tokensaver okf verify`, a body edit makes it unusable until it is verified again, drafts are not
  usable, `tokensaver okf unverify` after renaming or deleting a verified concept or to withdraw a verification,
  and `stale_after` is 90 days), CLAUDE.md (Commands: `make data-bitext`, `tokensaver okf verify`,
  `tokensaver okf unverify`; OKF section: stamp `generated` with `scripts/okf_stamp.py --model <own model ID>`,
  keep Bitext placeholders, state no number the cited answers lack, never run `okf verify` or `okf unverify` or
  write `verified.lock`; RAG rules: "usable" means
  `tokensaver.okf.is_usable`, i.e. verified with a matching locked hash, `stable`, and not stale);
  `.env.example` needs no change.

## Workflow follow-up

- The reviewer reads each concept and runs `uv run tokensaver okf verify <concept> --by <name>` in their own
  terminal for each one they approve (and `uv run tokensaver okf unverify <concept>` to withdraw one), then
  commits the concepts and `knowledge/verified.lock`.
- Archive with `openspec-archive-change add-okf-knowledge-bundle` after verify.
