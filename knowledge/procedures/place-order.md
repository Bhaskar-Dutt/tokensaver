---
type: Procedure
title: Place an order
description: How a customer buys items through the online store.
tags: [orders, purchase]
sources:
  - id: bitext-place-order
    title: Bitext customer support dataset, intent place_order
    resource: https://huggingface.co/datasets/bitext/Bitext-customer-support-llm-chatbot-training-dataset/tree/430d1a89bd93bd1fa23c16f29dd53e73f0087443
generated:
  by: "claude-code/claude-opus-5-5"
  at: "2026-12-18T19:18:23+05:30"
stale_after: "2027-03-18T19:18:23+05:30"
verified:
  - by: "human:Boss"
    at: "2026-12-19T09:32:37+05:30"
---

A customer places an order in the online store, from the cart through checkout.[^bitext-place-order] When the
customer is unsure what to buy, the assistant first asks which items, how many and any requirements.[^bitext-place-order]

# Steps

1. Browse the online store or catalog and find the items wanted.[^bitext-place-order]
2. Add each item to the cart with its "Add to Cart" button.[^bitext-place-order]
3. Go to the checkout page.[^bitext-place-order]
4. Enter the shipping address; the delivery methods are listed in
   [Delivery methods](../policies/delivery.md).[^bitext-place-order]
5. Choose a payment method; the accepted ones are listed in
   [Accepted payment methods](../policies/payment-methods.md).[^bitext-place-order]
6. Confirm the order. A confirmation email with the details of the purchase follows.[^bitext-place-order]
7. For help while choosing, contact the support team through a channel listed in
   [Customer support channels](../policies/customer-support.md).[^bitext-place-order]

[^bitext-place-order]: Bitext customer support dataset, intent place_order
