"""Review app: see each proposed CRM change with its evidence, then approve, edit, refer or reject.

    python app.py          # then open http://127.0.0.1:5050

Only Approve (of a proposal or of a previewed override) writes to the CRM, via bellhaven_sync.executor.
Refer for Review, Reject and Return to queue are workflow actions inside this app; they never touch the CRM.

Mode (BELLHAVEN_MODE): demo (default) uses the synthetic data and a local file CRM in data/demo/;
assessment uses Clipboard's assessment CRM and data/assessment/. Use the Start *.command launchers.
"""
import json

from flask import Flask, flash, redirect, render_template, request, url_for

from bellhaven_sync import config, demo, review, store
from bellhaven_sync.crm import CRM
from bellhaven_sync.executor import ExecutionError, PreconditionUnmet, StaleProposal, check, execute
from bellhaven_sync.scraper import scrape

app = Flask(__name__)
app.secret_key = f"local-review-app-{config.MODE}"
app.config["CRM_FACTORY"] = demo.DemoCRM if config.IS_DEMO else CRM  # tests swap in a fake CRM
app.config["SCRAPE_FN"] = demo.demo_scrape if config.IS_DEMO else scrape

CATEGORY_ORDER = [
    "Wrong parent → CHOW (billing SOP)", "CHOW link (billing SOP)", "Billing data unclear", "Wrong parent → re-parent",
    "New facility", "Duplicate record", "No longer on website", "Outdated name", "Field correction",
    "Name formatting", "Reviewer override",
]
REJECT_REASONS = ["Different facility (wrong match)", "Wrong record kept as survivor", "Evidence insufficient",
                  "Change not needed (cosmetic)", "Conflicts with billing rule", "Other (see note)"]
TEAMS = ["Billing", "Sales Operations", "Account Management", "Data Operations"]
ESCALATION_REASONS = ["Ownership unclear", "Billing / financial question", "Facility identity unclear",
                      "Needs local market knowledge", "Data quality issue", "Other (see notes)"]
FIELDS = [("name", "name"), ("street", "billing_street"), ("city", "billing_city"), ("state", "billing_state"),
          ("zip", "billing_zip"), ("phone", "phone")]
STATUS_ORDER = ["pending", "escalated", "approved", "rejected", "overridden", "partial", "failed", "stale",
                "executing", "superseded"]


def db():
    return store.connect()


def get_crm():
    factory = app.config["CRM_FACTORY"]
    if config.IS_DEMO and factory is CRM:  # hard stop: demo can never talk to the assessment CRM
        raise RuntimeError("Demo mode cannot use the assessment CRM.")
    return factory()


def hydrate(row):
    p = dict(row)
    for k in ("payload", "evidence", "result", "edits", "confirmations"):
        p[k] = json.loads(p[k]) if p.get(k) else ({} if k in ("payload", "evidence") else None)
    return p


def decorate(con, p):
    p["explain"] = review.explain(p)
    p["conf"], p["conf_why"] = review.confidence(p)
    p["risk"], p["risk_why"] = review.risk(p)
    p["check"] = review.checklist(p)
    p["esc"] = store.open_escalation(con, p["id"]) if p.get("id") else None
    p["blocking"] = review.blocking_failures(p)
    p["recovery"] = review.recovery(p)
    p["can_edit"] = bool(review.override_form(p)["fields"] or review.override_form(p)["resolutions"]
                         or review.override_form(p)["notes"])
    return p


def cat_key(c):
    return CATEGORY_ORDER.index(c) if c in CATEGORY_ORDER else 99


# ---------- reviewer identity (self-reported; production would use authenticated accounts) ----------------

REVIEWER_MAX = 60


def reviewer_cookie():
    return f"bh_reviewer_{config.MODE}"  # Demo and Assessment each remember their own reviewer


def current_reviewer():
    """The name this browser entered in the header, or None. Kept in a local cookie, never sent to the CRM."""
    return " ".join((request.cookies.get(reviewer_cookie()) or "").split())[:REVIEWER_MAX] or None


def _who(strict=True):
    """Reviewer for a decision, or None (after saying why): nothing is then recorded or written.
    Every decision form carries the name shown on that page (reviewer_seen). If another tab has since switched this
    browser's reviewer, the page is stale and the decision is refused, so nobody is credited with a review they
    didn't see. Pages always send it; strict=False (Refer, Reject, Return, which never write to the CRM) also
    accepts a request that omits it."""
    name = current_reviewer()
    if not name:
        flash("Enter your name at the top of the page before recording a decision. Nothing was recorded or written.",
              "err")
        return None
    seen = request.form.get("reviewer_seen")
    if seen is None and not strict:
        return name
    seen = " ".join((seen or "").split())
    if seen != name:
        flash(f"This page was opened as {seen or 'no reviewer'}, but this browser's reviewer is now {name}. The page "
              "has been reloaded: review it again before deciding. Nothing was recorded or written.", "err")
        return None
    return name


def _header_back():
    """Where Save in the header returns to: always a page that can be opened with GET (never a POST-only preview)."""
    pid = (request.view_args or {}).get("pid")
    if request.method == "GET":
        return request.full_path.rstrip("?")
    if pid is not None and request.endpoint in ("preview", "approve_override"):
        return url_for("edit", pid=pid)
    return url_for("detail", pid=pid) if pid is not None else url_for("queue")


@app.post("/reviewer")
def set_reviewer():
    target = request.form.get("back") or ""
    if not target.startswith("/") or target.startswith("//") or "\\" in target:  # local GET pages only
        target = url_for("queue")
    name = " ".join((request.form.get("reviewer") or "").split())
    if not 2 <= len(name) <= REVIEWER_MAX:
        flash(f"Enter your name (2–{REVIEWER_MAX} characters).", "err")
        return redirect(target)
    resp = redirect(target)
    resp.set_cookie(reviewer_cookie(), name, max_age=365 * 24 * 3600, httponly=True, samesite="Lax")
    flash(f"Reviewing as {name}. Decisions recorded from now on carry this name; earlier ones keep theirs.", "ok")
    if target.split("?")[0].endswith("/edit"):
        flash("Any edit you had not previewed yet wasn't kept: enter it again and preview it. Nothing was recorded.",
              "err")
    return resp


ACTION_LABELS = {"approved": "approved", "retried": "retried", "rejected": "rejected", "referred": "referred",
                 "returned_to_queue": "returned to queue", "closed_obsolete": "closed (no longer supported)",
                 "overridden": "edited (override)", "created_by_override": "approved the edit"}


def event_view(e):
    """One audit-trail row: who did it, and whether it was a human decision or an automated event."""
    data = json.loads(e["data"] or "{}")
    if e["actor"] == store.PIPELINE_ACTOR:
        return dict(e, data=data, by="Pipeline (automated)", human=False)
    if e["actor"] == store.SYSTEM_ACTOR or e["event"] in store.SYSTEM_EVENTS:
        t = data.pop("triggered_by", None)
        return dict(e, data=data, by="System" + (f", after {t}'s decision" if t else ""), human=False)
    name = data.pop("reviewer", None)
    return dict(e, data=data, by=name or "Reviewer (name not recorded)", human=True)


def reviewed_by(con, ids):
    """proposal id -> [(reviewer, action), ...] in order: every human decision, so a referral by one person and an
    approval by another both show."""
    out = {}
    if not ids:
        return out
    rows = con.execute(f"SELECT * FROM events WHERE proposal_id IN ({','.join('?' * len(ids))}) ORDER BY id", ids)
    for r in rows:
        v = event_view(r)
        if v["human"] and r["event"] in ACTION_LABELS:
            action = ACTION_LABELS[r["event"]] + (f" to {v['data']['team']}" if r["event"] == "referred" else "")
            out.setdefault(r["proposal_id"], []).append((v["by"], action))
    return out


@app.context_processor
def helpers():
    return {"MODE": config.MODE, "IS_DEMO": config.IS_DEMO, "crm_url": config.crm_browser_url, "FIELDS": FIELDS, "money": review.money, "label": review.label,
            "reviewer": current_reviewer(), "REVIEWER_MAX": REVIEWER_MAX, "header_back": _header_back(),
            "TIPS": review.TIPS, "short_parent": review.short_parent, "REJECT_REASONS": REJECT_REASONS,
            "TEAMS": TEAMS, "ESCALATION_REASONS": ESCALATION_REASONS}


def progress(con):
    counts = store.status_counts(con)
    reviewable = sum(n for s, n in counts.items() if s not in ("superseded",)) - counts.get("overridden", 0)
    done = counts.get("approved", 0) + counts.get("rejected", 0)
    return {"counts": {s: counts.get(s, 0) for s in STATUS_ORDER if counts.get(s)}, "reviewable": reviewable,
            "done": done, "pct": round(100 * done / reviewable) if reviewable else 0}


def back():
    return redirect(request.form.get("back") or request.referrer or url_for("queue"))


# ---------- pages ---------------------------------------------------------------------

@app.route("/")
def queue():
    con = db()
    show = request.args.get("show", "pending")
    statuses = {"pending": ("pending",), "escalated": ("escalated",)}.get(show, ("failed", "partial", "stale"))
    rows = [decorate(con, hydrate(r)) for r in con.execute(
        f"SELECT * FROM proposals WHERE status IN ({','.join('?' * len(statuses))}) ORDER BY id", statuses)]
    cat, team, sort = request.args.get("cat"), request.args.get("team"), request.args.get("sort", "risk")
    counts = {}
    for p in rows:
        counts[p["category"]] = counts.get(p["category"], 0) + 1
    if cat:
        rows = [p for p in rows if p["category"] == cat]
    if team:
        rows = [p for p in rows if p["esc"] and p["esc"]["team"] == team]
    if sort == "risk":
        rows.sort(key=lambda p: (-review.LEVEL[p["risk"]], cat_key(p["category"]), p["id"]))
    else:
        rows.sort(key=lambda p: (cat_key(p["category"]), p["id"]))
    last_run = con.execute("SELECT * FROM runs WHERE finished_at IS NOT NULL ORDER BY id DESC LIMIT 1").fetchone()
    return render_template("queue.html", proposals=rows, counts=sorted(counts.items(), key=lambda kv: cat_key(kv[0])),
                           total=sum(counts.values()), last_run=last_run, cat=cat, team=team, show=show, sort=sort,
                           prog=progress(con))


@app.route("/p/<int:pid>")
def detail(pid):
    con = db()
    row = store.get(con, pid)
    if row is None:
        flash("No such proposal.", "err")
        return redirect(url_for("queue"))
    p = decorate(con, hydrate(row))
    family = [hydrate(r) for r in con.execute(
        "SELECT * FROM proposals WHERE id=? OR parent_proposal_id=? OR id=? ORDER BY id",
        (pid, pid, p.get("parent_proposal_id") or -1))]
    escs = con.execute("SELECT * FROM escalations WHERE proposal_id=? ORDER BY id", (pid,)).fetchall()
    evs = [event_view(e) for e in store.events(con, pid)]
    decided = con.execute("SELECT * FROM decision_units WHERE proposal_id=? ORDER BY id", (pid,)).fetchall()
    return render_template("detail.html", p=p, family=family, escs=escs, evs=evs, decided=decided, prog=progress(con))


@app.route("/history")
def history():
    con = db()
    status = request.args.get("status")
    q, args = "SELECT * FROM proposals WHERE status NOT IN ('pending','escalated')", []
    if status:
        q, args = "SELECT * FROM proposals WHERE status=?", [status]
    rows = [hydrate(r) for r in con.execute(q + " ORDER BY decided_at DESC, id DESC", args)]
    runs = con.execute("SELECT * FROM runs ORDER BY id DESC LIMIT 20").fetchall()
    return render_template("history.html", proposals=rows, runs=runs, status=status, prog=progress(con),
                           who=reviewed_by(con, [r["id"] for r in rows]))


@app.post("/run")
def run_pipeline():
    from bellhaven_sync.pipeline import run
    try:
        res = run(verbose=False, crm=get_crm(), scrape_fn=app.config["SCRAPE_FN"])
        flash(f"Pipeline run #{res['run_id']}: {res['inserted']} new, {res['known']} already open/known, "
              f"{res['suppressed']} hidden by past decisions, {res['superseded']} superseded.", "ok")
    except Exception as exc:
        flash(f"Pipeline failed, nothing queued: {exc}", "err")
    return redirect(url_for("queue"))


@app.route("/health")
def health():
    """Used by the launchers to tell this app (and its mode) apart from anything else on the port."""
    return {"app": "bellhaven-sync", "mode": config.MODE}


# ---------- demo-only pages ---------------------------------------------------------------

def _demo_only():
    if not config.IS_DEMO:
        flash("That page exists only in Demo mode.", "err")
        return redirect(url_for("queue"))
    return None


@app.post("/demo/reset")
def demo_reset():
    if (stop := _demo_only()) is not None:
        return stop
    res = demo.reset()
    flash(f"Demo reset: synthetic CRM restored, demo review history cleared, {res['inserted']} proposals queued.", "ok")
    return redirect(url_for("queue"))


@app.route("/demo/crm")
@app.route("/demo/crm/<aid>")
def demo_crm(aid=None):
    """Read-only view of the local demo CRM (stands in for Clipboard's CRM browser)."""
    if (stop := _demo_only()) is not None:
        return stop
    crm = get_crm()
    if aid:
        try:
            a = crm.get_account(aid)
        except Exception:
            flash(f"No demo CRM account {aid}.", "err")
            return redirect(url_for("demo_crm"))
        people = [c for c in crm.list_contacts() if c["account_id"] == aid]
        return render_template("demo_record.html", title=a["name"], rec=a, people=people, accounts=None,
                               prog=progress(db()))
    accounts = sorted(crm.list_accounts(), key=lambda a: (a.get("updated_at") or "", a["account_id"]), reverse=True)
    return render_template("demo_record.html", title="Demo CRM accounts", rec=None, people=None, accounts=accounts,
                           prog=progress(db()))


@app.route("/demo/communities/<slug>")
def demo_site(slug):
    """The demo 'website' page for one community."""
    if (stop := _demo_only()) is not None:
        return stop
    site = next((s for s in demo.load_seed("website.json") if s["slug"] == f"/communities/{slug}"), None)
    if site is None:
        flash("No such demo community.", "err")
        return redirect(url_for("queue"))
    return render_template("demo_record.html", title=site["name"] + " (demo website)", rec=site, people=None,
                           accounts=None, prog=progress(db()))


# ---------- decisions -------------------------------------------------------------------

def _confirmations(p, form):
    human = review.checklist(p)["human"]
    missing = [lbl for key, lbl in human if not form.get(f"confirm__{key}")]
    return missing, {key: lbl for key, lbl in human}


STALE_PAGE = ("This proposal changed, or was already decided, after your page loaded. Nothing was written. "
              "Reload the page and review the current version.")


def _execute(con, p, note, confirmations, crm, was, resume=None, reviewer=None):
    """Shared write path for approvals, overrides and retries. Caller has already claimed the proposal.
    Every outcome keeps the log of steps completed by earlier attempts (e.g. a CHOW's new account ID), so a retry
    can never forget a write and repeat it."""
    pid = p["id"]
    prior = list(resume or [])
    prior_wrote = any(e.get("account_id") and (e.get("status") or e.get("skipped")) for e in prior)

    def close_referral(outcome):
        if was == "escalated":
            store.close_escalation(con, pid, outcome)

    def kept(error, new_log=()):
        steps = {x.get("step") for x in prior}
        return {"error": error, "log": prior + [e for e in new_log if e.get("step") not in steps]}
    try:
        log = execute(p["payload"], crm=crm, resume=resume)
    except PreconditionUnmet as exc:  # nothing written now; the proposal stays open until its prerequisite is met
        if was == "executing":  # a new override child has no earlier state to return to
            store.set_status(con, pid, "partial" if prior_wrote else "failed", note, kept(str(exc)),
                             confirmations=confirmations)
        else:
            store.release(con, pid, was)  # back to pending / escalated / failed / partial; stored log untouched
        store.log_event(con, pid, "blocked", actor=store.SYSTEM_ACTOR, triggered_by=reviewer, error=str(exc))
        flash(f"{exc} Nothing was written.", "err")
        return False
    except StaleProposal as exc:
        store.set_status(con, pid, "stale", note, kept(str(exc)), confirmations=confirmations)
        store.log_event(con, pid, "execution_stale", actor=store.SYSTEM_ACTOR, triggered_by=reviewer, error=str(exc))
        close_referral("approval attempted: CRM had changed (stale)")
        flash(f"Not written: the CRM changed since this was prepared. Run the pipeline to re-evaluate. ({exc})", "err")
        return False
    except ExecutionError as exc:
        status = "partial" if (exc.wrote_something or prior_wrote) else "failed"
        result = dict(kept(str(exc), exc.log), failure=exc.failure)
        log = result["log"]
        store.set_status(con, pid, status, note, result, confirmations=confirmations)
        store.log_event(con, pid, f"execution_{status}", actor=store.SYSTEM_ACTOR, triggered_by=reviewer,
                        error=str(exc), log=exc.log)
        close_referral(f"approval attempted: {status}")
        flash(f"{status.upper()}: {exc}. Completed steps are logged; Retry resumes from them.", "err")
        return False
    except Exception as exc:
        status = "partial" if prior_wrote else "failed"
        store.set_status(con, pid, status, note, kept(str(exc)), confirmations=confirmations)
        store.log_event(con, pid, f"execution_{status}", actor=store.SYSTEM_ACTOR, triggered_by=reviewer,
                        error=str(exc))
        close_referral(f"approval attempted: {status}")
        flash(f"{status.upper()}: {exc}. Nothing new was written; completed steps stay logged.", "err")
        return False
    store.set_status(con, pid, "approved", note, {"log": log}, confirmations=confirmations)
    store.log_event(con, pid, "executed", actor=store.SYSTEM_ACTOR, triggered_by=reviewer, log=log)
    close_referral("approved by reviewer")
    if p.get("origin") == "override" and p.get("parent_proposal_id"):  # remember the reviewer's final decision
        parent = hydrate(store.get(con, p["parent_proposal_id"]))
        units = review.override_ledger_units({"actions": parent["payload"]["actions"], "subject": parent["subject"]},
                                             log, crm)
        store.record_units(con, parent["id"], units, "overridden")
    ids = sorted({e["account_id"] for e in log if e.get("account_id")})
    flash(f"Approved, written and verified by read-back: {p['title']} → {', '.join(ids)}", "ok")
    return True


@app.post("/p/<int:pid>/approve")
def approve(pid):
    con = db()
    row = store.get(con, pid)
    if row is None:
        return back()
    p = hydrate(row)
    who = _who()
    if not who:
        return back()
    version = request.form.get("version")
    if not version:
        flash("This page is out of date. Reload it and review the current version. Nothing was written.", "err")
        return back()
    if row["obsolete"]:
        flash("The latest run no longer supports this change, so it can't be approved or retried. Its history is "
              "kept. Nothing was written.", "err")
        return back()
    blocking = review.blocking_failures(p)
    if blocking:
        flash("Approval is disabled by a failed check: " + "; ".join(blocking) + ". Refer it or reject it.", "err")
        return back()
    missing, conf = _confirmations(p, request.form)
    if missing:
        flash("Tick the human confirmations first: " + "; ".join(missing), "err")
        return back()
    was = p["status"]
    resume = (p.get("result") or {}).get("log") if was in ("partial", "failed") else None
    if not store.claim(con, pid, version=version, actionable=True):
        flash(STALE_PAGE, "err")
        return back()
    note = request.form.get("note") or None
    store.log_event(con, pid, "retried" if was in ("partial", "failed") else "approved", reviewer=who, from_status=was,
                    confirmations=list(conf), note=note, version=version)
    _execute(con, p, note, conf, get_crm(), was, resume, reviewer=who)
    return back()


@app.post("/p/<int:pid>/reject")
def reject(pid):
    con = db()
    row = store.get(con, pid)
    reason = request.form.get("reason")
    if row is None:
        return back()
    if not reason:
        flash("Pick a rejection reason first.", "err")
        return back()
    who = _who(strict=False)
    if not who:
        return back()
    was = row["status"]
    version = request.form.get("version") or None  # pages always send it; when present it must match
    if not store.claim(con, pid, to_status="rejected", from_statuses=("pending", "escalated"), version=version):
        flash(STALE_PAGE if version else "That proposal is no longer open.", "err")
        return back()
    p = hydrate(row)
    note = request.form.get("note") or None
    store.set_status(con, pid, "rejected", note, reject_reason=reason)
    store.record_units(con, pid, store.units({"actions": p["payload"]["actions"], "subject": p["subject"]}), "rejected")
    store.log_event(con, pid, "rejected", reviewer=who, from_status=was, reason=reason, note=note)
    if was == "escalated":
        store.close_escalation(con, pid, f"rejected: {reason}")
    flash(f"Rejected ({reason}). These exact field changes won't be proposed again; new evidence will be. "
          f"No CRM change.", "ok")
    return back()


@app.post("/p/<int:pid>/refer")
def refer(pid):
    con = db()
    team, reason = request.form.get("team"), request.form.get("esc_reason")
    if not team or not reason:
        flash("Pick a team and an escalation reason.", "err")
        return back()
    who = _who(strict=False)
    if not who:
        return back()
    if store.escalate(con, pid, team, reason, request.form.get("esc_notes") or "",
                      version=request.form.get("version") or None, reviewer=who):
        flash(f"Referred to {team} ({reason}). Nothing was written to the CRM; find it under Escalated.", "ok")
    else:
        flash("Only pending proposals can be referred (or the page was out of date: reload it).", "err")
    return back()


@app.post("/p/<int:pid>/return")
def return_to_queue(pid):
    con = db()
    who = _who(strict=False)
    if not who:
        return back()
    if store.return_to_queue(con, pid, request.form.get("note") or "", reviewer=who):
        flash("Returned to the review queue (or closed, if no longer supported). No CRM change.", "ok")
    else:
        flash("That proposal is not escalated.", "err")
    return back()


# ---------- reviewer override ------------------------------------------------------------

def _open_proposal(con, pid):
    row = store.get(con, pid)
    if row is None or row["status"] not in ("pending", "escalated") or row["obsolete"]:
        return None
    return decorate(con, hydrate(row))


def _preview_page(con, p, revised, edits, form, error=None):
    if error:
        flash(error, "err")
    r = decorate(con, dict(revised, id=None, origin="override",
                           payload={"actions": revised["actions"], "plan": revised["plan"]}))
    return render_template("preview.html", p=p, r=r, edits=edits, form=form,
                           phash=review.preview_hash(revised), prog=progress(con))


@app.route("/p/<int:pid>/edit")
def edit(pid):
    con = db()
    p = _open_proposal(con, pid)
    if p is None:
        flash("Only open proposals can be edited.", "err")
        return redirect(url_for("queue"))
    return render_template("edit.html", p=p, opt=review.override_form(p), form={}, errors=[], prog=progress(con))


@app.post("/p/<int:pid>/preview")
def preview(pid):
    con = db()
    p = _open_proposal(con, pid)
    if p is None:
        flash("Only open proposals can be edited.", "err")
        return redirect(url_for("queue"))
    if request.form.get("version") != p["version"]:
        return render_template("edit.html", p=p, opt=review.override_form(p), form={}, prog=progress(con),
                               errors=["This proposal was refreshed by a newer run after you opened the editor. "
                                       "Review the current version below."])
    if not _who():
        return render_template("edit.html", p=p, opt=review.override_form(p), form=request.form, prog=progress(con),
                               errors=["Check the reviewer name at the top of the page and review this proposal "
                                       "again, then preview: an edit is a recorded decision."])
    revised, edits, errors = review.build_override(p, request.form, get_crm())
    if errors:
        return render_template("edit.html", p=p, opt=review.override_form(p), form=request.form, errors=errors,
                               prog=progress(con))
    return _preview_page(con, p, revised, edits, request.form)


@app.get("/p/<int:pid>/preview")
@app.get("/p/<int:pid>/override")
def edit_again(pid):
    """A preview can't be reopened by URL (it is built from the submitted form): go back to the editor."""
    return redirect(url_for("edit", pid=pid))


@app.post("/p/<int:pid>/override")
def approve_override(pid):
    con = db()
    p = _open_proposal(con, pid)
    if p is None:
        flash("Only open proposals can be overridden.", "err")
        return redirect(url_for("queue"))
    who = _who()
    if not who:
        return redirect(url_for("edit", pid=pid))
    crm = get_crm()
    revised, edits, errors = review.build_override(p, request.form, crm)  # rebuilt server-side, never trusted
    if errors:
        return render_template("edit.html", p=p, opt=review.override_form(p), form=request.form, errors=errors,
                               prog=progress(con))
    if request.form.get("version") != p["version"]:
        flash(STALE_PAGE, "err")
        return redirect(url_for("queue"))
    if review.preview_hash(revised) != request.form.get("phash"):
        return _preview_page(con, p, revised, edits, request.form,
                             "The CRM changed since your preview. Check the updated preview before approving.")
    child_view = dict(revised, origin="override", payload={"actions": revised["actions"], "plan": revised["plan"]})
    blocking = review.blocking_failures(child_view)
    if blocking:
        return _preview_page(con, p, revised, edits, request.form,
                             "Approval is disabled by a failed check: " + "; ".join(blocking))
    missing, conf = _confirmations(child_view, request.form)
    if missing:
        return _preview_page(con, p, revised, edits, request.form,
                             "Tick the human confirmations first: " + "; ".join(missing))
    try:  # same pre-write checks as a normal approval, before anything is claimed or recorded
        check({"actions": revised["actions"], "target_parent_id": revised.get("target_parent_id")}, crm)
    except (StaleProposal, PreconditionUnmet) as exc:
        return _preview_page(con, p, revised, edits, request.form, f"{exc} Nothing was written.")
    was = p["status"]
    if not store.claim(con, pid, to_status="overridden", from_statuses=("pending", "escalated"),
                       version=request.form.get("version"), actionable=True):
        flash(STALE_PAGE, "err")
        return redirect(url_for("queue"))
    reason = revised["evidence"]["override_reason"]
    child_id = store.insert_override(con, store.get(con, pid), revised, reason, edits)
    store.set_status(con, pid, "overridden", reviewer_note=f"Replaced by override #{child_id}")
    store.log_event(con, pid, "overridden", reviewer=who, from_status=was, child=child_id, reason=reason, edits=edits)
    store.log_event(con, child_id, "created_by_override", reviewer=who, parent=pid, reason=reason, edits=edits,
                    confirmations=list(conf))
    if was == "escalated":
        store.close_escalation(con, pid, f"resolved by reviewer override #{child_id}")
    child = hydrate(store.get(con, child_id))
    _execute(con, child, request.form.get("note") or None, conf, crm, "executing", reviewer=who)
    return redirect(url_for("detail", pid=child_id))


if __name__ == "__main__":
    print(f"bellhaven-sync review app · mode: {config.MODE} · data: {config.DATA_DIR}")
    if config.IS_DEMO and demo.ensure_initialized(verbose=True):  # first demo launch only; never in assessment
        print("Demo data initialized and demo review queue generated.")
    if not config.IS_DEMO:
        print("Assessment mode: nothing is run or written on startup.")
    app.run(host="127.0.0.1", port=config.PORT, debug=False)
