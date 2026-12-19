# OKF knowledge bundle: review report (2026-12-18)

Reviewed by Claude against all 26,872 Bitext answers at commit 430d1a89bd93bd1fa23c16f29dd53e73f0087443
(not only the digests). Each claim was checked by counting how many answers of the cited intent support it.
A claim found in fewer than about 2% of its intent's answers is flagged as weak.

This report is input for the human reviewer. It is not a verification: only `tokensaver okf verify`, run by
a person who has read the concept, records one.

## Result: 29 concepts (4 policies, 25 procedures)

- 25 concepts: every claim supported, no invented numbers, placeholders kept as in the answers, rules
  stated in policies and linked from procedures.
- 4 concepts: one weak claim each. Fix them before verifying (see below).
- None has `status`, `verified` or a verified.lock entry yet, so none is usable today.

## Fix before verifying

| Concept | Weak claim | Support | Suggested fix |
| --- | --- | --- | --- |
| procedures/create-account | "for themselves or for a family member" (description and intro) | 5 of 997 answers | Drop the family-member part |
| procedures/place-order | Step 4 "choose a delivery method" | 6 of 998 answers | Keep "enter the shipping address" (48 answers); keep the policy link, drop "choose a delivery method" |
| procedures/get-invoice | Step 1 "with the username and password" | 6 of 999 answers | "Sign in to the account on the website." |
| procedures/get-refund | Step 1 "and where it was bought" | 10 of 997 answers | Drop "and where it was bought" |

## Notes (no change needed)

- policies/refunds: "refund time depends on the payment method and bank or card issuer" is in 44 of 997
  answers (4%). Supported, but less common than the six eligibility cases (66-77% each).
- procedures/check-cancellation-fee: the answers name many different sections (Billing 8%, Fees and Charges 9%,
  Termination Charges, and others), and many simply ask for account details. The concept lists the sections
  as alternatives, which is a fair summary.
- policies/payment-methods: Google Pay (31%) and Google Wallet (38%) are the same method, as the concept says.
  Discover (4%) and crypto (2%) are rightly left out.

## Supported claims (share of the cited intent's answers)

| Concept | Key claims checked |
| --- | --- |
| policies/refunds | defect 75%, grace period 76%, unauthorized 76%, event 72%, duplicate 67%, non-receipt 70%, vendor terms 77% |
| policies/payment-methods | Visa/Mastercard/Amex 57%, PayPal 71%, bank transfer 70%, Apple Pay 69%, location 9% |
| policies/delivery | standard 54%, expedited 54%, overnight 43%, in-store pickup 46%, {{Date Range}} 40%, {{Store Location}} 32% |
| policies/customer-support | phone 46%, live chat 37%, email 15%, {{Customer Support Hours}} 62%, {{Customer Support Phone Number}} 37% |
| procedures/cancel-order | {{Online Company Portal Info}} 84%, {{Online Order Interaction}} 86%, {{Order Number}} 98% |
| procedures/delivery-period | {{Tracking Number}} 91%, {{Order Number}} 93%, expected date 60% |
| procedures/switch-account | {{Settings}} 57%, {{Profile}} 48%, {{Upgrade Account}} 45%, {{Account Type}} 69% |
| procedures/set-up-shipping-address | Shipping Addresses 67%, add a new address 67%, save 71%, ZIP/postal 40% |
| procedures/recover-password | {{Login Page URL}} 40%, {{Forgot Password}} 21%, spam/junk 52%, identity check 33% |
| procedures/contact-human-agent | transfer/connect 88%, live chat 35%, Contact Us 13% |
| others | each step found in 5-98% of the cited intent's answers |
