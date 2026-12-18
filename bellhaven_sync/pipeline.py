"""Daily pipeline: scrape website -> read CRM -> match -> filter by past decisions -> store proposals.

Run:  BELLHAVEN_MODE=assessment python -m bellhaven_sync.pipeline     (real website + assessment CRM, read-only)
      python -m bellhaven_sync.pipeline                                (demo: synthetic data, local only)
It never writes to the CRM; writes happen only when a reviewer approves in the app.
"""
import json
import sys

from . import config, store
from .crm import CRM
from .matcher import DIVISIBLE_KINDS, build_proposals, restrict_fields
from .scraper import scrape


def default_sources():
    """(crm, scrape function) for the active mode. Demo can never reach the assessment CRM or the website."""
    if config.IS_DEMO:
        from .demo import DemoCRM, demo_scrape
        return DemoCRM(), demo_scrape
    return CRM(), scrape


def apply_decisions(con, proposals):
    """Drop field changes a reviewer already rejected or overrode (same record, field, from and to values).
    Independently editable proposals lose only the decided fields; atomic ones (CHOW, re-parent, duplicates,
    creates) are either fully hidden or shown whole, never split."""
    out, suppressed = [], 0
    for p in proposals:
        us = store.units(p)
        cov = [store.covered(con, u) for u in us]
        if us and all(cov):
            suppressed += 1
            continue
        if any(cov) and p["kind"] in DIVISIBLE_KINDS:
            keep = {u[1] for u, c in zip(us, cov) if not c}
            dropped = sorted({u[1] for u, c in zip(us, cov) if c})
            p = restrict_fields(p, keep)
            if p is None:
                suppressed += 1
                continue
            p["evidence"]["signals"].append("Left out because a reviewer already decided them: " + ", ".join(dropped))
        out.append(p)
    return out, suppressed


def run(con=None, verbose=True, crm=None, scrape_fn=None, accept_new_baseline=False):
    con = con or store.connect()
    if crm is None or scrape_fn is None:
        d_crm, d_scrape = default_sources()
        crm, scrape_fn = crm or d_crm, scrape_fn or d_scrape
    run_id = store.start_run(con)
    say = print if verbose else (lambda *a, **k: None)
    say(f"Mode: {config.MODE}")

    sites, errors = scrape_fn()
    say(f"Scraped {len(sites)} communities ({len(errors)} errors)")
    for e in errors:
        say("  scrape error:", json.dumps(e)[:200])

    accounts = crm.list_accounts()          # raises if the listing is incomplete
    contacts = crm.list_contacts()
    say(f"Read {len(accounts)} CRM accounts and {len(contacts)} contacts")

    # Safety rail: only judge "missing from website" when the scrape looks complete.
    last = store.last_good_site_count(con)
    floor = max(config.MIN_SITES_ABSOLUTE, int((last or 0) * config.MIN_SITES_RATIO_OF_LAST_RUN))
    off_ok = len(sites) >= floor and not errors
    if accept_new_baseline and not errors and len(sites) >= config.MIN_SITES_ABSOLUTE:
        say(f"Operator accepted {len(sites)} communities as the new baseline (was {last}).")
        off_ok = True
    if not off_ok:
        say(f"WARNING: scrape looks incomplete ({len(sites)} sites, floor {floor}, {len(errors)} errors); "
            "skipping 'no longer on website' proposals and keeping all existing work unchanged this run. "
            "If the website really shrank, rerun with --accept-new-baseline after checking it.")

    # Keep the raw inputs of every run (git-ignored) for audits and before/after reconciliation.
    snap = config.DB_PATH.parent / "snapshots"
    snap.mkdir(parents=True, exist_ok=True)
    (snap / f"run{run_id:04d}_website.json").write_text(json.dumps(sites, indent=1))
    (snap / f"run{run_id:04d}_crm.json").write_text(json.dumps(accounts, indent=1))
    (snap / f"run{run_id:04d}_contacts.json").write_text(json.dumps(contacts, indent=1))

    proposals, matches = build_proposals(sites, accounts, contacts=contacts, allow_off_website=off_ok)
    for p in proposals:
        p["evidence"]["run_complete"] = off_ok
    clean = sum(1 for m in matches if m.get("result") == "matched" and not m.get("changes"))
    proposals, suppressed = apply_decisions(con, proposals)
    inserted, known, superseded = store.save_proposals(con, run_id, proposals, complete=off_ok)
    store.finish_run(con, run_id, sites=len(sites), accounts=len(accounts), scrape_errors=len(errors),
                     clean_matches=clean, generated=len(proposals), inserted=inserted, already_known=known,
                     superseded=superseded, suppressed=suppressed, off_website_enabled=int(off_ok),
                     message=f"{inserted} new, {known} already open/known, {suppressed} hidden by past decisions, "
                             f"{superseded} superseded")

    by_cat = {}
    for p in proposals:
        by_cat[p["category"]] = by_cat.get(p["category"], 0) + 1
    say(f"{len(proposals)} proposals after past decisions: {inserted} new, {known} already open/known, "
        f"{suppressed} hidden by past decisions, {superseded} superseded")
    for cat, n in sorted(by_cat.items()):
        say(f"  {n:3d}  {cat}")
    say(f"{clean} communities matched with no change needed")
    return {"run_id": run_id, "inserted": inserted, "known": known, "superseded": superseded,
            "suppressed": suppressed}


if __name__ == "__main__":
    try:
        run(accept_new_baseline="--accept-new-baseline" in sys.argv)
    except Exception as exc:
        print(f"Pipeline failed: {exc}", file=sys.stderr)
        sys.exit(1)
