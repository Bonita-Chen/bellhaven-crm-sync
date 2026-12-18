"""Pre-publish check: scan the files that would go to GitHub for secrets and real assessment data.

    python scripts/check_public_repo.py

Skips everything .gitignore excludes (.env, data/, logs/, tests/local_real/, _to_delete/, .venv/ ...).
Exits 1 and lists the problems if it finds a token, a personalised workspace URL, a real CRM account ID,
or a private folder that is not ignored.
"""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
IGNORED_DIRS = {".env", "data", "logs", "_to_delete", ".venv", "venv", "__pycache__", ".pytest_cache", ".git"}
IGNORED_PATHS = {"tests/local_real"}
PATTERNS = {
    "API token": re.compile(r"\bbh_[A-Za-z0-9]{16,}"),
    "personalised workspace/CRM URL": re.compile(r"/(welcome|crm)/bh_[A-Za-z0-9]+"),
    "real CRM account id": re.compile(r"\b001[A-Z0-9]{15}\b"),
}
REQUIRED_IGNORES = [".env", "data/", "logs/", "tests/local_real/"]


def public_files():
    for p in sorted(ROOT.rglob("*")):
        rel = p.relative_to(ROOT).as_posix()
        if p.is_dir() or any(part in IGNORED_DIRS for part in p.relative_to(ROOT).parts):
            continue
        if any(rel == ig or rel.startswith(ig + "/") for ig in IGNORED_PATHS) or p.name == ".DS_Store":
            continue
        yield rel, p


def main():
    problems = []
    ignore = (ROOT / ".gitignore").read_text() if (ROOT / ".gitignore").exists() else ""
    problems += [f".gitignore does not exclude {x}" for x in REQUIRED_IGNORES if x not in ignore]
    n = 0
    for rel, p in public_files():
        n += 1
        try:
            text = p.read_text(errors="ignore")
        except OSError:
            continue
        for label, rx in PATTERNS.items():
            if rel == "scripts/check_public_repo.py":
                continue
            for m in rx.finditer(text):
                problems.append(f"{rel}: {label}: {m.group(0)[:12]}…")
    print(f"Scanned {n} files that would be published.")
    if problems:
        print("NOT SAFE TO PUBLISH:")
        print("\n".join("  - " + x for x in problems))
        sys.exit(1)
    print("OK: no tokens, workspace URLs, real CRM IDs or private folders found.")


if __name__ == "__main__":
    main()
