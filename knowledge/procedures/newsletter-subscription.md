---
type: Procedure
title: Subscribe to or leave the newsletter
description: How a customer subscribes to the company newsletter or cancels the subscription.
tags: [newsletter, subscription]
sources:
  - id: bitext-newsletter-subscription
    title: Bitext customer support dataset, intent newsletter_subscription
    resource: https://huggingface.co/datasets/bitext/Bitext-customer-support-llm-chatbot-training-dataset/tree/430d1a89bd93bd1fa23c16f29dd53e73f0087443
generated:
  by: "claude-code/claude-opus-5-5"
  at: "2026-12-18T19:19:58+05:30"
stale_after: "2027-03-18T19:19:58+05:30"
verified:
  - by: "human:Boss"
    at: "2026-12-18T20:07:26+05:30"
---

A customer subscribes to the newsletter on the website and leaves it through the link in any newsletter;
the assistant can do either when given the email address.[^bitext-newsletter-subscription]

# Steps

1. To subscribe, open the newsletter subscription section of the website.[^bitext-newsletter-subscription]
2. Enter the email address in the form and submit it.[^bitext-newsletter-subscription]
3. To unsubscribe, click the "unsubscribe" link at the bottom of any newsletter received.[^bitext-newsletter-subscription]
4. For either request, the assistant can act instead when given the email address used for the newsletter.[^bitext-newsletter-subscription]

[^bitext-newsletter-subscription]: Bitext customer support dataset, intent newsletter_subscription
