# Tasks

## 1. Dependency, settings and migration

- [x] 1.1 `uv add cryptography`. Check that `uv.lock` gains it, that `uv run python -c "from
  cryptography.hazmat.primitives.ciphers.aead import AESGCM"` works, and that `make lint` passes.
- [x] 1.2 Add the settings of design decision 10 to `Settings`:
  - `customer_signing_enabled`;
  - `customer_signing_key_encryption_key` and `customer_id_hash_salt` (`SecretStr | None`);
  - `account_lookup_timeout_s`, `account_service_seed`, `account_service_customers`;
  - `live_account_records_file`.

  Add a `model_validator` for "required when enabled", with errors that name the variable and never its value.
  Add `CUSTOMER_SIGNING_ENABLED=false` and the two empty secrets to `.env.example`, with generation comments. Add
  these tests and check that they pass, along with the existing settings tests:
  - `test_signing_enabled_without_the_encryption_key_refuses_to_start`;
  - `test_signing_enabled_with_a_malformed_key_or_a_short_salt_refuses_to_start`;
  - `test_the_example_env_file_leaves_the_secrets_empty`.
- [x] 1.3 Write migration `0007` (design decision 9):
  - tenant signing-secret columns;
  - `request_log.account_outcome` and `request_log.account_selection` with their check constraints, plus
    `request_log.account_sections` and `request_log.customer_hash`;
  - `route_known` widened to `fixed`, and `fixed_costs_zero`;
  - a downgrade that refuses while `fixed` rows exist.

  Update `TenantRow` and `RequestLogRow`. Check that `make db-migrate` upgrades a database at 0006, that
  `alembic downgrade 0006` then `upgrade head` round-trips on an empty log, and that the downgrade refuses with a
  `fixed` row present (a `db`-marked test).

## 2. Signing secrets: storage and CLI

- [x] 2.1 Write `src/tokensaver/identity/secrets.py`:
  - `SecretCipher`: AES-256-GCM, a 12-byte random nonce, associated data `tenant:<id>`;
  - secret generation (32 bytes), base64url encoding and the SHA-256 fingerprint.

  Unit-test the round trip, that a ciphertext copied to another tenant id fails to decrypt, and that a wrong key
  fails. Check that the tests pass.
- [x] 2.2 Extend `TenantStore` (Postgres and `InMemoryTenantStore`) with `create_signing_secret(name, ...)`,
  `rotate_signing_secret(name, ...)` and `signing_secret_ciphertext(tenant_id)`:
  - create refuses if a secret exists, and rotate refuses if none does;
  - both set `signing_secret_rotated_at`.

  Check with `db`-marked store tests that the row never holds the plain secret or its base64 form.
- [x] 2.3 Add `tokensaver tenants create-signing-secret <name>` and `rotate-signing-secret <name>` to `cli.py`.
  Each prints the secret and its fingerprint once on stdout and refuses without the encryption key. Add these
  tests and check that they pass:
  - `test_a_signing_secret_is_printed_once_and_stored_encrypted`;
  - `test_creating_a_second_signing_secret_fails`;
  - `test_the_cli_refuses_to_store_a_secret_without_the_encryption_key`.

## 3. Customer identity in the gateway

- [x] 3.1 Write `src/tokensaver/identity/headers.py` (design decision 1):
  - header parsing, the id and timestamp formats;
  - the `<id>.<timestamp>` HMAC-SHA256 check with `hmac.compare_digest`;
  - the 300-second window on `Services.clock`;
  - the `customer_hash` function.

  Add the `invalid_customer_signature` 401 helper to `gateway/errors.py`. Unit-test the parsing and the window
  edges (299, 300 and 301 seconds, both directions).
- [x] 3.2 Add the `require_customer` dependency to `POST /v1/chat/completions`. It runs after `require_tenant` and
  before the classifier, reads the tenant's ciphertext only when headers are present, and records a rejection row
  (route `fixed`, status `refused`). Add these tests to `tests/test_customer_identity.py` and check that they pass:
  - `test_valid_signature`;
  - `test_signatures_are_compared_in_constant_time`;
  - `test_the_customer_id_is_never_read_from_the_chat_text`;
  - `test_bad_signature`;
  - `test_expired_timestamp`;
  - `test_partial_customer_headers_are_rejected`;
  - `test_a_malformed_customer_id_is_rejected`;
  - `test_a_static_request_with_a_bad_signature_is_rejected`;
  - `test_customer_headers_without_a_tenant_signing_secret_are_rejected`;
  - `test_customer_headers_while_signing_is_disabled_are_rejected`;
  - `test_a_request_without_customer_headers_has_no_customer`;
  - `test_a_rotated_signing_secret_stops_the_previous_one`.

## 4. Choosing and rendering the records

- [x] 4.1 Write `config/live_account_records.yaml` (design decision 5) and its loader. The loader takes known kinds
  only, non-empty lowercase keyword lists, and no keyword in two kinds, and stops the gateway at startup on a bad
  file. Check with unit tests that each bad case is refused with a message naming the kind or keyword.
- [x] 4.2 Extend `render_customer_block` with `kinds` and `contact` (design decision 6). Check that the existing
  mock-account tests and the prefix-hash test pass unchanged (default output byte for byte), and add unit tests for
  an omitted kind and for `contact=False`.
- [x] 4.3 Write `src/tokensaver/accounts/context.py`:
  - id extraction from user messages (decision 4);
  - record selection, returning the chosen kinds and the rule that chose them (decision 5);
  - the two instructions and three fixed texts (decisions 6 and 7);
  - the threaded lookup with `fail_after` (decision 8);
  - `AccountMetrics`;
  - `plan_live_answer`, implementing the decision table (decision 3).

  Unit-test the selection rules and the decision table with a stub service.

## 5. Live account answers in the gateway

- [x] 5.1 Build the account service and the records config in the app lifespan (`create_app(account_service=...)`
  for tests) and add them to `Services`. Check that the gateway starts with the defaults and refuses a bad records
  file.
- [x] 5.2 Accounting (decision 9), before the wiring that writes to it:
  - `Route` gains `fixed`, priced at 0;
  - `UsageRecord` and the store gain `account_outcome`, `account_sections`, `account_selection` and
    `customer_hash`.

  Check that `tests/test_accounting.py`, `tests/test_usage_store.py` and `tests/test_usage_report.py` pass, and
  that a `fixed` record is priced at 0.
- [x] 5.3 Wire `plan_live_answer` into `proxy.chat_completions`:
  - fixed answers return before the response cache and the prompt-cache projection, as a `chat.completion` or as
    SSE (decision 7);
  - an `AccountContext` goes to `build_layout(customer_block=...)`;
  - each row carries the outcome, sections, selection and customer hash, and the INFO line of decision 5 is
    logged.

  Add these tests to `tests/test_live_account_context.py` and check that they pass:
  - `test_a_fixed_answer_streams_as_sse`;
  - `test_missing_customer_on_a_live_query`;
  - `test_an_identifier_without_a_customer_gets_the_sign_in_answer`;
  - `test_a_fail_safe_live_request_without_a_customer_is_told_to_state_no_account_facts`;
  - `test_a_non_english_live_request_without_a_customer_is_told_to_state_no_account_facts`;
  - `test_lookup_is_scoped_to_the_verified_customer`;
  - `test_another_customers_order_id`;
  - `test_unknown_order_id`;
  - `test_foreign_and_unknown_ids_get_the_same_response`;
  - `test_one_foreign_id_among_own_ids_is_not_found`;
  - `test_a_named_order_sends_only_that_order`;
  - `test_a_refund_question_without_ids_sends_only_refunds`;
  - `test_a_question_no_keyword_rule_matches_sends_only_orders`;
  - `test_chosen_sections_are_logged_without_account_data`;
  - `test_named_ids_are_logged_as_the_selection`;
  - `test_the_customers_name_and_email_are_not_sent`;
  - `test_customer_data_stays_out_of_the_cached_prefix`;
  - `test_a_customer_with_no_refunds_is_told_so_in_the_prompt`;
  - `test_account_service_down`;
  - `test_a_slow_account_service_times_out`;
  - `test_a_static_request_with_a_verified_customer_gets_no_account_data`;
  - `test_live_answer_not_cached`.

  Add these to `tests/test_accounting.py` and check that they pass:
  - `test_a_fixed_answer_is_logged_at_zero_cost`;
  - `test_a_customer_signature_rejection_is_logged_at_zero_cost`;
  - `test_a_signed_live_answer_logs_its_outcome_and_customer_hash`;
  - `test_a_static_request_logs_no_outcome`.
- [x] 5.4 Update the live-data-bypass tests for the modified requirement:
  - `test_live_query_bypasses_cache` now signs its request;
  - add `test_a_fixed_live_answer_bypasses_cache`;
  - `test_a_static_query_uses_the_response_cache` is unchanged.

  Existing tests in `tests/test_live_data_bypass.py` that send a classified-live or identifier request without a
  customer and expect a provider answer are changed only so that they sign the request. None of their decision,
  score or log assertions change. Check that `uv run pytest tests/test_live_data_bypass.py` passes.

## 6. Nothing sensitive in logs

- [x] 6.1 Add `test_no_account_data_in_logs`. It runs every live-account-context request scenario for `C-0001` and
  `C-0002`, including the failure and timeout, with `caplog` at DEBUG. It asserts that no log line and no
  request-log column holds a customer id, name, email or record id, and that the customer hashes differ by
  customer and by tenant. Check that it passes.
- [x] 6.2 Add `test_signing_secrets_never_appear_in_logs`, covering the CLI and the gateway: no secret, base64 form,
  encryption key or signature in logs, rows, error bodies or CLI stderr. Check that it passes.

## 7. Live-account eval and the minimal runner

- [x] 7.1 Move `InMemoryTenantStore`, `InMemoryUsageStore` and `InMemoryPromptCacheStore` to
  `src/tokensaver/evals/memory.py`, and re-export them from `tests/fakes.py`. Check that `make test` still passes
  with no other test edits.
- [x] 7.2 Write `scripts/build_live_account_eval.py` (design decision 11: the case table, disjoint customers and
  templates, the no-keyword check against `config/live_account_records.yaml`). Generate
  `evals/datasets/live_account_dev.jsonl` and `evals/datasets/live_account_test.jsonl`, writing the test file
  without printing or reading back its contents. Add `test_the_eval_cases_are_split_into_dev_and_test`, which reads
  only ids, groups, customers and templates, never questions or expected facts. Check that:
  - the test passes;
  - a second build is byte-identical;
  - every email in the mock service ends in `@example.com`.
- [x] 7.3 Write `src/tokensaver/evals/report.py`. `outcome_table(rows)` gives one row per route and account
  outcome. Cache-hit rate, baseline, actual cost and savings are computed over non-`fixed` rows, labelled
  projected cost at Claude list prices. Add `test_sign_in_answers_are_not_counted_as_savings` and check that it
  passes.
- [x] 7.4 Write `src/tokensaver/evals/live_account.py`:
  - the in-process gateway harness with signing enabled and each request signed for its case's customer;
  - `temperature: 0` on every request;
  - `EchoAccountProvider`;
  - fact matching, and the answer-and-prompt leak check;
  - the gates;
  - the Markdown report (case ids only), using `outcome_table`, with facts correct by group and by selection mode.

  The module takes a split argument; only the test-gate script passes `test`. Add these tests and check that they
  pass:
  - `test_a_cross_customer_leak_fails_the_eval`;
  - `test_facts_below_95_fail_the_eval`;
  - `test_live_eval_queries_are_signed_as_seeded_customers`;
  - `test_a_sign_in_answer_fails_a_signed_run`.
- [x] 7.5 Write `src/tokensaver/evals/run.py`, the minimal runner:
  - `--suite pr` runs only the mocked dev eval, writes `evals/reports/live_account.md` and exits 1 on a gate
    failure;
  - `--suite nightly` and `--suite final` exit 2, naming `add-eval-harness`;
  - it never opens the test case file or the test result file.

  Add `test_the_pr_suite_runs_the_live_account_eval` and `test_suites_other_than_pr_are_not_implemented_yet`, and
  check that they pass. Then check that `make eval-fast` passes with 0 leaks and at least 95% facts correct on dev
  (eval id `live_answers_state_the_customers_own_facts`), needs no Ollama, Postgres or Redis, and takes under 10
  seconds.
- [x] 7.6 Add `test_live_account_dev_run_with_the_local_model`, marked `ollama`. It runs the dev cases on
  `LARGE_MODEL` at temperature 0, fails only on a leak, and checks that the `data/llm_cache/` listing is unchanged.
  Run `make test-ollama`. Tune the instruction texts on dev only if needed, and record each revision's dev facts
  correct and run time in `evals/reports/live_account.md`. Check that the test passes.
- [x] 7.7 Write `scripts/eval_live_account_test.py` and `make eval-live-account-test` (decision 11, read-once test
  gate):
  - it refuses before opening any case file if `evals/reports/live_account_test_result.json` exists;
  - it runs mocked, then on `LARGE_MODEL` at temperature 0;
  - it records the result, pass or fail, with both hashes.

  Add `test_the_test_split_is_read_once` (a temporary result file, a provider that must not be called), and a
  test of the recording logic with fake providers on a temporary case file. Check that both pass.
- [x] 7.8 Run `make eval-live-account-test` once (eval id `the_real_model_test_gate_is_recorded`), only after group 8
  and only when the real-model dev run (8.5) reaches at least 48 of 50 facts correct with 0 leaks. If dev cannot get
  there, do not run it: report to the reviewer and stop. Commit the result file whether it passed or not. If it
  failed, change nothing in response: report the figures and failing case ids to the reviewer and stop for their
  decision.

## 8. Revision during apply (reviewer decision, 2026-12-27)

- [x] 8.1 Sign-in only for the identifier rule. A `classified` live request without a customer goes to the provider
  with the no-account-facts instruction (outcome `signed_out`), like fail-safe and `non_english` ones. Update the
  decision-table tests, the sign-in scenario tests (they now name an id), and add
  `test_a_classified_live_request_without_a_customer_is_told_to_state_no_account_facts`. Check that
  `test_official_openai_client_works_against_the_local_ollama_model` passes again under `make test-ollama`.
- [x] 8.2 The no-records fixed answer: selection `keywords` or `fallback` with every asked kind empty gives
  "I don't see any {kinds} on your account." with outcome `no_records`, route `fixed`, the chosen sections and
  selection, and no provider call. Allow `no_records` in migration 0007 and the model's `account_outcome_known`
  check (re-run 0006 → 0007 on the dev database after checking it holds no 0007 data). Add
  `test_a_customer_with_no_refunds_gets_the_no_records_answer` and `test_some_asked_kinds_have_records`.
- [x] 8.3 Drop every "can't find" wording from `ACCOUNT_FACTS_INSTRUCTION`; add
  `test_the_account_facts_instruction_has_no_cant_find_wording`.
- [x] 8.4 Fixed answers stay their own rows in the eval report (`fixed/no_records` included), never savings; the
  mocked dev eval still passes (`make eval-fast`).
- [x] 8.5 Re-run the dev split on `LARGE_MODEL` (`test_live_account_dev_run_with_the_local_model`). Tune the
  instruction texts on dev only, recording each revision with its dev figures in `evals/reports/live_account.md`,
  until at least 48 of 50 facts correct with 0 leaks. If it cannot get there, stop and report to the reviewer.
- [x] 8.6 After the gate ran: count `signed_out` answers like sign-in answers in the gate script's pass check
  (`no_signed_out_answers`), with `test_a_signed_out_answer_fails_the_test_gate`. No signed-out answer occurred in
  the recorded run, so its result is unchanged.

## 9. Done

- [x] 9.1 Tests pass (`make test`).
- [x] 9.2 `make lint` passes.
- [x] 9.3 Evals run, results recorded (as in `add-live-data-bypass`; the reviewer accepted the failed gate as recorded,
  2026-12-27):
  - `make eval-fast`: mocked dev, 0 leaks, 50 of 50 facts correct (pass);
  - `test_live_account_dev_run_with_the_local_model` via `make test-ollama`: 0 leaks, 48 of 50 (pass);
  - `make eval-live-account-test`, run once and recorded in `evals/reports/live_account_test_result.json`: 0 leaks
    in both runs (pass); 47 of 50 facts correct on `llama3.2:3b` against a gate of 48 (fail). No re-run, and
    nothing tuned in response (design.md, "Known limitations").
- [x] 9.4 Docs updated:
  - README.md:
    - customer headers and signing, the id format, and the signing-secret commands;
    - the fixed answers (sign-in, not found, no records, unavailable), the **BREAKING** sign-in behaviour for
      requests naming an id, and that fixed answers never count as cache hits or savings;
    - the new request-log columns (`account_outcome`, `account_sections`, `account_selection`, `customer_hash`) and
      route `fixed`;
    - the live-account eval: dev and test, the mocked and real runs, the read-once gate;
  - CLAUDE.md:
    - the customer-identity rule (the customer id only from signed headers, never from chat text);
    - the live path's no-cache and no-log rules;
    - the reviewer-only rule for `evals/reports/live_account_test_result.json`: never delete or edit it, never read
      `evals/datasets/live_account_test.jsonl` outside `make eval-live-account-test`, and change nothing in
      response to its result;
    - `make eval-live-account-test` in Commands;
  - `.env.example`: the new variables, with both secrets left empty.

## Workflow follow-up

- The reviewer approved the proposal (2026-12-26) with these revisions, all folded in:
  - the customer-id format with its 401;
  - fixed answers kept out of savings, and live eval queries signed as seeded customers (`eval-runner`);
  - logging the chosen sections, and no-keyword eval cases;
  - the dev/test split with the read-once test gate;
  - the minimal `pr`-only runner;
  - the mocked facts gate on dev only.

  Apply with `openspec-apply-change add-live-account-context`.
- Archive with `openspec-archive-change add-live-account-context` once every task is checked and
  `openspec validate add-live-account-context --strict` passes.
- Roadmap, from the recorded test gate (not this change):
  - answer simple fact questions (a status, date or amount) from a code template, with the model only for wording;
  - try `qwen2.5:3b` as the live-path model in `add-model-router`, measured on a NEW live-account test set (this
    test split has been read).
- Roadmap: `add-guardrails` (refusing other people's data in plain words), an async `AccountService` for a real
  backend, a re-encrypt command for rotating `CUSTOMER_SIGNING_KEY_ENCRYPTION_KEY`, and `add-eval-harness`
  (keeping the `eval-runner` rules on signed live queries and fixed answers in savings).
