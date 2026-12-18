"""Demo mode: a synthetic website and a local, file-based CRM so anyone can try the whole workflow safely.

Nothing in this module touches the network or the assessment CRM. MemoryCRM is also the fake CRM the tests use,
so the demo and the test suite exercise exactly the same stand-in.
"""
import copy
import json
import shutil
from datetime import datetime, timezone
from pathlib import Path

from . import config, store
from .crm import CRMError

SEED_DIR = Path(__file__).resolve().parent / "demo_data"


def load_seed(name):
    return json.loads((SEED_DIR / name).read_text())


class MemoryCRM:
    """In-memory stand-in with the same methods as crm.CRM."""
    fail_next_update = False          # tests: simulate an API error on the next update
    ignore_fields = frozenset()       # tests: simulate an API that answers 200 but drops fields
    id_prefix = "NEW"

    def __init__(self, accounts, contacts=()):
        self.db = {a["account_id"]: dict(a) for a in copy.deepcopy(list(accounts))}
        self.contacts = copy.deepcopy(list(contacts))
        self.n = 0

    def list_accounts(self, **f):
        out = list(self.db.values())
        if "zip" in f:
            out = [a for a in out if a.get("billing_zip") == f["zip"]]
        if "parent_id" in f:
            out = [a for a in out if a.get("parent_id") == f["parent_id"]]
        return [dict(a) for a in out]

    def list_contacts(self):
        return copy.deepcopy(self.contacts)

    def get_account(self, aid):
        if aid not in self.db:
            raise CRMError(f"account {aid} not found")
        return dict(self.db[aid])

    def update_account(self, aid, fields):
        if self.fail_next_update:
            self.fail_next_update = False
            raise CRMError("simulated 500 from CRM")
        if aid not in self.db:
            raise CRMError(f"account {aid} not found")
        rec = self.db[aid]
        rec.update({k: v for k, v in fields.items() if k not in self.ignore_fields})
        if "parent_id" in fields and "parent_id" not in self.ignore_fields:
            rec["parent_name"] = self.db[fields["parent_id"]]["name"] if fields["parent_id"] else ""
        rec["updated_at"] = _now()
        self._save()
        return 200, dict(rec)

    def create_account(self, fields):
        self.n += 1
        aid = f"{self.id_prefix}{self.n:04d}"
        template = {k: "" for k in next(iter(self.db.values()), {})}
        rec = template | {"lifetime_revenue": 0, "outstanding_ar": 0} | fields | {
            "account_id": aid, "created_by_candidate": True, "updated_at": _now()}
        rec["parent_name"] = self.db[fields["parent_id"]]["name"] if fields.get("parent_id") else ""
        self.db[aid] = rec
        self._save()
        return 201, dict(rec)

    def _save(self):
        pass


class DemoCRM(MemoryCRM):
    """MemoryCRM persisted to data/demo/crm.json, so demo approvals survive restarts."""
    id_prefix = "DEMO-NEW-"

    def __init__(self, path=None):
        self.path = Path(path or config.DATA_DIR / "crm.json")
        state = json.loads(self.path.read_text())
        super().__init__(state["accounts"], state["contacts"])
        self.n = state.get("n", 0)

    def _save(self):
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"accounts": list(self.db.values()), "contacts": self.contacts, "n": self.n},
                                  indent=1))
        tmp.replace(self.path)


def _now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ")


def demo_scrape():
    """The demo 'website': a fixed synthetic list of communities (same shape the real scraper returns)."""
    sites = load_seed("website.json")
    for s in sites:
        s["retrieved_at"] = _now()
    return sites, []


def _require_demo():
    """Assessment data can never be reset or seeded by this module."""
    if not config.IS_DEMO:
        raise RuntimeError("Demo data can only be initialized or reset in demo mode.")
    data, db = config.DATA_DIR.resolve(), config.DB_PATH.resolve()
    assessment = (config.ROOT / "data" / "assessment").resolve()
    if db.parent != data or data == assessment or assessment in data.parents:
        raise RuntimeError(f"Refusing to reset: {db} is not inside the demo data folder.")


def reset(verbose=False):
    """Restore the synthetic CRM, clear the demo review history and generate a fresh demo queue."""
    _require_demo()
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    (config.DATA_DIR / "crm.json").write_text(json.dumps(
        {"accounts": load_seed("crm_accounts.json"), "contacts": load_seed("crm_contacts.json"), "n": 0}, indent=1))
    con = store.connect()
    con.executescript("DELETE FROM proposals; DELETE FROM decision_units; DELETE FROM escalations; "
                      "DELETE FROM events; DELETE FROM runs; DELETE FROM sqlite_sequence;")
    shutil.rmtree(config.DATA_DIR / "snapshots", ignore_errors=True)
    from .pipeline import run
    return run(con, verbose=verbose, crm=DemoCRM(), scrape_fn=demo_scrape)


def ensure_initialized(verbose=False):
    """First demo launch: seed the CRM and build the queue. Later launches keep the existing demo progress."""
    _require_demo()
    con = store.connect()
    ready = (config.DATA_DIR / "crm.json").exists() and con.execute(
        "SELECT 1 FROM runs WHERE finished_at IS NOT NULL LIMIT 1").fetchone()
    if ready:
        return False
    reset(verbose=verbose)
    return True
