"""Scrape every Bellhaven community from the public website.

Discovery is deliberately broad: we follow the directory's "Next" links until
they stop, AND collect /communities/<slug> links from the homepage and About
page. On the live site at least one community is linked only from the homepage.
"""
import re
import time
from datetime import datetime, timezone
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

from . import config

HEADERS = {"User-Agent": "bellhaven-sync/1.0 (CRM ownership sync exercise)"}
DETAIL_RE = re.compile(r"^/communities/[a-z0-9-]+/?$")
CITY_LINE_RE = re.compile(r"^(?P<city>.+?),\s*(?P<state>[A-Z]{2})\s+(?P<zip>\d{5}(?:-\d{4})?)$")


def _get(session, url, tries=3):
    for attempt in range(tries):
        try:
            r = session.get(url, headers=HEADERS, timeout=20)
            if r.status_code < 500:
                r.raise_for_status()
                return r.text
        except requests.RequestException:
            if attempt == tries - 1:
                raise
        time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"GET {url} failed after {tries} tries")


def _detail_links(html):
    soup = BeautifulSoup(html, "html.parser")
    return {a["href"].rstrip("/") for a in soup.find_all("a", href=True) if DETAIL_RE.match(a["href"])}


def discover_slugs(session, base=config.BASE_URL):
    slugs, sources = set(), {}
    # 1) paginated directory: follow "Next" links (page numbers past the end repeat the last page)
    url, seen_pages = urljoin(base, "/communities"), set()
    while url and url not in seen_pages:
        seen_pages.add(url)
        html = _get(session, url)
        for s in _detail_links(html):
            slugs.add(s)
            sources.setdefault(s, "directory")
        soup = BeautifulSoup(html, "html.parser")
        nxt = next((a for a in soup.find_all("a", href=True) if "next" in a.get_text(strip=True).lower()), None)
        url = urljoin(base, nxt["href"]) if nxt else None
    # 2) other pages that link to communities (homepage features, about page)
    for path in ("/", "/about"):
        for s in _detail_links(_get(session, urljoin(base, path))):
            if s not in slugs:
                slugs.add(s)
                sources[s] = f"linked from {path} only"
    return sorted(slugs), sources


def parse_detail(html, slug, base=config.BASE_URL):
    soup = BeautifulSoup(html, "html.parser")
    rec = {"slug": slug, "url": urljoin(base, slug), "name": soup.h1.get_text(strip=True) if soup.h1 else "",
           "retrieved_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ")}
    fields = {}
    for dt in soup.select("dl.detail dt"):
        dd = dt.find_next_sibling("dd")
        if dd is not None:
            fields[dt.get_text(strip=True).lower()] = dd
    addr = fields.get("address")
    if addr is not None:
        lines = [l.strip() for l in addr.get_text("\n").split("\n") if l.strip()]
        rec["street"] = lines[0] if lines else ""
        m = CITY_LINE_RE.match(lines[-1]) if len(lines) > 1 else None
        if m:
            rec.update(city=m["city"].strip(), state=m["state"], zip=m["zip"][:5])
    offerings = fields.get("care offerings")
    rec["offerings"] = [b.get_text(strip=True) for b in offerings.select(".badge")] if offerings is not None else []
    if offerings is not None and not rec["offerings"]:
        rec["offerings"] = [t.strip() for t in offerings.get_text(",").split(",") if t.strip()]
    for key in ("administrator", "phone"):
        if key in fields:
            rec[key] = fields[key].get_text(" ", strip=True)
    notice = soup.select_one(".notice")
    if notice:
        rec["notice"] = notice.get_text(" ", strip=True)
    rec["complete"] = all(rec.get(k) for k in ("name", "street", "city", "state", "zip"))
    return rec


def scrape(base=config.BASE_URL):
    session = requests.Session()
    slugs, sources = discover_slugs(session, base)
    sites, errors = [], []
    for slug in slugs:
        try:
            rec = parse_detail(_get(session, urljoin(base, slug)), slug, base)
            rec["discovered_via"] = sources.get(slug, "directory")
            (sites if rec["complete"] else errors).append(rec)
        except Exception as exc:  # keep going; a single broken page shouldn't stop the run
            errors.append({"slug": slug, "error": str(exc)})
    return sites, errors


if __name__ == "__main__":
    import json
    s, e = scrape()
    print(json.dumps({"count": len(s), "errors": e, "sites": s}, indent=2))
