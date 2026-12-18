# Startup guide (Mac)

You won't need to type any Terminal commands. Everything below is double-clicking files in the
`bellhaven-sync` folder.

| File | What it does |
|---|---|
| **Start Demo.command** | Opens the dashboard with **synthetic practice data**. Safe: it can never change Clipboard's CRM. |
| **Start Assessment.command** | Opens the dashboard connected to **Clipboard's assessment CRM**. In this mode, Approve makes real changes. |
| **Stop Dashboard.command** | Stops the dashboard (both modes). It changes no data. |

## First time only

1. **Open the folder in Finder** (`Documents › bellhaven-sync`).
2. **Double-click `Start Demo.command`.** A Terminal window opens and prints what it is doing.
   - It needs internet the first time: it creates a private Python environment and installs three packages, which
     takes about a minute.
   - If macOS asks *"Terminal would like to access files in your Documents folder"*, click **Allow**.
   - If macOS says the file *"cannot be opened"* or comes from an *"unidentified developer"*: right-click the file,
     choose **Open**, then click **Open** again. You only have to do this once per file.
   - If it says *"you do not have appropriate access privileges"*, the file has lost its "can run" setting. Open
     Terminal once and paste:
     `chmod +x ~/Documents/bellhaven-sync/*.command ~/Documents/bellhaven-sync/scripts/*.sh`
3. Your browser opens **http://127.0.0.1:5051** with a **blue DEMO MODE** banner. The first Demo launch builds
   the practice queue automatically.
4. You can close the Terminal window. The dashboard keeps running.

## Everyday use

- **Start:** double-click `Start Demo.command` or `Start Assessment.command`. If that mode is already running, the
  launcher just opens it again. It never starts a second copy.
- **Stop:** double-click `Stop Dashboard.command`.
- **Restart:** Stop, then Start.
- **Reset the practice data:** click **Reset Demo** in the blue banner. This only works in Demo mode. It restores
  the practice CRM and clears the practice review history; assessment data is not touched. Restarting Demo does
  **not** reset anything, so your practice progress is kept.

## Enter your name before reviewing

The dark header shows **"Enter your name to record decisions"** until you type your name and click **Save**. It then
shows **"Reviewing as …"**. Click **Change** to switch, for example when a colleague takes over the same computer.
Decisions are refused without a name. Each mode (Demo and Assessment) remembers its own name in this browser.
If you change the name in one tab, other open tabs are out of date: reload them before deciding (the app
refuses decisions from a page that showed a different name).

The name is recorded with each decision in the app's own history. It is never sent to the CRM. Names are
self-reported: in a production system they would come from a proper login.

## Which mode am I in?

| | Demo | Assessment |
|---|---|---|
| Banner | **blue** "DEMO MODE" | **red** "ASSESSMENT MODE" |
| Browser address | 127.0.0.1:**5051** | 127.0.0.1:**5050** |
| Browser tab title | starts with [DEMO] | starts with [ASSESSMENT] |
| What Approve changes | the local practice CRM only | Clipboard's assessment CRM |

The two modes keep separate review histories (`data/demo/` and `data/assessment/`). Both can run at the same time.

## What is safe to click

- **Never changes any CRM, never records a decision:** opening the dashboard, filters, sorting, expanding
  *Technical details*, opening a proposal's audit trail, *Edit proposal…*, and the preview page.
- **Recorded in this app only, no CRM change:** Reject, Refer for review, Return to review queue.
- **Reads the CRM, adds proposals to the queue, no CRM change:** *Run pipeline now*. In Assessment mode it asks you
  to confirm first.
- **Writes to the CRM:** *Approve & write to CRM* and *Approve revised change*. In Demo mode this means the
  practice CRM; in Assessment mode, Clipboard's.

Starting Assessment mode runs nothing on its own: no pipeline, no reset, no CRM changes. To build the real queue,
click **Run pipeline now** yourself.

## Assessment mode needs your API token (one-time setup)

Before the first Assessment launch, create a file named **`.env`** in the project folder with one line:
```
CRM_API_TOKEN=your-token-here
```
The easiest way is to copy `.env.example`, rename the copy to `.env`, and paste your token in. Demo mode never reads
this file. The file is excluded from GitHub. If it's missing, the Assessment launcher stops and says so.

## Recording the demo safely

Clipboard's CRM browser address contains your personal token. When you record:
- Capture the page content only: hide the browser's address bar and status bar (the hover link preview), and don't
  show the workspace link.
- Don't show `.env`, `logs/` or Terminal history.
- Watch the exported video before sharing it.

## If something goes wrong

The Terminal window shows a **PROBLEM** line, a **What to do** line, and the last lines of the log. To get help,
share those lines, or the whole log: `logs/server-demo.log` or `logs/server-assessment.log`.

| Message | Fix |
|---|---|
| Python 3.9 or newer was not found | Install Python from python.org (or Anaconda), then start again |
| Could not install the required packages | Check your internet connection and start again (first run only) |
| Port 5050/5051 is already used by another program | Double-click Stop Dashboard. If the message stays, another app is using that port; quit it |
| Port is running the dashboard in a different mode | Double-click Stop Dashboard, then start the mode you want |
| No API token found | Create the `.env` file described above |
| The dashboard stopped while starting | Share the log lines shown |
| The browser didn't open | Open the address shown in the Terminal window yourself |

## Interview-day checklist

1. Start Demo and Assessment once, a few minutes before the call.
2. Check the banner colour before every Approve, and that the header says "Reviewing as" with your name.
3. Practise in Demo, and use Reset Demo to start over.
4. Afterwards, double-click Stop Dashboard.
