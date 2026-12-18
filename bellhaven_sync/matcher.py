"""Match website communities to CRM accounts and turn differences into proposals.

A proposal is a self-contained, reviewable change:
    kind      machine type (reparent, chow_create, rename, fix_fields, create,
              mark_duplicate, chow_link, flag_off_website)
    category  label shown to the reviewer
    subject   account_id or "site:<slug>" the proposal is about
    actions   ordered API operations executed on approval
    evidence  website record, CRM records, match signals, near-misses, SOP check

Nothing here writes to the CRM.
"""
import math

from . import config
from .normalize import (
    clean, is_po_box, map_care_types, name_similarity, names_equivalent,
    phone10, street_parts, zip5,
)

STRONG_NAME_SIM = 0.85
NEAR_MISS_LOCAL_SIM = 0.4
NEAR_MISS_ANYWHERE_SIM = 0.75


# ---------- record views ----------------------------------------------------

def site_view(s):
    return {"name": s.get("name", ""), "street": s.get("street", ""), "city": s.get("city", ""),
            "state": s.get("state", ""), "zip": s.get("zip", ""), "phone": s.get("phone", "")}


def acct_view(a):
    return {"name": a.get("name", ""), "street": a.get("billing_street", ""), "city": a.get("billing_city", ""),
            "state": a.get("billing_state", ""), "zip": a.get("billing_zip", ""), "phone": a.get("phone", "")}


def is_parent_account(a):
    return (a.get("name") or "").endswith("(Parent Account)")


def billing(a):
    """(revenue, ar) as floats, or None for a value that is missing/malformed/non-finite. Never silently 0."""
    def num(x):
        if x is None or isinstance(x, bool) or (isinstance(x, str) and not x.strip()):
            return None
        try:
            v = float(x)
        except (TypeError, ValueError):
            return None
        return v if math.isfinite(v) else None  # "NaN" / "inf" are unreadable, never a number to compare
    return num(a.get("lifetime_revenue")), num(a.get("outstanding_ar"))


def billing_unclear(a):
    rev, ar = billing(a)
    return rev is None or ar is None or rev < 0 or ar < 0


def billing_state(a):
    """'unknown'  revenue or unpaid balance missing/unreadable: no ownership decision can be made;
    'chow'     revenue > 0 AND unpaid balance > 0: the CHOW rule applies (old account kept as is);
    'transfer' anything else: the account may be moved (re-parented) or retired directly."""
    if billing_unclear(a):
        return "unknown"
    rev, ar = billing(a)
    return "chow" if rev > 0 and ar > 0 else "transfer"


def billing_protected(a):
    """Never moved and never retired: confirmed CHOW billing, or billing we cannot read."""
    return billing_state(a) != "transfer"


def money(x):
    try:
        v = float(x)
    except (TypeError, ValueError):
        return f"{x!r} (unreadable)"
    if not math.isfinite(v):
        return f"{x!r} (unreadable)"
    return f"${v:,.2f}" if v != int(v) else f"${v:,.0f}"


# Re-checked at write time. Every write checks its record was not retired or made historical in the meantime
# (RETIRE_FIELDS); parent and billing are checked where they decide the action; status where the action writes it.
# Sibling proposals for the same facility (e.g. re-parent, then rename) therefore don't invalidate each other.
RETIRE_FIELDS = ("duplicate_of_account", "chow_current_account")
LIVE_FIELDS = ("parent_id", "status") + RETIRE_FIELDS
BILLING_FIELDS = ("lifetime_revenue", "outstanding_ar")
OWNERSHIP_GUARD = ("parent_id",) + RETIRE_FIELDS + BILLING_FIELDS


def _snap(a, fields):
    return {k: a.get(k, "") for k in fields}


def _requires_live(target, why, parent_id=None):
    """Execution precondition on another record: it must still be live (not retired, not historical) and,
    if given, under `parent_id`. Checked against the CRM at approval time, never from the stored snapshot."""
    return {"account_id": target["account_id"], "why": why,
            "equals": {"parent_id": parent_id if parent_id is not None else target.get("parent_id", ""),
                       "duplicate_of_account": "", "chow_current_account": ""},
            "not": {"status": "Inactive"}}


def _same_facility(s, accounts, strength):
    """Execution precondition: the match the proposal rests on must still hold on the LIVE records.
    With a website listing, each account is compared with the saved listing ('matched' = street, or the PO Box
    fallback; 'address' = street only). Without one (off-website), the accounts must still share a street address."""
    return {"site": site_view(s) if s else None, "accounts": [a["account_id"] for a in accounts], "strength": strength}


def short(a):
    return f"{a['name']} [{a['account_id']}]"


# ---------- comparison ------------------------------------------------------

def compare(x, y):
    """Compare two record views. Returns match signals."""
    nx, sx = street_parts(x["street"])
    ny, sy = street_parts(y["street"])
    same_state = x["state"].upper() == y["state"].upper() and bool(x["state"])
    same_city = clean(x["city"]) == clean(y["city"]) and bool(x["city"])
    same_zip = zip5(x["zip"]) == zip5(y["zip"]) and bool(zip5(x["zip"]))
    both_numbered = bool(nx and ny)
    street_equal = both_numbered and nx == ny and sx == sy
    sig = {
        "street_equal": street_equal,
        "street_conflict": both_numbered and not street_equal,
        "same_state": same_state, "same_city": same_city, "same_zip": same_zip,
        "phone_match": bool(phone10(x["phone"])) and phone10(x["phone"]) == phone10(y["phone"]),
        "name_sim": name_similarity(x["name"], y["name"]),
        "po_box": is_po_box(x["street"]) or is_po_box(y["street"]),
    }
    # Strong: same building (number + street) in the same state, and city or zip agrees.
    sig["address_match"] = street_equal and same_state and (same_city or same_zip)
    # Medium: no conflicting street (e.g. CRM has a PO box), same city/state/zip,
    # and either the phone matches or the name is essentially the same.
    sig["fallback_match"] = (not sig["street_conflict"] and same_state and same_city and same_zip
                             and (sig["phone_match"] or sig["name_sim"] >= STRONG_NAME_SIM))
    sig["matched"] = sig["address_match"] or sig["fallback_match"]
    return sig


def describe(sig, other_label="website"):
    out = []
    if sig["address_match"]:
        out.append("Street address matches (number + street, normalized)")
        if not sig["same_zip"]:
            out.append("…but ZIP differs")
    elif sig["fallback_match"]:
        out.append("Matched on name/phone + city/state/ZIP (street could not be compared"
                   + (": PO Box)" if sig["po_box"] else ")"))
    out.append(f"Phone {'matches' if sig['phone_match'] else 'differs from'} {other_label}")
    out.append(f"Name similarity {sig['name_sim']:.2f} (brand word ignored)")
    return out


# ---------- main ------------------------------------------------------------

def build_proposals(sites, accounts, *, contacts=None, target_parent_name=config.TARGET_PARENT_NAME,
                    allow_off_website=True, care_map=config.CARE_TYPE_MAP):
    target = next((a for a in accounts if a["name"] == target_parent_name), None)
    if not target:
        raise ValueError(f"Parent account '{target_parent_name}' not found in CRM")
    tid, tname = target["account_id"], target["name"]

    # Active contacts per account: used as identity evidence and to warn before retiring a record.
    contacts_by = {}
    for c in contacts or []:
        if c.get("is_active", True):
            contacts_by.setdefault(c.get("account_id"), []).append(
                {"name": c.get("name", ""), "title": c.get("title", "")})

    def with_contacts(ev):
        ev["contacts"] = {a["account_id"]: contacts_by.get(a["account_id"], []) for a in ev["accounts"]}
        return ev

    def admin_match(s, a):
        admin = clean(s.get("administrator", ""))
        return bool(admin) and any(clean(c["name"]) == admin for c in contacts_by.get(a["account_id"], []))

    def protected(a):
        """Wrong parent AND billing-protected (confirmed CHOW or unreadable): never the survivor, never moved."""
        return a.get("parent_id") != tid and billing_protected(a)

    facilities = [a for a in accounts if not is_parent_account(a)]
    # Records already retired (duplicates) or preserved for billing (CHOW old) are history, not candidates.
    live = [a for a in facilities if not a.get("duplicate_of_account") and not a.get("chow_current_account")]

    proposals, matches = [], []

    # 1) score every site against every live account; each account is claimed by its best site
    pair_sig = {}
    for s in sites:
        for a in live:
            sig = compare(site_view(s), acct_view(a))
            if sig["matched"]:
                pair_sig[(s["slug"], a["account_id"])] = sig
    best_site_for = {}
    for (slug, aid), sig in pair_sig.items():
        score = (sig["address_match"], sig["phone_match"], sig["name_sim"])
        if aid not in best_site_for or score > best_site_for[aid][1]:
            best_site_for[aid] = (slug, score)

    by_id = {a["account_id"]: a for a in accounts}
    claimed = set()

    for s in sites:
        sv = site_view(s)
        cluster = [by_id[aid] for aid, (slug, _) in best_site_for.items() if slug == s["slug"]]
        offerings = map_care_types(s.get("offerings"), care_map)
        near = _near_misses(s, live, {a["account_id"] for a in cluster})

        if not cluster:
            proposals.append(_create(s, sv, offerings, tid, tname, near))
            matches.append({"site": s["slug"], "result": "new"})
            continue

        claimed.update(a["account_id"] for a in cluster)
        sig_of = lambda a: pair_sig[(s["slug"], a["account_id"])]  # noqa: E731
        # Survivor, step 1: a CHOW-protected record (wrong parent + revenue + unpaid balance) is never the
        # survivor while another candidate exists; it stays as billing history and is linked instead.
        pool = [a for a in cluster if not protected(a)] or cluster
        # Step 2: billing history > already under Bellhaven > contact = website administrator > phone > name.
        survivor = sorted(pool, key=lambda a: (
            not (billing(a)[0] or 0) > 0,
            a.get("parent_id") != tid,
            not admin_match(s, a),
            not sig_of(a)["phone_match"],
            not names_equivalent(a["name"], s["name"]),
            -sig_of(a)["name_sim"],
            a["account_id"],
        ))[0]
        sig = sig_of(survivor)
        signals = describe(sig)
        if admin_match(s, survivor):
            signals.append(f"A contact on this CRM record is the website's administrator ({s.get('administrator')})")
        if len(cluster) > 1:
            signals.append(f"{len(cluster)} CRM records describe this facility; keeping {short(survivor)} "
                           "(rule: never a CHOW-protected record > has revenue history > already under Bellhaven > "
                           "contact is the website administrator > phone match > name match > lowest id)")
        base_ev = with_contacts({"site": s, "accounts": [survivor] + [a for a in cluster if a is not survivor],
                                 "signals": signals, "near_misses": near, "match": sig,
                                 "admin_match": admin_match(s, survivor)})
        losers = [a for a in cluster if a is not survivor]
        changes = []

        # 1a) parent
        chow_pending = False
        if survivor.get("parent_id") != tid:
            if billing_state(survivor) == "unknown":
                if survivor.get("status") != "Needs Review":  # already flagged: nothing more to propose
                    proposals.append(_billing_hold(survivor, base_ev, facility=_same_facility(s, [survivor], "matched"),
                                                   title=f"{survivor['name']}: should move to "
                                                   f"{tname}, but billing fields are unreadable → Needs Review",
                                                   note=f"Listed on {config.WEBSITE_LABEL} ({s['url']}) so it likely "
                                                        f"belongs under {tname}; parent not changed because "
                                                        "lifetime_revenue/outstanding_ar could not be read."))
                chow_pending = True
            elif billing_state(survivor) == "chow":
                proposals.append(_chow_create(s, sv, offerings, survivor, tid, tname, base_ev, len(losers)))
                chow_pending = True
            else:
                proposals.append(_reparent(s, survivor, tid, tname, base_ev))
            changes.append("parent")

        if not chow_pending:
            # 1b) name
            if survivor["name"].strip() != s["name"].strip():
                cosmetic = names_equivalent(survivor["name"], s["name"])
                proposals.append(_rename(s, survivor, cosmetic, base_ev))
                changes.append("name")
            # 1c) address / care type / status
            fix = _field_fixes(s, sv, survivor, offerings, sig)
            if fix:
                proposals.append(_fix_fields(s, survivor, fix, base_ev))
                changes.append("fields")
            # 1d) other records for the same facility. Both links require a verified same-facility match
            #     (street address, not the weaker name/phone fallback).
            if losers:
                changes.append("duplicates")
            for l in losers:
                same_place = sig_of(l)["address_match"] and sig["address_match"]
                lev = with_contacts(dict(base_ev, match=sig_of(l)))
                if not same_place:
                    base_ev["signals"].append(f"{short(l)} may also be this facility (name/phone evidence only); "
                                              "not proposed as a duplicate without a street-address match")
                elif billing_state(l) == "unknown":
                    # Unknown billing blocks every ownership decision: no link, no retirement. Flag it instead.
                    if l.get("status") != "Needs Review":
                        proposals.append(_billing_hold(
                            l, dict(lev, accounts=[l, survivor]), facility=_same_facility(s, [l, survivor], "address"),
                            title=f"{l['name']} [{l['account_id']}]: second record for {s['name']}, but its billing "
                                  "fields are unreadable → Needs Review",
                            note=f"Same address as {survivor['account_id']} ({survivor['name']}); not linked or retired "
                                 "because lifetime_revenue/outstanding_ar could not be read."))
                elif billing_state(l) == "chow" and l.get("parent_id") != tid:
                    # CHOW link only to a current account verified as the same facility AND already under the
                    # correct parent. Otherwise wait: the link is proposed on a later run, once it qualifies.
                    if survivor.get("parent_id") == tid:
                        proposals.append(_chow_link(l, survivor, s, lev, tid,
                                                    reason="old-owner record of a facility now under Bellhaven"))
                    else:
                        base_ev["signals"].append(f"{short(l)} has billing history and an unpaid balance; its CHOW link "
                                                  "will be proposed once the kept record is confirmed under Bellhaven")
                else:
                    # Retire as a duplicate. Approval stays blocked until the kept record is live under Bellhaven
                    # (e.g. its re-parent was approved), and, if this record itself has an unpaid balance, entirely.
                    proposals.append(_mark_duplicate(l, survivor, s, lev, require_parent=tid))

        matches.append({"site": s["slug"], "result": "matched", "survivor": survivor["account_id"],
                        "cluster": [a["account_id"] for a in cluster], "changes": changes})

    # 2) Bellhaven accounts that no website community claimed
    if allow_off_website:
        for a in live:
            if a.get("parent_id") != tid or a["account_id"] in claimed or a.get("status") == "Inactive":
                continue
            others = [b for b in live if b is not a and b.get("parent_id") != tid
                      and compare(acct_view(a), acct_view(b))["address_match"]]
            ev = {"site": None, "accounts": [a] + others, "near_misses": [], "absence_based": True,
                  "signals": ["Not found among the communities on the Bellhaven website"]}
            if len(others) > 1 or (others and not others[0].get("parent_id")):
                # Several possible successors, or one with no parent company: the new operator isn't identified.
                # Never pick one by ID; flag for review.
                listing = "; ".join(f"{short(b)} under {b.get('parent_name') or 'no parent company'}" for b in others)
                if len(others) > 1:
                    ev["signals"].append(f"Several other CRM records share this street address: {listing}. The new "
                                         "owner is ambiguous, so no link or duplicate is proposed")
                    ev["successor_state"] = "ambiguous"
                else:
                    ev["signals"].append(f"Another CRM record shares this street address but has no parent company: "
                                         f"{listing}. The new operator isn't identified, so no link or duplicate is "
                                         "proposed")
                    ev["successor_state"] = "unidentified"
                if a.get("status") != "Needs Review":
                    proposals.append(_flag_off_website(a, with_contacts(ev)))
            elif others:
                new_owner = others[0]
                ev["accounts"] = [a, new_owner]
                ev["successor_unverified"] = True
                ev["signals"].append(f"Another CRM record at the same street address is under "
                                     f"{new_owner.get('parent_name') or 'no parent'}: {short(new_owner)}")
                ev["signals"].append("The new owner is inferred from the CRM, not confirmed by an outside source; "
                                     "the reviewer must confirm it")
                with_contacts(ev)
                state = billing_state(a)
                if state == "unknown":
                    if a.get("status") != "Needs Review":
                        proposals.append(_billing_hold(
                            a, ev, facility=_same_facility(None, [a, new_owner], "address"),
                            title=f"{a['name']}: not on Bellhaven's website and billing fields are unreadable "
                                         "→ Needs Review",
                            note=f"Not listed on {config.WEBSITE_LABEL}; {new_owner['account_id']} at the same address "
                                 "may be the new owner. Not linked because lifetime_revenue/outstanding_ar could not "
                                 "be read."))
                elif state == "chow":
                    proposals.append(_chow_link(a, new_owner, None, ev, None, reason="facility appears sold"))
                else:
                    proposals.append(_mark_duplicate(a, new_owner, None, ev, require_parent=None))
            elif a.get("status") != "Needs Review":
                proposals.append(_flag_off_website(a, with_contacts(ev)))
            matches.append({"account": a["account_id"], "result": "off_website"})

    for p in proposals:  # the executor's SOP invariant needs to know which parent is "correct"
        p["target_parent_id"] = tid
    _attach_diffs(proposals, by_id)
    return proposals, matches


def _attach_diffs(proposals, by_id):
    """Before → after rows for every field each proposal would write (shown in the review app)."""
    def label(field, value):
        if field in ("parent_id", "chow_current_account", "duplicate_of_account") and value in by_id:
            return f"{by_id[value]['name']} [{value}]"
        return value
    for p in proposals:
        rows = []
        for step, act in enumerate(p["actions"], start=1):
            if act["op"] == "create":
                for k, v in act["fields"].items():
                    rows.append({"step": step, "target": "new account", "field": k, "before": "",
                                 "after": label(k, v)})
            else:
                a = by_id.get(act["account_id"], {})
                for k, v in act["fields"].items():
                    after = f"id of the account created in step {step - 1}" if v == "$new" else label(k, v)
                    rows.append({"step": step, "target": act["account_id"], "field": k,
                                 "before": label(k, a.get(k, "")) or "(empty)", "after": after})
                if act.get("note_append"):
                    rows.append({"step": step, "target": act["account_id"], "field": "note",
                                 "before": a.get("note") or "(empty)",
                                 "after": "existing note kept + “" + act["note_append"] + "”"})
        p["evidence"]["diff"] = rows


# ---------- helpers that build each proposal type ---------------------------

def _near_misses(s, live, exclude):
    sv, out = site_view(s), []
    for a in live:
        if a["account_id"] in exclude or is_parent_account(a):
            continue
        sig = compare(sv, acct_view(a))
        if sig["same_state"] and sig["same_city"] and sig["name_sim"] >= NEAR_MISS_LOCAL_SIM:
            why = "same city, similar name, but different street" + ("" if sig["phone_match"] else " and phone")
        elif sig["name_sim"] >= NEAR_MISS_ANYWHERE_SIM:
            why = f"similar name but located in {a.get('billing_city')}, {a.get('billing_state')}"
        else:
            continue
        out.append({"account": a, "why": why, "name_sim": sig["name_sim"]})
    return sorted(out, key=lambda x: -x["name_sim"])[:3]


def _new_account_fields(s, offerings, tid, note):
    return {
        "name": s["name"], "parent_id": tid,
        "billing_street": s["street"], "billing_city": s["city"], "billing_state": s["state"],
        "billing_zip": s["zip"], "phone": s.get("phone", ""),
        "care_type": offerings[0] if offerings else "", "status": "Active", "note": note,
    }


def _create(s, sv, offerings, tid, tname, near):
    note = f"Created by bellhaven-sync from {config.WEBSITE_LABEL} listing {s['url']}."
    signals = ["No CRM account matches this address (or name + phone in the same city)"]
    if s.get("discovered_via", "directory") != "directory":
        signals.append(f"Community is {s['discovered_via']} (not in the paginated directory)")
    return {
        "kind": "create", "category": "New facility", "subject": f"site:{s['slug']}",
        "title": f"Create {s['name']} ({s['city']}, {s['state']}) under {tname}",
        "actions": [{"op": "create", "ref": "new", "fields": _new_account_fields(s, offerings, tid, note),
                     "dedupe": {"zip": s["zip"], "parent_id": tid, "street": s["street"]}}],
        "evidence": {"site": s, "accounts": [], "signals": signals, "near_misses": near,
                     "sop": None},
        "plan": [f"POST /accounts: '{s['name']}', parent = {tname}, {s['street']}, {s['city']}, {s['state']} {s['zip']}"],
    }


def _sop_text(a):
    if billing_state(a) == "unknown":
        return (f"lifetime_revenue {a.get('lifetime_revenue')!r}, outstanding_ar {a.get('outstanding_ar')!r}: missing or "
                "malformed → treated as protected. The parent is not changed until billing values are confirmed.")
    rev, ar = billing(a)
    if rev > 0 and ar > 0:
        return (f"lifetime_revenue {money(rev)} > 0 AND outstanding_ar {money(ar)} > 0 → billing must keep the old "
                "account: do NOT change its parent; create a new account and link it via chow_current_account.")
    text = (f"lifetime_revenue {money(rev)}, outstanding_ar {money(ar)} → not both > 0, so the existing account "
            "is re-parented directly.")
    if rev == 0 and ar > 0:
        text += " Unusual: AR without revenue history. Verify with billing before approving."
    return text


def _billing_hold(a, ev, title, note, facility):
    return {
        "kind": "billing_hold", "category": "Billing data unclear", "subject": a["account_id"],
        "title": title,
        "actions": [{"op": "patch", "account_id": a["account_id"], "fields": {"status": "Needs Review"},
                     "note_append": note, "expect": _snap(a, LIVE_FIELDS + BILLING_FIELDS),
                     "same_facility": facility}],
        "evidence": {**ev, "sop": _sop_text(a)},
        "plan": [f"PATCH {a['account_id']}: status → Needs Review; append note. Parent unchanged."],
    }


def _reparent(s, a, tid, tname, ev):
    return {
        "kind": "reparent", "category": "Wrong parent → re-parent", "subject": a["account_id"],
        "title": f"{a['name']}: move from {a.get('parent_name') or '(no parent)'} to {tname}",
        "actions": [{"op": "patch", "account_id": a["account_id"], "fields": {"parent_id": tid},
                     "note_append": f"Parent changed from {a.get('parent_name') or 'none'} to {tname}: "
                                    f"community listed on {config.WEBSITE_LABEL} ({s['url']}).",
                     "expect": _snap(a, OWNERSHIP_GUARD), "same_facility": _same_facility(s, [a], "matched")}],
        "evidence": {**ev, "sop": _sop_text(a)},
        "plan": [f"PATCH {a['account_id']}: parent_id {a.get('parent_name') or '(none)'} → {tname}; append note"],
    }


def _chow_create(s, sv, offerings, old, tid, tname, ev, n_losers):
    note = (f"Created by bellhaven-sync (change of ownership). Previous account {old['account_id']} under "
            f"{old.get('parent_name') or 'no parent'} kept for billing history. Source: {s['url']}.")
    signals = list(ev["signals"])
    if n_losers:
        signals.append(f"{n_losers} other record(s) at this address will be re-evaluated on the next run, "
                       "after the new account exists")
    return {
        "kind": "chow_create", "category": "Wrong parent → CHOW (billing SOP)", "subject": old["account_id"],
        "title": f"{old['name']}: CHOW from {old.get('parent_name') or '(no parent)'} to {tname} (old account preserved)",
        "actions": [
            {"op": "create", "ref": "new", "fields": _new_account_fields(s, offerings, tid, note),
             "dedupe": {"zip": s["zip"], "parent_id": tid, "street": s["street"]}},
            {"op": "patch", "account_id": old["account_id"], "fields": {"chow_current_account": "$new"},
             "expect": _snap(old, OWNERSHIP_GUARD), "same_facility": _same_facility(s, [old], "matched")},
        ],
        "evidence": {**ev, "signals": signals, "sop": _sop_text(old)},
        "plan": [f"POST /accounts: '{s['name']}' under {tname} (address from website)",
                 f"PATCH {old['account_id']}: chow_current_account = <new id>. Nothing else on the old account changes."],
    }


def _rename(s, a, cosmetic, ev):
    return {
        "kind": "rename", "category": "Name formatting" if cosmetic else "Outdated name",
        "subject": a["account_id"],
        "title": f"Rename '{a['name']}' → '{s['name']}'",
        "actions": [{"op": "patch", "account_id": a["account_id"], "fields": {"name": s["name"]},
                     "note_append": f"Renamed from '{a['name']}' to match {config.WEBSITE_LABEL} ({s['url']}).",
                     "expect": dict(_snap(a, RETIRE_FIELDS), name=a["name"]),
                     "same_facility": _same_facility(s, [a], "matched")}],
        "evidence": {**ev, "sop": None},
        "plan": [f"PATCH {a['account_id']}: name → '{s['name']}'; append note with old name"],
    }


def _field_fixes(s, sv, a, offerings, sig):
    fix = {}
    if is_po_box(a.get("billing_street")) or not (a.get("billing_street") or "").strip():
        fix["billing_street"] = s["street"]
    if zip5(a.get("billing_zip")) != zip5(s["zip"]):
        fix["billing_zip"] = s["zip"]
    if clean(a.get("billing_city")) != clean(s["city"]):
        fix["billing_city"] = s["city"]
    if (a.get("billing_state") or "").upper() != s["state"].upper():
        fix["billing_state"] = s["state"]
    if offerings and a.get("care_type") not in offerings:
        fix["care_type"] = offerings[0]
    if a.get("status") == "Inactive":  # listed on the website, so operating. Never auto-clear a human "Needs Review".
        fix["status"] = "Active"
    return fix


def _fix_fields(s, a, fix, ev):
    labels = {"billing_street": "street", "billing_zip": "ZIP", "billing_city": "city", "billing_state": "state",
              "care_type": "care type", "status": "status"}
    before = {k: a.get(k, "") for k in fix}
    desc = ", ".join(f"{labels[k]} '{before[k]}' → '{v}'" for k, v in fix.items())
    return {
        "kind": "fix_fields", "category": "Field correction", "subject": a["account_id"],
        "title": f"{a['name']}: {desc}",
        "actions": [{"op": "patch", "account_id": a["account_id"], "fields": fix,
                     "note_append": "Corrected from " + config.WEBSITE_LABEL + f" ({s['url']}); previous values: "
                                    + "; ".join(f"{k}={before[k]!r}" for k in fix),
                     "expect": dict(_snap(a, RETIRE_FIELDS), **before),
                     "same_facility": _same_facility(s, [a], "matched")}],
        "evidence": {**ev, "sop": None},
        "plan": [f"PATCH {a['account_id']}: {desc}; append note with previous values"],
    }


def _mark_duplicate(loser, survivor, s, ev, require_parent):
    where = f"{loser.get('billing_street')}, {loser.get('billing_city')}"
    why = ("the kept record must be live under Bellhaven Senior Living (approve its re-parent first)"
           if require_parent else "the new owner's record must still be live and under the same parent")
    return {
        "kind": "mark_duplicate", "category": "Duplicate record", "subject": loser["account_id"],
        "title": f"Mark '{loser['name']}' [{loser['account_id']}] ({loser.get('parent_name') or 'no parent'}) "
                 f"as duplicate of '{survivor['name']}' [{survivor['account_id']}]",
        "actions": [{"op": "patch", "account_id": loser["account_id"],
                     "fields": {"duplicate_of_account": survivor["account_id"], "status": "Inactive"},
                     "note_append": f"Duplicate of {survivor['account_id']} ({survivor['name']}): same facility at {where}.",
                     "expect": _snap(loser, ("status",) + RETIRE_FIELDS + BILLING_FIELDS),
                     "requires": [_requires_live(survivor, why, require_parent)],
                     "same_facility": _same_facility(s, [loser, survivor], "address")}],
        "evidence": {**ev, "accounts": [loser, survivor], "sop": _dup_sop(loser)},
        "plan": [f"PATCH {loser['account_id']}: duplicate_of_account = {survivor['account_id']}, status = Inactive; append note"],
    }


def _dup_sop(a):
    if billing_protected(a):
        return (f"Losing record has lifetime_revenue {money(a.get('lifetime_revenue'))} and outstanding_ar "
                f"{money(a.get('outstanding_ar'))}: it carries billing that must not be retired. Approval is "
                "disabled; refer it to Billing.")
    return (f"Losing record has lifetime_revenue {money(a.get('lifetime_revenue'))}, outstanding_ar "
            f"{money(a.get('outstanding_ar'))} (not both > 0, so nothing billing needs is retired); parent is not changed.")


def _chow_link(old, current, s, ev, require_parent, reason):
    why = ("the current account must be live under Bellhaven Senior Living" if require_parent
           else "the new owner's record must still be live and under the same parent")
    return {
        "kind": "chow_link", "category": "CHOW link (billing SOP)", "subject": old["account_id"],
        "title": f"{old['name']}: {reason}; link to {current['name']} ({current.get('parent_name') or 'no parent'})",
        "actions": [{"op": "patch", "account_id": old["account_id"],
                     "fields": {"chow_current_account": current["account_id"]},
                     "expect": _snap(old, OWNERSHIP_GUARD),
                     "requires": [_requires_live(current, why, require_parent)],
                     "same_facility": _same_facility(s, [old, current], "address")}],
        "evidence": {**ev, "accounts": [old, current], "sop": _sop_text(old)},
        "plan": [f"PATCH {old['account_id']}: chow_current_account = {current['account_id']}. "
                 "Parent, status and note left exactly as they are."],
    }


def _flag_off_website(a, ev):
    why = {"ambiguous": "several other CRM records at this address are possible new operators, so none is linked",
           "unidentified": "another CRM record at this address has no parent company, so the new operator isn't "
                           "identified"}.get(ev.get("successor_state"),
                                             "no other CRM record at this address identifies a new operator")
    return {
        "kind": "flag_off_website", "category": "No longer on website", "subject": a["account_id"],
        "title": f"{a['name']} ({a.get('billing_city')}, {a.get('billing_state')}): not on Bellhaven website → Needs Review",
        "actions": [{"op": "patch", "account_id": a["account_id"], "fields": {"status": "Needs Review"},
                     "note_append": f"Not listed on {config.WEBSITE_LABEL}; {why}. Parent left unchanged pending "
                                    "research.",
                     "expect": _snap(a, LIVE_FIELDS)}],
        "evidence": {**ev, "sop": "Parent is not changed (new owner unknown), so the CHOW rule does not apply."},
        "plan": [f"PATCH {a['account_id']}: status → Needs Review; append note. Parent unchanged."],
    }


# ---------- field-level restriction (used when some fields were already decided) -------------

DIVISIBLE_KINDS = {"rename", "fix_fields"}


def restrict_fields(p, keep):
    """Rebuild an independently-editable proposal with only the fields in `keep`.
    Returns None if nothing is left. Atomic proposals (CHOW, re-parent, ...) are never split."""
    if p["kind"] not in DIVISIBLE_KINDS:
        return p
    ev = {k: v for k, v in p["evidence"].items() if k != "diff"}
    site, acct = ev["site"], ev["accounts"][0]
    fields = {k: v for k, v in p["actions"][0]["fields"].items() if k in keep}
    if not fields:
        return None
    if p["kind"] == "rename":
        q = _rename(site, acct, p["category"] == "Name formatting", ev)
    else:
        q = _fix_fields(site, acct, fields, ev)
    q["target_parent_id"] = p.get("target_parent_id")
    _attach_diffs([q], {a["account_id"]: a for a in ev["accounts"]})
    return q
