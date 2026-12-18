# How Bellhaven CRM Sync works

[Demo walkthrough](README.md#walk-through-one-decision) · [Matching](#matching-facilities) · [Billing](#ownership-and-billing) · [Recovery](#verification-and-recovery) · [Daily runs](#daily-runs) · [Tests](#tests) · [Assessment setup](#assessment-setup)

The pipeline reads the facility directory and CRM, compares the records and stores proposals in SQLite. A reviewer can inspect the evidence, change a proposal, approve it, reject it or refer it to a team. Only the executor can send approved changes to the CRM.

## Matching facilities

The scraper follows the paginated directory and checks the homepage and About page for additional community links. The matcher compares each facility with current CRM accounts. It sets aside parent accounts, accounts already marked as duplicates and historical accounts linked to a successor.

| Evidence | How the app uses it |
| --- | --- |
| Numbered street address | Require the same house number, normalized street and state, plus either the same city or ZIP. |
| Two different numbered streets | Rule out the match, even if the names are similar. The reviewer can inspect close alternatives. |
| Missing street or PO box | Require the same city, state and ZIP, plus either a matching phone or a name similarity score of at least 0.85. |
| Several candidates | Rank the candidates, show the alternatives and ask the reviewer to confirm the match. |
| No match | Propose a new account under Bellhaven. The reviewer must first check for an existing record. |

When several records match, the app first looks for candidates it can safely move or retain. It sets aside old accounts protected by the billing rule when another eligible candidate exists. It then prefers revenue history, an existing Bellhaven parent, a matching administrator, phone and name, in that order. Account ID breaks any remaining tie. **A tie can still require investigation.** The reviewer can refer the case but cannot select a different retained account in the UI.

A listing can support a facility match without establishing the right billing address or the legal owner. Phone differences help reviewers judge a match. The app does not automatically update an existing account’s phone just because it differs from the website. New accounts use the first mapped care offering.

## Ownership and billing

For a facility under the wrong parent, the proposed action depends on lifetime revenue and outstanding receivables.

| CRM evidence | Proposed action |
| --- | --- |
| Both amounts are valid and at least one is zero | Move the existing account to the confirmed parent. Flag a positive balance with zero revenue for Billing. |
| Both amounts are positive | Follow the change of ownership (CHOW) procedure. Create or reuse a current account and set only `chow_current_account` on the old account. |
| Either amount is missing, negative, nonnumeric or nonfinite | Pause the transfer and propose **Needs Review**. The account cannot be moved, linked or retired on that evidence. |

**Existing successors.** Creating a second current account would split the facility’s contacts and activity. If a matching current account already exists under the intended parent, the app can link to it. Immediately before a create, the executor checks the approved parent, street and ZIP. One candidate must pass verification before reuse. Several candidates stop execution.

**Duplicates.** A confirmed duplicate can be marked Inactive and linked through `duplicate_of_account`. The retained account must already be current under the expected parent. Approve and verify any required parent change first. The app flags active contacts on the retiring account. Reassigning contacts remains a manual follow-up.

**Missing listings.** A single same-address candidate under another named parent can suggest a successor. The reviewer must confirm the current owner before approving a link or duplicate. A missing listing and shared address alone cannot establish who took over or when. With no candidate, several candidates or an unidentified parent, the app proposes **Needs Review**.

## Human review

| Action | Effect |
| --- | --- |
| **Approve** | Execute the displayed proposal after checking the live records and the reviewer’s confirmations. |
| **Edit proposal** | Require a reason, validate the changes and show a revised preview. Only approval of that revision can write to the CRM. |
| **Refer for review** | Record the team, reason and notes in the local **Escalated** queue. The reviewer handles any external communication separately. |
| **Reject** | Save the reason and remember the decision for future runs. The CRM stays unchanged. |
| **Return to review queue** | Reopen a supported referral. If a complete run no longer supports it, close the referral and retain its history. |

An approved **Needs Review** proposal changes the CRM account’s status. A referral changes only the app’s review history.

The editor can adjust permitted names, phone numbers, care types and notes, omit individual correction fields or select an allowed resolution. Address corrections can be omitted but cannot be retyped. The server checks the original assumptions, rebuilds the proposed operations and enforces the same billing rules. Reviewers cannot edit IDs, parents, billing amounts or relationship links directly. A CHOW proposal can be referred or rejected if evidence is missing.

The header saves a self-reported name separately for each mode in the browser. The event log keeps the reviewer’s name at the time of each action. Switching names leaves earlier events intact. Changing reviewers in another tab requires refreshing the original page before deciding. A production deployment would need authenticated users and access controls.

## Verification and recovery

The app checks the proposal version and claims it in one database operation. This guards against stale approvals and double clicks. It rereads relevant CRM fields, checks both sides of a proposed link and rechecks the billing rule before writing. An existing relationship link cannot be overwritten.

After a write, the executor retrieves the CRM record and compares the saved fields with the approved values and protected fields. It skips verbatim comparison of free-text notes because the CRM may reformat them. A successful API response alone cannot mark the step verified.

![The Demo history shows one approval with two verified steps, a new account and a link on the previous account.](docs/demo-verified.png)

| What happened | What to do |
| --- | --- |
| The write returned successfully but the read timed out | Use **Verify again** when offered. It reads the saved record without repeating the write. |
| The saved value differs from the approved value | Open the CRM record and investigate. A recheck alone cannot correct the value. |
| A new account exists but its link is unconfirmed | Check the recorded ID. **Resume** reuses that account, verifies it again and may write the missing link. |
| A live record changed after review | Refresh the evidence and review the current proposal before acting. |

An unresolved partial CHOW blocks competing proposals for the old account. If the new record is missing a field, correct it and then resume. A stale final step leaves the account ID in the audit log for manual reconciliation. The app has no automatic rollback. A failed attempt with no completed writes stays eligible for retry only while the latest run supports the same change.

## Daily runs

The [cron example](schedule/crontab.txt) runs at **06:17 local time** once installed on the machine hosting the review database. Replace the example path with the project directory. The repository includes the configuration only. Each scheduled run reads the CRM and updates the local queue. It cannot approve proposals.

- Open issues get fresh evidence. The same issue does not produce two open cards.
- The app remembers rejected and overridden changes by account, field, previous value and proposed value. If a reviewer rejected A → B and someone changes the CRM to C, the app can propose C → B.
- Independent field corrections can be filtered individually. Creates, parent changes, CHOW and duplicates stay together as complete proposals.
- An incomplete CRM listing aborts the run. Website absence checks require an error-free scrape and at least the greater of 10 facilities or 80% of the previous accepted count, rounded down. An incomplete scrape suspends absence-based decisions and preserves other pending work. A rejected count never lowers the baseline. After confirming a genuine reduction, an operator can pass `--accept-new-baseline` to the pipeline.
- Each run saves input snapshots in the active mode’s local data folder. Keep snapshots and logs private.

The [GitHub Actions example](schedule/daily-sync.github-actions.yml) uses a separate cached database. It cannot see decisions in a local dashboard. A hosted deployment would need shared storage for the scheduler and reviewers.

## Tests

Run the following from the project root after installing the dependencies. These commands use the macOS or Linux virtual environment from the [demo setup](README.md#try-the-demo).

```bash
.venv/bin/python -m pytest -q
.venv/bin/python scripts/check_public_repo.py
```

The 116 public tests run offline. The 74 [synthetic tests](tests/test_synthetic.py) cover matching, decisions, recovery and mode isolation. Two independent regression suites add [22 tests](tests/test_independent_review.py) and [20 tests](tests/test_bellhaven_round2.py). The [test fixture](tests/conftest.py) supplies a reviewer name for ordinary test sessions. Identity tests exercise the missing-name case.

The publication check scans for common token, workspace URL and CRM ID patterns. Keep `.env`, `data/`, `logs/` and private snapshot tests out of the repository.

## Assessment setup

**The red ASSESSMENT MODE banner means approved changes and some retries can modify Clipboard’s assessment CRM.** Use the [local demo](README.md#try-the-demo) for practice.

| | Demo | Assessment |
| --- | --- | --- |
| Website and CRM | Synthetic local files | Bellhaven website and assessment API |
| Dashboard | Blue, port 5051 | Red, port 5050 |
| Review database | `data/demo/state.db` | `data/assessment/state.db` |
| First launch | Creates the practice queue | Waits for a manual or scheduled run |
| Reset | Restores practice data and clears Demo history | Unavailable |

1. Install the dependencies using the demo setup. If the project has no `.env` file, copy `.env.example` to `.env`. Set `CRM_API_TOKEN` privately. Keep existing credentials intact.
2. On a Mac, open `Start Assessment.command`. From a macOS or Linux terminal, run `BELLHAVEN_MODE=assessment .venv/bin/python app.py` and open <http://127.0.0.1:5050>.
3. Check the red banner. Use **Run pipeline now** to read the website and CRM and prepare the queue. The equivalent standalone command is `BELLHAVEN_MODE=assessment .venv/bin/python -m bellhaven_sync.pipeline`.
4. Review the evidence before approving. The assessment CRM browser embeds a token in its URL. Keep the address bar and link previews out of recordings and screenshots.

## Code map

| Where to look | Responsibility |
| --- | --- |
| [App](app.py), [templates](templates/) and [review](bellhaven_sync/review.py) | Dashboard, evidence, checks, reviewer actions and previews |
| [Pipeline](bellhaven_sync/pipeline.py), [scraper](bellhaven_sync/scraper.py) and [CRM client](bellhaven_sync/crm.py) | Read both sources and build the review queue |
| [Normalization](bellhaven_sync/normalize.py) and [matching](bellhaven_sync/matcher.py) | Address comparison, candidate ranking and billing rules |
| [Storage](bellhaven_sync/store.py) and [execution](bellhaven_sync/executor.py) | Decision history, preconditions, writes and verification |
| [Configuration](bellhaven_sync/config.py), [demo](bellhaven_sync/demo.py) and [synthetic data](bellhaven_sync/demo_data/) | Mode isolation, sample CRM and reset |
