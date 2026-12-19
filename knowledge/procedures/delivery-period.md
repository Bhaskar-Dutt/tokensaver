---
type: Procedure
title: Find out when a delivery arrives
description: How a customer gets the expected delivery date of a shipment.
tags: [delivery, tracking]
sources:
  - id: bitext-delivery-period
    title: Bitext customer support dataset, intent delivery_period
    resource: https://huggingface.co/datasets/bitext/Bitext-customer-support-llm-chatbot-training-dataset/tree/430d1a89bd93bd1fa23c16f29dd53e73f0087443
generated:
  by: "claude-code/claude-opus-5-5"
  at: "2026-12-18T19:19:22+05:30"
stale_after: "2027-03-18T19:19:22+05:30"
verified:
  - by: "human:Boss"
    at: "2026-12-18T20:07:04+05:30"
---

A customer gets the expected delivery date of a shipment from its tracking or order number.[^bitext-delivery-period]
The usual time each delivery method takes is in [Delivery methods](../policies/delivery.md).

# Steps

1. Find the {{Tracking Number}} or the {{Order Number}} of the shipment.[^bitext-delivery-period]
2. Give it to the assistant, which looks up the shipment and its expected delivery date.[^bitext-delivery-period]
3. Alternatively, open the "Track Order" or "Order Tracking" section of the website and enter the number there.[^bitext-delivery-period]
4. Without either number, contact the support team with the order details, through a channel listed in
   [Customer support channels](../policies/customer-support.md).[^bitext-delivery-period]

[^bitext-delivery-period]: Bitext customer support dataset, intent delivery_period
