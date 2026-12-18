---
type: Procedure
title: Create an account
description: How a customer opens a new account, for themselves or for someone else.
tags: [account, sign-up]
sources:
  - id: bitext-create-account
    title: Bitext customer support dataset, intent create_account
    resource: https://huggingface.co/datasets/bitext/Bitext-customer-support-llm-chatbot-training-dataset/tree/430d1a89bd93bd1fa23c16f29dd53e73f0087443
generated:
  by: "claude-code/claude-opus-5-5"
  at: "2026-12-18T19:18:56+05:30"
stale_after: "2027-03-18T19:18:56+05:30"
---

A customer opens an account with the assistant's help, for themselves or for a family member.[^bitext-create-account]
The assistant collects a few details first and then guides the customer through the creation.[^bitext-create-account]

# Steps

1. Say which kind of account is wanted, for example a {{Account Type}} account.[^bitext-create-account]
2. Give the full name, the email address and a preferred username of the person the account is for.[^bitext-create-account]
3. Follow the assistant's guidance through the remaining steps of the account creation.[^bitext-create-account]
4. For questions along the way, contact the support team through a channel listed in
   [Customer support channels](../policies/customer-support.md).[^bitext-create-account]

[^bitext-create-account]: Bitext customer support dataset, intent create_account
