---
type: Policy
title: Accepted payment methods
description: The payment methods customers can use to pay for a purchase.
tags: [payments]
sources:
  - id: bitext-check-payment-methods
    title: Bitext customer support dataset, intent check_payment_methods
    resource: https://huggingface.co/datasets/bitext/Bitext-customer-support-llm-chatbot-training-dataset/tree/430d1a89bd93bd1fa23c16f29dd53e73f0087443
generated:
  by: "claude-code/claude-opus-5-5"
  at: "2026-12-18T19:17:55+05:30"
stale_after: "2027-03-18T19:17:55+05:30"
verified:
  - by: "human:Boss"
    at: "2026-12-18T20:04:33+05:30"
---

This policy lists the payment methods the store accepts. Where to see the list online is described in
[Check accepted payment methods](../procedures/check-payment-methods.md).

# Rules

The accepted payment methods are:[^bitext-check-payment-methods]

* credit and debit cards, including Visa, Mastercard and American Express;[^bitext-check-payment-methods]
* PayPal;[^bitext-check-payment-methods]
* bank transfer;[^bitext-check-payment-methods]
* Apple Pay;[^bitext-check-payment-methods]
* Google Pay, which some answers call Google Wallet.[^bitext-check-payment-methods]

Which of these methods is offered may depend on the customer's location and on the products or services
bought.[^bitext-check-payment-methods]

[^bitext-check-payment-methods]: Bitext customer support dataset, intent check_payment_methods
