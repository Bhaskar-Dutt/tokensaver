---
type: Procedure
title: Track an order
description: How a customer checks the current status and expected arrival of an order.
tags: [orders, tracking]
sources:
  - id: bitext-track-order
    title: Bitext customer support dataset, intent track_order
    resource: https://huggingface.co/datasets/bitext/Bitext-customer-support-llm-chatbot-training-dataset/tree/430d1a89bd93bd1fa23c16f29dd53e73f0087443
generated:
  by: "claude-code/claude-opus-5-5"
  at: "2026-12-18T19:18:23+05:30"
stale_after: "2027-03-18T19:18:23+05:30"
verified:
  - by: "human:Boss"
    at: "2026-12-18T20:08:31+05:30"
---

A customer checks an order's status on the website, where the order's progress and estimated arrival are
shown.[^bitext-track-order] The assistant can also look the order up when given the order number.[^bitext-track-order]

# Steps

1. Have the order number {{Order Number}} ready.[^bitext-track-order]
2. Go to the '{{Order Status}}' section of the website, also called "Order Tracking" or "Order History".[^bitext-track-order]
3. Find the order by its number and open it to see its status and estimated arrival.[^bitext-track-order]
4. Without access to the website, give the order number to the assistant; it may also ask for the name or
   email address on the order.[^bitext-track-order]
5. If the status is unclear, contact the support team through a channel listed in
   [Customer support channels](../policies/customer-support.md).[^bitext-track-order]

[^bitext-track-order]: Bitext customer support dataset, intent track_order
