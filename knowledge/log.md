# Log

## 2026-12-19

* Reviewed: all 29 concepts verified by `human:Boss` with `tokensaver okf verify`; each body hash is recorded in
  `verified.lock`.
* `procedures/create-account`, `procedures/place-order`, `procedures/get-invoice`, `procedures/get-refund` and
  `procedures/recover-password` were re-verified after body edits.
* The bodies of `procedures/create-account`, `procedures/place-order`, `procedures/get-invoice` and
  `procedures/get-refund` were edited after stamping (claims found in under 1% of the cited answers were removed)
  and verified afterwards. Their `generated` values were kept, not restamped: a new `generated.at` later than the
  verification would make it outdated and the concepts unusable.

## 2026-12-18

* Created the bundle from the Bitext customer support dataset, `bitext/Bitext-customer-support-llm-chatbot-training-dataset`, at revision `430d1a89bd93bd1fa23c16f29dd53e73f0087443`
  ([dataset at this revision](https://huggingface.co/datasets/bitext/Bitext-customer-support-llm-chatbot-training-dataset/tree/430d1a89bd93bd1fa23c16f29dd53e73f0087443)), licensed CDLA-Sharing-1.0 (see [NOTICE](NOTICE)).
* Intents (27): `cancel_order`, `change_order`, `change_shipping_address`, `check_cancellation_fee`, `check_invoice`, `check_payment_methods`, `check_refund_policy`, `complaint`, `contact_customer_service`, `contact_human_agent`, `create_account`, `delete_account`, `delivery_options`, `delivery_period`, `edit_account`, `get_invoice`, `get_refund`, `newsletter_subscription`, `payment_issue`, `place_order`, `recover_password`, `registration_problems`, `review`, `set_up_shipping_address`, `switch_account`, `track_order`, `track_refund`.
* Concepts: 4 policies and 25 procedures. Each rule is stated only in its policy;
  `check_refund_policy` and `contact_customer_service` have no procedure of their own and are cited by their policies.
* Written by: `claude-code/claude-opus-5-5` (as recorded in `generated.by`).
* Review cycle: 90 days; every concept's `stale_after` is 90 days after its `generated.at`.
* No concept is verified yet: each awaits a human reviewer.
