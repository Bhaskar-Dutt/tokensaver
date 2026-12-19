---
type: Policy
title: Customer support channels
description: How customers can reach the support team and when the team is available.
tags: [contact, customer-support]
sources:
  - id: bitext-contact-customer-service
    title: Bitext customer support dataset, intent contact_customer_service
    resource: https://huggingface.co/datasets/bitext/Bitext-customer-support-llm-chatbot-training-dataset/tree/430d1a89bd93bd1fa23c16f29dd53e73f0087443
  - id: bitext-contact-human-agent
    title: Bitext customer support dataset, intent contact_human_agent
    resource: https://huggingface.co/datasets/bitext/Bitext-customer-support-llm-chatbot-training-dataset/tree/430d1a89bd93bd1fa23c16f29dd53e73f0087443
generated:
  by: "claude-code/claude-opus-5-5"
  at: "2026-12-18T19:17:55+05:30"
stale_after: "2027-03-18T19:17:55+05:30"
verified:
  - by: "human:Boss"
    at: "2026-12-18T20:01:46+05:30"
---

This policy states how a customer reaches the support team: the channels it offers and the hours it is
available. Procedures that end with "contact the support team" link here instead of repeating these details.
Values in double braces are placeholders taken from the Bitext answers; this bundle does not fill them in.

# Rules

* The support team can be reached by phone, by email and by live chat.[^bitext-contact-customer-service]
* The phone number is {{Customer Support Phone Number}}.[^bitext-contact-customer-service]
* The email address is {{Customer Support Email}}.[^bitext-contact-customer-service]
* Live chat is offered on the website at {{Website URL}}.[^bitext-contact-customer-service]
* The team is available during {{Customer Support Hours}}.[^bitext-contact-customer-service]
* The support hours are also published on the website, in its "Contact Us" or "Support" section.[^bitext-contact-customer-service]
* A customer who wants a person rather than the assistant can use any of these channels.[^bitext-contact-human-agent]
  How to ask for one is described in [Reach a human agent](../procedures/contact-human-agent.md).

[^bitext-contact-customer-service]: Bitext customer support dataset, intent contact_customer_service
[^bitext-contact-human-agent]: Bitext customer support dataset, intent contact_human_agent
