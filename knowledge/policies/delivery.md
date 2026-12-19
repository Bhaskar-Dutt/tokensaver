---
type: Policy
title: Delivery methods
description: The delivery methods offered, how long each takes, and where orders are delivered.
tags: [delivery, shipping]
sources:
  - id: bitext-delivery-options
    title: Bitext customer support dataset, intent delivery_options
    resource: https://huggingface.co/datasets/bitext/Bitext-customer-support-llm-chatbot-training-dataset/tree/430d1a89bd93bd1fa23c16f29dd53e73f0087443
generated:
  by: "claude-code/claude-opus-5-5"
  at: "2026-12-18T19:17:55+05:30"
stale_after: "2027-03-18T19:17:55+05:30"
verified:
  - by: "human:Boss"
    at: "2026-12-18T20:04:21+05:30"
---

This policy lists the delivery methods a customer can choose and how long each takes. The times are
placeholders taken from the Bitext answers; this bundle sets no number of days. How to see and choose a method
for an order is described in [Choose a delivery option](../procedures/delivery-options.md).

# Rules

* Standard shipping arrives within {{Date Range}} business days.[^bitext-delivery-options]
* Expedited shipping is faster than standard shipping and arrives within {{Date Range}} business days.[^bitext-delivery-options]
* Overnight shipping delivers on the next business day.[^bitext-delivery-options]
* In-store pickup lets the customer collect the items at one of the {{Store Location}}.[^bitext-delivery-options]
* Orders are delivered to {{Delivery Country}} and to {{Delivery City}}.[^bitext-delivery-options]
* Actual delivery times can vary with the delivery location and other factors.[^bitext-delivery-options]

[^bitext-delivery-options]: Bitext customer support dataset, intent delivery_options
