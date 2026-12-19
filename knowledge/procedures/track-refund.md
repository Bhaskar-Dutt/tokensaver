---
type: Procedure
title: Track a refund
description: How a customer checks the status of a refund they have requested.
tags: [refunds, tracking]
sources:
  - id: bitext-track-refund
    title: Bitext customer support dataset, intent track_refund
    resource: https://huggingface.co/datasets/bitext/Bitext-customer-support-llm-chatbot-training-dataset/tree/430d1a89bd93bd1fa23c16f29dd53e73f0087443
generated:
  by: "claude-code/claude-opus-5-5"
  at: "2026-12-18T19:19:58+05:30"
stale_after: "2027-03-18T19:19:58+05:30"
verified:
  - by: "human:Boss"
    at: "2026-12-18T20:08:36+05:30"
---

A customer checks a refund's progress in their online account, or asks the assistant to look it up.[^bitext-track-refund]
What affects how long a refund takes is set out in [Refund eligibility](../policies/refunds.md).

# Steps

1. Sign in to the account on the website.[^bitext-track-refund]
2. Open the 'My Orders' or 'My Account' section, then the part for refunds.[^bitext-track-refund]
3. Read the status there: whether the refund has been processed or is still in progress.[^bitext-track-refund]
4. To ask the assistant instead, give a reference for the request, such as its confirmation number, the date it
   was made or the email address used.[^bitext-track-refund]
5. If the status is unclear, contact the support team through a channel listed in
   [Customer support channels](../policies/customer-support.md).[^bitext-track-refund]

[^bitext-track-refund]: Bitext customer support dataset, intent track_refund
