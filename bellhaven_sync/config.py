"""Runtime configuration, read from environment variables or a local .env file.

Two modes share all code, rules and screens but never share data:
  * demo        (default) synthetic website + a local file-based CRM in data/demo/. No token, no network.
  * assessment  the live Bellhaven website + Clipboard's assessment CRM API, review data in data/assessment/.

Pick the mode with BELLHAVEN_MODE=demo|assessment (the launchers do this for you).
The API token is never hard-coded: it lives in .env (git-ignored) and is only used in assessment mode.
"""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load_dotenv(path: Path) -> None:
    """Minimal .env reader (KEY=VALUE lines) so we don't need python-dotenv."""
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


MODE = os.environ.get("BELLHAVEN_MODE", "demo").strip().lower()
if MODE not in ("demo", "assessment"):
    raise SystemExit(f"BELLHAVEN_MODE must be 'demo' or 'assessment', not {MODE!r}")
IS_DEMO = MODE == "demo"
if not IS_DEMO:  # credentials and endpoints are loaded only in assessment mode, never into a demo process
    _load_dotenv(ROOT / ".env")
PORT = 5051 if IS_DEMO else 5050

BASE_URL = os.environ.get("BASE_URL", "https://analyst-assessment-production.up.railway.app").rstrip("/")
API_BASE = f"{BASE_URL}/api/v1"
API_TOKEN = "" if IS_DEMO else os.environ.get("CRM_API_TOKEN", "")  # demo never sees the token

# The operator we are syncing. The parent account is looked up by this exact name.
TARGET_PARENT_NAME = os.environ.get("TARGET_PARENT_NAME", "Bellhaven Senior Living (Parent Account)")
WEBSITE_LABEL = "Bellhaven website (demo copy)" if IS_DEMO else "Bellhaven website"

# Each mode has its own folder: review database, run snapshots and (demo only) the local CRM file.
# Fixed by mode on purpose (no environment override), so the two modes can never share storage.
DATA_DIR = ROOT / "data" / MODE
DB_PATH = DATA_DIR / "state.db"


def crm_browser_url(account_id: str) -> str:
    """Link to a read-only view of a CRM account: the local demo CRM page, or Clipboard's CRM browser."""
    if IS_DEMO:
        return f"/demo/crm/{account_id}"
    return f"{BASE_URL}/crm/{API_TOKEN}/accounts/{account_id}"


# Safety rail: if a scrape returns far fewer communities than the last good run,
# we do NOT propose "no longer on website" changes (the site may be down or changed).
MIN_SITES_ABSOLUTE = 10
MIN_SITES_RATIO_OF_LAST_RUN = 0.8

# Website care offerings -> CRM care_type picklist values.
CARE_TYPE_MAP = {
    "assisted living": "Assisted Living",
    "memory support": "Memory Care",
    "memory care": "Memory Care",
    "short-term rehabilitation & nursing": "Skilled Nursing",
    "skilled nursing": "Skilled Nursing",
    "independent living": "Independent Living",
}
