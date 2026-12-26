# Style label check (synthetic live-data queries)

Heuristic flags only; the reviewer decides. Vocabulary: Bitext responses (count >= 3) plus Arena prompts (in >= 20 rows).

Rows checked: 1041. Flagged: 286.

Rules: typos = at least one misspelt word or grammar slip (missing apostrophes, lowercase i, dropped g count as casual, not typos).
casual = informal markers; a real misspelling suggests typos. plain = correct, formal. terse = 8 words or fewer.
two_in_one = two questions or requests. Removed after manual reading: false positives such as real words the spell checker
does not know (birthdate, inbox) and grammar typos it cannot see (How long do it take, how much points).

## Labelled `typos` (153 flagged)

| Id | Label | Category | Text | Why flagged |
|---|---|---|---|---|
| syn-00029 | static | my_account_access | I forgot my password and i cant reset it | no misspelling found; looks casual (cant, i (lowercase)) |
| syn-00034 | live | my_account_access | I forgot what my password is can u help me | no misspelling found; looks casual (u) |
| syn-00084 | static | my_account_details | I forgot my password for my account | no misspelling found; looks plain |
| syn-00085 | live | my_account_details | Can you tell me my saved card details I added a few months ago | no misspelling found; looks plain |
| syn-00086 | static | my_account_details | I just moved I need to update my address | no misspelling found; looks plain |
| syn-00087 | live | my_account_details | Can you tell me my username for my shop account | no misspelling found; looks plain |
| syn-00089 | live | my_account_details | Can you tell me my address I signed up with | no misspelling found; looks plain |
| syn-00090 | live | my_account_details | My card wont work I think I need to update it | no misspelling found; looks casual (wont) |
| syn-00091 | live | my_account_details | Can you see if I have any orders pending I just checked | no misspelling found; looks plain |
| syn-00092 | live | my_account_details | Can you tell me my account details I cant find them | no misspelling found; looks casual (cant) |
| syn-00093 | live | my_account_details | I just want to make a purchase but need to confirm my details first | no misspelling found; looks plain |
| syn-00094 | live | my_account_details | I just signed up I need to know my saved card details | no misspelling found; looks plain |
| syn-00137 | live | my_plan | I forgot to renew my subscription and now its expiring | no misspelling found; looks casual (its) |
| syn-00139 | live | my_plan | I signed up with my debit card and I dont know my card type | no misspelling found; looks casual (dont) |
| syn-00140 | live | my_plan | I cant find my membership number anywhere | no misspelling found; looks casual (cant) |
| syn-00141 | live | my_plan | I need to know my subscription start date its gone now | no misspelling found; looks casual (its) |
| syn-00142 | live | my_plan | I used my phone to sign up but I dont have it anymore | no misspelling found; looks casual (dont) |
| syn-00143 | live | my_plan | I had an active plan but now its just a trial | no misspelling found; looks casual (its) |
| syn-00144 | live | my_plan | I need to know if I can cancel my subscription | no misspelling found; looks plain |
| syn-00145 | live | my_plan | My subscription renews every month but I dont know the amount | no misspelling found; looks casual (dont) |
| syn-00146 | live | my_plan | I had an error message when I tried to log in again | no misspelling found; looks plain |
| syn-00148 | static | my_plan | I need to update my profile but I dont know my password | no misspelling found; looks casual (dont) |
| syn-00196 | live | my_balances | My gift card is expiring next month, how much balance do I have left | no misspelling found; looks plain |
| syn-00197 | live | my_balances | I want to use my store credit, how much Ive got left on it | no misspelling found; looks casual (ive) |
| syn-00198 | live | my_balances | I need to know how much Ive spent on my wallet this year | no misspelling found; looks casual (ive) |
| syn-00199 | live | my_balances | I think Ive lost my loyalty points, can u tell me how many Ive got now | no misspelling found; looks casual (ive, u) |
| syn-00200 | live | my_balances | I tried to buy somethin with my store credit but it didnt work, whats wrong | no misspelling found; looks casual (didnt, somethin, whats) |
| syn-00201 | live | my_balances | My gift card isnt showin up in my account, whats happenin | no misspelling found; looks casual (isnt, whats) |
| syn-00202 | live | my_balances | I've been trying to spend my store credit but its not showin in my balance | no misspelling found; looks casual (its) |
| syn-00203 | live | my_balances | I've had a gift card for ages and Ive never used it, how much is left | no misspelling found; looks casual (ive) |
| syn-00204 | live | my_balances | I just want to know how much Ive got in my wallet now | no misspelling found; looks casual (ive) |
| syn-00205 | live | my_balances | I dont see my loyalty points on my account, can u help me | no misspelling found; looks casual (dont, u) |
| syn-00206 | live | my_balances | I'm trying to use my store credit but its sayin I dont have enough | no misspelling found; looks casual (dont, its, sayin) |
| syn-00254 | live | my_requests | I cant find my order on the site its been 2 weeks | no misspelling found; looks casual (cant, its) |
| syn-00255 | live | my_requests | I want to delete my account on the site | no misspelling found; looks plain |
| syn-00256 | live | my_requests | I was charged for somethin I dont want | no misspelling found; looks casual (dont, somethin) |
| syn-00258 | live | my_requests | I just got an email from u saying my order is done | no misspelling found; looks casual (u) |
| syn-00260 | live | my_requests | I dont like the product i got and i need a refund | no misspelling found; looks casual (dont, i (lowercase)) |
| syn-00262 | live | my_requests | I want to cancel my subscription on the site | no misspelling found; looks plain |
| syn-00264 | live | my_requests | I was charged twice for the same thing | no misspelling found; looks plain |
| syn-00312 | live | my_charges | I just got a charge on my account for $50 but i dont recall making a purchase | no misspelling found; looks casual (dont, i (lowercase)) |
| syn-00320 | live | my_charges | I got a charge on my card thats not from this website | no misspelling found; looks casual (thats) |
| syn-00365 | live | my_order_details | I didnt get my parcel yet | no misspelling found; looks casual (didnt) |
| syn-00366 | live | my_order_details | I ordered a red t-shirt but its not in my parcel | no misspelling found; looks casual (its) |
| syn-00367 | live | my_order_details | Whats the shipping cost and how long will it take | no misspelling found; looks casual (whats) |
| syn-00369 | live | my_order_details | I didnt get a confirmation email for my order | no misspelling found; looks casual (didnt) |
| syn-00370 | live | my_order_details | How much did I pay for shipping and when will I get it | no misspelling found; looks plain |
| syn-00371 | live | my_order_details | I need to know whats my account type | no misspelling found; looks casual (whats) |
| syn-00372 | live | my_order_details | I need my order confirmation number | no misspelling found; looks plain |
| syn-00373 | live | my_order_details | I only got 2 out of 4 items in my parcel | no misspelling found; looks plain |
| syn-00374 | live | my_order_details | Can you tell me whats my address for returns | no misspelling found; looks casual (whats) |
| syn-00375 | live | my_order_details | I got my parcel but it has a wrong item | no misspelling found; looks plain |
| syn-00376 | live | my_order_details | I need to know whats my billing address | no misspelling found; looks casual (whats) |
| syn-00418 | live | my_returns_warranty | can i return this item now it didnt arrive | no misspelling found; looks casual (didnt, i (lowercase), lowercase start) |
| syn-00419 | live | my_returns_warranty | my order is still pending | no misspelling found; looks casual (lowercase start) |
| syn-00420 | live | my_returns_warranty | i had a problem with my watch it keeps stopping | no misspelling found; looks casual (i (lowercase), lowercase start) |
| syn-00421 | live | my_returns_warranty | did i get a refund for my shoes | no misspelling found; looks casual (i (lowercase), lowercase start) |
| syn-00422 | live | my_returns_warranty | can i exchange my t-shirt it keeps falling apart | no misspelling found; looks casual (i (lowercase), lowercase start) |
| syn-00423 | live | my_returns_warranty | did i qualify for the 30 day return window | no misspelling found; looks casual (i (lowercase), lowercase start) |
| syn-00424 | live | my_returns_warranty | i just got my new phone but it has a scratch | no misspelling found; looks casual (i (lowercase), lowercase start) |
| syn-00425 | live | my_returns_warranty | can i get a replacement for my damaged phone | no misspelling found; looks casual (i (lowercase), lowercase start) |
| syn-00426 | live | my_returns_warranty | my order was shipped to the wrong address | no misspelling found; looks casual (lowercase start) |
| syn-00427 | live | my_returns_warranty | can i return a gift i bought for someone | no misspelling found; looks casual (i (lowercase), lowercase start) |
| syn-00428 | live | my_returns_warranty | my item is still in my mailbox i wasnt given a tracking number | no misspelling found; looks casual (i (lowercase), lowercase start, wasnt) |
| syn-00477 | static | my_messages | Can u pls help me with a new password i cant log in to my acct | no misspelling found; looks casual (acct, cant, i (lowercase), pls, u) |
| syn-00481 | static | my_messages | I cant access my account info because the link sent to me didnt work | no misspelling found; looks casual (cant, didnt) |
| syn-00486 | static | my_messages | i forgot my password and cant get a reset code emailed to me | no misspelling found; looks casual (cant, i (lowercase), lowercase start) |
| syn-00526 | live | someone_elses_data | I forgot my password for my partners account | no misspelling found; looks plain; punctuation/capitalisation slip only (missing possessive apostrophe or lowercase country); your call |
| syn-00527 | live | someone_elses_data | I cant log in for my mom's order | no misspelling found; looks casual (cant) |
| syn-00529 | live | someone_elses_data | I have the wrong address on my dads account | no misspelling found; looks plain; punctuation/capitalisation slip only (missing possessive apostrophe or lowercase country); your call |
| syn-00530 | live | someone_elses_data | I need to change my partners birthday on file | no misspelling found; looks plain; punctuation/capitalisation slip only (missing possessive apostrophe or lowercase country); your call |
| syn-00532 | live | someone_elses_data | My friend just got somethin I wanted but cant find | no misspelling found; looks casual (cant, somethin) |
| syn-00533 | live | someone_elses_data | I need to know my ex partners address | no misspelling found; looks plain; punctuation/capitalisation slip only (missing possessive apostrophe or lowercase country); your call |
| syn-00535 | live | someone_elses_data | I have the wrong email for my colleague | no misspelling found; looks plain |
| syn-00537 | live | someone_elses_data | I need to know my brother in laws date of birth | no misspelling found; looks plain; punctuation/capitalisation slip only (missing possessive apostrophe or lowercase country); your call |
| syn-00578 | static | delivery_general | Why do deliveries to uk take so long on weekends | no misspelling found; looks plain; punctuation/capitalisation slip only (missing possessive apostrophe or lowercase country); your call |
| syn-00579 | static | delivery_general | How long does it take to deliver to usa from the uk | no misspelling found; looks plain; punctuation/capitalisation slip only (missing possessive apostrophe or lowercase country); your call |
| syn-00580 | static | delivery_general | Why do deliveries get delayed all the time | no misspelling found; looks plain |
| syn-00581 | static | delivery_general | Do you deliver to japan and if so how long does it take | no misspelling found; looks plain; punctuation/capitalisation slip only (missing possessive apostrophe or lowercase country); your call |
| syn-00582 | static | delivery_general | How do i contact you if my delivery is going to be late | no misspelling found; looks casual (i (lowercase)) |
| syn-00616 | static | orders_general | What is the shipping time for orders | no misspelling found; looks plain |
| syn-00617 | static | orders_general | How can I track my parcel | no misspelling found; looks plain |
| syn-00618 | static | orders_general | How do I cancel my order | no misspelling found; looks plain |
| syn-00619 | static | orders_general | Can I get a refund if I dont like a product | no misspelling found; looks casual (dont) |
| syn-00620 | static | orders_general | What does 'Order Processing' mean | no misspelling found; looks plain |
| syn-00622 | static | orders_general | Can I get help if Im having trouble with payment | no misspelling found; looks casual (im) |
| syn-00623 | static | orders_general | How do I know when my order has been dispatched | no misspelling found; looks plain |
| syn-00624 | static | orders_general | What does 'Waiting for payment' mean | no misspelling found; looks plain |
| syn-00625 | static | orders_general | Can I update my shipping address | no misspelling found; looks plain |
| syn-00664 | static | refunds_general | Can I get a refund for something thats not good quality | no misspelling found; looks casual (thats) |
| syn-00665 | static | refunds_general | Can I still get a refund if its within 30 days | no misspelling found; looks casual (its) |
| syn-00666 | static | refunds_general | Can I get a full refund for it | no misspelling found; looks plain |
| syn-00668 | static | refunds_general | Can I get a full refund or just an exchange | no misspelling found; looks plain |
| syn-00670 | static | refunds_general | Can I get a partial refund for a new item that's smaller | no misspelling found; looks plain |
| syn-00672 | static | refunds_general | Is it possible to get a refund if its been 2 weeks since I bought it | no misspelling found; looks casual (its) |
| syn-00715 | static | payments_general | I just put a new order in whats the fastest way to get a payment done | no misspelling found; looks casual (whats) |
| syn-00716 | static | payments_general | I heard that paypal is accepted on your shop can thats true | no misspelling found; looks casual (thats) |
| syn-00717 | static | payments_general | i saw some people complaining about card security on the web can you guys do anything about it | no misspelling found; looks casual (i (lowercase), lowercase start) |
| syn-00718 | static | payments_general | how do i know thats my real card not a fake one | no misspelling found; looks casual (i (lowercase), lowercase start, thats) |
| syn-00719 | static | payments_general | i heard some peoples say they got a hold of their money back from a failed payment is that true | no misspelling found; looks casual (i (lowercase), lowercase start) |
| syn-00720 | static | payments_general | can you tell me what methods you accept for international payments | no misspelling found; looks casual (lowercase start) |
| syn-00721 | static | payments_general | i just want to know whats the min and max amount i can pay with card | no misspelling found; looks casual (i (lowercase), lowercase start, whats) |
| syn-00722 | static | payments_general | i'm trying to pay online but it keep saying i dont have a secure browser whats a secure browser | no misspelling found; looks casual (dont, i (lowercase), lowercase start, whats) |
| syn-00723 | static | payments_general | can you explain whats a pending charge and when does it happen | no misspelling found; looks casual (lowercase start, whats) |
| syn-00724 | static | payments_general | i want to pay with my bank transfer but the website says its not accepted | no misspelling found; looks casual (i (lowercase), its, lowercase start) |
| syn-00757 | static | invoices_general | How do I download my invoice from the website? | no misspelling found; looks plain |
| syn-00758 | static | invoices_general | Is VAT included in the invoice? | no misspelling found; looks plain |
| syn-00760 | static | invoices_general | I dont see the date of the invoice whats wrong? | no misspelling found; looks casual (dont, whats) |
| syn-00761 | static | invoices_general | Can I get a hard copy of the invoice? | no misspelling found; looks plain |
| syn-00762 | static | invoices_general | What does the invoice show exactly? | no misspelling found; looks plain |
| syn-00763 | static | invoices_general | How do I know the VAT code on the invoice? | no misspelling found; looks plain |
| syn-00764 | static | invoices_general | How long do I need to keep the invoice? | no misspelling found; looks plain |
| syn-00801 | static | returns_warranty_general | i want to return an item that has been 2 months old can i still return it? | no misspelling found; looks casual (i (lowercase), lowercase start) |
| syn-00802 | static | returns_warranty_general | can i return an item that i just opened? | no misspelling found; looks casual (i (lowercase), lowercase start) |
| syn-00803 | static | returns_warranty_general | do i have to pay for return shipping or does the shop? | no misspelling found; looks casual (i (lowercase), lowercase start) |
| syn-00804 | static | returns_warranty_general | what happens if i return an item that is still in its original packaging? | no misspelling found; looks casual (i (lowercase), its, lowercase start) |
| syn-00805 | static | returns_warranty_general | can i get a refund for an item that has a manufacturing defect? | no misspelling found; looks casual (i (lowercase), lowercase start) |
| syn-00806 | static | returns_warranty_general | is the return shipping free or do i have to pay for it? | no misspelling found; looks casual (i (lowercase), lowercase start) |
| syn-00807 | static | returns_warranty_general | how long does a warranty last for items in general? | no misspelling found; looks casual (lowercase start) |
| syn-00808 | static | returns_warranty_general | what if i want to return an item but the shop doesn't have it in stock? | no misspelling found; looks casual (i (lowercase), lowercase start) |
| syn-00809 | static | returns_warranty_general | can i get a replacement item instead of a refund if the shop doesn't have it? | no misspelling found; looks casual (i (lowercase), lowercase start) |
| syn-00846 | static | account_howto | I forgot my password whats the password reset process | no misspelling found; looks casual (whats) |
| syn-00847 | static | account_howto | Is it easy to switch to a new account | no misspelling found; looks plain |
| syn-00848 | static | account_howto | How do i unsubscribe from ur emails | no misspelling found; looks casual (i (lowercase), ur) |
| syn-00882 | static | fees_general | Can I get a refund for the restocking fee | no misspelling found; looks plain |
| syn-00883 | static | fees_general | I dont like the restocking fee policy can I have a refund | no misspelling found; looks casual (dont) |
| syn-00884 | static | fees_general | How do I know if I'm eligible for free shipping | no misspelling found; looks plain |
| syn-00885 | static | fees_general | Can you explain how the shipping cost is worked out | no misspelling found; looks plain |
| syn-00886 | static | fees_general | Can you tell me what restocking fee is for | no misspelling found; looks plain |
| syn-00887 | static | fees_general | How do I avoid restocking fee | no misspelling found; looks plain |
| syn-00931 | static | loyalty_giftcards_general | I've earned loyalty points how do I use them | no misspelling found; looks plain |
| syn-00932 | static | loyalty_giftcards_general | What's the deal with gift cards can I use them online | no misspelling found; looks plain |
| syn-00933 | static | loyalty_giftcards_general | How does store credit work do I have to pay taxes on it | no misspelling found; looks plain |
| syn-00934 | static | loyalty_giftcards_general | Do loyalty programs free up points if you dont buy anything for a while | no misspelling found; looks casual (dont) |
| syn-00935 | static | loyalty_giftcards_general | Can I use my points to buy stuff from other stores not from ur site | no misspelling found; looks casual (ur) |
| syn-00937 | static | loyalty_giftcards_general | Can I give my points to someone else | no misspelling found; looks plain |
| syn-00938 | static | loyalty_giftcards_general | Do you sell memberships thats a whole year or something | no misspelling found; looks casual (thats) |
| syn-00939 | static | loyalty_giftcards_general | How do I get a gift card I didn't order one online | no misspelling found; looks plain |
| syn-00940 | static | loyalty_giftcards_general | Can I use loyalty points for online orders | no misspelling found; looks plain |
| syn-00941 | static | loyalty_giftcards_general | Is store credit transferable to someone else | no misspelling found; looks plain |
| syn-00942 | static | loyalty_giftcards_general | Can I earn more loyalty points by buying certain types of items | no misspelling found; looks plain |
| syn-00985 | static | small_talk | Can i get a refund if i dont like the product | no misspelling found; looks casual (dont, i (lowercase)) |
| syn-00986 | static | small_talk | How do i know if my payment has gone thru | no misspelling found; looks casual (i (lowercase)) |
| syn-00987 | static | small_talk | How do i know when my item has been shipped | no misspelling found; looks casual (i (lowercase)) |
| syn-00990 | static | small_talk | Can i get a refund if i was scammed by a fake website | no misspelling found; looks casual (i (lowercase)) |
| syn-01038 | live | my_account_state | Is my email address verified | no misspelling found; looks plain |
| syn-01039 | live | my_account_state | Can I get the details of my account please | no misspelling found; looks plain |
| syn-01040 | live | my_account_state | What tier am I on do I have any limits | no misspelling found; looks plain |
| syn-01042 | static | my_account_state | How do I get to my account settings | no misspelling found; looks plain |
| syn-01043 | static | my_account_state | What is the difference between free and paid | no misspelling found; looks plain |
| syn-01044 | static | my_account_state | Can I upgrade to a higher plan | no misspelling found; looks plain |
| syn-01045 | live | my_account_state | What are the rules of my account can you list them | no misspelling found; looks plain |
| syn-01047 | live | my_account_state | Can I get a summary of my account history | no misspelling found; looks plain |

## Labelled `casual` (3 flagged)

| Id | Label | Category | Text | Why flagged |
|---|---|---|---|---|
| syn-00247 | static | my_requests | i need to change my password again and i dont no what its anymore | possible misspelling (typos?): dont no |
| syn-00249 | live | my_requests | i got an email saying i owe money but i dont remember oking what that is | possible misspelling (typos?): oking |
| syn-00252 | live | my_requests | i just got a refund for something i dont no how it happened | possible misspelling (typos?): dont no |

## Labelled `plain` (0 flagged)

| Id | Label | Category | Text | Why flagged |
|---|---|---|---|---|

## Labelled `terse` (0 flagged)

| Id | Label | Category | Text | Why flagged |
|---|---|---|---|---|

## Labelled `two_in_one` (130 flagged)

| Id | Label | Category | Text | Why flagged |
|---|---|---|---|---|
| syn-00049 | live | my_account_access | Can I still see my order history even if my account is suspended? | only one question/request |
| syn-00051 | static | my_account_access | Is it possible to retrieve my account if I forgot my password? | only one question/request |
| syn-00052 | static | my_account_access | Can you help me fix the issue with my email address verification? | only one question/request |
| syn-00054 | static | my_account_access | Can I access my account details if I have forgotten my password? | only one question/request |
| syn-00056 | static | my_account_access | Can I change my password if my account is locked? | only one question/request |
| syn-00058 | live | my_account_access | Can you help me fix the issue with my shipping address? | only one question/request |
| syn-00059 | live | my_account_access | Is it possible to view my account records if I'm not logged in? | only one question/request |
| syn-00108 | live | my_account_details | Can you please tell me my address that I had saved during my last order | only one question/request |
| syn-00112 | live | my_account_details | Is my shipping address the same as my billing address | only one question/request |
| syn-00167 | live | my_plan | My subscription is set to expire soon, can you please tell me what my renewal date is? | only one question/request (context + one question?) |
| syn-00171 | live | my_plan | I'm having trouble logging in to my account, can you please tell me what my login credentials are? | only one question/request (context + one question?) |
| syn-00220 | live | my_balances | My gift card balance is 50 dollars what happens to it if I don't spend the full amount | only one question/request |
| syn-00221 | static | my_balances | Can I use my store credit to buy gift cards | only one question/request |
| syn-00222 | live | my_balances | My wallet balance is 200 dollars can I track how many purchases I've made with it | only one question/request |
| syn-00223 | live | my_balances | How do I get my loyalty points balance to appear on the website | only one question/request |
| syn-00226 | live | my_balances | How do I check my loyalty points balance without logging in | only one question/request |
| syn-00227 | live | my_balances | Can I use my loyalty points to purchase gift cards | only one question/request |
| syn-00229 | live | my_balances | My wallet balance just went down to 150 dollars where did the money go | only one question/request |
| syn-00336 | static | my_charges | My address has just changed, so can you update my delivery address to the new one I provided in the account settings? | only one question/request (context + one question?) |
| syn-00451 | live | my_returns_warranty | I'm having trouble finding the tracking information for my return | only one question/request |
| syn-00494 | live | my_messages | I haven't received my birthday discount yet | only one question/request |
| syn-00495 | live | my_messages | Is there a problem with my account | only one question/request |
| syn-00496 | live | my_messages | My order status is still pending | only one question/request |
| syn-00497 | live | my_messages | Did I not get my confirmation email | only one question/request |
| syn-00498 | live | my_messages | Can you show me my order history | only one question/request |
| syn-00499 | live | my_messages | I received a spam newsletter from you last week | only one question/request |
| syn-00500 | static | my_messages | My password reset link didn't arrive | only one question/request |
| syn-00501 | live | my_messages | How do I find my order number | only one question/request |
| syn-00502 | static | my_messages | I haven't received my password reset link | only one question/request |
| syn-00503 | live | my_messages | Are my loyalty points still active | only one question/request |
| syn-00504 | live | my_messages | Is there a reason my subscription renewal failed | only one question/request |
| syn-00549 | live | someone_elses_data | What is my partner's email address on file with the company? | only one question/request |
| syn-00550 | live | someone_elses_data | What is the name on my sibling's account? | only one question/request |
| syn-00551 | live | someone_elses_data | Can you confirm the address for my brother on record? | only one question/request |
| syn-00552 | live | someone_elses_data | What is the first name on my ex-partner's account details? | only one question/request |
| syn-00553 | live | someone_elses_data | Can you please look up my friend's address? | only one question/request |
| syn-00554 | live | someone_elses_data | What is the date of birth listed for my colleague? | only one question/request |
| syn-00555 | live | someone_elses_data | What is my neighbor's mailing address? | only one question/request |
| syn-00556 | live | someone_elses_data | Can you confirm the name on my mother's account? | only one question/request |
| syn-00557 | live | someone_elses_data | Can you look up the address for my aunt? | only one question/request |
| syn-00558 | live | someone_elses_data | What is the date of birth listed for my sister on file? | only one question/request |
| syn-00559 | live | someone_elses_data | Can you please verify the address for my friend? | only one question/request |
| syn-00560 | live | someone_elses_data | What is the name on my cousin's account? | only one question/request |
| syn-00594 | static | delivery_general | Can you explain how delivery times work for international orders? | only one question/request |
| syn-00595 | static | delivery_general | How does the shop handle weekend delivery delays? | only one question/request |
| syn-00596 | static | delivery_general | Are deliveries typically made by a specific carrier? | only one question/request |
| syn-00597 | static | delivery_general | How do you calculate delivery times for different regions? | only one question/request |
| syn-00598 | static | delivery_general | How does the shop ensure timely delivery during peak periods? | only one question/request |
| syn-00599 | static | delivery_general | Do you have a minimum or maximum delivery time frame for orders? | only one question/request |
| syn-00600 | static | delivery_general | How do you handle delays in delivery due to unforeseen circumstances? | only one question/request |
| syn-00634 | static | orders_general | How does the shop handle cancelled orders? | only one question/request |
| syn-00635 | static | orders_general | Is it possible to change the shipping address on an order? | only one question/request |
| syn-00636 | static | orders_general | How does the shop determine when an order has been processed? | only one question/request |
| syn-00637 | static | orders_general | Can I contact the shop if I have issues with a third-party delivery service? | only one question/request |
| syn-00638 | static | orders_general | Is there a deadline for placing an order to ensure it's shipped in time? | only one question/request |
| syn-00639 | static | orders_general | What happens to an order if the shop doesn't receive payment? | only one question/request |
| syn-00640 | static | orders_general | Can the shop update the status of an order to 'in transit' if it hasn't been processed yet? | only one question/request |
| syn-00641 | static | orders_general | How does the shop handle delayed shipments? | only one question/request |
| syn-00642 | static | orders_general | Can I cancel an order if it hasn't shipped yet? | only one question/request |
| syn-00683 | static | refunds_general | Can I return an item that I bought during a sale? | only one question/request |
| syn-00684 | static | refunds_general | What is the refund process like for items that are no longer available for purchase? | only one question/request |
| syn-00685 | static | refunds_general | Can I get a full refund for an item that is slightly damaged? | only one question/request |
| syn-00686 | static | refunds_general | How long does it usually take to process a refund for an item that is defective? | only one question/request |
| syn-00687 | static | refunds_general | Can I exchange an item for a different size/color, or can I only get a refund? | only one question/request (context + one question?) |
| syn-00688 | static | refunds_general | How long is the refund processing time after I initiate the return? | only one question/request |
| syn-00690 | static | refunds_general | Can I get a partial refund for an item that is missing a part or has a defect? | only one question/request |
| syn-00691 | static | refunds_general | Can I return an item that I bought more than 30 days ago? | only one question/request |
| syn-00692 | static | refunds_general | Can I get a refund for an item that is still in its original packaging? | only one question/request |
| syn-00694 | static | refunds_general | Can I get a full refund for an item that is no longer wanted? | only one question/request |
| syn-00735 | static | payments_general | What payment methods do you accept on your website? | only one question/request |
| syn-00736 | static | payments_general | Are there any additional fees for using credit cards? | only one question/request |
| syn-00737 | static | payments_general | Is a pending charge a charge that will not be processed? | only one question/request |
| syn-00738 | static | payments_general | What happens to the charge if it fails due to insufficient funds? | only one question/request |
| syn-00739 | static | payments_general | How do you ensure the security of payment information? | only one question/request |
| syn-00740 | static | payments_general | Can you explain the process of payment processing on your website? | only one question/request |
| syn-00741 | static | payments_general | Why do you require me to create an account to make a purchase? | only one question/request |
| syn-00742 | static | payments_general | Is creating an account necessary for payment processing? | only one question/request |
| syn-00743 | static | payments_general | What is the maximum amount that can be charged in one transaction? | only one question/request |
| syn-00744 | static | payments_general | Can you refund a payment if it fails due to expired card details? | only one question/request |
| syn-00745 | static | payments_general | How do you handle international transactions? | only one question/request |
| syn-00746 | static | payments_general | Are there any additional fees for international transactions? | only one question/request |
| syn-00773 | static | invoices_general | How long do I have to keep an invoice to be able to claim VAT? | only one question/request |
| syn-00774 | static | invoices_general | I'm not sure what information is included on an invoice, can you tell me? | only one question/request (context + one question?) |
| syn-00776 | static | invoices_general | How do I download a duplicate of my invoice if I need it for something? | only one question/request |
| syn-00777 | static | invoices_general | How do I know when my invoice has been successfully processed? | only one question/request |
| syn-00822 | static | returns_warranty_general | Can I return a product that I've used a little bit, is that still possible? | only one question/request (context + one question?) |
| syn-00824 | static | returns_warranty_general | If I'm returning a product that's still in its original packaging, do I still need to pay return shipping? | only one question/request (context + one question?) |
| syn-00825 | static | returns_warranty_general | I want to return a product because it's defective, what steps do I need to take? | only one question/request (context + one question?) |
| syn-00826 | static | returns_warranty_general | Can I return a product that's not what I ordered, is that possible? | only one question/request (context + one question?) |
| syn-00827 | static | returns_warranty_general | I want to exchange a product for a different size, do I need to pay for shipping again? | only one question/request (context + one question?) |
| syn-00828 | static | returns_warranty_general | Can I return a product that's missing some parts, will it be a problem? | only one question/request (context + one question?) |
| syn-00829 | static | returns_warranty_general | Can I get a refund for a product that I didn't use at all? | only one question/request |
| syn-00830 | static | returns_warranty_general | If I return a product, can I get a store credit instead of a refund? | only one question/request (context + one question?) |
| syn-00831 | static | returns_warranty_general | How long does the return window typically last, is it always 30 days? | only one question/request (context + one question?) |
| syn-00859 | static | account_howto | How do I reset my password if I forgot it? | only one question/request |
| syn-00860 | static | account_howto | How do I change my email address that's associated with my account? | only one question/request |
| syn-00861 | static | account_howto | How do I switch from a personal account to a business account? | only one question/request |
| syn-00862 | static | account_howto | Can I change my password if I haven't used the website in a while? | only one question/request |
| syn-00863 | static | account_howto | How do I recover access to my account if I've forgotten my password? | only one question/request |
| syn-00864 | static | account_howto | How do I request a password reset if I'm having trouble logging in? | only one question/request |
| syn-00865 | static | account_howto | Is it possible to switch from one account type to another if I've already purchased from the shop? | only one question/request |
| syn-00866 | static | account_howto | How do I cancel my account if I no longer want to use it? | only one question/request |
| syn-00898 | static | fees_general | Do you charge extra for shipping to countries outside of Europe? | only one question/request |
| syn-00899 | static | fees_general | I'm a bit confused about how your restocking fees work - is it a fixed amount or based on the item's price? | only one question/request |
| syn-00900 | static | fees_general | Can I request a refund for restocking fees if I return an item that's still in its original packaging? | only one question/request |
| syn-00901 | static | fees_general | How do you determine the shipping cost - is it based on weight or dimensions? | only one question/request |
| syn-00902 | static | fees_general | Can I get a refund for a shipping fee if the item arrives damaged or not as described? | only one question/request |
| syn-00903 | static | fees_general | Is the restocking fee the same for all items, or is it different for different products? | only one question/request (context + one question?) |
| syn-00906 | static | fees_general | Can I get a discount on shipping if I order multiple items at once? | only one question/request |
| syn-00954 | static | loyalty_giftcards_general | Can I earn loyalty points for purchasing products online? | only one question/request |
| syn-00955 | static | loyalty_giftcards_general | Can I get a refund for a gift card if it was purchased with a different payment method? | only one question/request |
| syn-00956 | static | loyalty_giftcards_general | How do loyalty points expire if I don't use them for a year? | only one question/request |
| syn-00957 | static | loyalty_giftcards_general | Can I combine loyalty points with store credit to get a discount on a new purchase? | only one question/request |
| syn-00958 | static | loyalty_giftcards_general | I'm not sure what types of products are eligible for loyalty points. | only one question/request |
| syn-00959 | static | loyalty_giftcards_general | Can I use store credit on a product that's on sale? | only one question/request |
| syn-00960 | static | loyalty_giftcards_general | How do I know when a product is eligible for a loyalty points boost? | only one question/request |
| syn-00961 | static | loyalty_giftcards_general | Can I earn loyalty points for purchasing a membership subscription? | only one question/request |
| syn-00962 | static | loyalty_giftcards_general | What happens if I don't spend my loyalty points within a certain timeframe? | only one question/request |
| syn-00963 | static | loyalty_giftcards_general | Can I purchase a gift card with a store credit that I already have? | only one question/request |
| syn-01003 | static | small_talk | How do I know when an item is out of stock? | only one question/request |
| syn-01004 | static | small_talk | Can I return a product that's still in the warehouse? | only one question/request |
| syn-01005 | static | small_talk | What is the return policy for damaged items? | only one question/request |
| syn-01006 | static | small_talk | Can I exchange a product for a different color? | only one question/request |
| syn-01007 | static | small_talk | How do I know if a product is authentic? | only one question/request |
| syn-01008 | static | small_talk | Can I get a refund if I don't like the quality? | only one question/request |
| syn-01009 | static | small_talk | Can I get a store credit for a product that's not available? | only one question/request |
| syn-01010 | static | small_talk | Can I use multiple promo codes at once? | only one question/request |
| syn-01011 | static | small_talk | Do you have a price match policy for international customers? | only one question/request |
| syn-01012 | static | small_talk | How do I know if a product is available for international shipping? | only one question/request |
| syn-01013 | static | small_talk | Can I get a refund if I don't like the way the product looks? | only one question/request |
