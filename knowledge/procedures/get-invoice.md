---
type: Procedure
title: Download an invoice
description: How a customer downloads a copy of an invoice from their account.
tags: [invoices, billing]
sources:
  - id: bitext-get-invoice
    title: Bitext customer support dataset, intent get_invoice
    resource: https://huggingface.co/datasets/bitext/Bitext-customer-support-llm-chatbot-training-dataset/tree/430d1a89bd93bd1fa23c16f29dd53e73f0087443
generated:
  by: "claude-code/claude-opus-5-5"
  at: "2026-12-18T19:19:57+05:30"
stale_after: "2027-03-18T19:19:57+05:30"
verified:
  - by: "human:Boss"
    at: "2026-12-19T09:32:20+05:30"
---

A customer downloads an invoice from the billing part of their online account.[^bitext-get-invoice]

# Steps

1. Sign in to the account on the website.[^bitext-get-invoice]
2. Open the "Billing" or "Invoices" section, which lists the invoices.[^bitext-get-invoice]
3. Find invoice {{Invoice Number}}, by searching for its number where a search is offered.[^bitext-get-invoice]
4. Choose the "Download" or "View" option next to it.[^bitext-get-invoice]
5. If the download does not work, contact the support team through a channel listed in
   [Customer support channels](../policies/customer-support.md).[^bitext-get-invoice]

[^bitext-get-invoice]: Bitext customer support dataset, intent get_invoice
