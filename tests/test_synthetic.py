"""Public test suite on the synthetic demo dataset (bellhaven_sync/demo_data). No network, no real CRM:
execution tests use MemoryCRM (in memory) or DemoCRM (a file in a temp folder) and a temporary database.

    pytest -q
"""
import copy
import json
import sys
from collections import Counter
from pathlib import Path

import pytest
from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from bellhaven_sync import config, demo, review, store  # noqa: E402
from bellhaven_sync.crm import CRM  # noqa: E402
from bellhaven_sync.executor import ExecutionError, StaleProposal, execute  # noqa: E402
from bellhaven_sync.matcher import build_proposals  # noqa: E402
from bellhaven_sync.normalize import street_parts  # noqa: E402
from bellhaven_sync.pipeline import run  # noqa: E402

SITES = demo.load_seed("website.json")
ACCTS = demo.load_seed("crm_accounts.json")
CONTACTS = demo.load_seed("crm_contacts.json")
BH = "DEMO-P-BH"


def props(sites=SITES, accts=ACCTS):
    return build_proposals(sites, accts, contacts=CONTACTS)[0]


def kinds_for(ps, subject):
    return sorted(p["kind"] for p in ps if p["subject"] == subject)


def acct(accts, aid):
    return next(a for a in accts if a["account_id"] == aid)


def site(sites, slug_part):
    return next(s for s in sites if slug_part in s["slug"])


def crm_of(accts=ACCTS):
    return demo.MemoryCRM(accts, CONTACTS)


@pytest.fixture
def con(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "demo")
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "demo" / "state.db")
    return store.connect()


def run_once(con, crm, sites=SITES):
    return run(con, verbose=False, crm=crm, scrape_fn=lambda: (copy.deepcopy(sites), []))


def pending(con):
    return [dict(r) for r in con.execute("SELECT * FROM proposals WHERE status='pending'")]


def reject_row(con, r):
    pp = json.loads(r["payload"])
    store.record_units(con, r["id"], store.units({"actions": pp["actions"], "subject": r["subject"]}), "rejected")
    store.set_status(con, r["id"], "rejected")


# ---------- matching: every scenario in build_demo_data.py --------------------------------------

def test_address_normalization():
    assert street_parts("215 W Water St") == street_parts("215 West Water Street")
    assert street_parts("455 Harding Way W") == street_parts("455 Harding Way West")
    assert street_parts("5100 Sebring-Warner Rd") == street_parts("5100 Sebring Warner Road")
    assert street_parts("PO Box 212") == (None, None)


def test_scenario_outcomes():
    ps = props()
    assert len(ps) == 28
    assert Counter(p["kind"] for p in ps) == Counter(
        {"mark_duplicate": 6, "reparent": 5, "rename": 4, "fix_fields": 4, "create": 4, "chow_link": 2,
         "chow_create": 1, "billing_hold": 1, "flag_off_website": 1})
    for clean in ("DEMO-ACC-01", "DEMO-ACC-02", "DEMO-ACC-20", "DEMO-ACC-24", "DEMO-ACC-25", "DEMO-ACC-30"):
        assert kinds_for(ps, clean) == []                        # S01 S02 S20 clean, S24 S25 untouched, noise
    assert kinds_for(ps, "DEMO-ACC-03") == ["reparent"]          # S03 revenue, no AR
    assert kinds_for(ps, "DEMO-ACC-04") == ["reparent"]          # S04 no parent
    assert kinds_for(ps, "DEMO-ACC-05") == ["chow_create"]       # S05 revenue AND AR
    assert kinds_for(ps, "DEMO-ACC-07") == ["billing_hold"]      # S07 unreadable billing
    assert kinds_for(ps, "DEMO-ACC-08") == ["rename"]            # S08 rebrand
    assert kinds_for(ps, "DEMO-ACC-10") == ["fix_fields"]        # S10 ZIP typo
    assert kinds_for(ps, "DEMO-ACC-11") == ["fix_fields"]        # S11 PO Box
    assert kinds_for(ps, "DEMO-ACC-23") == ["flag_off_website"]  # S23 gone, owner unknown
    assert kinds_for(ps, "DEMO-ACC-26") == ["fix_fields"]        # S26 care type
    assert kinds_for(ps, "DEMO-ACC-27") == ["fix_fields"]        # S27 Inactive but listed
    created = {p["actions"][0]["fields"]["name"] for p in ps if p["kind"] == "create"}
    assert created == {"Bellhaven of Wauseon", "Cedar Bluff Manor", "Bellhaven at Lakeview Commons",
                       "Bellhaven of Lexington"}                 # S17 + decoys S18 S19 S20 not matched


def test_decoys_are_shown_as_rejected_alternatives():
    ps = {p["actions"][0]["fields"]["name"]: p for p in props() if p["kind"] == "create"}
    near = lambda n: {m["account"]["account_id"] for m in ps[n]["evidence"]["near_misses"]}  # noqa: E731
    assert near("Cedar Bluff Manor") == {"DEMO-ACC-18"}
    assert near("Bellhaven at Lakeview Commons") == {"DEMO-ACC-19"}
    assert "DEMO-ACC-20" in near("Bellhaven of Lexington")


def test_homepage_only_community_is_found():
    assert site(SITES, "meadows-of-bryan")["discovered_via"] == "linked from / only"


def test_sop_never_reparents_revenue_plus_ar():
    for p in props():
        if p["kind"] == "reparent":
            a = p["evidence"]["accounts"][0]
            assert not ((a["lifetime_revenue"] or 0) > 0 and (a["outstanding_ar"] or 0) > 0)


def test_zero_revenue_with_ar_is_flagged():
    p = next(p for p in props() if p["subject"] == "DEMO-ACC-06")
    assert p["kind"] == "reparent" and "Unusual" in p["evidence"]["sop"]


def test_admin_contact_decides_survivor_and_loser_contacts_surface():
    dup = next(p for p in props() if p["subject"] == "DEMO-ACC-13A")
    assert dup["actions"][0]["fields"]["duplicate_of_account"] == "DEMO-ACC-13B"
    assert dup["evidence"]["contacts"]["DEMO-ACC-13A"]


def test_revenue_history_survives_over_empty_copy():                # S14
    ps = props()
    assert sorted(kinds_for(ps, "DEMO-ACC-14B")) == ["rename", "reparent"]
    dup = next(p for p in ps if p["subject"] == "DEMO-ACC-14A")
    assert dup["actions"][0]["fields"]["duplicate_of_account"] == "DEMO-ACC-14B"


def test_existing_current_account_reused_no_third_account():        # S15
    ps = props()
    link = next(p for p in ps if p["subject"] == "DEMO-ACC-15B")
    assert link["kind"] == "chow_link" and link["actions"][0]["fields"] == {"chow_current_account": "DEMO-ACC-15A"}
    crm = crm_of()
    for p in ps:
        execute({"actions": p["actions"]}, crm=crm)
    troy = [a for a in crm.list_accounts() if a["billing_zip"] == "45373"]
    assert len(troy) == 2 and crm.db["DEMO-ACC-15B"]["parent_id"] == "DEMO-P-SUM"


def test_chow_link_waits_until_current_account_is_under_bellhaven():
    accts = copy.deepcopy(ACCTS)
    acct(accts, "DEMO-ACC-15A")["parent_id"] = ""
    ps = props(accts=accts)
    assert "chow_link" not in kinds_for(ps, "DEMO-ACC-15B")
    rep = next(p for p in ps if p["subject"] == "DEMO-ACC-15A")
    assert rep["kind"] == "reparent" and any("will be proposed once" in s for s in rep["evidence"]["signals"])


def test_sold_facility_off_website():                                # S21, S22
    ps = props()
    link = next(p for p in ps if p["subject"] == "DEMO-ACC-21A")
    assert link["kind"] == "chow_link" and link["evidence"]["successor_unverified"]
    assert set(link["actions"][0]["fields"]) == {"chow_current_account"}
    dup = next(p for p in ps if p["subject"] == "DEMO-ACC-22A")
    assert dup["actions"][0]["fields"]["duplicate_of_account"] == "DEMO-ACC-22B"


def test_needs_review_is_never_auto_cleared():
    accts = copy.deepcopy(ACCTS)
    acct(accts, "DEMO-ACC-01")["status"] = "Needs Review"
    assert kinds_for(props(accts=accts), "DEMO-ACC-01") == []


# ---------- reruns and field-level decisions ------------------------------------------------------

def test_reject_all_then_rerun_proposes_nothing(con):
    crm = crm_of()
    run_once(con, crm)
    for r in pending(con):
        reject_row(con, r)
    res = run_once(con, crm)
    assert res["inserted"] == 0 and res["suppressed"] == 28 and pending(con) == []


def test_rejected_a_to_b_resurfaces_when_crm_becomes_c(con):
    crm = crm_of()
    run_once(con, crm)
    r = next(r for r in pending(con) if r["subject"] == "DEMO-ACC-08")
    reject_row(con, r)
    assert run_once(con, crm)["inserted"] == 0
    crm.db["DEMO-ACC-08"]["name"] = "Willow Glen Memory Care"
    run_once(con, crm)
    again = [r for r in pending(con) if r["subject"] == "DEMO-ACC-08"]
    assert len(again) == 1 and "Willow Glen Memory Care" in again[0]["title"]


def test_partial_coverage_name_and_street(con):
    """Rejected name + street. Website street then changes: only the street returns; the name stays out."""
    sites = copy.deepcopy(SITES)
    site(sites, "van-wert")["name"] = "Bellhaven Prairie of Van Wert"
    crm = crm_of()
    run_once(con, crm, sites)
    mine = [r for r in pending(con) if r["subject"] == "DEMO-ACC-11"]
    assert {r["kind"] for r in mine} == {"rename", "fix_fields"}
    for r in mine:
        reject_row(con, r)
    site(sites, "van-wert")["street"] = "1177 Ervin Rd"
    run_once(con, crm, sites)
    mine = [r for r in pending(con) if r["subject"] == "DEMO-ACC-11"]
    assert [r["kind"] for r in mine] == ["fix_fields"]
    assert json.loads(mine[0]["payload"])["actions"][0]["fields"] == {"billing_street": "1177 Ervin Rd"}


def test_partial_coverage_inside_one_proposal(con):
    accts = copy.deepcopy(ACCTS)
    acct(accts, "DEMO-ACC-11")["care_type"] = "Assisted Living"
    sites = copy.deepcopy(SITES)
    crm = crm_of(accts)
    run_once(con, crm, sites)
    r = next(r for r in pending(con) if r["subject"] == "DEMO-ACC-11")
    assert set(json.loads(r["payload"])["actions"][0]["fields"]) == {"billing_street", "care_type"}
    reject_row(con, r)
    site(sites, "van-wert")["street"] = "1177 Ervin Rd"
    run_once(con, crm, sites)
    r = next(r for r in pending(con) if r["subject"] == "DEMO-ACC-11")
    assert json.loads(r["payload"])["actions"][0]["fields"] == {"billing_street": "1177 Ervin Rd"}


def test_chow_is_never_split(con):
    crm = crm_of()
    sites = copy.deepcopy(SITES)
    run_once(con, crm, sites)
    reject_row(con, next(r for r in pending(con) if r["kind"] == "chow_create"))
    site(sites, "norwalk")["phone"] = "(419) 555-0199"
    run_once(con, crm, sites)
    r = next(r for r in pending(con) if r["kind"] == "chow_create")
    assert [a["op"] for a in json.loads(r["payload"])["actions"]] == ["create", "patch"]


def test_pending_item_refreshed_not_duplicated(con):
    crm = crm_of()
    run_once(con, crm)
    run_once(con, crm)
    assert con.execute("SELECT COUNT(*) FROM proposals").fetchone()[0] == 28


def test_applied_changes_converge():
    crm = crm_of()
    for _ in range(3):
        for p in props(accts=crm.list_accounts()):
            execute({"actions": p["actions"]}, crm=crm)
    assert props(accts=crm.list_accounts()) == []
    assert crm.db["DEMO-ACC-05"]["chow_current_account"] and crm.db["DEMO-ACC-05"]["parent_id"] == "DEMO-P-SUM"


# ---------- execution safety --------------------------------------------------------------------

def test_double_approve_is_claimed_once(con):
    run_once(con, crm_of())
    pid = pending(con)[0]["id"]
    assert store.claim(con, pid) is True and store.claim(con, pid) is False


def test_chow_partial_failure_resumes_without_second_create():
    crm = crm_of()
    p = next(p for p in props() if p["kind"] == "chow_create")
    crm.fail_next_update = True
    with pytest.raises(ExecutionError) as e:
        execute({"actions": p["actions"]}, crm=crm)
    assert e.value.wrote_something and e.value.log[0]["op"] == "create"
    created = crm.n
    log = execute({"actions": p["actions"]}, crm=crm)
    assert crm.n == created and "reused" in log[0]["skipped"]
    assert crm.db["DEMO-ACC-05"]["chow_current_account"] == log[0]["account_id"]


def test_readback_catches_silent_api_failure():
    crm = crm_of()
    crm.ignore_fields = {"parent_id"}
    with pytest.raises(ExecutionError):
        execute({"actions": next(p for p in props() if p["subject"] == "DEMO-ACC-03")["actions"]}, crm=crm)


def test_stale_proposal_is_not_written():
    crm = crm_of()
    p = next(p for p in props() if p["subject"] == "DEMO-ACC-03")
    crm.db["DEMO-ACC-03"]["outstanding_ar"] = 999
    with pytest.raises(StaleProposal):
        execute({"actions": p["actions"]}, crm=crm)
    assert crm.db["DEMO-ACC-03"]["parent_id"] == "DEMO-P-OAK"


# ---------- reviewer features through the app ----------------------------------------------------

@pytest.fixture
def client(con):
    import app as appmod
    crm = crm_of()
    appmod.app.config["CRM_FACTORY"] = lambda: crm
    appmod.app.config["SCRAPE_FN"] = lambda: (copy.deepcopy(SITES), [])
    run_once(con, crm)
    c = appmod.app.test_client()
    c.crm, c.con = crm, con
    return c


def _pid(con, subject, kind=None):
    q, args = "SELECT id FROM proposals WHERE status='pending' AND subject=?", [subject]
    if kind:
        q, args = q + " AND kind=?", args + [kind]
    return con.execute(q, args).fetchone()[0]


def _seen(client, pid):
    """The reviewer name the proposal's page shows (sent back with every decision as reviewer_seen)."""
    page = BeautifulSoup(client.get(f"/p/{pid}").data, "html.parser")
    tag = page.select_one('input[name="reviewer_seen"]')
    return tag["value"] if tag else ""


def _confirm_all(client, pid):
    """What the card's form sends: the page's version and reviewer, plus every human confirmation ticked."""
    row = dict(store.get(client.con, pid))
    p = dict(row, payload=json.loads(row["payload"]), evidence=json.loads(row["evidence"]))
    return ({f"confirm__{k}": "1" for k, _ in review.checklist(p)["human"]}
            | {"version": row["version"], "reviewer_seen": _seen(client, pid)})


def _version(con, pid):
    return store.get(con, pid)["version"]


def _hidden(page, action_suffix):
    """Hidden inputs of the form whose action ends with action_suffix (what the browser would post back)."""
    form = BeautifulSoup(page, "html.parser").select_one(f'form[action$="{action_suffix}"]')
    assert form is not None, page[:300]
    return {t["name"]: t.get("value", "") for t in form.select("input[type=hidden][name]")}


def _override(client, pid, form, confirms):
    form = dict(form, version=_version(client.con, pid), reviewer_seen=_seen(client, pid))
    page = client.post(f"/p/{pid}/preview", data=form).data.decode()
    assert "Nothing has been written yet" in page, page[page.find("err-list"):][:400]
    return client.post(f"/p/{pid}/override",
                       data=_hidden(page, "/override") | {f"confirm__{c}": "1" for c in confirms})


def test_every_card_renders(client):
    html = client.get("/").data.decode()
    assert html.count('class="card"') == 28 and "What happened?" in html and "DEMO MODE" in html
    for r in client.con.execute("SELECT * FROM proposals"):
        p = dict(r, payload=json.loads(r["payload"]), evidence=json.loads(r["evidence"]))
        assert review.explain(p)["what"] and review.checklist(p)["human"]
        assert review.confidence(p)[0] in review.LEVEL and review.risk(p)[0] in review.LEVEL
    for url in ("/?show=escalated", "/?show=attention", "/?sort=type", "/history", "/demo/crm",
                "/demo/crm/DEMO-ACC-05", "/demo/communities/bellhaven-of-norwalk", "/health"):
        assert client.get(url).status_code == 200, url


def test_browsing_changes_nothing(client):
    before_crm = copy.deepcopy(client.crm.db)
    before = [tuple(r) for r in client.con.execute("SELECT id, status FROM proposals ORDER BY id")]
    pid = _pid(client.con, "DEMO-ACC-08")
    for url in ("/", "/?sort=type", f"/p/{pid}", f"/p/{pid}/edit", "/history", "/demo/crm/DEMO-ACC-08"):
        client.get(url)
    client.post(f"/p/{pid}/preview", data={"override_reason": "just looking at the preview", "value__0__name": "X Y",
                                           "version": _version(client.con, pid), "reviewer_seen": _seen(client, pid)})
    assert client.crm.db == before_crm
    assert [tuple(r) for r in client.con.execute("SELECT id, status FROM proposals ORDER BY id")] == before
    assert client.con.execute("SELECT COUNT(*) FROM decision_units").fetchone()[0] == 0


def test_checklist_marks_fallback_match_as_warning(client):
    row = dict(store.get(client.con, _pid(client.con, "DEMO-ACC-11")))
    p = dict(row, payload=json.loads(row["payload"]), evidence=json.loads(row["evidence"]))
    assert {lbl: st for lbl, st, _ in review.checklist(p)["system"]}["Street address matches"] == "warn"


def test_risk_and_confidence_are_independent(client):
    row = dict(store.get(client.con, _pid(client.con, "DEMO-ACC-05")))
    p = dict(row, payload=json.loads(row["payload"]), evidence=json.loads(row["evidence"]))
    assert review.risk(p)[0] == "High" and review.confidence(p)[0] in ("High", "Medium")
    row = dict(store.get(client.con, _pid(client.con, "DEMO-ACC-09")))
    p = dict(row, payload=json.loads(row["payload"]), evidence=json.loads(row["evidence"]))
    assert review.risk(p)[0] == "Low"


def test_approve_requires_human_confirmations(client):
    pid = _pid(client.con, "DEMO-ACC-10")
    client.post(f"/p/{pid}/approve", data={})
    assert store.get(client.con, pid)["status"] == "pending" and client.crm.db["DEMO-ACC-10"]["billing_zip"] == "43087"
    client.post(f"/p/{pid}/approve", data=_confirm_all(client, pid))
    assert store.get(client.con, pid)["status"] == "approved" and client.crm.db["DEMO-ACC-10"]["billing_zip"] == "43078"


def test_refer_for_review_never_writes_and_stays_single(client):
    before = copy.deepcopy(client.crm.db)
    pid = _pid(client.con, "DEMO-ACC-21A")
    client.post(f"/p/{pid}/refer", data={"team": "Billing", "esc_reason": "Ownership unclear", "esc_notes": "verify"})
    assert store.get(client.con, pid)["status"] == "escalated" and client.crm.db == before
    run_once(client.con, client.crm)
    rows = client.con.execute("SELECT status FROM proposals WHERE subject='DEMO-ACC-21A'").fetchall()
    assert [r["status"] for r in rows] == ["escalated"]
    assert "Referred to Billing" in client.get("/?show=escalated&team=Billing").data.decode()
    client.post(f"/p/{pid}/return", data={"note": "Billing confirmed the sale"})
    assert store.get(client.con, pid)["status"] == "pending" and client.crm.db == before


def test_escalated_item_can_be_approved_later(client):
    pid = _pid(client.con, "site:/communities/bellhaven-of-wauseon")
    client.post(f"/p/{pid}/refer", data={"team": "Data Operations", "esc_reason": "Data quality issue"})
    client.post(f"/p/{pid}/approve", data=_confirm_all(client, pid))
    assert store.get(client.con, pid)["status"] == "approved" and store.open_escalation(client.con, pid) is None


def test_override_edit_value_then_rerun_respects_it(client):
    pid = _pid(client.con, "DEMO-ACC-08")
    _override(client, pid, {"override_reason": "Marketing confirmed the full legal name", "resolution": "recommended",
                            "value__0__name": "Bellhaven Willow Glen Memory Care"},
              ["revised_ok", "same_facility", "value_ok"])
    child = client.con.execute("SELECT * FROM proposals WHERE parent_proposal_id=?", (pid,)).fetchone()
    assert store.get(client.con, pid)["status"] == "overridden" and child["status"] == "approved"
    assert client.crm.db["DEMO-ACC-08"]["name"] == "Bellhaven Willow Glen Memory Care"
    run_once(client.con, client.crm)
    assert not client.con.execute("SELECT 1 FROM proposals WHERE status='pending' AND subject='DEMO-ACC-08'").fetchone()


def test_override_duplicate_to_needs_review(client):
    pid = _pid(client.con, "DEMO-ACC-16C")
    _override(client, pid, {"override_reason": "Data Ops wants to verify the Summit record", "resolution": "needs_review"},
              ["revised_ok"])
    a = client.crm.db["DEMO-ACC-16C"]
    assert a["status"] == "Needs Review" and a["duplicate_of_account"] == "" and a["parent_id"] == "DEMO-P-SUM"
    run_once(client.con, client.crm)
    assert not client.con.execute("SELECT 1 FROM proposals WHERE status='pending' AND subject='DEMO-ACC-16C'").fetchone()


def test_override_cannot_touch_protected_fields_or_skip_preview(client):
    pid = _pid(client.con, "DEMO-ACC-05")
    for bad in ("value__0__parent_id", "value__1__chow_current_account", "value__0__outstanding_ar",
                "exclude__1__chow_current_account"):
        page = client.post(f"/p/{pid}/preview", data={"override_reason": "trying to bypass the rule", bad: "x",
                                                     "version": _version(client.con, pid),
                                                     "reviewer_seen": _seen(client, pid)})
        assert "can&#39;t be edited by reviewers" in page.data.decode()
    client.post(f"/p/{pid}/override", data={"override_reason": "no preview", "resolution": "recommended",
                                            "phash": "forged"})
    assert store.get(client.con, pid)["status"] == "pending" and client.crm.n == 0


def test_override_rechecks_billing_rule_on_live_data(client):
    pid = _pid(client.con, "DEMO-ACC-03")
    client.crm.db["DEMO-ACC-03"]["outstanding_ar"] = 2500
    page = client.post(f"/p/{pid}/preview", data={"override_reason": "editing the note only",
                                                 "resolution": "recommended", "note__0": "call ops first",
                                                 "version": _version(client.con, pid),
                                                 "reviewer_seen": _seen(client, pid)})
    assert "CHOW rule forbids a direct move" in page.data.decode()


def test_override_excludes_one_field(client):
    accts = copy.deepcopy(ACCTS)
    acct(accts, "DEMO-ACC-11")["care_type"] = "Assisted Living"
    client.crm.db = {a["account_id"]: a for a in accts}
    run_once(client.con, client.crm)
    pid = _pid(client.con, "DEMO-ACC-11")
    _override(client, pid, {"override_reason": "Billing mails invoices to the PO Box; fix care type only",
                            "resolution": "recommended", "exclude__0__billing_street": "1"},
              ["revised_ok", "same_facility", "value_ok"])
    a = client.crm.db["DEMO-ACC-11"]
    assert a["billing_street"] == "PO Box 212" and a["care_type"] == "Skilled Nursing"
    run_once(client.con, client.crm)
    assert not client.con.execute("SELECT 1 FROM proposals WHERE status='pending' AND subject='DEMO-ACC-11'").fetchone()


def test_audit_trail_page(client):
    pid = _pid(client.con, "DEMO-ACC-23")
    client.post(f"/p/{pid}/reject", data={"reason": "Evidence insufficient", "note": "will call the facility"})
    html = client.get(f"/p/{pid}").data.decode()
    assert "Evidence insufficient" in html and "Decisions remembered for future runs" in html


# ---------- demo mode -----------------------------------------------------------------------------

def test_demo_first_launch_initializes_then_preserves_progress(con):
    assert demo.ensure_initialized() is True
    assert len(pending(con)) == 28 and (config.DATA_DIR / "crm.json").exists()
    pid = pending(con)[0]["id"]
    store.set_status(con, pid, "rejected")
    assert demo.ensure_initialized() is False                  # second launch: nothing reset
    assert store.get(con, pid)["status"] == "rejected"


def test_demo_crm_persists_and_reset_restores(con):
    demo.ensure_initialized()
    crm = demo.DemoCRM()
    crm.update_account("DEMO-ACC-10", {"billing_zip": "43078"})
    assert demo.DemoCRM().get_account("DEMO-ACC-10")["billing_zip"] == "43078"   # survives a restart
    store.set_status(con, pending(con)[0]["id"], "rejected")
    res = demo.reset()
    assert res["inserted"] == 28 and demo.DemoCRM().get_account("DEMO-ACC-10")["billing_zip"] == "43087"
    assert con.execute("SELECT COUNT(*) FROM proposals WHERE status != 'pending'").fetchone()[0] == 0


def test_demo_can_never_use_the_assessment_crm(monkeypatch):
    import app as appmod
    monkeypatch.setitem(appmod.app.config, "CRM_FACTORY", CRM)
    with pytest.raises(RuntimeError):
        appmod.get_crm()
    assert config.API_TOKEN == ""                               # the token is not even loaded in demo mode


def test_demo_reset_refused_outside_demo_mode(monkeypatch):
    monkeypatch.setattr(config, "IS_DEMO", False)
    with pytest.raises(RuntimeError):
        demo.reset()
    with pytest.raises(RuntimeError):
        demo.ensure_initialized()


# ---------- regressions from the independent review (Dec 2026) ----------------------------------------

def test_stale_page_cannot_approve_or_reject_refreshed_content(client):
    pid = _pid(client.con, "DEMO-ACC-08")
    old_page = _confirm_all(client, pid)                       # what the reviewer's open tab holds
    sites = copy.deepcopy(SITES)
    site(sites, "willow-glen")["name"] = "Bellhaven Willow Glen Memory Care"
    run_once(client.con, client.crm, sites)                        # same proposal id, new content
    client.post(f"/p/{pid}/approve", data=old_page)
    client.post(f"/p/{pid}/reject", data={"reason": "Evidence insufficient", "version": old_page["version"]})
    assert store.get(client.con, pid)["status"] == "pending"
    assert client.crm.db["DEMO-ACC-08"]["name"] == "Willow Glen Retirement Home"
    client.post(f"/p/{pid}/approve", data=_confirm_all(client, pid))   # the current page works
    assert client.crm.db["DEMO-ACC-08"]["name"] == "Bellhaven Willow Glen Memory Care"


def test_obsolete_referral_cannot_be_approved_and_closes_cleanly(client):
    pid = _pid(client.con, "DEMO-ACC-23")
    client.post(f"/p/{pid}/refer", data={"team": "Sales Operations", "esc_reason": "Ownership unclear"})
    a = acct(ACCTS, "DEMO-ACC-23")
    sites = SITES + [dict(SITES[0], slug="/communities/coshocton-again", name=a["name"], street=a["billing_street"],
                          city=a["billing_city"], state=a["billing_state"], zip=a["billing_zip"])]
    run_once(client.con, client.crm, sites)
    row = store.get(client.con, pid)
    assert row["status"] == "escalated" and row["obsolete"] == 1
    client.post(f"/p/{pid}/approve", data=_confirm_all(client, pid))
    assert client.crm.db["DEMO-ACC-23"]["status"] == "Active"
    client.post(f"/p/{pid}/return", data={"note": "reappeared on the website"})
    assert store.get(client.con, pid)["status"] == "superseded" and store.open_escalation(client.con, pid) is None


def test_duplicate_waits_for_its_prerequisite_then_succeeds(client):
    dup = _pid(client.con, "DEMO-ACC-14A")                         # kept record 14B is still under Oakridge
    client.post(f"/p/{dup}/approve", data=_confirm_all(client, dup))
    assert store.get(client.con, dup)["status"] == "pending"       # blocked, not consumed, nothing written
    assert client.crm.db["DEMO-ACC-14A"]["status"] == "Active"
    move = _pid(client.con, "DEMO-ACC-14B", "reparent")
    client.post(f"/p/{move}/approve", data=_confirm_all(client, move))
    client.post(f"/p/{dup}/approve", data=_confirm_all(client, dup))
    assert client.crm.db["DEMO-ACC-14A"]["duplicate_of_account"] == "DEMO-ACC-14B"


def test_sibling_proposals_do_not_invalidate_each_other(client):
    for kind in ("reparent", "rename"):                            # Xenia: move, then rename the same account
        pid = _pid(client.con, "DEMO-ACC-16A", kind)
        client.post(f"/p/{pid}/approve", data=_confirm_all(client, pid))
        assert store.get(client.con, pid)["status"] == "approved", kind
    a = client.crm.db["DEMO-ACC-16A"]
    assert a["parent_id"] == BH and a["name"] == "Bellhaven of Xenia"


def test_unknown_billing_blocks_links_and_retirement():
    accts = copy.deepcopy(ACCTS)
    acct(accts, "DEMO-ACC-15B")["outstanding_ar"] = None           # protected old-owner record, billing unreadable
    acct(accts, "DEMO-ACC-12B")["lifetime_revenue"] = "n/a"        # unprotected copy, billing unreadable
    ps = props(accts=accts)
    assert kinds_for(ps, "DEMO-ACC-15B") == ["billing_hold"] and kinds_for(ps, "DEMO-ACC-12B") == ["billing_hold"]
    for p in ps:
        if p["subject"] in ("DEMO-ACC-15B", "DEMO-ACC-12B"):
            assert set(p["actions"][0]["fields"]) == {"status"}   # never a link, never a retirement


def test_same_parent_copy_with_open_balance_cannot_be_retired(client):
    for key in ("13A", "13B"):
        client.crm.db["DEMO-ACC-" + key].update(lifetime_revenue=45000, outstanding_ar=500)
    run_once(client.con, client.crm)
    pid = _pid(client.con, "DEMO-ACC-13A")
    assert "Approval disabled" in client.get(f"/p/{pid}").data.decode()
    client.post(f"/p/{pid}/approve", data=_confirm_all(client, pid))
    assert client.crm.db["DEMO-ACC-13A"]["status"] == "Active"
    client.post(f"/p/{pid}/refer", data={"team": "Billing", "esc_reason": "Billing / financial question",
                                         "version": _version(client.con, pid)})
    assert store.get(client.con, pid)["status"] == "escalated"


def test_edited_chow_resumes_by_exact_created_id(client):
    pid = _pid(client.con, "DEMO-ACC-05")
    client.crm.fail_next_update = True                             # create succeeds, link fails once
    _override(client, pid, {"override_reason": "Legal name per the operating license", "resolution": "recommended",
                            "value__0__name": "Bellhaven of Norwalk Rehabilitation"},
              ["revised_ok", "same_facility", "ownership"])
    child = client.con.execute("SELECT * FROM proposals WHERE parent_proposal_id=?", (pid,)).fetchone()
    assert child["status"] == "partial" and client.crm.n == 1
    created = json.loads(child["result"])["log"][0]["account_id"]
    client.post(f"/p/{child['id']}/approve", data=_confirm_all(client, child["id"]))
    assert store.get(client.con, child["id"])["status"] == "approved" and client.crm.n == 1
    assert client.crm.db["DEMO-ACC-05"]["chow_current_account"] == created


def test_create_readback_checks_every_approved_field():
    crm = crm_of()
    real_create = crm.create_account
    crm.create_account = lambda fields: real_create(dict(fields, phone=""))   # API silently drops a field
    p = next(p for p in props() if p["kind"] == "chow_create")
    with pytest.raises(ExecutionError) as e:
        execute({"actions": p["actions"]}, crm=crm)
    assert e.value.wrote_something and not crm.db["DEMO-ACC-05"]["chow_current_account"]


def test_chow_offers_no_crm_deferral_and_override_notes_follow_the_final_action(client):
    p = review.override_form(hydrate_row(client.con, _pid(client.con, "DEMO-ACC-05")))
    assert p["resolutions"] == {}                                  # defer a CHOW with Refer/Reject only
    pid = _pid(client.con, "DEMO-ACC-12B")
    _override(client, pid, {"override_reason": "Ops will confirm the old owner's record first",
                            "resolution": "needs_review"}, ["revised_ok"])
    note = client.crm.db["DEMO-ACC-12B"]["note"]
    assert "not confirmed" in note and "Duplicate of" not in note


def test_address_fields_cannot_be_retyped_but_can_be_left_unchanged(client):
    pid = _pid(client.con, "site:/communities/bellhaven-of-wauseon")
    page = client.post(f"/p/{pid}/preview", data={"override_reason": "add the suite number please",
                                                 "value__0__billing_street": "303 W Elm St Suite A",
                                                 "version": _version(client.con, pid),
                                                 "reviewer_seen": _seen(client, pid)}).data.decode()
    assert "can&#39;t be retyped" in page and client.crm.n == 0


def test_incomplete_scrape_keeps_work_and_suspends_absence_based_items(client):
    before = {r["id"] for r in client.con.execute("SELECT id FROM proposals WHERE status='pending'")}
    run_once(client.con, client.crm, SITES[:11])                   # 11 of 23: incomplete
    rows = {r["id"]: r for r in client.con.execute("SELECT * FROM proposals")}
    suspended = {i for i in before if rows[i]["status"] == "superseded"}
    assert {rows[i]["subject"] for i in suspended} == {"DEMO-ACC-21A", "DEMO-ACC-22A", "DEMO-ACC-23"}
    assert all(rows[i]["status"] == "pending" for i in before - suspended)   # everything else kept
    run_once(client.con, client.crm, SITES)                         # complete again: re-proposed
    assert {"DEMO-ACC-21A", "DEMO-ACC-22A", "DEMO-ACC-23"} <= {r["subject"] for r in pending(client.con)}


def test_short_scrapes_never_lower_the_baseline_without_an_operator(con):
    crm = crm_of()
    for sites in (SITES, SITES[:15], SITES[:15]):
        run_once(con, crm, sites)
    assert [r[0] for r in con.execute("SELECT off_website_enabled FROM runs ORDER BY id")] == [1, 0, 0]
    run(con, verbose=False, crm=crm, scrape_fn=lambda: (copy.deepcopy(SITES[:15]), []), accept_new_baseline=True)
    assert store.last_good_site_count(con) == 15


def test_ambiguous_successors_are_never_picked_by_id():
    accts = copy.deepcopy(ACCTS)
    twin = dict(acct(accts, "DEMO-ACC-21B"), account_id="DEMO-ACC-21C", name="Oakridge Kenton",
                parent_id="DEMO-P-OAK", parent_name="Oakridge Care Partners (Parent Account)")
    ps = props(accts=accts + [twin])
    assert kinds_for(ps, "DEMO-ACC-21A") == ["flag_off_website"]


def test_risk_and_money_reflect_actual_writes():
    p = next(p for p in props() if p["subject"] == "DEMO-ACC-27")  # Inactive -> Active
    assert review.risk(p)[0] == "Medium" and "status" in review.risk(p)[1][0]
    assert review.money(0.25) == "$0.25" and review.money(7400) == "$7,400"


def test_demo_reset_refuses_paths_outside_the_demo_folder(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "demo")
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "elsewhere" / "state.db")
    with pytest.raises(RuntimeError):
        demo.reset()


# ---------- second independent review: shared write-time checks and one recovery path per failure -------------

def _partial_chow(client):
    pid = _pid(client.con, "DEMO-ACC-05")
    client.crm.fail_next_update = True                             # create succeeds, link fails once
    client.post(f"/p/{pid}/approve", data=_confirm_all(client, pid))
    row = store.get(client.con, pid)
    assert row["status"] == "partial" and client.crm.n == 1
    return pid, json.loads(row["result"])["log"][0]["account_id"]


def test_partial_chow_is_repaired_then_retried_on_the_same_account(client):
    real_create = client.crm.create_account
    client.crm.create_account = lambda fields: real_create(dict(fields, billing_zip=""))  # API drops the ZIP
    pid = _pid(client.con, "DEMO-ACC-05")
    client.post(f"/p/{pid}/approve", data=_confirm_all(client, pid))
    client.crm.create_account = real_create
    assert store.get(client.con, pid)["status"] == "partial" and client.crm.n == 1
    created = json.loads(store.get(client.con, pid)["result"])["log"][0]["account_id"]
    run_once(client.con, client.crm)
    others = client.con.execute("SELECT kind FROM proposals WHERE status='pending' AND subject='DEMO-ACC-05'").fetchall()
    assert not others                                              # no second path around the unverified create
    fix = _pid(client.con, created, "fix_fields")                  # the repair is offered on the new account
    client.post(f"/p/{fix}/approve", data=_confirm_all(client, fix))
    client.post(f"/p/{pid}/approve", data=_confirm_all(client, pid))
    assert store.get(client.con, pid)["status"] == "approved" and client.crm.n == 1
    assert client.crm.db["DEMO-ACC-05"]["chow_current_account"] == created


def test_stale_retry_keeps_the_created_account_in_the_log(client):
    pid, created = _partial_chow(client)
    client.crm.db["DEMO-ACC-05"]["outstanding_ar"] = 0             # paid off before the retry: no longer a CHOW
    client.post(f"/p/{pid}/approve", data=_confirm_all(client, pid))
    row = store.get(client.con, pid)
    assert row["status"] == "stale" and json.loads(row["result"])["log"][0]["account_id"] == created
    assert not client.crm.db["DEMO-ACC-05"]["chow_current_account"] and client.crm.n == 1


def test_failed_absence_item_gets_retry_back_after_a_complete_scrape(client):
    pid = _pid(client.con, "DEMO-ACC-23", "flag_off_website")
    client.crm.fail_next_update = True
    client.post(f"/p/{pid}/approve", data=_confirm_all(client, pid))
    assert store.get(client.con, pid)["status"] == "failed"
    run_once(client.con, client.crm, SITES[:11])                   # incomplete: absence can't be confirmed
    assert store.get(client.con, pid)["obsolete"] == 1
    client.post(f"/p/{pid}/approve", data=_confirm_all(client, pid))
    assert client.crm.db["DEMO-ACC-23"]["status"] == "Active"     # Retry disabled meanwhile
    run_once(client.con, client.crm)                               # complete again, same change: Retry returns
    assert store.get(client.con, pid)["obsolete"] == 0
    client.post(f"/p/{pid}/approve", data=_confirm_all(client, pid))
    assert store.get(client.con, pid)["status"] == "approved"
    assert client.crm.db["DEMO-ACC-23"]["status"] == "Needs Review"


def test_failed_override_follows_the_same_retry_rules(client):
    pid = _pid(client.con, "DEMO-ACC-03")
    client.crm.fail_next_update = True
    _override(client, pid, {"override_reason": "Regional ops disputes the ownership change",
                            "resolution": "needs_review"}, ["revised_ok"])
    child = client.con.execute("SELECT id, status FROM proposals WHERE parent_proposal_id=?", (pid,)).fetchone()
    assert child["status"] == "failed"
    client.crm.db["DEMO-ACC-03"].update(parent_id=BH, parent_name="Bellhaven Senior Living (Parent Account)")
    run_once(client.con, client.crm)                               # the issue no longer exists
    assert store.get(client.con, child["id"])["obsolete"] == 1
    client.post(f"/p/{child['id']}/approve", data=_confirm_all(client, child["id"]))
    assert client.crm.db["DEMO-ACC-03"]["status"] == "Active"


def test_sop_invariant_only_guards_records_under_the_wrong_parent(client):
    client.crm.db["DEMO-ACC-10"].update(lifetime_revenue=5000, outstanding_ar=300)   # correct parent, open balance
    pid = _pid(client.con, "DEMO-ACC-10", "fix_fields")
    client.post(f"/p/{pid}/approve", data=_confirm_all(client, pid))
    assert store.get(client.con, pid)["status"] == "approved"


def test_nonfinite_billing_is_unreadable_not_a_number():
    accts = copy.deepcopy(ACCTS)
    acct(accts, "DEMO-ACC-03")["outstanding_ar"] = "inf"
    assert kinds_for(props(accts=accts), "DEMO-ACC-03") == ["billing_hold"]


# ---------- reviewer accountability (self-reported names, stored with each event) ------------------------------

def _as(client, name):
    """Switch the browser's reviewer, as the header form does."""
    client.post("/reviewer", data={"reviewer": name})


def _human_events(con, pid):
    import app as appmod
    return [(v["event"], v["by"]) for v in map(appmod.event_view, store.events(con, pid)) if v["human"]]


def test_decisions_require_a_reviewer_name(client):
    import app as appmod
    client.delete_cookie(appmod.reviewer_cookie())
    assert "Enter your name to record decisions" in client.get("/").data.decode()
    pid = _pid(client.con, "DEMO-ACC-12B")
    client.post(f"/p/{pid}/approve", data=_confirm_all(client, pid))
    client.post(f"/p/{pid}/reject", data={"reason": "Evidence insufficient", "version": _version(client.con, pid)})
    client.post(f"/p/{pid}/refer", data={"team": "Billing", "esc_reason": "Ownership unclear",
                                         "version": _version(client.con, pid)})
    page = client.post(f"/p/{pid}/preview", data={"override_reason": "Ops will confirm the old record first",
                                                 "resolution": "needs_review", "version": _version(client.con, pid)})
    assert "Enter your name" in page.data.decode()
    assert store.get(client.con, pid)["status"] == "pending" and not _human_events(client.con, pid)
    assert client.crm.db["DEMO-ACC-12B"]["status"] == "Active"


def test_referral_and_approval_keep_their_own_reviewers(client):
    pid = _pid(client.con, "DEMO-ACC-12B")
    _as(client, "Ana Ruiz")
    client.post(f"/p/{pid}/refer", data={"team": "Billing", "esc_reason": "Ownership unclear",
                                         "version": _version(client.con, pid)})
    _as(client, "Ben Okafor")
    client.post(f"/p/{pid}/approve", data=_confirm_all(client, pid))
    assert store.get(client.con, pid)["status"] == "approved"
    _as(client, "Cai Wen")                                         # a later reviewer change never rewrites history
    assert _human_events(client.con, pid) == [("referred", "Ana Ruiz"), ("approved", "Ben Okafor")]
    executed = [e for e in store.events(client.con, pid) if e["event"] == "executed"][0]
    assert executed["actor"] == "system" and json.loads(executed["data"])["triggered_by"] == "Ben Okafor"
    history = client.get("/history").data.decode()
    assert "Ana Ruiz</span> · referred to Billing" in history and "Ben Okafor</span> · approved" in history
    detail = client.get(f"/p/{pid}").data.decode()
    assert "System, after Ben Okafor" in detail and "Reviewing as <b>Cai Wen</b>" in detail
    assert "Ben Okafor" not in client.crm.db["DEMO-ACC-12B"]["note"]   # names stay in the app, never in the CRM


def test_override_reject_return_and_retry_record_their_reviewer(client):
    _as(client, "Dee Park")
    pid = _pid(client.con, "DEMO-ACC-03")
    _override(client, pid, {"override_reason": "Regional ops disputes the ownership change",
                            "resolution": "needs_review"}, ["revised_ok"])
    child = client.con.execute("SELECT id FROM proposals WHERE parent_proposal_id=?", (pid,)).fetchone()["id"]
    assert ("overridden", "Dee Park") in _human_events(client.con, pid)
    assert _human_events(client.con, child) == [("created_by_override", "Dee Park")]
    _as(client, "Eli Grant")
    rej = _pid(client.con, "DEMO-ACC-08")
    client.post(f"/p/{rej}/reject", data={"reason": "Evidence insufficient", "version": _version(client.con, rej)})
    ref = _pid(client.con, "DEMO-ACC-12B")
    client.post(f"/p/{ref}/refer", data={"team": "Billing", "esc_reason": "Ownership unclear",
                                         "version": _version(client.con, ref)})
    _as(client, "Fay Moss")
    client.post(f"/p/{ref}/return", data={"note": "Billing confirmed"})
    flag = _pid(client.con, "DEMO-ACC-23", "flag_off_website")
    client.crm.fail_next_update = True
    client.post(f"/p/{flag}/approve", data=_confirm_all(client, flag))
    _as(client, "Gil Hart")
    client.post(f"/p/{flag}/approve", data=_confirm_all(client, flag))
    assert _human_events(client.con, rej) == [("rejected", "Eli Grant")]
    assert _human_events(client.con, ref) == [("referred", "Eli Grant"), ("returned_to_queue", "Fay Moss")]
    assert _human_events(client.con, flag) == [("approved", "Fay Moss"), ("retried", "Gil Hart")]


def test_pipeline_events_stay_automated_and_old_history_still_renders(client):
    pid = _pid(client.con, "DEMO-ACC-12B")
    store.log_event(client.con, pid, "approved", from_status="pending")   # written before reviewer names existed
    store.log_event(client.con, pid, "executed", log=[])
    import app as appmod
    views = [appmod.event_view(e) for e in store.events(client.con, pid)]
    assert all(not v["human"] and v["by"] == "Pipeline (automated)" for v in views if v["actor"] == "pipeline")
    assert [v["by"] for v in views if v["event"] == "approved"] == ["Reviewer (name not recorded)"]
    assert [v["human"] for v in views if v["event"] == "executed"] == [False]
    assert client.get(f"/p/{pid}").status_code == 200 and client.get("/history").status_code == 200


def test_reviewer_name_is_validated_and_kept_per_mode(client, monkeypatch):
    _as(client, "  José   Núñez ")
    assert "Reviewing as <b>José Núñez</b>" in client.get("/").data.decode()
    _as(client, "J")                                               # too short: refused, previous name kept
    assert "Reviewing as <b>José Núñez</b>" in client.get("/").data.decode()
    monkeypatch.setattr(config, "MODE", "assessment")              # the Assessment app reads its own cookie
    assert "Enter your name to record decisions" in client.get("/").data.decode()


def test_saving_a_name_on_a_preview_page_returns_to_a_page_that_opens(client):
    import app as appmod
    pid = _pid(client.con, "DEMO-ACC-12B")
    form = {"override_reason": "Ops will confirm the old record first", "resolution": "needs_review",
            "version": _version(client.con, pid), "reviewer_seen": _seen(client, pid)}
    page = client.post(f"/p/{pid}/preview", data=form).data.decode()
    back = BeautifulSoup(page, "html.parser").select_one('form[action$="/reviewer"] input[name="back"]')["value"]
    assert back == f"/p/{pid}/edit"
    r = client.post("/reviewer", data={"reviewer": "Cai Wen", "back": back})
    assert r.status_code == 302 and client.get(r.headers["Location"]).status_code == 200
    assert store.get(client.con, pid)["status"] == "pending"      # saving a name never submits the decision
    client.delete_cookie(appmod.reviewer_cookie())                 # first-time reviewer previews before naming
    page = client.post(f"/p/{pid}/preview", data=form).data.decode()
    back = BeautifulSoup(page, "html.parser").select_one('form[action$="/reviewer"] input[name="back"]')["value"]
    r = client.post("/reviewer", data={"reviewer": "Dee Park", "back": back})
    assert client.get(r.headers["Location"]).status_code == 200
    assert client.get(f"/p/{pid}/preview").status_code == 302      # a reopened preview URL lands on the editor
    assert client.post("/reviewer", data={"reviewer": "Eve", "back": "//evil.example"}).headers["Location"] == "/"


def test_a_stale_tab_cannot_credit_the_new_reviewer(client):
    _as(client, "Ben Okafor")
    pid = _pid(client.con, "DEMO-ACC-12B")
    ben_tab = _confirm_all(client, pid)                            # the card as Ben's tab shows it
    edit_tab = {"override_reason": "Ops will confirm the old record first", "resolution": "needs_review",
                "version": _version(client.con, pid), "reviewer_seen": "Ben Okafor"}
    _as(client, "Cai Wen")                                         # another tab switches the reviewer
    client.post(f"/p/{pid}/approve", data=ben_tab)
    client.post(f"/p/{pid}/reject", data={"reason": "Evidence insufficient", "version": ben_tab["version"],
                                          "reviewer_seen": "Ben Okafor"})
    client.post(f"/p/{pid}/refer", data={"team": "Billing", "esc_reason": "Ownership unclear",
                                         "version": ben_tab["version"], "reviewer_seen": "Ben Okafor"})
    assert "opened as Ben Okafor" in client.post(f"/p/{pid}/preview", data=edit_tab).data.decode()
    client.post(f"/p/{pid}/override", data=dict(edit_tab, phash="x"))
    assert store.get(client.con, pid)["status"] == "pending" and not _human_events(client.con, pid)
    assert client.crm.db["DEMO-ACC-12B"]["status"] == "Active"
    client.post(f"/p/{pid}/approve", data=_confirm_all(client, pid))   # after a reload, the decision is Cai's
    assert _human_events(client.con, pid) == [("approved", "Cai Wen")]


def test_a_stale_tab_cannot_retry_as_the_new_reviewer(client):
    _as(client, "Ben Okafor")
    pid = _pid(client.con, "DEMO-ACC-23", "flag_off_website")
    client.crm.fail_next_update = True
    client.post(f"/p/{pid}/approve", data=_confirm_all(client, pid))
    ben_tab = _confirm_all(client, pid)
    _as(client, "Cai Wen")
    client.post(f"/p/{pid}/approve", data=ben_tab)
    assert store.get(client.con, pid)["status"] == "failed" and client.crm.db["DEMO-ACC-23"]["status"] == "Active"


def _card(client, pid):
    return client.get(f"/p/{pid}").data.decode()


def test_recovery_verify_timeout_after_a_saved_zip(client):
    pid = _pid(client.con, "DEMO-ACC-10", "fix_fields")
    real_update, real_get, state = client.crm.update_account, client.crm.get_account, {"after": False}
    def update(aid, fields):
        state["after"] = True
        return real_update(aid, fields)
    def get(aid):
        if state.pop("after", False):
            raise TimeoutError("read timed out")
        return real_get(aid)
    client.crm.update_account, client.crm.get_account = update, get
    client.post(f"/p/{pid}/approve", data=_confirm_all(client, pid))
    client.crm.update_account, client.crm.get_account = real_update, real_get
    card = _card(client, pid)
    assert store.get(client.con, pid)["status"] == "partial"
    assert "couldn&#39;t confirm the saved" in card and "ZIP code" in card and ">Verify again<" in card
    assert "Technical details" in card and "read timed out" in card
    writes = []
    client.crm.update_account = lambda aid, fields: writes.append(aid)    # Verify again must not write
    client.post(f"/p/{pid}/approve", data=_confirm_all(client, pid))
    assert writes == [] and store.get(client.con, pid)["status"] == "approved"


def test_recovery_saved_zip_that_did_not_change(client):
    pid = _pid(client.con, "DEMO-ACC-10", "fix_fields")
    client.crm.ignore_fields = frozenset({"billing_zip"})          # API says OK but keeps the old ZIP
    client.post(f"/p/{pid}/approve", data=_confirm_all(client, pid))
    card = _card(client, pid)
    assert "Expected ZIP code 43078. CRM still shows 43087." in card and "Rechecking alone won" in card
    assert "Open CRM record" in card and ">Recheck<" in card and "Verify again" not in card


def test_recovery_chow_link_unconfirmed_after_verified_create(client):
    pid, created = _partial_chow(client)
    card = _card(client, pid)
    assert f"New account {created} was created and verified." in card
    assert "link is unconfirmed" in card and "Check the link before resuming" in card
    assert "Check link and resume (may write: New account after ownership change on DEMO-ACC-05)" in card


def test_recovery_partial_chow_with_a_missing_zip_never_says_verify_again(client):
    real_create = client.crm.create_account
    client.crm.create_account = lambda fields: real_create(dict(fields, billing_zip=""))
    pid = _pid(client.con, "DEMO-ACC-05")
    client.post(f"/p/{pid}/approve", data=_confirm_all(client, pid))
    card = _card(client, pid)
    assert "CRM still shows empty" in card and "Verify again" not in card
    assert "Resume (may write: New account after ownership change on DEMO-ACC-05)" in card
    client.post(f"/p/{pid}/approve", data=_confirm_all(client, pid))   # resuming still refuses to link
    assert not client.crm.db["DEMO-ACC-05"]["chow_current_account"] and client.crm.n == 1


def test_recovery_falls_back_for_old_history():
    p = {"status": "failed", "result": {"error": "boom"}, "payload": {"actions": [
        {"op": "patch", "account_id": "A", "fields": {"name": "X"}}]}}
    r = review.recovery(p)
    assert r["issue"] == "The last attempt stopped before finishing." and r["action"] == "Resume (may write: Facility name on A)"


def hydrate_row(con, pid):
    row = dict(store.get(con, pid))
    return dict(row, payload=json.loads(row["payload"]), evidence=json.loads(row["evidence"]))
