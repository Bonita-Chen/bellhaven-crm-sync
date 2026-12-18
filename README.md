# Bellhaven CRM Sync

When a facility changes hands, Sales needs the new operator’s account. Billing still needs the old account to collect unpaid invoices. This app compares Bellhaven Senior Living’s website with the CRM and puts proposed changes in a daily review queue. **A reviewer approves each change before the app writes to the CRM.**

[Try the demo](#try-the-demo) · [Read my writeup](WRITEUP.md) · [Inspect the matching rules](TECHNICAL_GUIDE.md#matching-facilities) · [Daily schedule](schedule/crontab.txt)

![The synthetic review queue with 28 proposals, sorted by business risk. The first card explains why Norwalk needs a new account.](docs/demo-queue.png)

## Try the demo

**No CRM token required.** The blue **DEMO MODE** banner means approvals affect only the local practice CRM. The first launch builds 28 proposals from synthetic data. You’ll need Python 3.9+ and internet access to install dependencies.

**On a Mac**, download and unzip the project, then double-click `Start Demo.command`. The browser opens automatically. Use `Stop Dashboard.command` when finished. [Mac startup help](STARTUP_GUIDE.md)

<details>
<summary>Start from a terminal on macOS or Linux</summary>

Run these commands from the folder containing `app.py`.

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
BELLHAVEN_MODE=demo .venv/bin/python app.py
```

Open <http://127.0.0.1:5051> and keep the terminal open. Press Ctrl+C to stop.

</details>

<details>
<summary>Start from Windows PowerShell</summary>

Run these commands from the folder containing `app.py`.

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
$env:BELLHAVEN_MODE = "demo"
.\.venv\Scripts\python.exe app.py
```

Open <http://127.0.0.1:5051> and keep PowerShell open. Press Ctrl+C to stop.

</details>

## Walk through one decision

1. **Find Norwalk.** Save a reviewer name in the header. In **Review queue**, click **#3** beside **Bellhaven of Norwalk**. The name and street match, so match confidence is high. Moving the old account could put $7,400 in unpaid invoices under the wrong parent, so business risk is also high.
2. **Check the proposed change of ownership (CHOW).** In **Before → after**, Sales gets a new account under Bellhaven. The old account stays with Summit Lane Health and keeps its $96,000 revenue history and $7,400 balance. Only its link to the new account changes.
3. **Approve in Demo.** For this exercise, assume Bellhaven’s ownership has been confirmed. Check the two confirmations and click **Approve & write to CRM** once. In **Decisions & runs**, look for two verified steps. Open the account IDs to compare the records. [See the verified result](docs/demo-verified.png)
4. **Run it again.** Go back to **Review queue** and click **Run pipeline now**. On a fresh demo with only Norwalk approved, expect **0 new proposals and 27 still pending**. The approved change stays closed.

**Reset Demo** restores the synthetic CRM and clears its review history. Restarting the app keeps your progress.

## For reviewers

- [Writeup](WRITEUP.md) explains the decisions I made, how I used AI and what I’d build next.
- [Technical guide](TECHNICAL_GUIDE.md) covers matching, billing protections, retries, daily scheduling and the 116 offline tests.
- [Assessment setup](TECHNICAL_GUIDE.md#assessment-setup) uses a separate database. In red **ASSESSMENT MODE**, approvals change Clipboard’s assessment CRM.
