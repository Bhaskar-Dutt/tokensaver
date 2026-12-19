---
type: Procedure
title: Recover a password
description: How a customer who has lost their password, PIN or access key resets it and regains access.
tags: [account, password, login]
sources:
  - id: bitext-recover-password
    title: Bitext customer support dataset, intent recover_password
    resource: https://huggingface.co/datasets/bitext/Bitext-customer-support-llm-chatbot-training-dataset/tree/430d1a89bd93bd1fa23c16f29dd53e73f0087443
generated:
  by: "claude-code/claude-opus-5-5"
  at: "2026-12-18T19:18:56+05:30"
stale_after: "2027-03-18T19:18:56+05:30"
verified:
  - by: "human:Boss"
    at: "2026-12-19T09:32:46+05:30"
---

A customer who has lost the password, PIN or access key to their account resets it from the login page.[^bitext-recover-password]
The identity check and the reset link reach the customer by email.[^bitext-recover-password]

# Steps

1. Go to the login page, "{{Login Page URL}}".[^bitext-recover-password]
2. Choose the "{{Forgot Password}}" option.[^bitext-recover-password]
3. Enter the email address linked to the account, and answer any questions that verify identity.[^bitext-recover-password]
4. Open the email with the reset instructions; if it is not in the inbox, check the spam or junk folder.[^bitext-recover-password]
5. Follow the instructions in the email to set a new password and keep it in a safe place.[^bitext-recover-password]
6. If the reset does not work, contact the support team through a channel listed in
   [Customer support channels](../policies/customer-support.md).[^bitext-recover-password]

[^bitext-recover-password]: Bitext customer support dataset, intent recover_password
