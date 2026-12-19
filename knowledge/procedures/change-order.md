---
type: Procedure
title: Change an order
description: How a customer asks to change the items or quantities in an order they have placed.
tags: [orders, changes]
sources:
  - id: bitext-change-order
    title: Bitext customer support dataset, intent change_order
    resource: https://huggingface.co/datasets/bitext/Bitext-customer-support-llm-chatbot-training-dataset/tree/430d1a89bd93bd1fa23c16f29dd53e73f0087443
generated:
  by: "claude-code/claude-opus-5-5"
  at: "2026-12-18T19:18:23+05:30"
stale_after: "2027-03-18T19:18:23+05:30"
verified:
  - by: "human:Boss"
    at: "2026-12-18T20:05:24+05:30"
---

A customer changes an order by telling the support team exactly what should change; the team then makes the
change or guides the customer through it.[^bitext-change-order]

# Steps

1. Have the order number {{Order Number}} ready.[^bitext-change-order]
2. Say precisely what should change: items to swap, products to add or remove, or quantities to adjust.[^bitext-change-order]
3. For an item swap, name both the item to send back and the item wanted instead.[^bitext-change-order]
4. Send the request to the assistant, or to the support team through a channel listed in
   [Customer support channels](../policies/customer-support.md).[^bitext-change-order]

[^bitext-change-order]: Bitext customer support dataset, intent change_order
