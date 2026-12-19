---
type: Procedure
title: Cancel an order
description: How a customer cancels an order they have placed.
tags: [orders, cancellation]
sources:
  - id: bitext-cancel-order
    title: Bitext customer support dataset, intent cancel_order
    resource: https://huggingface.co/datasets/bitext/Bitext-customer-support-llm-chatbot-training-dataset/tree/430d1a89bd93bd1fa23c16f29dd53e73f0087443
generated:
  by: "claude-code/claude-opus-5-5"
  at: "2026-12-18T19:18:23+05:30"
stale_after: "2027-03-18T19:18:23+05:30"
verified:
  - by: "human:Boss"
    at: "2026-12-18T20:05:03+05:30"
---

A customer cancels an order themselves, from the order history in their online account.[^bitext-cancel-order]
The steps name the account pages with the placeholders the Bitext answers use.

# Steps

1. Sign in to the account on {{Online Company Portal Info}}.[^bitext-cancel-order]
2. Open the '{{Online Order Interaction}}' section, which shows the order history.[^bitext-cancel-order]
3. Find the purchase with the order number {{Order Number}} and open it.[^bitext-cancel-order]
4. Choose the '{{Online Order Interaction}}' option on that purchase to start the cancellation.[^bitext-cancel-order]
5. Answer the confirmation or feedback prompts that follow to complete it.[^bitext-cancel-order]
6. If a step does not work, contact the support team through a channel listed in
   [Customer support channels](../policies/customer-support.md).[^bitext-cancel-order]

[^bitext-cancel-order]: Bitext customer support dataset, intent cancel_order
