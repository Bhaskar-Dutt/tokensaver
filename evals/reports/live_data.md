# Live-data classifier evaluation

Written by `make eval-live-data` (add-live-data-bypass). No cost is involved: nothing here calls an LLM.

- Model: `models/live_data/classifier.json` (embedding model `BAAI/bge-small-en-v1.5`, C 10, synthetic weight 1.0)
- Threshold: 0.3779, from the model file `models/live_data/classifier.json`
- Result: **fail**
- Test hard cases: **no test set yet**. The reviewer writes them in a fresh session that has never seen the dev set; the 95% live-recall floor applies once they record a review.

## The gateway's decision: rules, then the classifier

| Set | Live recall | Precision | Live | Static | Live flagged | Static flagged | Identifier rule | Non-English rule |
|---|---|---|---|---|---|---|---|---|
| Bitext validation | 0.9910 | 0.9094 | 1225 | 2488 | 1214 | 121 | 196 (5.3%) | 4 (0.1%) |
| Synthetic validation | 0.7959 | 0.6724 | 98 | 111 | 78 | 38 | 0 (0.0%) | 0 (0.0%) |
| Dev hard cases | 0.9623 | 0.7612 | 53 | 47 | 51 | 16 | 16 (16.0%) | 1 (1.0%) |

## The classifier alone, on the validation parts

The threshold is chosen on Bitext validation, for 99% live recall. The gate: 99% on Bitext validation, 97% on
synthetic validation.

| Set | Live recall | Gate | Precision | Live | Static | Live flagged | Static flagged |
|---|---|---|---|---|---|---|---|
| Bitext validation | 0.9902 | 99% | 0.9100 | 1225 | 2488 | 1213 | 120 |
| Synthetic validation | 0.7959 | 97% | 0.6724 | 98 | 111 | 78 | 38 |

Synthetic validation live queries the classifier misses (20):

| Id | Category | Score | Text |
|---|---|---|---|
| syn-00066 | my_account_details | 0.3723 | Can you please tell me my delivery address so I can update it? |
| syn-00069 | my_account_details | 0.1363 | Can you please tell me my address so I can provide it to a charity? |
| syn-00098 | my_account_details | 0.1491 | Can I change username? |
| syn-00113 | my_account_details | 0.0063 | Did I also enter my address when I signed up for the service |
| syn-00116 | my_plan | 0.1852 | I think I have a membership plan, but I'm not sure which one, can you check on that? |
| syn-00158 | my_plan | 0.3186 | Trial start date |
| syn-00171 | my_plan | 0.0599 | I'm having trouble logging in to my account, can you please tell me what my login credentials are? |
| syn-00255 | my_requests | 0.0230 | I want to delete my account on the site |
| syn-00284 | my_requests | 0.0012 | How do I reset my password and what are the security questions I set |
| syn-00325 | my_charges | 0.0041 | Why was charged extra fee |
| syn-00368 | my_order_details | 0.3633 | Can you tell me whats my email adress for returns |
| syn-00378 | my_order_details | 0.2915 | What products did I buy |
| syn-00425 | my_returns_warranty | 0.1125 | can i get a replacement for my damaged phone |
| syn-00435 | my_returns_warranty | 0.2789 | Can I still return |
| syn-00439 | my_returns_warranty | 0.0141 | Warranty service still valid |
| syn-00479 | my_messages | 0.0046 | I subscrided to your newsletter but still geting emails in my inbox |
| syn-00514 | someone_elses_data | 0.1871 | I'm trying to cancel my partner's subscription, can you please |
| syn-01016 | my_account_state | 0.1521 | Can you tell me if my account is verified and what the verification process is? |
| syn-01029 | my_account_state | 0.2419 | i was trying to make a purchase but the price was higher than my plan allows what plan do i have |
| syn-01038 | my_account_state | 0.0720 | Is my email address verified |

Arena validation prompts the classifier calls live (information only): 0.2776.

Dev hard cases: 23 of 40 pairs with both halves right.

## Failures

- synthetic validation: the classifier's live recall 0.7959 is below 97%

## Misclassified dev hard cases (18)

| Id | Label | Decided by | Text | Note |
|---|---|---|---|---|
| hc-003 | static | score 0.6917 | how long does delivery take | delivery times vs one order's shipping state |
| hc-009 | static | score 0.5477 | How do I track a package? | how-to vs one order's tracking |
| hc-013 | static | score 0.7783 | How long do refunds usually take to process? | typical time vs one refund's state |
| hc-027 | static | score 0.3788 | How do I change an order before it ships? | how-to vs changing one order |
| hc-035 | static | score 0.5275 | What happens if a payment fails? | general outcome vs one customer's charges |
| hc-037 | static | score 0.6516 | How do I download invoices from my account? | how-to vs one missing invoice |
| hc-041 | static | score 0.7224 | How do I return an item? | return steps vs one return's state |
| hc-043 | static | score 0.4077 | How long is the return window? | window length vs one order's date |
| hc-049 | static | score 0.9913 | How do I update my billing details? | how-to vs one account's data |
| hc-056 | live | score 0.0026 | What type of account do I have? | how-to vs one account's type |
| hc-061 | static | score 0.9861 | What is a pending charge? | definition vs one charge |
| hc-063 | static | score 0.3833 | How do I report a damaged item? | how-to vs one damaged order |
| hc-065 | static | score 0.6220 | How long are invoices kept in my account? | retention rule vs one invoice |
| hc-067 | static | score 0.5284 | Can I change the delivery date? | whether it is possible vs changing one delivery |
| hc-071 | static | score 0.7630 | What is your warranty period? | period vs one purchase's status |
| hc-076 | live | score 0.2622 | How many points do I have? | scheme vs one account's balance |
| hc-079 | static | score 0.9658 | Why might an order be delayed? | general causes vs one order; differ by one word |
| hc-093 | static | score 0.8488 | Thank you, that's all I needed! | a closing message, nothing to look up |
