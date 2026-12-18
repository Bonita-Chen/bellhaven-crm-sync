"""Save a read-only snapshot of the real website and assessment CRM into tests/local_real/fixtures/
(git-ignored) for the local-only real-data tests.

    BELLHAVEN_MODE=assessment python tests/snapshot.py          # refuses to overwrite existing fixtures
    BELLHAVEN_MODE=assessment python tests/snapshot.py --force  # overwrite (only GET requests either way)
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from bellhaven_sync import config  # noqa: E402
from bellhaven_sync.crm import CRM  # noqa: E402
from bellhaven_sync.scraper import scrape  # noqa: E402

if config.IS_DEMO:
    sys.exit("Run with BELLHAVEN_MODE=assessment: the snapshot reads the real website and assessment CRM.")
out = Path(__file__).resolve().parent / "local_real" / "fixtures"
out.mkdir(parents=True, exist_ok=True)
targets = {"website.json": None, "crm_accounts.json": None, "crm_contacts.json": None}
if any((out / n).exists() for n in targets) and "--force" not in sys.argv:
    sys.exit("Fixtures already exist (they are the original snapshot the tests rely on). Use --force to replace.")
sites, errors = scrape()
crm = CRM()
(out / "website.json").write_text(json.dumps(sites, indent=1))
(out / "crm_accounts.json").write_text(json.dumps(crm.list_accounts(), indent=1))
(out / "crm_contacts.json").write_text(json.dumps(crm.list_contacts(), indent=1))
print(f"saved {len(sites)} sites ({len(errors)} errors), CRM accounts and contacts to {out}")
