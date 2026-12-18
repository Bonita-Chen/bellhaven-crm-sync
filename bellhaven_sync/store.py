"""SQLite state: proposals, reviewer decisions, escalations and an audit event log.

Three separate kinds of "status" exist in this system. Keep them apart:
  * Reviewer decision   what a person did: approve, reject, edit (override), refer.
  * Review status       this app's internal workflow state of a proposal (column `status` below).
  * CRM account status  the account's own field in the CRM (Active / Inactive / Needs Review).
    It changes ONLY when an approved proposal writes it.

Review statuses
    pending     waiting for review
    escalated   referred to another team; still open, nothing written to the CRM. If a later complete run no
                longer supports it, it is marked obsolete: kept for the team, but it can no longer be approved
    executing   claimed by an approval in progress (blocks double-clicks)
    approved    written to the CRM and verified by read-back
    partial     some writes succeeded, then something failed (retry resumes safely)
    failed      nothing was written (API error); can be retried
    stale       CRM changed before writing; nothing written; the next run re-evaluates
    rejected    reviewer said no
    overridden  reviewer replaced it with an edited version (see parent_proposal_id on the child)
    superseded  the latest run no longer generates it

Decision binding
  * Every proposal row has a `version` (hash of exactly what it would write). Pages carry it; Approve and
    overrides only proceed if the version still matches, checked in the same UPDATE that claims the row.
    A refreshed proposal therefore cannot be approved from a page that showed the older content.

Rerun rules
  * One open item (pending or escalated) per issue_key. Seeing the issue again refreshes that item.
  * Only a complete run (every page scraped, count within range) supersedes pending items or marks escalations
    obsolete. An incomplete run never removes or invalidates existing work.
  * Rejections and overrides are remembered per field in `decision_units`:
    (record, field, from value, to value). A new run hides a field change only if that exact
    change was already decided. So "rejected A→B" does not hide "C→B" (the CRM changed), and a
    new website value is always surfaced.
"""
import hashlib
import json
import sqlite3
from datetime import datetime, timezone

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT, finished_at TEXT,
    sites INTEGER, accounts INTEGER, scrape_errors INTEGER, clean_matches INTEGER,
    generated INTEGER, inserted INTEGER, already_known INTEGER, superseded INTEGER, suppressed INTEGER,
    off_website_enabled INTEGER, message TEXT
);
CREATE TABLE IF NOT EXISTS proposals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    fingerprint TEXT NOT NULL,
    issue_key TEXT NOT NULL,
    run_id INTEGER, created_at TEXT, updated_at TEXT,
    kind TEXT, category TEXT, subject TEXT, title TEXT,
    payload TEXT,                 -- actions + plan (JSON)
    evidence TEXT,                -- JSON
    status TEXT NOT NULL DEFAULT 'pending',
    origin TEXT NOT NULL DEFAULT 'system',   -- system | override
    parent_proposal_id INTEGER,              -- for overrides: the original recommendation
    override_reason TEXT, edits TEXT,        -- reviewer modifications (JSON)
    confirmations TEXT,                      -- human checklist items confirmed (JSON)
    decided_at TEXT, reviewer_note TEXT, reject_reason TEXT,
    evidence_changed INTEGER NOT NULL DEFAULT 0,
    version TEXT,                            -- hash of the payload; binds a reviewer's page to this exact content
    obsolete INTEGER NOT NULL DEFAULT 0,     -- escalated item no longer supported by the latest complete run
    result TEXT                              -- JSON log of API calls / errors
);
CREATE INDEX IF NOT EXISTS ix_p_status ON proposals(status);
CREATE INDEX IF NOT EXISTS ix_p_issue ON proposals(issue_key);
CREATE INDEX IF NOT EXISTS ix_p_fp ON proposals(fingerprint);
CREATE TABLE IF NOT EXISTS decision_units (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    proposal_id INTEGER, subject TEXT, field TEXT, from_value TEXT, to_value TEXT,
    decision TEXT, created_at TEXT
);
CREATE INDEX IF NOT EXISTS ix_du ON decision_units(subject, field, from_value, to_value);
CREATE TABLE IF NOT EXISTS escalations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    proposal_id INTEGER, team TEXT, reason TEXT, notes TEXT,
    state TEXT NOT NULL DEFAULT 'open',      -- open | closed
    created_at TEXT, closed_at TEXT, resolution TEXT
);
CREATE TABLE IF NOT EXISTS events (            -- append-only audit trail (also feeds future review analytics)
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    proposal_id INTEGER, at TEXT, event TEXT, actor TEXT, data TEXT
);
CREATE INDEX IF NOT EXISTS ix_ev ON events(proposal_id);
"""

OPEN = ("pending", "escalated")
EXECUTABLE = ("pending", "escalated", "failed", "partial")
BLOCKING = ("executing", "partial", "failed", "rejected", "overridden")
OWNERSHIP_KINDS = {"reparent", "chow_create", "billing_hold"}


def now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ")


def connect(path=None):
    path = path or config.DB_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path, timeout=10)
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    return con


# ---------- identity of a proposal ----------------------------------------------------

def _s(v):
    return "" if v is None else str(v)


def units(p):
    """Field-level changes a proposal makes: (record, field, from, to). Notes are not decisions."""
    out = []
    for act in p["actions"]:
        if act["op"] == "patch":
            exp = act.get("expect", {})
            out += [(act["account_id"], k, _s(exp.get(k)), _s(v)) for k, v in act["fields"].items() if k != "note"]
        else:
            out += [(p["subject"], "new." + k, "", _s(v)) for k, v in act["fields"].items() if k != "note"]
    return out


def fingerprint(p):
    """Exact content: kind + subject + every (field, from, to). Changes when the CRM's current value changes."""
    key = {"kind": p["kind"], "subject": p["subject"], "units": sorted(units(p))}
    return hashlib.sha256(json.dumps(key, sort_keys=True).encode()).hexdigest()[:20]


def payload_json(p):
    """What is executed (and what the version hashes): the actions, their plan and the correct parent's ID."""
    return json.dumps({"actions": p["actions"], "plan": p.get("plan", []),
                       "target_parent_id": p.get("target_parent_id")}, default=str)


def payload_version(payload_json):
    return hashlib.sha256(payload_json.encode()).hexdigest()[:16]


def issue_key(p):
    """What the proposal is about. Ownership kinds share one key, so a CHOW/re-parent flip updates one item."""
    family = "ownership" if p["kind"] in OWNERSHIP_KINDS else p["kind"]
    return f"{family}|{p['subject']}"


# ---------- decision ledger -------------------------------------------------------

def covered(con, unit):
    return con.execute("SELECT 1 FROM decision_units WHERE subject=? AND field=? AND from_value=? AND to_value=? "
                       "LIMIT 1", unit).fetchone() is not None


def record_units(con, proposal_id, unit_list, decision):
    for u in unit_list:
        con.execute("INSERT INTO decision_units(proposal_id, subject, field, from_value, to_value, decision, created_at) "
                    "VALUES (?,?,?,?,?,?,?)", (proposal_id, *u, decision, now()))
    con.commit()


# ---------- events -------------------------------------------------------------

HUMAN_ACTOR, SYSTEM_ACTOR, PIPELINE_ACTOR = "reviewer", "system", "pipeline"
# Outcomes the executor reports after a reviewer's decision. Older logs recorded them under "reviewer"; they are
# system events, attributed to the reviewer whose decision triggered them via `triggered_by`.
SYSTEM_EVENTS = {"executed", "execution_stale", "execution_partial", "execution_failed", "blocked"}


def log_event(con, proposal_id, event, actor=HUMAN_ACTOR, **data):
    """Append to the audit trail. Human decisions carry `reviewer` (the self-reported name of whoever recorded them);
    it is stored with the event, so changing the current reviewer later never rewrites history."""
    con.execute("INSERT INTO events(proposal_id, at, event, actor, data) VALUES (?,?,?,?,?)",
                (proposal_id, now(), event, actor, json.dumps(data, default=str)))
    con.commit()


def events(con, proposal_id):
    return con.execute("SELECT * FROM events WHERE proposal_id=? ORDER BY id", (proposal_id,)).fetchall()


# ---------- runs -----------------------------------------------------------------

def last_good_site_count(con):
    """Baseline = the last run whose scrape was ACCEPTED as complete. A rejected short scrape never lowers it."""
    row = con.execute("SELECT sites FROM runs WHERE finished_at IS NOT NULL AND off_website_enabled=1 "
                      "ORDER BY id DESC LIMIT 1").fetchone()
    return row["sites"] if row else None


def start_run(con):
    cur = con.execute("INSERT INTO runs(started_at) VALUES (?)", (now(),))
    con.commit()
    return cur.lastrowid


def finish_run(con, run_id, **fields):
    fields["finished_at"] = now()
    cols = ", ".join(f"{k}=?" for k in fields)
    con.execute(f"UPDATE runs SET {cols} WHERE id=?", (*fields.values(), run_id))
    con.commit()


def save_proposals(con, run_id, proposals, complete=True):
    """Insert new proposals, refresh open ones, and (complete runs only) supersede pending ones that no longer
    apply. `proposals` must already be filtered through the decision ledger (pipeline.apply_decisions).

    Retryable items follow the same evidence rules: a FAILED item (nothing written) keeps its Retry only while the
    latest run still proposes exactly the same change; otherwise it is marked obsolete (history kept, Retry off).
    A PARTIAL item (some steps written, e.g. a CHOW whose new account exists but isn't linked yet) is the only
    recovery path for its record: while it is unresolved, no other proposal for the same record is offered, so
    nothing can link to its new account without the verification Retry performs."""
    inserted = known = 0
    seen_issues = set()
    unresolved = {r["subject"] for r in con.execute("SELECT subject FROM proposals WHERE status='partial'")}
    for p in proposals:
        fp, ik = fingerprint(p), issue_key(p)
        seen_issues.add(ik)
        if p["subject"] in unresolved:
            known += 1
            continue
        payload = payload_json(p)
        version = payload_version(payload)
        evidence = json.dumps(p["evidence"], default=str)
        row = con.execute(f"SELECT id, status, fingerprint FROM proposals WHERE issue_key=? AND status IN "
                          f"({','.join('?' * len(OPEN))}) ORDER BY id DESC LIMIT 1", (ik, *OPEN)).fetchone()
        if row:  # one open item per issue: refresh it in place
            known += 1
            changed = row["fingerprint"] != fp
            con.execute("UPDATE proposals SET fingerprint=?, kind=?, category=?, title=?, payload=?, evidence=?, "
                        "version=?, obsolete=0, run_id=?, updated_at=?, evidence_changed=CASE WHEN status='escalated' "
                        "AND ? THEN 1 ELSE evidence_changed END WHERE id=?",
                        (fp, p["kind"], p["category"], p["title"], payload, evidence, version, run_id, now(),
                         int(changed), row["id"]))
            if changed:
                log_event(con, row["id"], "refreshed", actor="pipeline", run_id=run_id, note="content changed")
            continue
        blocked = con.execute(f"SELECT id, status, obsolete FROM proposals WHERE fingerprint=? AND status IN "
                              f"({','.join('?' * len(BLOCKING))}) ORDER BY id DESC LIMIT 1", (fp, *BLOCKING)).fetchone()
        if blocked:
            if blocked["status"] == "failed" and blocked["obsolete"]:  # supported again: Retry is the path
                con.execute("UPDATE proposals SET obsolete=0, evidence_changed=1 WHERE id=?", (blocked["id"],))
                log_event(con, blocked["id"], "supported_again", actor="pipeline", run_id=run_id)
            known += 1
            continue
        cur = con.execute(
            "INSERT INTO proposals(fingerprint, issue_key, run_id, created_at, updated_at, kind, category, subject, "
            "title, payload, evidence, version) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (fp, ik, run_id, now(), now(), p["kind"], p["category"], p["subject"], p["title"], payload, evidence,
             version))
        log_event(con, cur.lastrowid, "created", actor="pipeline", run_id=run_id, kind=p["kind"],
                  category=p["category"])
        inserted += 1
    superseded = 0
    # Failed items: one recovery path per issue. Retry stays only while this run proposes the same change and no
    # newer open item exists for the issue; absence-based failures are suspended by an incomplete scrape.
    open_issues = {r["issue_key"] for r in con.execute(
        f"SELECT issue_key FROM proposals WHERE obsolete=0 AND status IN ({','.join('?' * len(OPEN))})", OPEN)}
    for r in con.execute("SELECT id, issue_key, evidence FROM proposals WHERE status='failed' AND obsolete=0").fetchall():
        absence = json.loads(r["evidence"] or "{}").get("absence_based")
        if (not complete and absence) or (complete and r["issue_key"] not in seen_issues) or r["issue_key"] in open_issues:
            con.execute("UPDATE proposals SET evidence_changed=1, obsolete=1 WHERE id=?", (r["id"],))
            log_event(con, r["id"], "retry_disabled", actor="pipeline", run_id=run_id,
                      note="the latest run no longer supports this change; history kept, Retry disabled")
    if not complete:
        # An incomplete scrape keeps all existing work, EXCEPT proposals that rest on a facility being absent from
        # the website: absence can't be confirmed from an incomplete scrape, so they are suspended (pending ->
        # superseded, escalated -> obsolete). The next complete run re-proposes whatever is still true.
        for r in con.execute(f"SELECT id, status, evidence FROM proposals WHERE origin='system' AND status IN "
                             f"({','.join('?' * len(OPEN))})", OPEN).fetchall():
            if not json.loads(r["evidence"] or "{}").get("absence_based"):
                continue
            if r["status"] == "pending":
                con.execute("UPDATE proposals SET status='superseded', decided_at=?, reviewer_note=? WHERE id=?",
                            (now(), "Suspended: the latest scrape was incomplete, so absence from the website can't "
                                    "be confirmed. A complete run re-proposes it if still true.", r["id"]))
                log_event(con, r["id"], "suspended_incomplete_scrape", actor="pipeline", run_id=run_id)
                superseded += 1
            else:
                con.execute("UPDATE proposals SET evidence_changed=1, obsolete=1 WHERE id=?", (r["id"],))
                log_event(con, r["id"], "suspended_incomplete_scrape", actor="pipeline", run_id=run_id)
        con.commit()
        return inserted, known, superseded
    for r in con.execute(f"SELECT id, status, issue_key FROM proposals WHERE status IN ({','.join('?' * len(OPEN))}) "
                         "AND origin='system'", OPEN).fetchall():
        if r["issue_key"] in seen_issues:
            continue
        if r["status"] == "pending":
            con.execute("UPDATE proposals SET status='superseded', decided_at=?, reviewer_note=? WHERE id=?",
                        (now(), "No longer generated by the latest run (CRM or website changed).", r["id"]))
            log_event(con, r["id"], "superseded", actor="pipeline", run_id=run_id)
            superseded += 1
        else:  # escalated items are kept for the team, but can no longer be approved or edited
            con.execute("UPDATE proposals SET evidence_changed=1, obsolete=1 WHERE id=?", (r["id"],))
            log_event(con, r["id"], "no_longer_generated", actor="pipeline", run_id=run_id,
                      note="approval disabled: the latest complete run no longer supports this change")
    con.commit()
    return inserted, known, superseded


# ---------- reviewer workflow ------------------------------------------------------

def get(con, pid):
    return con.execute("SELECT * FROM proposals WHERE id=?", (pid,)).fetchone()


def claim(con, pid, to_status="executing", from_statuses=EXECUTABLE, version=None, actionable=False):
    """Atomically move a proposal out of an actionable state. False if it was already taken (double-click guard),
    if `version` no longer matches what the reviewer's page showed, or (actionable=True) if it is obsolete."""
    sql = (f"UPDATE proposals SET status=?, decided_at=? WHERE id=? AND status IN "
           f"({','.join('?' * len(from_statuses))})")
    args = [to_status, now(), pid, *from_statuses]
    if version is not None:
        sql += " AND version=?"
        args.append(version)
    if actionable:
        sql += " AND obsolete=0"
    cur = con.execute(sql, args)
    con.commit()
    return cur.rowcount == 1


def release(con, pid, back_to):
    """Undo a claim when nothing was written (e.g. a precondition is not met yet)."""
    con.execute("UPDATE proposals SET status=? WHERE id=? AND status='executing'", (back_to, pid))
    con.commit()


def set_status(con, pid, status, reviewer_note=None, result=None, reject_reason=None, confirmations=None):
    con.execute("UPDATE proposals SET status=?, decided_at=?, reviewer_note=COALESCE(?, reviewer_note), "
                "reject_reason=COALESCE(?, reject_reason), result=COALESCE(?, result), "
                "confirmations=COALESCE(?, confirmations) WHERE id=?",
                (status, now(), reviewer_note, reject_reason,
                 json.dumps(result, default=str) if result is not None else None,
                 json.dumps(confirmations) if confirmations is not None else None, pid))
    con.commit()


def insert_override(con, original, revised, reason, edits):
    fp = fingerprint(revised)
    payload = payload_json(revised)
    cur = con.execute(
        "INSERT INTO proposals(fingerprint, issue_key, run_id, created_at, updated_at, kind, category, subject, title, "
        "payload, evidence, version, status, origin, parent_proposal_id, override_reason, edits) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?, 'executing', 'override', ?,?,?)",
        (fp, original["issue_key"], original["run_id"], now(), now(), revised["kind"], revised["category"],
         revised["subject"], revised["title"], payload, json.dumps(revised["evidence"], default=str),
         payload_version(payload), original["id"], reason, json.dumps(edits)))
    con.commit()
    return cur.lastrowid


def open_escalation(con, pid):
    return con.execute("SELECT * FROM escalations WHERE proposal_id=? AND state='open' ORDER BY id DESC LIMIT 1",
                       (pid,)).fetchone()


def escalate(con, pid, team, reason, notes, version=None, reviewer=None):
    if not claim(con, pid, to_status="escalated", from_statuses=("pending",), version=version):
        return False
    con.execute("INSERT INTO escalations(proposal_id, team, reason, notes, created_at) VALUES (?,?,?,?,?)",
                (pid, team, reason, notes, now()))
    con.commit()
    log_event(con, pid, "referred", reviewer=reviewer, team=team, reason=reason, notes=notes)
    return True


def close_escalation(con, pid, resolution):
    con.execute("UPDATE escalations SET state='closed', closed_at=?, resolution=? WHERE proposal_id=? AND state='open'",
                (now(), resolution, pid))
    con.commit()


def return_to_queue(con, pid, note, reviewer=None):
    row = get(con, pid)
    if row is not None and row["status"] == "escalated" and row["obsolete"]:
        # nothing left to review: close the referral and retire the item (history is kept)
        if not claim(con, pid, to_status="superseded", from_statuses=("escalated",)):
            return False
        close_escalation(con, pid, f"closed: no longer supported by the latest run. {note}".strip())
        log_event(con, pid, "closed_obsolete", reviewer=reviewer, note=note)
        return True
    if not claim(con, pid, to_status="pending", from_statuses=("escalated",)):
        return False
    con.execute("UPDATE proposals SET evidence_changed=0 WHERE id=?", (pid,))
    close_escalation(con, pid, f"returned to review queue: {note}")
    log_event(con, pid, "returned_to_queue", reviewer=reviewer, note=note)
    return True


def status_counts(con):
    return {r["status"]: r["n"] for r in con.execute("SELECT status, COUNT(*) n FROM proposals GROUP BY status")}
