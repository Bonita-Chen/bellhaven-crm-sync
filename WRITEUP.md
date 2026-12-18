# Bellhaven CRM review

## Results

I compared Bellhaven’s community listings with the CRM. I corrected account details, linked confirmed duplicates and preserved billing history during ownership changes. I referred unresolved cases for follow-up.

## How I decided what to change

I matched facilities by street address, treating “Dr” and “Drive” as equivalent. I checked the state and either the city or ZIP code, then compared names, phone numbers and administrators. I considered both the strength of the match and the risk of approving the wrong change.

When two records described the same facility, I used the address and administrator to identify the current account. I marked the confirmed duplicate inactive and linked it to that account.

In another case, the phone number and administrator matched. I still rejected the address change. The website told me where the facility was, but it didn’t tell me where to send invoices. I kept the billing PO box.

When Bellhaven no longer listed a facility and two operators shared its address, I couldn’t tell who took over. I left the accounts unlinked and flagged the case for follow-up.

## How I protected billing history

I used Bellhaven’s listings as evidence of the current operator. Before changing the parent company, I checked lifetime revenue and outstanding receivables. If either amount is zero, the existing account can move to the new parent. Missing or invalid amounts put the transfer on hold.

When both amounts were positive, the app created a new account for Sales, then added a link to it on the old account. The original parent and unpaid balance stayed on the old account for Billing.

## How I used AI

I asked Claude to build the scraper, matching logic and review app. I wanted reviewers to see the evidence, edit proposals, refer uncertain cases and track who made each decision.

I asked ChatGPT to review the code and write 42 independent tests. One simulated a CRM that reported success without saving a new account’s ZIP code. Claude fixed the workflow so the app checks the new account before linking the old one to it.

## How I checked the results

After each write, the app retrieved the affected record from the CRM and verified the saved values.

I ran the pipeline again manually. No new proposals appeared. The rejected address change stayed closed, and the referrals stayed open. The [daily cron configuration](schedule/crontab.txt) uses the same review history.

## What I’d build next

Read-back verification confirms that the CRM saved the intended change, but it cannot tell whether the reviewer made the right decision.

I’d start with a way to correct mistakes. Reviewers could compare the original, approved and current values before approving a correction. This would help them avoid overwriting a colleague’s later edit. I’d keep both decisions on record and let reviewers reopen a rejection with new evidence.

When several proposals depend on which account to keep, I’d let reviewers refer the question once. The app would notify the person responsible and pause the affected changes until the team confirmed the account.

I’d add an ownership timeline showing when each transfer took effect and the evidence behind it. Sales could find the current account. Billing could trace older invoices and get a reminder to review the old account when its balance reaches zero.

I’d track why reviewers edit, reject or refer proposals and how long cases stay open. Using past cases involving PO boxes, I’d test whether separating billing and street addresses prevents unnecessary changes without missing valid corrections.
