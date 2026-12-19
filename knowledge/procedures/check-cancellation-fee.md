---
type: Procedure
title: Check a cancellation fee
description: How a customer finds the fee that applies if they cancel or end their contract early.
tags: [cancellation, fees, account]
sources:
  - id: bitext-check-cancellation-fee
    title: Bitext customer support dataset, intent check_cancellation_fee
    resource: https://huggingface.co/datasets/bitext/Bitext-customer-support-llm-chatbot-training-dataset/tree/430d1a89bd93bd1fa23c16f29dd53e73f0087443
generated:
  by: "claude-code/claude-opus-5-5"
  at: "2026-12-18T19:18:23+05:30"
stale_after: "2027-03-18T19:18:23+05:30"
verified:
  - by: "human:Boss"
    at: "2026-12-18T20:05:45+05:30"
---

A customer finds the cancellation or early termination fee that applies to them in their online account.
The bundle states no fee: the amount depends on the customer's own contract.[^bitext-check-cancellation-fee]

# Steps

1. Sign in to the account on the website.[^bitext-check-cancellation-fee]
2. Open the "Billing", "Account" or "Fees and Charges" section, or the section about cancellation, the
   subscription or the contract.[^bitext-check-cancellation-fee]
3. Read the cancellation fee listed there for the account.[^bitext-check-cancellation-fee]
4. Alternatively, check the account statements, or give the assistant the contract details, such as its start
   date and duration.[^bitext-check-cancellation-fee]
5. If the fee cannot be found, contact the support team through a channel listed in
   [Customer support channels](../policies/customer-support.md).[^bitext-check-cancellation-fee]

[^bitext-check-cancellation-fee]: Bitext customer support dataset, intent check_cancellation_fee
