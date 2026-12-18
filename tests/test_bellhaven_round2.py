"""Bellhaven second review. Disposable Demo copy only, no .env required.

From the project root, keeping tests/test_independent_review.py available:
    BELLHAVEN_MODE=demo python -m pytest -q /path/to/test_bellhaven_round2.py
The file can also be copied to tests/. It reuses the public fake CRM,
temporary review DB, offline guard and real Flask form helpers from round 1.
All identifiers and changes below are synthetic. No app source is patched.
"""
from copy import deepcopy
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path.cwd() / "tests"))
from test_independent_review import (  # noqa: E402
    approve, captured_approval, ctx, edit, offline, record, review, store, web,
)


def saved(f, p):
    return web.hydrate(store.get(f.con, p["id"]))


def retry_if_offered(f, p):
    row = saved(f, p)
    if row["status"] in ("partial", "failed") and not row.get("obsolete"):
        approve(f, row)


def relist(f, account):
    f.sites.append(dict(f.sites[0], slug="/communities/returned", name=account["name"],
                        street=account["billing_street"], city=account["billing_city"],
                        state=account["billing_state"], zip=account["billing_zip"]))


# A. A card can still be the latest stored version while the live CRM has changed.

def test_a1_new_ar_protects_old_account_from_sibling_rename(ctx):
    p = record(ctx, "14B", "rename")
    form = captured_approval(ctx, p)
    a = ctx.crm.db[p["subject"]]
    assert a["lifetime_revenue"] > 0 and a["outstanding_ar"] == 0
    a["outstanding_ar"] = 50
    before = deepcopy(a)
    approve(ctx, p, form)
    assert a == before, "An old-owner record now requiring CHOW was renamed"


def test_a2_defer_old_transfer_cannot_write_to_newly_protected_account(ctx):
    p = record(ctx, "03", "reparent")
    a = ctx.crm.db[p["subject"]]
    a["outstanding_ar"] = 100
    before = deepcopy(a)
    edit(ctx, p, "needs_review")
    assert a == before, "A stale transfer override wrote a status or note to the protected account"


def test_a3_edited_chow_cannot_replace_newly_existing_link(ctx):
    p = record(ctx, "05", "chow_create")
    a = ctx.crm.db[p["subject"]]
    a["chow_current_account"] = "DEMO-ACC-15A"
    before = deepcopy(ctx.crm.db)
    edit(ctx, p, value__0__name="Norwalk branch")
    assert ctx.crm.db == before, "An override created another successor or replaced an existing link"


def test_a4_only_link_may_be_written_to_old_chow_account(ctx):
    # Contract check. The UI offers a note on the NEW account only.
    p = record(ctx, "05", "chow_create")
    a = ctx.crm.db[p["subject"]]
    before = deepcopy(a)
    edit(ctx, p, note__1="This note is outside the allowed new-account step")
    assert {k: v for k, v in a.items() if k not in ("chow_current_account", "updated_at")} == {
        k: v for k, v in before.items() if k not in ("chow_current_account", "updated_at")}


@pytest.mark.parametrize("key,kind,changed", [
    ("03", "reparent", "03"), ("05", "chow_create", "05"),
    ("15B", "chow_link", "15A"), ("12B", "mark_duplicate", "12A"),
    ("10", "fix_fields", "10"),
])
def test_a5_conflicting_live_street_invalidates_match(ctx, key, kind, changed):
    p = record(ctx, key, kind)
    form = captured_approval(ctx, p)
    ctx.crm.db["DEMO-ACC-" + changed]["billing_street"] = "900 Unrelated Boulevard"
    before = deepcopy(ctx.crm.db)
    approve(ctx, p, form)
    assert ctx.crm.db == before, f"{kind} proceeded with a conflicting street"


def test_a6_control_valid_transfer_then_rename_still_works(ctx):
    move = record(ctx, "14B", "reparent")
    rename = record(ctx, "14B", "rename")
    approve(ctx, move)
    approve(ctx, rename)
    assert saved(ctx, move)["status"] == saved(ctx, rename)["status"] == "approved"


# B. Retry is an approval too. Reconciliation must cover failures as well as referrals.

def test_b1_failed_departure_link_cannot_write_after_relisting(ctx):
    p = record(ctx, "21A", "chow_link")
    ctx.crm.fail_next_update = True
    approve(ctx, p)
    assert saved(ctx, p)["status"] == "failed"
    a = ctx.crm.db[p["subject"]]
    relist(ctx, a)
    ctx.run()
    retry_if_offered(ctx, p)
    assert not a["chow_current_account"], "Retry linked away a relisted facility"


def test_b2_incomplete_scrape_also_suspends_failed_absence_action(ctx):
    p = record(ctx, "23", "flag_off_website")
    ctx.crm.fail_next_update = True
    approve(ctx, p)
    assert saved(ctx, p)["status"] == "failed"
    ctx.sites = ctx.sites[:11]
    ctx.run()
    retry_if_offered(ctx, p)
    assert ctx.crm.db[p["subject"]]["status"] == "Active"


def test_b3_rerun_cannot_link_to_an_unverified_partial_create(ctx, monkeypatch):
    p = record(ctx, "05", "chow_create")
    create = ctx.crm.create_account
    monkeypatch.setattr(ctx.crm, "create_account", lambda fields: create(dict(fields, billing_zip="")))
    approve(ctx, p)
    assert saved(ctx, p)["status"] == "partial" and ctx.crm.n == 1
    ctx.run()
    new_card = record(ctx, "05", "chow_link")
    if new_card:
        approve(ctx, new_card)
    assert not ctx.crm.db[p["subject"]]["chow_current_account"], "New card bypassed failed ZIP verification"


def partial_chow(f):
    p = record(f, "05", "chow_create")
    f.crm.fail_next_update = True
    approve(f, p)
    row = saved(f, p)
    assert row["status"] == "partial" and f.crm.n == 1
    return row, row["result"]["log"][0]["account_id"]


def test_b4_preflight_outage_must_not_lose_prior_create_id(ctx, monkeypatch):
    p, first = partial_chow(ctx)
    # A transient GET failure on retry, followed by a corrected address.
    with monkeypatch.context() as local:
        def outage(*args, **kwargs):
            raise RuntimeError("temporary read outage")
        local.setattr(ctx.crm, "get_account", outage)
        approve(ctx, p)
    ctx.crm.db[first]["billing_zip"] = "44858"
    retry_if_offered(ctx, p)
    assert ctx.crm.n == 1, "The successful POST was forgotten and issued a second time"
    assert not ctx.crm.db[p["subject"]]["chow_current_account"], "The approved ZIP no longer matches"


def test_b5_retry_must_not_link_to_an_account_that_is_now_historical(ctx):
    p, first = partial_chow(ctx)
    ctx.crm.db[first]["chow_current_account"] = "DEMO-ACC-15A"
    retry_if_offered(ctx, p)
    assert not ctx.crm.db[p["subject"]]["chow_current_account"]


def test_b6_control_ordinary_retry_uses_exact_created_record(ctx):
    p, first = partial_chow(ctx)
    retry_if_offered(ctx, p)
    assert ctx.crm.n == 1 and ctx.crm.db[p["subject"]]["chow_current_account"] == first


# C. Render business exceptions as usable, accurate evidence.

def test_c1_missing_ar_on_departure_does_not_break_the_queue(ctx):
    ctx.crm.db["DEMO-ACC-21A"]["outstanding_ar"] = None
    ctx.run()
    p = record(ctx, "21A")
    assert p and p["kind"] == "billing_hold"
    assert ctx.c.get("/").status_code == 200
    assert ctx.c.get(f"/p/{p['id']}").status_code == 200
    assert not any(key == "same_facility" and "website listing" in label.lower()
                   for key, label in review.checklist(p)["human"])


def test_c2_ambiguous_successors_are_not_reported_as_zero_candidates(ctx):
    ctx.crm.db["DEMO-ACC-21C"] = dict(ctx.crm.db["DEMO-ACC-21B"], account_id="DEMO-ACC-21C",
                                     parent_id="DEMO-P-RIV", parent_name="Riverway Living (Parent Account)")
    ctx.run()
    p = record(ctx, "21A")
    assert p["kind"] == "flag_off_website" and len(p["evidence"]["accounts"]) == 3
    assert not any("none, so no new owner" in detail.lower()
                   for _, _, detail in review.checklist(p)["system"])


def test_c3_unreadable_nonfinite_ar_should_not_abort_the_run(ctx):
    ctx.crm.db["DEMO-ACC-03"]["outstanding_ar"] = "NaN"
    ctx.run()
    assert record(ctx, "03")["kind"] == "billing_hold"
    assert ctx.c.get("/").status_code == 200


def test_c4_policy_unidentified_parent_is_not_confirmed_ownership(ctx):
    ctx.crm.db["DEMO-ACC-21B"].update(parent_id="", parent_name="")
    ctx.run()
    p = record(ctx, "21A", "chow_link")
    if p:
        approve(ctx, p)
    assert not ctx.crm.db["DEMO-ACC-21A"]["chow_current_account"], "There is no named successor owner to confirm"
