"""Everything the reviewer sees or edits, in one place.

  * Business labels and tooltips for CRM fields
  * Plain-language explanations (what happened / why it matters / if you approve)
  * Match confidence and business risk, as two separate ratings with their reasons
  * Review checklists: system-verified checks vs human confirmations
  * Controlled overrides: which edits a reviewer may make, and the server-side rebuild

All of it is deterministic templating over the proposal's own data (no LLM calls).
Business rules are never re-implemented here: they come from matcher.py.
"""
import copy
import hashlib
import json
import re

from . import config
from .executor import _same
from .matcher import (BILLING_FIELDS, LIVE_FIELDS, _attach_diffs, _snap, _sop_text, billing, billing_protected,
                      billing_state, money)

# ---------- labels ----------------------------------------------------------------------

LABELS = {
    "name": "Facility name", "billing_street": "Street address", "billing_city": "City", "billing_state": "State",
    "billing_zip": "ZIP code", "phone": "Phone", "care_type": "Care type", "parent_id": "Parent company",
    "status": "CRM account status", "note": "CRM note", "lifetime_revenue": "Total historical revenue",
    "outstanding_ar": "Unpaid balance", "chow_current_account": "New account after ownership change",
    "duplicate_of_account": "Duplicate of (kept account)", "account_id": "CRM account ID",
}
TIPS = {
    "parent_id": "The corporate owner. Contracts and outreach often go through this company.",
    "outstanding_ar": "Money the facility still owes us (accounts receivable).",
    "lifetime_revenue": "Everything this account has ever been billed.",
    "chow_current_account": "Set on an old account after a change of ownership (CHOW). Points to the account "
                            "Sales should use now. The old account is kept for billing.",
    "duplicate_of_account": "Set on a record retired as a copy. Points to the record that is kept.",
    "status": "The account's status inside the CRM (Active, Inactive, Needs Review). Not the same as this "
              "app's review status.",
}


def label(field):
    if field.startswith("new."):
        return "New account · " + label(field[4:])
    return LABELS.get(field, field)


def short_parent(name):
    return (name or "no parent company").replace(" (Parent Account)", "")


TARGET = short_parent(config.TARGET_PARENT_NAME)


def _kind(p):
    return p["evidence"].get("original_kind") or p["kind"]


# ---------- plain-language explanation ----------------------------------------------------

def _actions(p):
    return p.get("actions") or p["payload"]["actions"]


def explain(p):
    ev, kind = p["evidence"], p["kind"]
    accts, site = ev.get("accounts") or [], ev.get("site")
    a = accts[0] if accts else {}
    nm, par = a.get("name", ""), short_parent(a.get("parent_name"))
    rev, ar = money(a.get("lifetime_revenue")), money(a.get("outstanding_ar"))
    where = f"{site['street']}, {site['city']}" if site else f"{a.get('billing_street')}, {a.get('billing_city')}"
    if kind == "set_status":
        new = _actions(p)[0]["fields"].get("status")
        return {"what": f"A reviewer replaced the system's recommendation for '{nm}'. Reason: {ev.get('override_reason')}",
                "why": "The discrepancy is real, but the recommended fix was not the right one yet.",
                "approve": f"Only the CRM account status changes, to {new}, plus a note. Parent company, billing "
                           "fields and links are not touched."}
    if kind == "reparent":
        return {"what": f"{site['name']} ({where}) is on Bellhaven's website, but the CRM lists the matching account "
                        f"'{nm}' under {par}.",
                "why": "Reps would go to the wrong corporate office for contracts and outreach.",
                "approve": f"The existing account moves to {TARGET}. Its history stays on the same record. Billing "
                           f"check: total revenue {rev}, unpaid balance {ar}, so a direct move is allowed."}
    if kind == "chow_create":
        return {"what": f"{site['name']} ({where}) is on Bellhaven's website, but its CRM account '{nm}' is under "
                        f"{par} and has billing history ({rev}) and an unpaid balance ({ar}).",
                "why": "Billing must keep the old account untouched to collect the unpaid balance, while Sales needs "
                       f"a current account under {TARGET}.",
                "approve": f"A new account is created under {TARGET}. The old account stays exactly as it is, except "
                           "it gets a pointer to the new account."}
    if kind == "chow_link":
        cur = accts[1] if len(accts) > 1 else {}
        if site:
            what = (f"Two CRM records describe {site['name']}: the current {TARGET} account '{cur.get('name')}' and "
                    f"an old-owner record '{nm}' ({par}) with billing history ({rev}) and an unpaid balance ({ar}).")
        else:
            what = (f"'{nm}' is no longer on Bellhaven's website. Another CRM record at the same address, "
                    f"'{cur.get('name')}', is under {short_parent(cur.get('parent_name'))}. The old record has billing "
                    f"history ({rev}) and an unpaid balance ({ar}).")
        return {"what": what,
                "why": "The old record must be kept for billing, but anyone opening it should be sent to the current "
                       "account.",
                "approve": "Only the 'New account after ownership change' field on the old record is set. Its parent "
                           "company, status, note and billing fields do not change."}
    if kind == "billing_hold":
        if not site:
            other = accts[1] if len(accts) > 1 else {}
            return {"what": f"'{nm}' is no longer on Bellhaven's website. Another CRM record at the same address, "
                            f"'{other.get('name')}', is under {short_parent(other.get('parent_name'))}, but the billing "
                            f"fields of '{nm}' can't be read.",
                    "why": "Whether the ownership-change rule applies depends on those two numbers, so no link or "
                           "retirement can be decided safely.",
                    "approve": "The CRM account status becomes Needs Review with a note. Nothing is linked or retired."}
        return {"what": f"{site['name']} is on Bellhaven's website, but '{nm}' is under {par} and its billing fields "
                        "can't be read.",
                "why": "The ownership-change rule depends on those two numbers, so the move can't be decided safely.",
                "approve": "The CRM account status becomes Needs Review with a note. The parent company is not changed."}
    if kind == "rename":
        if p["category"] == "Name formatting":
            why = "Formatting only (abbreviations or punctuation). Optional, but keeps names consistent for search."
        else:
            why = "Reps searching for the current name won't find this account."
        return {"what": f"The CRM calls this facility '{nm}'. Bellhaven's website lists it as '{site['name']}' at the "
                        "same address.",
                "why": why, "approve": "The name is updated. The old name is saved in the CRM note."}
    if kind == "fix_fields":
        flds = [k for k in _actions(p)[0]["fields"] if k != "note"]
        return {"what": f"For '{nm}', the CRM's " + ", ".join(label(f).lower() for f in flds)
                        + " differs from Bellhaven's website.",
                "why": "Wrong address data breaks future matching, mailings and territory assignment.",
                "approve": "Those fields take the website's values. Previous values are saved in the CRM note."}
    if kind == "create":
        alt = len(ev.get("near_misses") or [])
        return {"what": f"{site['name']} ({where}, {site['state']}) is on Bellhaven's website but no CRM account "
                        "matches its street address"
                        + (f". {alt} similar record(s) were checked and ruled out." if alt else "."),
                "why": "Sales can't see or target a facility that isn't in the CRM.",
                "approve": f"A new Active account is created under {TARGET} with the website's address and phone."}
    if kind == "mark_duplicate":
        keep = accts[1] if len(accts) > 1 else {}
        n = len((ev.get("contacts") or {}).get(a.get("account_id"), []))
        extra = f" Its {n} active contact(s) stay on the retired record and must be reassigned by hand." if n else ""
        return {"what": f"'{nm}' ({par}) is a second CRM record for the same building as '{keep.get('name')}'.",
                "why": "Duplicates split activity history and cause double outreach.",
                "approve": "The copy is marked Inactive and linked to the kept account. Its parent company and billing "
                           "fields are not touched." + extra}
    if kind == "flag_off_website":
        others = accts[1:]
        if len(others) > 1:
            who = (f" {len(others)} other CRM records share its address ("
                   + ", ".join(f"'{o.get('name')}' under {short_parent(o.get('parent_name'))}" for o in others)
                   + "), so the new owner is ambiguous.")
        elif others:
            who = (f" Another CRM record at its address, '{others[0].get('name')}', has no parent company, so the new "
                   "operator isn't identified.")
        else:
            who = " No other CRM record shows a new owner."
        return {"what": f"'{nm}' ({a.get('billing_city')}, {a.get('billing_state')}) is under {TARGET} in the CRM "
                        "but no longer on Bellhaven's website." + who,
                "why": "It may have been sold or closed, so reps may be contacting the wrong company.",
                "approve": "The CRM account status becomes Needs Review with a note. The parent company stays as is "
                           "until a new owner is known."}
    return {"what": p["title"], "why": "", "approve": ""}


# ---------- confidence and risk (independent ratings) ---------------------------------------

def confidence(p):
    ev, kind = p["evidence"], _kind(p)
    m = ev.get("match")
    if kind == "create":
        n = len(ev.get("near_misses") or [])
        return ("High", ["No CRM account at this street address, searched across all accounts"]) if not n else \
            ("Medium", [f"No account at this street address, but {n} similar record(s) exist (see alternatives)"])
    if kind == "flag_off_website":
        return "Medium", ["Based on absence from the website (scrape was complete); absence alone can't prove a sale"]
    if kind == "chow_link" and ev.get("successor_unverified"):
        return "Medium", ["Same street address as the successor record", "New owner inferred from the CRM, not "
                                                                          "confirmed independently"]
    if not m:
        return "Medium", ["No structured match evidence stored"]
    if m["address_match"]:
        extra = [x for x, ok in (("phone matches", m["phone_match"]), ("CRM contact is the website administrator",
                                                                         ev.get("admin_match")),
                                 (f"name similarity {m['name_sim']:.2f}", m["name_sim"] >= 0.85)) if ok]
        if extra:
            return "High", ["Street address matches"] + extra
        return "Medium", ["Street address matches", "Name and phone differ (consistent with a rename)"]
    if m["fallback_match"]:
        return "Medium", ["Street can't be compared (PO Box)", "Matched on name/phone + city, state and ZIP"]
    return "Low", ["Weak evidence"]


def risk(p):
    ev, kind = p["evidence"], p["kind"]
    a = (ev.get("accounts") or [{}])[0]
    rev, ar = billing(a)
    if kind in ("chow_create", "chow_link"):
        return "High", ["Changes ownership links on an account with billing history and an unpaid balance"]
    if kind == "billing_hold":
        return "High", ["Billing fields are unreadable on an account that should change owner"]
    if kind == "reparent":
        if (rev or 0) > 0:
            return "High", [f"Changes the parent company of an account with {money(rev)} revenue history"]
        return "Medium", ["Changes the parent company (no billing history)"]
    if kind == "mark_duplicate":
        n = len((ev.get("contacts") or {}).get(a.get("account_id"), []))
        reasons = ["Retires a CRM record (status Inactive)"]
        if (rev or 0) > 0:
            return "High", reasons + [f"Record has {money(rev)} revenue history"]
        if n:
            return "Medium", reasons + [f"{n} active contact(s) on the record need reassigning"]
        return "Medium", reasons
    if kind in ("flag_off_website", "set_status"):
        return "Medium", ["Changes a CRM account status"]
    if kind == "create":
        return "Medium", ["Adds a new account (a wrong one creates a future duplicate)"]
    written = [f for act in _actions(p) for f in act["fields"] if f != "note"]
    if "status" in written:
        return "Medium", ["Changes the CRM account status (Inactive → Active)",
                          "Also changes: " + (", ".join(label(f) for f in written if f != "status") or "nothing else")]
    return "Low", ["Changes " + ", ".join(label(f) for f in written) + " only; no ownership, billing or status change"]


LEVEL = {"High": 3, "Medium": 2, "Low": 1}


# ---------- checklist -----------------------------------------------------------------------

def checklist(p):
    """system: (label, state, detail) with state pass | warn | fail. human: (key, label), all required to approve."""
    ev, kind = p["evidence"], _kind(p)
    site, accts, m = ev.get("site"), ev.get("accounts") or [], ev.get("match")
    a = accts[0] if accts else {}
    sysc, human = [], []
    if site:
        sysc.append(("Listed on Bellhaven's website", "pass", site["url"]
                     + ("" if site.get("discovered_via", "directory") == "directory" else f" ({site['discovered_via']})")))
    if m:
        if m["address_match"]:
            sysc.append(("Street address matches", "pass", "number + street + city/ZIP agree after normalization"))
        elif m["fallback_match"]:
            sysc.append(("Street address matches", "warn", "Not comparable (PO Box); matched on name/phone + city/ZIP"))
        sysc.append(("Phone matches website", "pass" if m["phone_match"] else "warn",
                     "same number" if m["phone_match"] else "different number (common in this CRM; weak signal)"))
    if ev.get("admin_match"):
        sysc.append(("CRM contact is the website's administrator", "pass", site.get("administrator", "")))
    if site or kind == "create":
        n = len(ev.get("near_misses") or [])
        sysc.append(("Alternative candidates searched (all CRM accounts)", "pass",
                     f"{n} similar record(s) ruled out, listed below" if n else "none found"))
    if kind in ("reparent", "chow_create", "chow_link", "billing_hold", "mark_duplicate"):
        unreadable = billing_state(a) == "unknown"
        sysc.append(("Billing data readable", ("warn" if kind == "billing_hold" else "fail") if unreadable else "pass",
                     f"total revenue {money(a.get('lifetime_revenue'))}, unpaid balance {money(a.get('outstanding_ar'))}"
                     + (" (the reason for this hold)" if unreadable and kind == "billing_hold" else "")))
    if kind in ("reparent", "chow_create", "chow_link", "billing_hold"):
        sysc.append(("Ownership-change (CHOW) rule evaluated", "pass", _sop_text(a)))
    if kind == "mark_duplicate":
        sysc.append(("Losing record has no billing to protect", "fail" if billing_protected(a) else "pass",
                     "it has revenue AND an unpaid balance (or unreadable billing): refer to Billing instead"
                     if billing_protected(a) else "revenue and unpaid balance are not both > 0"))
        n = (ev.get("contacts") or {}).get(a.get("account_id"), [])
        sysc.append(("Active contacts on the losing record", "warn" if n else "pass",
                     ", ".join(f"{c['name']} ({c['title']})" for c in n) + " — reassign by hand" if n else "none"))
    if kind == "flag_off_website":
        sysc.append(("Website scrape was complete", "pass" if ev.get("run_complete", True) else "warn",
                     "all pages loaded; count within normal range"))
        others = accts[1:]
        if len(others) > 1:
            sysc.append(("Other CRM records at this address", "warn",
                         f"{len(others)} records (" + ", ".join(f"{o.get('name')} under "
                                                                f"{short_parent(o.get('parent_name'))}" for o in others)
                         + "): the new owner is ambiguous, so none is linked"))
        elif others:
            sysc.append(("Other CRM record at this address", "warn",
                         f"{others[0].get('name')} has no parent company: the new operator isn't identified, so it "
                         "isn't linked"))
        else:
            sysc.append(("Other CRM record at this address", "pass", "none, so no new owner can be inferred"))
    by_id = {x["account_id"]: x for x in accts}
    for act in (_actions(p) if p["kind"] != "set_status" else []):
        for req in act.get("requires", []):
            other = by_id.get(req["account_id"], {})
            ok = all((other.get(k) or "") == (v or "") for k, v in req["equals"].items()) and \
                all(other.get(k) != v for k, v in req.get("not", {}).items())
            sysc.append(("Prerequisite: " + req["why"], "pass" if ok else "warn",
                         ("met when proposed" if ok else "not met yet") + "; re-checked live when you approve"))
    if kind == "chow_link" and ev.get("successor_unverified"):
        sysc.append(("Successor record at the same street address", "pass", accts[1]["name"] if len(accts) > 1 else ""))
        sysc.append(("Successor's owner confirmed by an outside source", "warn", "Not verified: inferred from the CRM"))

    if p["kind"] == "set_status" or p.get("origin") == "override":
        human.append(("revised_ok", "I reviewed the revised change and its before → after preview"))
    if kind in ("reparent", "chow_create", "rename", "fix_fields") or (kind == "billing_hold" and site):
        human.append(("same_facility", "The website listing and the CRM record are the same facility"))
    if kind == "billing_hold" and not site:
        human.append(("status_ok", "Needs Review is right: billing must be confirmed before any link or retirement"))
    if kind in ("reparent", "chow_create") and p["kind"] != "set_status":
        human.append(("ownership", f"This facility is now owned by {TARGET}"))
    if kind == "chow_link":
        if ev.get("successor_unverified") and len(accts) > 1:
            human.append(("new_owner", f"{short_parent(accts[1].get('parent_name'))} is the facility's current owner"))
        else:
            human.append(("current_account", "The kept record is the facility's current account"))
    if kind == "mark_duplicate":
        human.append(("duplicate", "Both records are the same facility and the right one is kept"))
        if (ev.get("contacts") or {}).get(a.get("account_id")):
            human.append(("contacts", "I'll reassign the contacts on the losing record (not done automatically)"))
    if kind == "create":
        human.append(("no_existing", "No existing CRM record represents this facility"))
    if kind == "flag_off_website" and p["kind"] != "set_status":
        human.append(("status_ok", "Needs Review is right: a sale or closure is not yet established"))
    if kind in ("rename", "fix_fields"):
        human.append(("value_ok", "The website value should replace the CRM value"))
    if p["kind"] == "set_status":  # a status-only override confirms the override itself, not the original action
        human = [h for h in human if h[0] == "revised_ok"]
    return {"system": sysc, "human": human}


def blocking_failures(p):
    """A failed system check blocks approval (warnings do not). Enforced by the server, not just the page."""
    return [f"{lbl}: {why}" for lbl, state, why in checklist(p)["system"] if state == "fail"]


# ---------- recovery after a failed or partial attempt -----------------------------------------

def _show(v):
    return "empty" if v in (None, "") else str(v)


def _step_desc(act):
    if act["op"] == "create":
        return f"the new account '{act['fields'].get('name')}'"
    return ", ".join(label(f) for f in act["fields"] if f != "note") + f" on {act['account_id']}"


def recovery(p):
    """Plain-language recovery for a failed or partial item: what is confirmed, what isn't, what to do next, and what
    the Retry button would do. Built from the stored step log and failure details; older history and unknown errors
    get a neutral message. The button never says "Verify again" while a step is still unwritten, and when one is, it
    names what may be written. Execution itself is unchanged: Retry still resumes, re-checks and verifies."""
    if p.get("status") not in ("failed", "partial") or not p.get("result"):
        return None
    actions, res = p["payload"]["actions"], p["result"]
    f = res.get("failure") or {}
    done = {e["step"]: e for e in res.get("log") or [] if e.get("account_id") and (e.get("status") or e.get("skipped"))}
    confirmed = [f"New account {e['account_id']} was created and verified." if actions[s - 1]["op"] == "create"
                 else f"{_step_desc(actions[s - 1])} was saved and verified."
                 for s, e in sorted(done.items()) if e.get("verified") and s <= len(actions)]
    remaining = [i for i in range(1, len(actions) + 1) if i not in done]
    writes = "; ".join(_step_desc(actions[i - 1]) for i in remaining)
    resume = f"Resume (may write: {writes})" if remaining else None
    step, phase, kind = f.get("step"), f.get("phase"), f.get("kind")
    act = actions[step - 1] if isinstance(step, int) and 1 <= step <= len(actions) else None
    out = {"confirmed": confirmed, "open_crm": None, "secondary": False}
    if act and phase == "verify" and kind == "mismatch" and f.get("mismatches"):
        out["issue"] = " ".join(f"Expected {label(m['field'])} {_show(m['wanted'])}. CRM still shows {_show(m['now'])}."
                                for m in f["mismatches"])
        out["open_crm"] = f.get("account_id")
        if remaining:
            out.update(next=f"Correct {f.get('account_id')} first: open it in the CRM (the next pipeline run also "
                            "proposes the fix). Resume then re-checks it and writes the remaining step only if it "
                            "matches. Rechecking alone won't change the value.", action=resume)
        else:
            out.update(next="Open the account and investigate. Rechecking alone won't change the value.",
                       action="Recheck", secondary=True)
    elif act and phase == "verify" and kind == "not_current":
        out.update(issue=f"Account {f.get('account_id')} is no longer a current account, so nothing was linked to it.",
                   next="Reconcile it in the CRM first. Resuming stops again until it is current.",
                   action=resume or "Recheck", open_crm=f.get("account_id"))
    elif act and phase == "verify":  # the read-back itself didn't complete (e.g. timed out)
        if remaining:
            out.update(issue=f"We couldn't confirm {_step_desc(act)}: the check didn't complete.",
                       next="Resume re-checks it first and writes the remaining step only if it matches.",
                       action=resume)
        else:
            out.update(issue=f"We couldn't confirm the saved {_step_desc(act)}.",
                       next="Check it again before making another change.", action="Verify again")
    elif act and phase == "write" and act["op"] == "patch" and "chow_current_account" in act["fields"]:
        new = next((e["account_id"] for s, e in done.items() if actions[s - 1]["op"] == "create"), "the new account")
        out.update(issue=f"The old account's link is unconfirmed: the CRM didn't confirm the update on "
                         f"{act['account_id']}.",
                   next=f"Check the link before resuming. If it is empty, Resume writes it. If it already points to "
                        f"{new}, the change went through and Resume stops without writing.",
                   action=f"Check link and resume (may write: {writes})", open_crm=act["account_id"])
    elif act and phase == "write":
        out.update(issue=f"The CRM didn't confirm the update of {_step_desc(act)}.",
                   next="Retry re-checks the record first and stops without writing if it already changed.",
                   action=resume or "Retry")
    elif phase == "check":
        out.update(issue="The CRM couldn't be read before writing, so nothing new was written in that attempt.",
                   next="Retry when the CRM responds.", action=resume or "Retry")
    else:  # older history or an unknown error
        out.update(issue="The last attempt stopped before finishing.",
                   next="Completed steps are listed below. Retry resumes from them and never repeats a confirmed write.",
                   action=resume or "Retry")
    return out


# ---------- controlled override -------------------------------------------------------------

VALUE_FIELDS = ("name", "phone", "care_type")       # reviewers may type a different value for these
ADDRESS_FIELDS = ("billing_street", "billing_city", "billing_state", "billing_zip")  # identity: never retyped
EDITABLE_FIELDS = VALUE_FIELDS
PROTECTED_FIELDS = ("parent_id", "lifetime_revenue", "outstanding_ar", "chow_current_account",
                    "duplicate_of_account", "account_id", "status")
CARE_TYPES = sorted(set(config.CARE_TYPE_MAP.values()))
# Alternatives to the recommended action; each is an explicit CRM change, previewed before approval.
# None for CHOW proposals: the SOP says the old account stays exactly as it is, so deferring a CHOW is done with
# Refer for review or Reject, which never touch the CRM.
RESOLUTIONS = {
    "reparent": {"needs_review": "Don't change the parent company. Set the CRM account status to Needs Review."},
    "mark_duplicate": {"needs_review": "Don't retire it. Keep the record (no duplicate link) and set its CRM status "
                                       "to Needs Review."},
    "flag_off_website": {"inactive": "Set the CRM status to Inactive instead (facility closed). Parent company "
                                     "unchanged."},
}
SOP_KINDS = ("reparent", "chow_create", "chow_link", "mark_duplicate")


def override_form(p):
    """What the edit form offers for this proposal. Address fields identify the facility: they are shown read-only
    (fix proposals may leave them unchanged) so an edit can never break the website-to-account match."""
    edits = []
    for i, act in enumerate(p["payload"]["actions"]):
        if act["op"] == "create" or p["kind"] in ("rename", "fix_fields"):
            edits += [{"step": i, "field": f, "label": label(f), "value": v, "editable": f in VALUE_FIELDS,
                       "excludable": p["kind"] == "fix_fields", "choices": CARE_TYPES if f == "care_type" else None}
                      for f, v in act["fields"].items()
                      if f in VALUE_FIELDS or (f in ADDRESS_FIELDS + ("status",) and p["kind"] == "fix_fields")]
    notes = [{"step": i, "value": act.get("note_append") or act["fields"].get("note", "")}
             for i, act in enumerate(p["payload"]["actions"]) if act.get("note_append") or "note" in act["fields"]]
    return {"fields": edits, "notes": notes, "resolutions": RESOLUTIONS.get(p["kind"], {})}


def _validate(field, value):
    if field in ("name", "billing_street", "billing_city") and not value:
        return f"{label(field)} can't be empty"
    if field == "billing_state" and not re.fullmatch(r"[A-Z]{2}", value):
        return "State must be a 2-letter code"
    if field == "billing_zip" and not re.fullmatch(r"\d{5}", value):
        return "ZIP must be 5 digits"
    if field == "care_type" and value not in CARE_TYPES:
        return "Care type must be one of: " + ", ".join(CARE_TYPES)
    return None


def build_override(p, form, crm):
    """Rebuild a proposal from the reviewer's edits. The browser never sends API operations: only these
    whitelisted inputs. Returns (revised_proposal, edits, errors)."""
    errors, kind = [], p["kind"]
    reason = (form.get("override_reason") or "").strip()
    if len(reason) < 10:
        errors.append("Give an override reason (at least 10 characters).")
    fix_fields_now = set(p["payload"]["actions"][0]["fields"]) - {"note"} if kind == "fix_fields" else set()
    for key in form:
        f = key.split("__")[-1]
        if key.startswith("value__") and f not in VALUE_FIELDS:
            errors.append(f"{label(f)} can't be retyped: it identifies the facility. Leave it unchanged or reject."
                          if f in ADDRESS_FIELDS else f"{label(f)} can't be edited by reviewers.")
        if key.startswith("exclude__") and f not in fix_fields_now:
            errors.append(f"{label(f)} can't be edited by reviewers.")
    resolution = form.get("resolution") or "recommended"
    if resolution != "recommended" and resolution not in RESOLUTIONS.get(kind, {}):
        errors.append("That resolution isn't allowed for this proposal type.")
    noted = {n["step"] for n in override_form(p)["notes"]}
    for key in form:
        if key.startswith("note__") and (form.get(key) or "").strip():
            step = key.split("__", 1)[1]
            if not step.isdigit() or int(step) not in noted:
                errors.append("A note can only be edited on the steps the form offers; this step takes no note.")
    if errors:
        return None, None, errors

    edits = {"resolution": resolution, "values": {}, "excluded": [], "note": None}
    target_id = next((a["fields"]["parent_id"] for a in p["payload"]["actions"] if a["op"] == "create"), None)
    live = {}

    def get(aid):
        if aid not in live:
            live[aid] = crm.get_account(aid)
        return live[aid]

    # The proposal's own assumptions (identity, parent, links, billing, values replaced) must still hold on the live
    # CRM before anything is rebuilt. They are never refreshed to whatever the CRM says now.
    for act in p["payload"]["actions"]:
        if act["op"] != "patch":
            continue
        a = get(act["account_id"])
        changed = [f"{label(k)} was {v!r}, now {a.get(k)!r}" for k, v in (act.get("expect") or {}).items()
                   if not _same(v, a.get(k))]
        if changed:
            errors.append(f"The CRM record {act['account_id']} changed since this proposal ({'; '.join(changed)}). "
                          "Run the pipeline to re-evaluate, or refer it. Nothing was written.")

    if resolution == "recommended":
        if kind in SOP_KINDS:  # business rules recalculated on the latest CRM data
            a = get(p["subject"])
            state = billing_state(a)
            if kind == "reparent" and state != "transfer":
                errors.append("The account now has billing history and an unpaid balance (or unreadable billing). "
                              "The CHOW rule forbids a direct move. Run the pipeline to re-evaluate.")
            if kind in ("chow_create", "chow_link") and state != "chow":
                errors.append("The account no longer has confirmed revenue and an unpaid balance. The CHOW rule no "
                              "longer applies as proposed. Run the pipeline to re-evaluate.")
            if kind == "mark_duplicate" and state != "transfer":
                errors.append("This record now has billing to protect and can't be retired as a duplicate.")
        actions = copy.deepcopy(p["payload"]["actions"])
        for i, act in enumerate(actions):
            for f in list(act["fields"]):
                if f == "note" or not (act["op"] == "create" or kind in ("rename", "fix_fields")):
                    continue
                if kind == "fix_fields" and form.get(f"exclude__{i}__{f}"):
                    del act["fields"][f]
                    act.get("expect", {}).pop(f, None)
                    edits["excluded"].append(f)
                    continue
                if f in VALUE_FIELDS and f"value__{i}__{f}" in form:
                    v = form[f"value__{i}__{f}"].strip()
                    err = _validate(f, v)
                    if err:
                        errors.append(err)
                    elif v != act["fields"][f]:
                        edits["values"][f] = {"recommended": act["fields"][f], "reviewer": v}
                        act["fields"][f] = v
            if kind == "fix_fields" and not [f for f in act["fields"] if f != "note"]:
                errors.append("Keep at least one field, or reject the proposal instead.")
            note = (form.get(f"note__{i}") or "").strip()
            if note:
                old = act.get("note_append") if act["op"] == "patch" else act["fields"].get("note")
                if note != old:
                    edits["note"] = note
                    if act["op"] == "patch":
                        act["note_append"] = note
                    else:
                        act["fields"]["note"] = note
        new_kind = kind
        title = f"Override of #{p['id']}: {p['title']}"
    else:
        a = get(p["subject"])
        status = "Needs Review" if resolution == "needs_review" else "Inactive"
        # The note describes the FINAL action. The original action's note (e.g. "Duplicate of ...") is never reused.
        note = (form.get("resolution_note") or "").strip() or _resolution_note(p, kind, resolution, reason)
        edits["note"] = note
        actions = [{"op": "patch", "account_id": p["subject"], "fields": {"status": status}, "note_append": note,
                    "expect": _snap(a, LIVE_FIELDS + BILLING_FIELDS)}]
        if p["payload"]["actions"][0].get("same_facility"):  # the same match must still hold when it's written
            actions[0]["same_facility"] = p["payload"]["actions"][0]["same_facility"]
        new_kind = "set_status"
        title = f"Override of #{p['id']}: set CRM status of '{a.get('name')}' to {status}"
    if errors:
        return None, edits, errors

    by_id = {}
    for act in actions:
        if act["op"] == "patch":
            a = get(act["account_id"])
            by_id[a["account_id"]] = a
    for acc in p["evidence"].get("accounts") or []:
        by_id.setdefault(acc["account_id"], acc)
    if target_id:
        by_id.setdefault(target_id, {"account_id": target_id, "name": config.TARGET_PARENT_NAME})
    ev = {k: v for k, v in p["evidence"].items() if k != "diff"}
    ev.update(original_kind=p["evidence"].get("original_kind") or kind, override_reason=reason, edits=edits)
    if kind in SOP_KINDS or new_kind == "set_status":
        ev["sop"] = _sop_text(get(p["subject"])) if not p["subject"].startswith("site:") else ev.get("sop")
    revised = {"kind": new_kind, "category": "Reviewer override", "subject": p["subject"], "title": title,
               "actions": actions, "evidence": ev, "plan": _plan(actions, by_id), "origin": "override",
               "target_parent_id": p["payload"].get("target_parent_id")}
    _attach_diffs([revised], by_id)
    return revised, edits, []


def _resolution_note(p, kind, resolution, reason):
    if kind == "mark_duplicate":
        match = p["payload"]["actions"][0]["fields"].get("duplicate_of_account", "")
        return (f"A proposed duplicate match with {match} was not confirmed; record kept active and flagged for review. "
                f"Reviewer reason: {reason}")
    if kind == "reparent":
        return (f"Listed on {config.WEBSITE_LABEL}, but the proposed parent change to {TARGET} was not approved; "
                f"flagged for review. Reviewer reason: {reason}")
    if kind == "flag_off_website":
        return (f"Not listed on {config.WEBSITE_LABEL}; reviewer recorded the facility as closed (Inactive). Parent "
                f"unchanged. Reviewer reason: {reason}")
    return f"Reviewer override ({resolution}). Reviewer reason: {reason}"


def _plan(actions, by_id):
    out = []
    for act in actions:
        if act["op"] == "create":
            pid = act["fields"].get("parent_id")
            out.append(f"POST /accounts: create '{act['fields'].get('name')}' under "
                       f"{by_id.get(pid, {}).get('name', pid)}")
        else:
            ch = ", ".join(f"{label(k)} → {'<new account id>' if v == '$new' else v}" for k, v in act["fields"].items())
            out.append(f"PATCH {act['account_id']}: {ch}" + ("; append note" if act.get("note_append") else ""))
    return out


def preview_hash(revised):
    return hashlib.sha256(json.dumps(revised["actions"], sort_keys=True, default=str).encode()).hexdigest()[:16]


def override_ledger_units(original, log, crm):
    """After an override executes: remember each originally proposed field change as decided, using the value the
    CRM holds now. A later run that proposes the same change again (from today's value) is then hidden."""
    from .store import units, _s
    new_id = next((e["account_id"] for e in log if e.get("op") == "create"), None)
    cache, out = {}, []

    def get(aid):
        if aid not in cache:
            cache[aid] = crm.get_account(aid)
        return cache[aid]
    for subj, field, frm, to in units(original):
        out.append((subj, field, frm, to))  # the original change as proposed
        if field.startswith("new."):
            if new_id:
                f = field[4:]
                out.append((new_id, f, _s(get(new_id).get(f)), to))
        else:
            out.append((subj, field, _s(get(subj).get(field)), to))
    return sorted(set(out))
