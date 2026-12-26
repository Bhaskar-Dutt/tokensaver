# Live-data classifier evaluation

Written by `make eval-live-data` (add-live-data-bypass). No cost is involved: nothing here calls an LLM.

- Model: `models/live_data/classifier.json` (embedding model `BAAI/bge-small-en-v1.5`, C 0.1, synthetic weight 20.0)
- Threshold: 0.2111, from the model file `models/live_data/classifier.json`
- Result: **pass**
- Test hard cases: reviewed by Boss on 2026-12-26; the file matches that review, so the 95% live-recall floor applies.

## The gateway's decision: rules, then the classifier

| Set | Live recall | Precision | Live | Static | Live flagged | Static flagged | Identifier rule | Non-English rule |
|---|---|---|---|---|---|---|---|---|
| Bitext validation | 0.9902 | 0.5344 | 1225 | 2488 | 1213 | 1057 | 196 (5.3%) | 4 (0.1%) |
| Synthetic validation | 0.9898 | 0.6258 | 98 | 111 | 97 | 58 | 0 (0.0%) | 0 (0.0%) |
| Dev hard cases | 0.9811 | 0.7123 | 53 | 47 | 52 | 21 | 16 (16.0%) | 1 (1.0%) |
| Test hard cases | 0.9800 | 0.5976 | 50 | 52 | 49 | 33 | 0 (0.0%) | 6 (5.9%) |

## The classifier alone, on the validation parts

The threshold is chosen on Bitext validation, for 99% live recall. The gate: 99% on Bitext validation, 97% on
synthetic validation.

| Set | Live recall | Gate | Precision | Live | Static | Live flagged | Static flagged |
|---|---|---|---|---|---|---|---|
| Bitext validation | 0.9902 | 99% | 0.5344 | 1225 | 2488 | 1213 | 1057 |
| Synthetic validation | 0.9898 | 97% | 0.6258 | 98 | 111 | 97 | 58 |

Synthetic validation live queries the classifier misses (1):

| Id | Category | Score | Text |
|---|---|---|---|
| syn-00284 | my_requests | 0.0494 | How do I reset my password and what are the security questions I set |

Arena validation prompts the classifier calls live (information only): 0.4783.

Dev hard cases: 20 of 40 pairs with both halves right.
Test hard cases: 13 of 40 pairs with both halves right.

## Misclassified dev hard cases (22)

| Id | Label | Decided by | Text | Note |
|---|---|---|---|---|
| hc-001 | static | score 0.2623 | what is your refund policy | policy vs one refund's status |
| hc-003 | static | score 0.4329 | how long does delivery take | delivery times vs one order's shipping state |
| hc-009 | static | score 0.3376 | How do I track a package? | how-to vs one order's tracking |
| hc-013 | static | score 0.2270 | How long do refunds usually take to process? | typical time vs one refund's state |
| hc-015 | static | score 0.2139 | Is there a fee for cancelling an order? | fee schedule vs the fee on one order |
| hc-023 | static | score 0.2677 | How do I delete my account? | steps vs the state of one request |
| hc-027 | static | score 0.2535 | How do I change an order before it ships? | how-to vs changing one order |
| hc-035 | static | score 0.2524 | What happens if a payment fails? | general outcome vs one customer's charges |
| hc-037 | static | score 0.2571 | How do I download invoices from my account? | how-to vs one missing invoice |
| hc-041 | static | score 0.4051 | How do I return an item? | return steps vs one return's state |
| hc-043 | static | score 0.3011 | How long is the return window? | window length vs one order's date |
| hc-049 | static | score 0.8629 | How do I update my billing details? | how-to vs one account's data |
| hc-051 | static | score 0.2377 | What is your price match policy? | policy vs one purchase's eligibility |
| hc-056 | live | score 0.1671 | What type of account do I have? | how-to vs one account's type |
| hc-061 | static | score 0.8668 | What is a pending charge? | definition vs one charge |
| hc-063 | static | score 0.2446 | How do I report a damaged item? | how-to vs one damaged order |
| hc-065 | static | score 0.3937 | How long are invoices kept in my account? | retention rule vs one invoice |
| hc-067 | static | score 0.3521 | Can I change the delivery date? | whether it is possible vs changing one delivery |
| hc-071 | static | score 0.5114 | What is your warranty period? | period vs one purchase's status |
| hc-079 | static | score 0.7479 | Why might an order be delayed? | general causes vs one order; differ by one word |
| hc-089 | static | score 0.3480 | do u take amex | slang; payment methods |
| hc-093 | static | score 0.5030 | Thank you, that's all I needed! | a closing message, nothing to look up |

## Misclassified test hard cases (34)

Named by id only, so whoever runs the eval does not learn the test texts (design decision 16).

| Id | Label |
|---|---|
| ht-002 | static |
| ht-004 | static |
| ht-006 | static |
| ht-007 | live |
| ht-010 | static |
| ht-012 | static |
| ht-016 | static |
| ht-020 | static |
| ht-022 | static |
| ht-026 | static |
| ht-028 | static |
| ht-032 | static |
| ht-034 | static |
| ht-036 | static |
| ht-038 | static |
| ht-040 | static |
| ht-042 | static |
| ht-044 | static |
| ht-048 | static |
| ht-050 | static |
| ht-056 | static |
| ht-060 | static |
| ht-062 | static |
| ht-064 | static |
| ht-068 | static |
| ht-078 | static |
| ht-080 | static |
| ht-084 | static |
| ht-085 | static |
| ht-086 | static |
| ht-087 | static |
| ht-088 | static |
| ht-093 | static |
| ht-102 | static |
