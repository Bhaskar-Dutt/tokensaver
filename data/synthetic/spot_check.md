# Spot-check: synthetic live-data queries

Written by `make data-live-synthetic` (add-live-data-bypass, task 7.3). For the reviewer: first every
static query that sounds personal (a first-person word within three words of an account noun; from a
question frame such as "how do I" or "can I" to the end of its sentence, first-person words are ignored),
then a stratified random sample of 5 queries per category (seed 42). Flags
change nothing. Static queries matching a personal pattern were already dropped (see the data card).

## Flagged static queries (84)

| Id | Category | Style | Text |
|---|---|---|---|
| syn-00001 | my_account_access | plain | I forgot my password and I don't have access to my account. |
| syn-00005 | my_account_access | plain | I can't log in to my account and I need help. |
| syn-00009 | my_account_access | plain | My account password is incorrect and I don't know how to reset it. |
| syn-00010 | my_account_access | plain | I have forgotten my password and I'm having trouble recovering it. |
| syn-00016 | my_account_access | casual | my password isnt working and i keep gettin an error message about a verification pending thing |
| syn-00019 | my_account_access | casual | my password has changed and i dont remember what it is anymore |
| syn-00022 | my_account_access | casual | i just signed up for an account but now i cant sign in and im gettin an error about a verification issue |
| syn-00024 | my_account_access | casual | i need help i cant access my account and i cant contact you through email |
| syn-00026 | my_account_access | typos | I had to reset my password and its not worikng |
| syn-00028 | my_account_access | typos | My email adress is verifed but i cant signin |
| syn-00029 | my_account_access | typos | I forgot my password and i cant reset it |
| syn-00030 | my_account_access | typos | My password is to long to submit |
| syn-00035 | my_account_access | typos | I got a email to verif my account info but i cant signin |
| syn-00038 | my_account_access | terse | I forgot my password |
| syn-00048 | my_account_access | two_in_one | I forgot my password and I'm having trouble signing in. |
| syn-00051 | my_account_access | two_in_one | Is it possible to retrieve my account if I forgot my password? |
| syn-00052 | my_account_access | two_in_one | Can you help me fix the issue with my email address verification? |
| syn-00060 | my_account_details | plain | I forgot my password and can't log in to my account. |
| syn-00070 | my_account_details | plain | I need to update my address and can't find it in my account. |
| syn-00075 | my_account_details | casual | i just tried to sign in but i forgot my password what do i need to do to reset it |
| syn-00077 | my_account_details | casual | i'm trying to save my payment details but the app keeps asking me to log in |
| syn-00082 | my_account_details | casual | i'm having trouble with my password reset and need help with the verification process |
| syn-00084 | my_account_details | typos | I forgot my password for my account |
| syn-00086 | my_account_details | typos | I just moved I need to update my address |
| syn-00088 | my_account_details | typos | I cant log in I dont rember my password |
| syn-00106 | my_account_details | two_in_one | I forgot my password and I'm having trouble logging in |
| syn-00127 | my_plan | casual | i need to change my plan what's the difference between free and premium |
| syn-00135 | my_plan | casual | i forgot my password and i don't have my birthdate what do i do |
| syn-00148 | my_plan | typos | I need to update my profile but I dont know my password |
| syn-00230 | my_requests | plain | I'd like to update my address on my account so I can receive my package at my new location. |
| syn-00235 | my_requests | plain | Can you please update my shipping address on my account? |
| syn-00236 | my_requests | plain | I'm experiencing issues with my account login and I need help recovering my password. |
| syn-00238 | my_requests | plain | I need to change my country of origin on my account. |
| syn-00247 | my_requests | casual | i need to change my password again and i dont no what its anymore |
| syn-00251 | my_requests | casual | i want to change my delivery location what are the options |
| syn-00266 | my_requests | terse | Forgot password help me. |
| syn-00281 | my_requests | two_in_one | I need to update my shipping address but I forgot my password |
| syn-00336 | my_charges | two_in_one | My address has just changed, so can you update my delivery address to the new one I provided in the account settings? |
| syn-00350 | my_order_details | plain | I need to update my delivery address on my account. |
| syn-00454 | my_messages | plain | I was supposed to get a password reset email but I never got it. |
| syn-00455 | my_messages | plain | I forgot my password and I'm having trouble logging in. |
| syn-00459 | my_messages | plain | I recently moved and I need to update my address. |
| syn-00461 | my_messages | plain | I'm having trouble logging into my account after changing my password. |
| syn-00466 | my_messages | casual | can u help me get my password reset email i never got it |
| syn-00469 | my_messages | casual | i forgot my password and cant log in my account |
| syn-00473 | my_messages | casual | i forgot my password and my account says my password cant be reset because i dont have 2fa enabled |
| syn-00475 | my_messages | casual | my password reset link expired and i dont know why |
| syn-00477 | my_messages | typos | Can u pls help me with a new password i cant log in to my acct |
| syn-00481 | my_messages | typos | I cant access my account info because the link sent to me didnt work |
| syn-00486 | my_messages | typos | i forgot my password and cant get a reset code emailed to me |
| syn-00487 | my_messages | typos | i signed up but didnt recieve the verification email like i did yrs ago |
| syn-00500 | my_messages | two_in_one | My password reset link didn't arrive |
| syn-00502 | my_messages | two_in_one | I haven't received my password reset link |
| syn-00575 | delivery_general | casual | what's the best way to contact you if i have delivery issues |
| syn-00613 | orders_general | casual | what if i miss the delivery time |
| syn-00648 | refunds_general | plain | How long does it take to process a refund after I request one? |
| syn-00688 | refunds_general | two_in_one | How long is the refund processing time after I initiate the return? |
| syn-00695 | payments_general | plain | Can you tell me which payment methods you accept on your website? |
| syn-00706 | payments_general | casual | can you tell me what payment methods you take on the site |
| syn-00755 | invoices_general | casual | my friend bought something from you can you tell me what an invoice is and what it shows |
| syn-00781 | returns_warranty_general | plain | If I return an item, will I get a full refund, or only a partial one? |
| syn-00784 | returns_warranty_general | plain | If I return an item that is defective, will you replace it with a new one or give a full refund? |
| syn-00796 | returns_warranty_general | casual | if i need to return something what do i do first |
| syn-00801 | returns_warranty_general | typos | i want to return an item that has been 2 months old can i still return it? |
| syn-00804 | returns_warranty_general | typos | what happens if i return an item that is still in its original packaging? |
| syn-00808 | returns_warranty_general | typos | what if i want to return an item but the shop doesn't have it in stock? |
| syn-00825 | returns_warranty_general | two_in_one | I want to return a product because it's defective, what steps do I need to take? |
| syn-00830 | returns_warranty_general | two_in_one | If I return a product, can I get a store credit instead of a refund? |
| syn-00833 | account_howto | plain | I forgot my password, how do I reset it? |
| syn-00841 | account_howto | casual | i forgot my password how do i reset it |
| syn-00846 | account_howto | typos | I forgot my password whats the password reset process |
| syn-00849 | account_howto | terse | Forgot my password help |
| syn-00851 | account_howto | terse | Change my email address now |
| syn-00855 | account_howto | terse | What if I forgot password |
| syn-00857 | account_howto | terse | Can't recall my password help |
| syn-00867 | fees_general | plain | I'm trying to return an item and I see that there is a shipping fee for the return, how does this work? |
| syn-00909 | loyalty_giftcards_general | plain | How do loyalty points expire if I don't use them within a certain time frame? |
| syn-00927 | loyalty_giftcards_general | casual | do loyalty points expire if i dont use them |
| syn-00931 | loyalty_giftcards_general | typos | I've earned loyalty points how do I use them |
| syn-00956 | loyalty_giftcards_general | two_in_one | How do loyalty points expire if I don't use them for a year? |
| syn-00962 | loyalty_giftcards_general | two_in_one | What happens if I don't spend my loyalty points within a certain timeframe? |
| syn-00965 | small_talk | plain | Can you help me with the return policy? |
| syn-01033 | my_account_state | casual | i saw another customer with the same membership tier as me do they get any more features |
| syn-01036 | my_account_state | casual | i just lost access to my account password cant i just get a reset link instead |

## Sample: 5 per category (105)

| Id | Label | Category | Style | Text |
|---|---|---|---|---|
| syn-00006 | live | my_account_access | plain | My account has been disabled and I don't know why. |
| syn-00014 | live | my_account_access | casual | i just tried to reset my password and i got a message sayin my account is suspended can u help me |
| syn-00072 | live | my_account_details | casual | i just signed up and can't remember my username can you help me find it in my account? |
| syn-00079 | live | my_account_details | casual | i just made a purchase but the confirmation email is missing can you help me with that? |
| syn-00104 | live | my_account_details | terse | Can I cancel payment? |
| syn-00108 | live | my_account_details | two_in_one | Can you please tell me my address that I had saved during my last order |
| syn-00109 | live | my_account_details | two_in_one | Did I also have a username saved for me |
| syn-01022 | live | my_account_state | plain | I'm getting an error message saying my account is suspended but I don't know why. |
| syn-01029 | live | my_account_state | casual | i was trying to make a purchase but the price was higher than my plan allows what plan do i have |
| syn-01040 | live | my_account_state | typos | What tier am I on do I have any limits |
| syn-01041 | live | my_account_state | typos | Is my account on hold can you activite it |
| syn-00172 | live | my_balances | plain | I have 500 loyalty points that I earned last year and I'd like to know how many I have left. |
| syn-00177 | live | my_balances | plain | Can you please tell me how many gift cards I have and their balances? |
| syn-00185 | live | my_balances | casual | i'm trying to use my loyalty points to get a discount but i cant see how many im left with |
| syn-00206 | live | my_balances | typos | I'm trying to use my store credit but its sayin I dont have enough |
| syn-00216 | live | my_balances | terse | Balance shows incorrect amount |
| syn-00287 | live | my_charges | plain | I received a charge for $20.00 that I don't recognize. |
| syn-00292 | live | my_charges | plain | I was charged for a purchase that I did not make. |
| syn-00300 | live | my_charges | casual | i got a hold on my payment and i dont know why |
| syn-00306 | live | my_charges | casual | my card says i have money in it but the charge isnt showing up |
| syn-00320 | live | my_charges | typos | I got a charge on my card thats not from this website |
| syn-00465 | live | my_messages | casual | i didn't get my newsletter anymore i unsubscribed like 2 weeks ago |
| syn-00472 | live | my_messages | casual | i got a new email address but it wasnt added to my account yet |
| syn-00494 | live | my_messages | two_in_one | I haven't received my birthday discount yet |
| syn-00496 | live | my_messages | two_in_one | My order status is still pending |
| syn-00355 | live | my_order_details | casual | i just placed an order on your site yesterday and i still dont see my confirmation email in my inbox |
| syn-00362 | live | my_order_details | casual | i sent my parcel to the correct address but the parcel arrived to my mates house is that a problem with your delivery service |
| syn-00384 | live | my_order_details | terse | Delivery date range please |
| syn-00386 | live | my_order_details | terse | Personal delivery details now |
| syn-00390 | live | my_order_details | two_in_one | I ordered a phone case and a watch but there was only one item in the parcel which one did I order the watch or the case did I pay extra for expedited shipping |
| syn-00114 | live | my_plan | plain | I have a subscription that expires in a week, what will happen to my service then? |
| syn-00119 | live | my_plan | plain | Can you tell me if my subscription is still active or was it cancelled recently? |
| syn-00158 | live | my_plan | terse | Trial start date |
| syn-00243 | live | my_requests | casual | can i delete my account please i no longer need it |
| syn-00260 | live | my_requests | typos | I dont like the product i got and i need a refund |
| syn-00264 | live | my_requests | typos | I was charged twice for the same thing |
| syn-00395 | live | my_returns_warranty | plain | I haven't received my return yet after 10 days, what's the status of my order? |
| syn-00400 | live | my_returns_warranty | plain | I need to return an item that was damaged during shipping, what can I do about it? |
| syn-00408 | live | my_returns_warranty | casual | i forgot my order details i just wanna check if its still possible to return it |
| syn-00429 | live | my_returns_warranty | terse | Order number |
| syn-00439 | live | my_returns_warranty | terse | Warranty service still valid |
| syn-00510 | live | someone_elses_data | plain | I'm trying to order a gift for my friend's birthday, can you please tell me if she's still living at the address listed? |
| syn-00518 | live | someone_elses_data | casual | i need to see my dad's address to send a gift to him |
| syn-00524 | live | someone_elses_data | casual | my aunt's package says its mine on the delivery note but thats not true |
| syn-00536 | live | someone_elses_data | typos | My sister just got somethin but didnt recieve |
| syn-00537 | live | someone_elses_data | typos | I need to know my brother in laws date of birth |
| syn-00841 | static | account_howto | casual | i forgot my password how do i reset it |
| syn-00848 | static | account_howto | typos | How do i unsubscribe from ur emails |
| syn-00852 | static | account_howto | terse | How to change email? |
| syn-00859 | static | account_howto | two_in_one | How do I reset my password if I forgot it? |
| syn-00860 | static | account_howto | two_in_one | How do I change my email address that's associated with my account? |
| syn-00565 | static | delivery_general | plain | How long does it take to deliver to rural areas? |
| syn-00576 | static | delivery_general | casual | do you guys have any discounts for expedited delivery |
| syn-00577 | static | delivery_general | casual | can i get a refund if my package is lost in transit |
| syn-00580 | static | delivery_general | typos | Why do deliveries get delayed all the time |
| syn-00587 | static | delivery_general | terse | Is international delivery available? |
| syn-00871 | static | fees_general | plain | Can you tell me if the restocking fee is always charged and can't be avoided? |
| syn-00875 | static | fees_general | casual | i just wanted to ask, how do u work out the shipping cost for me? |
| syn-00880 | static | fees_general | casual | i just want to know, can i get a refund for the restocking fee if i return the item? |
| syn-00891 | static | fees_general | terse | Do you charge restocking |
| syn-00892 | static | fees_general | terse | Are shipping fees always added |
| syn-00755 | static | invoices_general | casual | my friend bought something from you can you tell me what an invoice is and what it shows |
| syn-00762 | static | invoices_general | typos | What does the invoice show exactly? |
| syn-00764 | static | invoices_general | typos | How long do I need to keep the invoice? |
| syn-00770 | static | invoices_general | terse | How often are invoices sent? |
| syn-00774 | static | invoices_general | two_in_one | I'm not sure what information is included on an invoice, can you tell me? |
| syn-00913 | static | loyalty_giftcards_general | plain | Can I use loyalty points to get discounts on future orders? |
| syn-00921 | static | loyalty_giftcards_general | casual | can i use loyalty points to get store credit |
| syn-00928 | static | loyalty_giftcards_general | casual | if so for how long |
| syn-00940 | static | loyalty_giftcards_general | typos | Can I use loyalty points for online orders |
| syn-00941 | static | loyalty_giftcards_general | typos | Is store credit transferable to someone else |
| syn-00001 | static | my_account_access | plain | I forgot my password and I don't have access to my account. |
| syn-00035 | static | my_account_access | typos | I got a email to verif my account info but i cant signin |
| syn-00046 | static | my_account_access | terse | Verification code not sent |
| syn-01033 | static | my_account_state | casual | i saw another customer with the same membership tier as me do they get any more features |
| syn-00500 | static | my_messages | two_in_one | My password reset link didn't arrive |
| syn-00127 | static | my_plan | casual | i need to change my plan what's the difference between free and premium |
| syn-00148 | static | my_plan | typos | I need to update my profile but I dont know my password |
| syn-00230 | static | my_requests | plain | I'd like to update my address on my account so I can receive my package at my new location. |
| syn-00235 | static | my_requests | plain | Can you please update my shipping address on my account? |
| syn-00605 | static | orders_general | plain | What is the procedure for reporting a damaged or missing parcel? |
| syn-00609 | static | orders_general | casual | how long does it take to get my stuff |
| syn-00614 | static | orders_general | casual | can i get a refund if i'm not happy |
| syn-00626 | static | orders_general | terse | How do I cancel order |
| syn-00627 | static | orders_general | terse | What does pending mean |
| syn-00707 | static | payments_general | casual | do you guys take paypal |
| syn-00714 | static | payments_general | casual | do you have any additional security measures to keep customers safe |
| syn-00736 | static | payments_general | two_in_one | Are there any additional fees for using credit cards? |
| syn-00738 | static | payments_general | two_in_one | What happens to the charge if it fails due to insufficient funds? |
| syn-00742 | static | payments_general | two_in_one | Is creating an account necessary for payment processing? |
| syn-00656 | static | refunds_general | casual | can i still get the sale price for the item i bought before |
| syn-00660 | static | refunds_general | casual | can i get a refund for the sale item or just a store credit |
| syn-00675 | static | refunds_general | terse | Can I return sale items? |
| syn-00684 | static | refunds_general | two_in_one | What is the refund process like for items that are no longer available for purchase? |
| syn-00690 | static | refunds_general | two_in_one | Can I get a partial refund for an item that is missing a part or has a defect? |
| syn-00783 | static | returns_warranty_general | plain | Can I return an item that is damaged due to normal wear and tear? |
| syn-00791 | static | returns_warranty_general | casual | do i need to pay for return shipping or does it come back free |
| syn-00797 | static | returns_warranty_general | casual | do you offer any type of warranty or guarantee |
| syn-00809 | static | returns_warranty_general | typos | can i get a replacement item instead of a refund if the shop doesn't have it? |
| syn-00810 | static | returns_warranty_general | terse | Can I return something? |
| syn-00989 | static | small_talk | typos | Do u have any coupons or promo codes avaliable |
| syn-00991 | static | small_talk | typos | How do i no if a product is availiable in the store |
| syn-00992 | static | small_talk | typos | Can u tell me more about the diffrent types of fabric |
| syn-01006 | static | small_talk | two_in_one | Can I exchange a product for a different color? |
| syn-01009 | static | small_talk | two_in_one | Can I get a store credit for a product that's not available? |
