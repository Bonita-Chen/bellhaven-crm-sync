"""Independent, offline regression checks for the submitted Bellhaven app.

Run from the project root in a fresh, disposable copy with no .env:
    python -m pytest -q /path/to/test_bellhaven_review.py
Use the requirements in the submitted project. No token, network or real records are needed.
Tests check behavior on the original public interface. If the UI changes, adapt form
selectors without weakening the business invariants.
"""
from copy import deepcopy
import os
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from bs4 import BeautifulSoup

sys.path.insert(0, str(Path.cwd()))
with patch.dict(os.environ, {"BELLHAVEN_MODE": "demo", "CRM_API_TOKEN": "",
                             "BASE_URL": "http://127.0.0.1:1"}):
    import app as web
    from bellhaven_sync import config, demo, store, pipeline, review, scraper

@pytest.fixture(autouse=True)
def offline(monkeypatch, tmp_path):
    def no_http(*args, **kwargs):
        pytest.fail("An outbound HTTP request was attempted in an offline test")
    monkeypatch.setattr("requests.sessions.Session.request", no_http)
    assert config.IS_DEMO
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "state.db")

@pytest.fixture
def ctx(monkeypatch):
    f = SimpleNamespace()
    f.crm = demo.MemoryCRM(demo.load_seed("crm_accounts.json"), demo.load_seed("crm_contacts.json"))
    f.con = store.connect()
    f.sites = demo.load_seed("website.json")
    f.src = lambda: (deepcopy(f.sites), [])
    f.run = lambda: pipeline.run(f.con, verbose=False, crm=f.crm, scrape_fn=f.src)
    monkeypatch.setitem(web.app.config, "CRM_FACTORY", lambda: f.crm)
    monkeypatch.setitem(web.app.config, "SCRAPE_FN", f.src)
    monkeypatch.setitem(web.app.config, "TESTING", True)
    f.c = web.app.test_client()
    f.run()
    yield f
    f.con.close()

def record(f, key, kind=None, status="pending"):
    rows = f.con.execute("SELECT * FROM proposals WHERE status=? AND subject=? ORDER BY id DESC",
                         (status, "DEMO-ACC-" + key)).fetchall()
    return next((web.hydrate(r) for r in rows if not kind or r["kind"] == kind), None)

def form_values(block):
    return {t["name"]: t.get("value","") for t in block.select("input[name]")
            if t.get("type") != "checkbox" or t["name"].startswith("confirm__")}

def captured_approval(f, p):
    html = f.c.get(f"/p/{p['id']}").data
    block = BeautifulSoup(html, "html.parser").select_one("form.actions")
    return form_values(block) if block else {}

def approve(f, p, data=None):
    if data is None:
        data = captured_approval(f, p)
    return f.c.post(f"/p/{p['id']}/approve", data=data)

def edit(f, p, resolution="recommended", **updates):
    pid = p["id"]
    page = BeautifulSoup(f.c.get(f"/p/{pid}/edit").data, "html.parser")
    form = page.select_one('form[action$="/preview"]')
    assert form is not None
    data = form_values(form)
    for field in form.select("select[name]"):
        selected = field.select_one("option[selected]") or field.select_one("option")
        data[field["name"]] = selected.get("value", selected.get_text())
    data.update(override_reason="Independent review of conflicting evidence", resolution=resolution, **updates)
    html = f.c.post(f"/p/{pid}/preview", data=data).data
    confirm = BeautifulSoup(html, "html.parser").select_one('form[action$="/override"]')
    if confirm:
        f.c.post(f"/p/{pid}/override", data=form_values(confirm))
    row = f.con.execute("SELECT * FROM proposals WHERE parent_proposal_id=?", (pid,)).fetchone()
    return web.hydrate(row) if row else None

def test_01_approval_must_apply_only_what_was_displayed(ctx):
    f = ctx
    old = record(f,"08")
    form = captured_approval(f, old)
    before = f.crm.db[old["subject"]]["name"]
    site = next(s for s in f.sites if "willow-glen" in s["slug"])
    site["name"] = "Revised listing after the reviewer opened the card"
    f.run()
    approve(f, old, form)
    assert f.crm.db[old["subject"]]["name"] == before, "An old tab authorized a newly refreshed name"

def test_02_a_retired_successor_must_not_receive_a_chow_link(ctx):
    f = ctx
    p = record(f,"15B")
    f.crm.db["DEMO-ACC-15A"].update(status="Inactive",duplicate_of_account="DEMO-ACC-15B")
    approve(f,p)
    assert not f.crm.db[p["subject"]]["chow_current_account"], "CHOW points at a retired copy"

def test_03_recheck_loser_billing_before_duplicate_approval(ctx):
    f = ctx
    p = record(f,"12B")
    f.crm.db[p["subject"]].update(lifetime_revenue=50000, outstanding_ar=5000)
    approve(f,p)
    assert not f.crm.db[p["subject"]]["duplicate_of_account"], "Retired a newly billing-protected record"

def test_04_missing_ar_is_not_evidence_for_a_chow_link(ctx):
    f = ctx
    f.crm.db["DEMO-ACC-15B"]["outstanding_ar"] = None
    f.run()
    p = record(f,"15B","chow_link")
    if p:
        approve(f,p)
    assert not f.crm.db["DEMO-ACC-15B"]["chow_current_account"], "Unreadable billing still permits link"

def test_05_retry_edited_chow_does_not_create_a_second_account(ctx):
    f = ctx
    p = record(f,"05")
    f.crm.fail_next_update = True
    child = edit(f,p,value__0__billing_street="300 Benedict Avenue Suite A")
    if child is None:   # safe if the implementation restricts address edits
        assert f.crm.n == 0
        return
    assert child["status"] == "partial" and f.crm.n == 1
    first_id = child["result"]["log"][0]["account_id"]
    approve(f,child)
    assert f.crm.n == 1, "Retry issued a second create for one approved ownership change"
    assert f.crm.db[p["subject"]]["chow_current_account"] == first_id

def test_06_chow_must_verify_the_approved_address_before_linking(ctx,monkeypatch):
    f = ctx
    p = record(f,"05")
    new = f.crm.create_account
    def silently_drop_zip(fields):
        return new(dict(fields,billing_zip=""))
    monkeypatch.setattr(f.crm,"create_account",silently_drop_zip)
    approve(f,p)
    linked = f.crm.db[p["subject"]]["chow_current_account"]
    status = store.get(f.con,p["id"])["status"]
    assert status != "approved" and not linked, (status,linked)

def test_07_stale_referral_cannot_change_a_relisted_facility(ctx):
    f = ctx
    p = record(f,"23")
    a = f.crm.db[p["subject"]]
    f.c.post(f"/p/{p['id']}/refer",data={"team":"Billing","esc_reason":"Ownership unclear"})
    f.sites.append(dict(f.sites[0],slug="/communities/returned",name=a["name"],street=a["billing_street"],
                        city=a["billing_city"],state=a["billing_state"],zip=a["billing_zip"]))
    f.run()
    r = record(f,"23",status="escalated")
    if r:
        approve(f,r)
    assert a["status"] == "Active", "A stale missing-listing action changed an account that reappeared"

def test_08_protected_old_record_stays_intact_when_chow_is_deferred(ctx):
    f = ctx
    p = record(f,"05")
    old = deepcopy(f.crm.db[p["subject"]])
    if "needs_review" in review.override_form(p)["resolutions"]:
        edit(f,p,"needs_review")
    assert f.crm.db[p["subject"]] == old, "Deferral wrote status and/or notes to the protected account"

def test_09_override_should_not_claim_that_a_duplicate_was_confirmed(ctx):
    f = ctx
    p = record(f,"16C")
    edit(f,p,"needs_review")
    a = f.crm.db[p["subject"]]
    assert not a["duplicate_of_account"]
    assert "Duplicate of DEMO-" not in a["note"], "The old action's default note survived the override"

def test_10_disabled_scrape_does_not_lower_next_baseline(ctx):
    f = ctx
    assert len(f.sites) == 23
    f.sites = f.sites[:11]
    f.run()
    f.run()
    flags=[r[0] for r in f.con.execute("SELECT off_website_enabled FROM runs ORDER BY id")]
    assert flags == [1,0,0], "A rejected 11-site snapshot replaced the 23-site baseline"

def test_11_status_reactivation_is_not_descriptive_only(ctx):
    p = record(ctx,"27")
    assert p["payload"]["actions"][0]["fields"]["status"]=="Active"
    level, why = review.risk(p)
    assert not any("no ownership, billing or status change" in reason for reason in why), (level,why)

def test_12_critical_dependency_before_retiring_the_only_current_copy(ctx):
    f = ctx
    move = record(f,"14B","reparent")
    f.c.post(f"/p/{move['id']}/reject",data={"reason":"Evidence insufficient"})
    dup = record(f,"14A","mark_duplicate")
    if dup:
        approve(f,dup)
    assert f.crm.db["DEMO-ACC-14A"]["status"]=="Active", "Retired the only current copy despite rejected move"

def test_13_ordinary_chow_preserves_all_old_business_fields(ctx):
    f = ctx
    p = record(f,"05")
    old = deepcopy(f.crm.db[p["subject"]])
    approve(f,p)
    new = f.crm.db[p["subject"]]
    assert new["chow_current_account"]
    assert {k for k in old if old[k] != new[k]} <= {"chow_current_account","updated_at"}
    assert f.crm.db[new["chow_current_account"]]["parent_id"] == "DEMO-P-BH"
    assert f.run()["inserted"] == 0

def test_14_real_parser_with_offline_pagination_and_homepage_only_site(monkeypatch):
    def detail(name):
        return ("<h1>"+name+"</h1><dl class='detail'><dt>Address</dt>"
                "<dd>16 Maple Street<br>Portland, ME 04101</dd><dt>Care Offerings</dt>"
                "<dd><span class='badge'>Assisted Living</span><span class='badge'>Memory Care</span></dd></dl>")
    base="https://fixture.invalid"
    fixtures={"/communities":"<a href='/communities/one'>one</a><a href='/communities?page=2'>Next</a>",
              "/communities?page=2":"<a href='/communities/two'>two</a>",
              "/":"<a href='/communities/three'>three</a><a href='/communities/one/'>one</a>",
              "/about":"",**{"/communities/"+k:detail(k) for k in ["one","two","three"]}}
    monkeypatch.setattr(scraper,"_get",lambda sess,url:fixtures[url[len(base):]])
    rows, errors = scraper.scrape(base)
    assert not errors and sorted(r["name"] for r in rows)==["one","three","two"]
    assert all(r["zip"]=="04101" and r["offerings"]==["Assisted Living","Memory Care"] for r in rows)

def test_15_ordinary_escalation_and_rejection_are_local(ctx):
    f = ctx
    before = deepcopy(f.crm.db)
    p=record(f,"23")
    f.c.post(f"/p/{p['id']}/refer",data={"team":"Billing","esc_reason":"Ownership unclear"})
    f.c.post(f"/p/{p['id']}/reject",data={"reason":"Evidence insufficient"})
    f.run()
    assert not record(f,"23") and f.crm.db==before
    assert store.get(f.con,p["id"])["status"]=="rejected"

def test_16_approved_address_override_must_not_trigger_a_repeat_create(ctx):
    f = ctx
    p = web.hydrate(f.con.execute("SELECT * FROM proposals WHERE kind='create' "
                                 "AND subject LIKE '%wauseon%'").fetchone())
    child = edit(f,p,value__0__billing_street="303 West Elm Street Suite A")
    if child is None:
        assert f.crm.n == 0
        return
    assert child["status"]=="approved"
    f.run()
    repeated = f.con.execute("SELECT title FROM proposals WHERE subject=? AND status='pending' AND kind='create'",
                             (p["subject"],)).fetchall()
    assert not repeated, [r["title"] for r in repeated]

def test_17_rejected_items_stay_closed_on_unchanged_input(ctx):
    f = ctx
    p = record(f,"08")
    f.c.post(f"/p/{p['id']}/reject",data={"reason":"Evidence insufficient"})
    f.run()
    assert not record(f,"08")
    f.crm.db[p["subject"]]["name"] = "Materially different name"
    f.run()
    assert record(f,"08") is not None

def test_18_display_nonzero_unpaid_balance_accurately(ctx):
    f = ctx
    f.crm.db["DEMO-ACC-05"]["outstanding_ar"] = 0.25
    f.run()
    p = record(f,"05","chow_create")
    assert p and "$0.25" in review.explain(p)["what"]

def test_19_same_parent_with_two_open_balances_cannot_be_retired_as_safe(ctx):
    f = ctx
    for key in ["13A","13B"]:
        f.crm.db["DEMO-ACC-"+key].update(lifetime_revenue=45000,outstanding_ar=500)
    f.run()
    for key in ["13A","13B"]:
        p=record(f,key,"mark_duplicate")
        if p:
            approve(f,p)
    assert all(f.crm.db["DEMO-ACC-"+key]["status"]=="Active" for key in ["13A","13B"])

def test_20_reparent_does_stop_on_new_outstanding_balance(ctx):
    f = ctx
    p = record(f,"03","reparent")
    old_parent = f.crm.db[p["subject"]]["parent_id"]
    f.crm.db[p["subject"]]["outstanding_ar"]=5000
    approve(f,p)
    assert f.crm.db[p["subject"]]["parent_id"]==old_parent
    assert store.get(f.con,p["id"])["status"] == "stale"

def test_21_approved_suite_change_must_not_invent_a_departure(ctx):
    f = ctx
    p = web.hydrate(f.con.execute("SELECT * FROM proposals WHERE kind='create' "
                                 "AND subject LIKE '%wauseon%'").fetchone())
    child = edit(f,p,value__0__billing_street="303 West Elm Street Suite A")
    if child is None:
        assert f.crm.n == 0
        return
    assert child["status"]=="approved"
    new_id=child["result"]["log"][0]["account_id"]
    f.run()
    false_exit=f.con.execute("SELECT title FROM proposals WHERE status='pending' AND subject=? "
                             "AND kind='flag_off_website'", (new_id,)).fetchone()
    assert not false_exit, false_exit["title"]

def test_22_first_short_scrape_suspends_departure_detection(ctx):
    f = ctx
    f.sites=f.sites[:11]
    f.run()
    assert f.con.execute("SELECT off_website_enabled FROM runs ORDER BY id DESC LIMIT 1").fetchone()[0]==0
    assert not f.con.execute("SELECT id FROM proposals WHERE kind='flag_off_website' AND status='pending'").fetchone()
