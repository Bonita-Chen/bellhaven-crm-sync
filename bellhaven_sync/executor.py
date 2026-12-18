"""Apply an approved proposal to the CRM. This is the only module that writes.

Before anything is written (check). The same checks run for Approve, an approved edit and Retry:
  * expect: re-read every account a PATCH touches. If anything the proposal relied on changed (parent, status,
    links, revenue/unpaid balance, current name ...) -> StaleProposal. Nothing is written.
  * same facility: the match the proposal rests on is re-evaluated on the LIVE records, on both sides of a link,
    against the saved website listing (or, off-website, between the two records). No match -> StaleProposal.
  * billing SOP invariant: an account under the wrong parent whose live billing is protected keeps everything as
    it is. With revenue AND an unpaid balance, the only allowed write is the CHOW link; with unreadable billing,
    only the Needs Review hold. An existing link (chow_current_account / duplicate_of_account) is never replaced.
  * requires: re-read every OTHER account an action points to (the kept record of a duplicate, the current
    account of a CHOW link). It must still be live (not Inactive, not a duplicate, not historical) and under the
    expected parent -> otherwise PreconditionUnmet. Nothing is written; the proposal stays open.

While writing:
  * creates: the lookup for an existing account uses the exact approved fields (street + ZIP + parent). One match
    is reused; several matches stop the run (ambiguous). After creating, EVERY approved field is read back.
  * resume: a retry receives the log of the failed attempt. A create that already happened is resumed by its
    exact account ID (fetched and verified again, and it must still be live: not a duplicate or historical
    record), and a PATCH that already returned is only re-verified. Any error, including a failed read before
    writing, keeps the earlier log, so a created account is never forgotten and never created twice.
  * read-back: after each write the record is read again; success is reported only once every write is verified.
  * partial: if a later step fails, the completed steps (e.g. the new CHOW account ID) are in the error's log.
"""
import json
from datetime import date

from .crm import CRM
from .matcher import acct_view, billing_state, compare
from .normalize import street_parts


class StaleProposal(Exception):
    pass


class PreconditionUnmet(Exception):
    pass


class ExecutionError(Exception):
    """`failure` says where it stopped, for the reviewer's recovery message: step, phase ('check' = reading before
    writing, 'write' = the API call, 'verify' = the read-back), kind ('mismatch', 'not_current' or 'error'),
    account_id and the fields that differed."""
    def __init__(self, message, log, wrote_something, failure=None):
        super().__init__(message)
        self.log = log
        self.wrote_something = wrote_something
        self.failure = failure or {}


class VerifyFailed(RuntimeError):
    """The read-back didn't confirm a write: values differ, or the account is no longer a current record."""
    def __init__(self, message, account_id, kind, mismatches=()):
        super().__init__(message)
        self.account_id, self.kind, self.mismatches = account_id, kind, list(mismatches)


def _loose(v):
    """Comparison normalisation: numbers as floats; text trimmed, inner whitespace collapsed, case-folded."""
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v)
    if v is None:
        return ""
    s = " ".join(str(v).split()).casefold()
    try:
        return float(s) if s and s.replace(".", "", 1).isdigit() else s
    except ValueError:
        return s


def _same(a, b):
    return _loose(a) == _loose(b)


def _stamp(text):
    return f"[{date.today().isoformat()} bellhaven-sync] {text}"


def _find_existing(crm, fields):
    """Live accounts at the approved street + ZIP under the approved parent."""
    want = street_parts(fields.get("billing_street", ""))
    return [a for a in crm.list_accounts(zip=fields.get("billing_zip", ""), parent_id=fields.get("parent_id", ""))
            if street_parts(a.get("billing_street", "")) == want and not a.get("duplicate_of_account")
            and not a.get("chow_current_account")]


def _diff(crm, account_id, intended, protected):
    """Read back and compare. Returns the differences (empty = verified)."""
    rec = crm.get_account(account_id)
    out = [{"field": k, "wanted": v, "now": rec.get(k)} for k, v in intended.items() if not _same(v, rec.get(k))]
    out += [{"field": k, "wanted": v, "now": rec.get(k), "protected": True}
            for k, v in protected.items() if k not in intended and not _same(v, rec.get(k))]
    return out


def _problems(diffs):
    return [(f"protected field {d['field']} changed: was {d['wanted']!r}, now {d['now']!r}" if d.get("protected")
             else f"{d['field']}: wanted {d['wanted']!r}, CRM has {d['now']!r}") for d in diffs]


def _done_steps(resume):
    """Steps of an earlier attempt whose API call returned (they may still need verifying)."""
    return {e["step"]: e for e in (resume or []) if e.get("account_id") and (e.get("status") or e.get("skipped"))}


def _same_facility_problem(spec, get):
    """None if the match still holds on the live records, else a description."""
    recs = [get(aid) for aid in spec["accounts"]]
    key = "address_match" if spec.get("strength") == "address" else "matched"
    if spec.get("site"):
        pairs = [(r, compare(spec["site"], acct_view(r))) for r in recs]
        bad = [r for r, sig in pairs if not sig[key]]
        where = "the website listing"
    else:
        bad = [r for r in recs[1:] if not compare(acct_view(recs[0]), acct_view(r))["address_match"]]
        where = recs[0]["account_id"]
    if not bad:
        return None
    return "; ".join(f"{r['account_id']} ({r.get('billing_street')}, {r.get('billing_city')} {r.get('billing_zip')}) "
                     f"no longer matches {where}" for r in bad)


def _sop_problem(act, current, target_parent):
    """The billing SOP's final invariant on the record being written. None if the write is allowed."""
    fields = set(act["fields"]) | ({"note"} if act.get("note_append") else set())
    for link in ("chow_current_account", "duplicate_of_account"):
        if link in fields and (current.get(link) or "").strip():
            return f"{current['account_id']} already has {link} = {current.get(link)!r}; an existing link is never replaced"
    if not target_parent or current.get("parent_id") == target_parent:
        return None
    state = billing_state(current)
    if state == "chow" and fields <= {"chow_current_account"}:
        return None
    if state == "unknown" and fields <= {"status", "note"} and act["fields"].get("status", "Needs Review") == "Needs Review":
        return None
    if state == "transfer":
        return None
    return (f"{current['account_id']} is under {current.get('parent_name') or 'no parent company'} and its billing is now "
            + ("revenue > 0 AND an unpaid balance > 0: the billing SOP keeps this account exactly as it is (only the "
               "CHOW link may be set)" if state == "chow" else
               "unreadable: no ownership decision can be made (only a Needs Review hold may be written)"))


def check(payload, crm, resume=None):
    """All pre-write checks. Raises StaleProposal or PreconditionUnmet; writes nothing."""
    done = _done_steps(resume)
    cache = {}

    def get(aid):
        if aid not in cache:
            cache[aid] = crm.get_account(aid)
        return cache[aid]
    for i, act in enumerate(payload["actions"], start=1):
        if act["op"] != "patch" or i in done:
            continue
        current = get(act["account_id"])
        if act.get("expect"):
            diffs = {k: {"expected": v, "now": current.get(k)} for k, v in act["expect"].items()
                     if not _same(v, current.get(k))}
            if diffs:
                raise StaleProposal(f"{act['account_id']} changed since proposal: {json.dumps(diffs, default=str)}")
        if act.get("same_facility"):
            problem = _same_facility_problem(act["same_facility"], get)
            if problem:
                raise StaleProposal(f"The match this proposal rests on no longer holds: {problem}")
        problem = _sop_problem(act, current, payload.get("target_parent_id"))
        if problem:
            raise StaleProposal(f"Not written: {problem}. Run the pipeline to re-evaluate.")
        for req in act.get("requires", []):
            other = get(req["account_id"])
            bad = [f"{k} is {other.get(k)!r}, needs {v!r}" for k, v in req.get("equals", {}).items()
                   if not _same(v, other.get(k))]
            bad += [f"{k} is {other.get(k)!r}" for k, v in req.get("not", {}).items() if _same(v, other.get(k))]
            if bad:
                raise PreconditionUnmet(f"Blocked: {req['why']} ({req['account_id']}: {'; '.join(bad)}).")


def execute(payload, crm=None, resume=None):
    """Run the actions in order. Returns the verified log. Raises StaleProposal / PreconditionUnmet / ExecutionError."""
    crm = crm or CRM()
    done = _done_steps(resume)
    log, refs, wrote = [], {}, False
    step, phase = None, "check"
    try:
        check(payload, crm, resume)  # inside the try: a failed read here must not lose the earlier attempt's log
        for i, act in enumerate(payload["actions"], start=1):
            step, phase = i, "check"
            if act["op"] == "create":
                fields = dict(act["fields"])
                if fields.get("note"):
                    fields["note"] = _stamp(fields["note"])
                if i in done:  # resume by the exact account created (or reused) in the earlier attempt
                    new_id = done[i]["account_id"]
                    log.append({"step": i, "op": "create", "account_id": new_id,
                                "skipped": "created in the earlier attempt (resumed by ID)"})
                else:
                    existing = _find_existing(crm, fields)
                    if len(existing) > 1:
                        raise RuntimeError("ambiguous: several existing accounts at the approved address under the "
                                           "approved parent: " + ", ".join(a["account_id"] for a in existing))
                    if existing:
                        new_id = existing[0]["account_id"]
                        log.append({"step": i, "op": "create", "account_id": new_id,
                                    "skipped": "account already exists at this address (reused)"})
                    else:
                        phase = "write"
                        status, body = crm.create_account(fields)
                        new_id = body.get("account_id")
                        if not new_id:
                            raise RuntimeError(f"create returned no account_id: {body}")
                        wrote = True
                        log.append({"step": i, "op": "create", "status": status, "account_id": new_id})
                refs[act.get("ref", "new")] = new_id
                phase = "verify"
                diffs = _diff(crm, new_id, {k: v for k, v in fields.items() if k != "note"}, {})
                if diffs:
                    raise VerifyFailed(f"read-back of new account {new_id} failed: {_problems(diffs)}", new_id,
                                       "mismatch", diffs)
                rec = crm.get_account(new_id)  # the account later steps link to must still be a live, current record
                retired = {k: rec.get(k) for k in ("duplicate_of_account", "chow_current_account") if rec.get(k)}
                if retired:
                    raise VerifyFailed(f"account {new_id} is no longer a current account ({retired}); stopped for "
                                       "manual reconciliation, nothing links to it", new_id, "not_current")
                log[-1]["verified"] = True
            elif act["op"] == "patch":
                aid = act["account_id"]
                fields = {k: (refs.get(v[1:], v) if isinstance(v, str) and v.startswith("$") else v)
                          for k, v in act["fields"].items()}
                if i in done:  # already written in the earlier attempt: verify only, never write twice
                    log.append({"step": i, "op": "patch", "account_id": aid, "fields": fields,
                                "skipped": "written in the earlier attempt (verified again)"})
                else:
                    if act.get("note_append"):
                        old = (crm.get_account(aid).get("note") or "").strip()
                        fields["note"] = (old + "\n" if old else "") + _stamp(act["note_append"])
                    phase = "write"
                    status, _ = crm.update_account(aid, fields)
                    wrote = True
                    log.append({"step": i, "op": "patch", "status": status, "account_id": aid, "fields": fields})
                checked = {k: v for k, v in fields.items() if k != "note"}  # note text may be reformatted
                phase = "verify"
                diffs = _diff(crm, aid, checked, act.get("expect", {}))
                if diffs:
                    raise VerifyFailed(f"read-back of {aid} failed: {_problems(diffs)}", aid, "mismatch", diffs)
                log[-1]["verified"] = True
    except (StaleProposal, PreconditionUnmet):
        raise
    except Exception as exc:
        failure = {"step": step, "phase": phase, "kind": getattr(exc, "kind", "error"),
                   "account_id": getattr(exc, "account_id", None), "mismatches": getattr(exc, "mismatches", [])}
        raise ExecutionError(str(exc), log, wrote or bool(done), failure) from exc
    return log
