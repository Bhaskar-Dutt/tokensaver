---
type: Procedure
title: Find an invoice
description: How a customer finds a specific invoice or bill in their account.
tags: [invoices, billing]
sources:
  - id: bitext-check-invoice
    title: Bitext customer support dataset, intent check_invoice
    resource: https://huggingface.co/datasets/bitext/Bitext-customer-support-llm-chatbot-training-dataset/tree/430d1a89bd93bd1fa23c16f29dd53e73f0087443
generated:
  by: "claude-code/claude-opus-5-5"
  at: "2026-12-18T19:19:57+05:30"
stale_after: "2027-03-18T19:19:57+05:30"
verified:
  - by: "human:Boss"
    at: "2026-12-18T20:05:55+05:30"
---

A customer finds an invoice in the billing part of their online account, by its number or its date.[^bitext-check-invoice]

# Steps

1. Sign in to the account on the website.[^bitext-check-invoice]
2. Open the 'Billing' or 'Invoices' section.[^bitext-check-invoice]
3. Search for the invoice number {{Invoice Number}}, or filter the invoices by date.[^bitext-check-invoice]
4. Open the invoice found to view, download or print it.[^bitext-check-invoice]
5. When asking the assistant instead, give the invoice number or the date range of the invoice.[^bitext-check-invoice]

[^bitext-check-invoice]: Bitext customer support dataset, intent check_invoice
