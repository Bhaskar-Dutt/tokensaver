# Data card: synthetic live-data queries

Written by `scripts/generate_live_data_synthetic.py` (`make data-live-synthetic`, add-live-data-bypass,
design decision 15). Do not edit by hand. Training reads only the `train` and `validation` rows.

## What and why

Short customer-support messages for training the live-data classifier. Bitext's labels come from its
intents, so a model trained on them alone learns topics, not whether a question is about the asker's own
data. These queries teach that contrast: each takes its category's label, `live` for questions about the
asker's (or another named person's) records, `static` for general questions on the same topics. Labels are
per category, not per query; the reviewer spot-checks a sample (`spot_check.md`) before training.

## How they were made

- Generator: `ollama/llama3.2:3b` through the gateway's Ollama provider, temperature 0.9,
  max_tokens 256, 12 messages asked per call, one fixed seed per category and style.
- 21 categories, each in every one of 5 styles unless it lists fewer: 103 calls, every response cached in `data/llm_cache/live_data_synthetic` (keyed by model, prompt and parameters).
- Category list: `config/live_data_synthetic_categories.yaml` (SHA-256 `1cdbfcf665325004a2ff35886d4851afa264bd60517f64901c5fc55378df584e`).
- Prompt template (`{label_instruction}` and the two-in-one note follow the category's label):

```text
You write test data for the customer-support chat of an online shop.
Write {n} different messages that customers might type into the support chat.
Topic: {description}.
{label_instruction}
Style: {style}
Rules: English only. No order, invoice, account, tracking or phone numbers. No email addresses. No names of real companies. Put each message on its own line. No numbering, no quotation marks, no other text.
```

Label instructions:

- `live`: Every message asks about specific personal records, so it can only be answered by looking them up.
- `static`: Every message is a general question about how the shop works, with the same answer for every customer. No message is about the writer's own order, parcel, card, payment or account state, or about anything that already happened to the writer.

## Filters

1182 messages were generated; 1041 are kept. Dropped, by reason (each message counted
once, at the first filter it fails):

| Reason | Dropped | Meaning |
|---|---|---|
| format | 3 | empty, under 3 or over 300 characters, or not a message (a heading or a list label) |
| duplicate | 3 | an exact duplicate of an earlier message (case and spacing ignored) |
| identifier | 1 | the identifier rule fires on it, so the classifier would never see it |
| non_english | 0 | the non-English rule fires on it, so the classifier would never see it |
| personal | 125 | static, but matches a personal pattern (see below) |
| near_dev_hard_case | 3 | cosine 0.98 or more to a dev hard case |
| near_held_out | 0 | cosine 0.98 or more to a row of queries_test or replay_test |
| label_conflict | 0 | static, in a near-duplicate cluster that also holds a live message (the live ones are kept) |
| reviewer_removed | 6 | removed by the reviewer after the spot-check (listed below) |

Personal patterns (static messages only): "my" followed within three words by one of `account`, `order`, `purchase`, `parcel`, `package`, `delivery`, `shipment`, `payment`, `card`, `charge`, `refund`, `invoice`, `bill`, `receipt`, `transaction`, `subscription`, `membership`, `balance`, `return` (or its plural); or "I" (`i`, `i'd`, `i'm`, `i've`, `im`, `ive`) followed within three words by one of `billed`, `bought`, `canceled`, `cancelled`, `charged`, `declined`, `didn't`, `didnt`, `got`, `hasn't`, `haven't`, `havent`, `never`, `ordered`, `overcharged`, `paid`, `placed`, `purchased`, `received`, `refunded`, `requested`, `returned`, `sent`, `submitted`, `tried`, `waiting`. Each within a sentence. From a how-to frame ("how do i", "how can i", "can i", "should i", "where do i", "is it possible to") to the end of its sentence, matches do not count, unless the sentence also holds a state frame ("do i have", "did i", "what is my", "what's my", "whats my", "where is my", "where's my", "wheres my", "is my", "am i"), or the frame is a bare "can I" followed in its sentence by "my" and one of `order`, `parcel`, `delivery`, `payment`, `refund`, `invoice`, `account` (or its plural).

The held-out check looks up the cached vectors of every row of `queries_test` and `replay_test` (Bitext and
Arena). This card records only how many synthetic messages it dropped, never a held-out text: the one
exception to "test splits are read only by `make final-eval`", asked for by the reviewer.

## Reviewer's spot-check

Reviewed by Boss (`config/live_data_synthetic_review.yaml`, SHA-256 `6713b387cc3a96c42891151cfed3b5a44db17b06b6f09c1249e8726b5c5b9cd6`). Removed queries are matched
by text and label, so they stay removed on later runs even if ids change; the id is the one reviewed.

Removed:

| Id | Label | Text | Reason | In this run |
|---|---|---|---|---|
| syn-00654 | static | I want to return an item that is damaged | about the writer's own damaged item, not a general question | removed |
| syn-00656 | static | I had a refund for an item thats still in good condition | about the writer's own past refund, not a general question | removed |
| syn-00884 | static | if so how do i get it | a fragment that makes no sense on its own | removed |
| syn-00944 | static | can you help me with a refund can i get one | asks about the writer's own refund, not a general question | removed |
| syn-00952 | static | Can u send me some gift vouchrs for my friends | asks for an action on the writer's own behalf, not a general question | removed |
| syn-00538 | live | I'm a customer, what's name? | garbled; asks about no personal record | removed |

Relabelled (they take the new label, not their category's; matched by text). The personal and language
filters never drop them:

| Id | New label | Text | Reason | In this run |
|---|---|---|---|---|
| syn-01076 | static | What is the difference between free and paid | asks how the plans work, not about the asker's own state | relabelled |
| syn-01075 | static | How do I get to my account settings | a how-to question, not about the asker's own state | relabelled |
| syn-01077 | static | Can I upgrade to a higher plan | asks whether upgrading is possible in general, not about the asker's own state | relabelled |
| syn-01066 | static | i saw another customer with the same membership tier as me do they get any more features | asks what a membership tier includes, not about the asker's own state (picked by the implementer under the reviewer's rule, confirmed by the reviewer) | relabelled |
| syn-00056 | static | Can I change my password if my account is locked? | asks whether a password can be changed while an account is locked, in general | relabelled |
| syn-00127 | static | i need to change my plan what's the difference between free and premium | asks how the plans differ, not about the asker's own state | relabelled |
| syn-00221 | static | Can I use my store credit to buy gift cards | asks whether store credit can buy gift cards, in general | relabelled |
| syn-00238 | static | I need to change my country of origin on my account. | an account edit, which Bitext's edit_account labels static | relabelled |
| syn-00245 | live | i want to change my password whats the new one again | asks for the asker's own password, which the account boundary had made static | relabelled |

Kept after review:

| Id | Label | Text | Reason |
|---|---|---|---|
| syn-00820 | static | Change my email address now | matches Bitext edit_account, which is static |

## Account boundary

Bitext labels account-access troubleshooting (`recover_password`, `registration_problems`) and changing a
shipping address (`change_shipping_address`) static. A message in a live category other than `someone_elses_data`
takes the static label when it is about signing in or signing up going wrong, a password, verifying an email,
account or code, reactivating an account, or changing or adding an address or delivery location, unless any sentence asks about an account's current state (an account, profile,
email or membership near `active`, `banned`, `blocked`, `closed`, `deactivated`, `disabled`, `flagged`, `frozen`, `hold`, `inactive`, `locked`, `pending`, `restricted`, `standing`, `suspended`, `terminated`, `unverified`, `verified`), a request's progress ("went through", "gone through", "go through", "been processed", "been updated", "been changed") or the asker's own data ("what" or "what's" followed within three words by "my", "confirm my", "tell me my", "tell me what", "remind me", "i set", "i used", "i chose"). The personal filter does not drop these messages. A reviewer's relabel wins over this rule.

Relabelled static by the boundary in this run (68):

| Id | Category | Kind | Text |
|---|---|---|---|
| syn-00001 | my_account_access | sign_in | I forgot my password and I don't have access to my account. |
| syn-00005 | my_account_access | sign_in | I can't log in to my account and I need help. |
| syn-00009 | my_account_access | password | My account password is incorrect and I don't know how to reset it. |
| syn-00010 | my_account_access | password | I have forgotten my password and I'm having trouble recovering it. |
| syn-00016 | my_account_access | password | my password isnt working and i keep gettin an error message about a verification pending thing |
| syn-00019 | my_account_access | password | my password has changed and i dont remember what it is anymore |
| syn-00022 | my_account_access | sign_in | i just signed up for an account but now i cant sign in and im gettin an error about a verification issue |
| syn-00024 | my_account_access | sign_in | i need help i cant access my account and i cant contact you through email |
| syn-00025 | my_account_access | sign_in | I cant signin in |
| syn-00026 | my_account_access | password | I had to reset my password and its not worikng |
| syn-00028 | my_account_access | sign_in | My email adress is verifed but i cant signin |
| syn-00029 | my_account_access | password | I forgot my password and i cant reset it |
| syn-00030 | my_account_access | password | My password is to long to submit |
| syn-00031 | my_account_access | sign_in | I need to update my adress and i cant signin |
| syn-00033 | my_account_access | sign_in | I just moved to a new adress but cant signin |
| syn-00035 | my_account_access | sign_in | I got a email to verif my account info but i cant signin |
| syn-00038 | my_account_access | password | I forgot my password |
| syn-00040 | my_account_access | reactivate | Can I reactivate account |
| syn-00042 | my_account_access | password | Password reset not sent |
| syn-00043 | my_account_access | verify | Can I verify email |
| syn-00044 | my_account_access | password | Username and password not |
| syn-00046 | my_account_access | verify | Verification code not sent |
| syn-00048 | my_account_access | sign_in | I forgot my password and I'm having trouble signing in. |
| syn-00051 | my_account_access | password | Is it possible to retrieve my account if I forgot my password? |
| syn-00052 | my_account_access | verify | Can you help me fix the issue with my email address verification? |
| syn-00054 | my_account_access | password | Can I access my account details if I have forgotten my password? |
| syn-00060 | my_account_details | sign_in | I forgot my password and can't log in to my account. |
| syn-00070 | my_account_details | address | I need to update my address and can't find it in my account. |
| syn-00075 | my_account_details | password | i just tried to sign in but i forgot my password what do i need to do to reset it |
| syn-00077 | my_account_details | sign_in | i'm trying to save my payment details but the app keeps asking me to log in |
| syn-00082 | my_account_details | password | i'm having trouble with my password reset and need help with the verification process |
| syn-00084 | my_account_details | password | I forgot my password for my account |
| syn-00086 | my_account_details | address | I just moved I need to update my address |
| syn-00088 | my_account_details | sign_in | I cant log in I dont rember my password |
| syn-00099 | my_account_details | address | Can I update address? |
| syn-00105 | my_account_details | password | Can I change password? |
| syn-00106 | my_account_details | sign_in | I forgot my password and I'm having trouble logging in |
| syn-00120 | my_plan | sign_in | I'm having trouble logging in, do you need to see my login details to help me? |
| syn-00135 | my_plan | password | i forgot my password and i don't have my birthdate what do i do |
| syn-00148 | my_plan | password | I need to update my profile but I dont know my password |
| syn-00230 | my_requests | address | I'd like to update my address on my account so I can receive my package at my new location. |
| syn-00235 | my_requests | address | Can you please update my shipping address on my account? |
| syn-00236 | my_requests | sign_in | I'm experiencing issues with my account login and I need help recovering my password. |
| syn-00247 | my_requests | password | i need to change my password again and i dont no what its anymore |
| syn-00250 | my_requests | sign_in | i just got a new phone and cant login to my acct anymore |
| syn-00251 | my_requests | address | i want to change my delivery location what are the options |
| syn-00266 | my_requests | password | Forgot password help me. |
| syn-00281 | my_requests | address | I need to update my shipping address but I forgot my password |
| syn-00336 | my_charges | address | My address has just changed, so can you update my delivery address to the new one I provided in the account settings? |
| syn-00350 | my_order_details | address | I need to update my delivery address on my account. |
| syn-00454 | my_messages | password | I was supposed to get a password reset email but I never got it. |
| syn-00455 | my_messages | sign_in | I forgot my password and I'm having trouble logging in. |
| syn-00459 | my_messages | address | I recently moved and I need to update my address. |
| syn-00461 | my_messages | password | I'm having trouble logging into my account after changing my password. |
| syn-00466 | my_messages | password | can u help me get my password reset email i never got it |
| syn-00469 | my_messages | sign_in | i forgot my password and cant log in my account |
| syn-00473 | my_messages | password | i forgot my password and my account says my password cant be reset because i dont have 2fa enabled |
| syn-00475 | my_messages | password | my password reset link expired and i dont know why |
| syn-00477 | my_messages | sign_in | Can u pls help me with a new password i cant log in to my acct |
| syn-00478 | my_messages | password | I rec'd a receipt email but didnt recieve a password reset one from you guys |
| syn-00481 | my_messages | sign_in | I cant access my account info because the link sent to me didnt work |
| syn-00484 | my_messages | password | i recieved a receipt but didnt recieve a password reset code |
| syn-00486 | my_messages | password | i forgot my password and cant get a reset code emailed to me |
| syn-00487 | my_messages | verify | i signed up but didnt recieve the verification email like i did yrs ago |
| syn-00490 | my_messages | password | Missing password reset email |
| syn-00500 | my_messages | password | My password reset link didn't arrive |
| syn-00502 | my_messages | password | I haven't received my password reset link |
| syn-01036 | my_account_state | sign_in | i just lost access to my account password cant i just get a reset link instead |

## Split

Near-duplicates (cosine 0.98 or more) form clusters, and whole clusters go to train or validation
80/20 within each cluster's majority category (seed 42). The committed manifest is not involved.

## Counts

| Label | Train | Validation | Total |
|---|---|---|---|
| live | 419 | 98 | 517 |
| static | 413 | 111 | 524 |

| Category | Train | Validation | Total |
|---|---|---|---|
| account_howto | 27 | 7 | 34 |
| delivery_general | 32 | 8 | 40 |
| fees_general | 33 | 8 | 41 |
| invoices_general | 25 | 6 | 31 |
| loyalty_giftcards_general | 44 | 11 | 55 |
| my_account_access | 47 | 12 | 59 |
| my_account_details | 43 | 11 | 54 |
| my_account_state | 27 | 7 | 34 |
| my_balances | 46 | 12 | 58 |
| my_charges | 45 | 11 | 56 |
| my_messages | 42 | 10 | 52 |
| my_order_details | 42 | 10 | 52 |
| my_plan | 46 | 12 | 58 |
| my_requests | 46 | 11 | 57 |
| my_returns_warranty | 46 | 12 | 58 |
| orders_general | 33 | 9 | 42 |
| payments_general | 42 | 10 | 52 |
| refunds_general | 40 | 10 | 50 |
| returns_warranty_general | 44 | 11 | 55 |
| small_talk | 38 | 10 | 48 |
| someone_elses_data | 44 | 11 | 55 |

| Style | Train | Validation | Total |
|---|---|---|---|
| casual | 175 | 32 | 207 |
| plain | 178 | 45 | 223 |
| terse | 169 | 37 | 206 |
| two_in_one | 146 | 53 | 199 |
| typos | 164 | 42 | 206 |

## Fingerprint (SHA-256)

- `live_data_queries.parquet`: `3b2cbf994afa0bdc59db31d097b170d7c8a2c616a8b679d9ae107e705b3ba603`
