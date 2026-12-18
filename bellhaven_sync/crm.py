"""Thin client for the CRM sandbox API."""
import time

import requests

from . import config


class CRMError(RuntimeError):
    pass


class CRM:
    def __init__(self, token=None, api_base=None):
        self.token = token or config.API_TOKEN
        if not self.token:
            raise CRMError("CRM_API_TOKEN is not set (put it in .env or the environment).")
        self.api = (api_base or config.API_BASE).rstrip("/")
        self.s = requests.Session()
        self.s.headers.update({"Authorization": f"Bearer {self.token}", "Accept": "application/json"})

    def _req(self, method, path, tries=3, **kw):
        url = f"{self.api}{path}"
        for attempt in range(tries):
            r = self.s.request(method, url, timeout=30, **kw)
            if r.status_code < 500 and r.status_code != 429:
                return r
            time.sleep(1.5 * (attempt + 1))
        return r

    def _ok(self, r):
        if r.status_code >= 400:
            raise CRMError(f"{r.request.method} {r.url} -> {r.status_code}: {r.text[:500]}")
        return r.json()

    def list_accounts(self, **filters):
        out, page = [], 1
        while True:
            body = self._ok(self._req("GET", "/accounts", params={**filters, "page": page, "page_size": 200}))
            data = body.get("data", body if isinstance(body, list) else [])
            out.extend(data)
            total = body.get("total", len(out)) if isinstance(body, dict) else len(out)
            if len(out) >= total:
                return out
            if not data:  # ran out of pages before reaching the reported total: refuse to decide on partial data
                raise CRMError(f"CRM listing incomplete: got {len(out)} of {total} accounts")
            page += 1

    def list_contacts(self):
        out, page = [], 1
        while True:
            body = self._ok(self._req("GET", "/contacts", params={"page": page, "page_size": 200}))
            data = body.get("data", [])
            out.extend(data)
            if len(out) >= body.get("total", len(out)) or not data:
                return out
            page += 1

    def get_account(self, account_id):
        body = self._ok(self._req("GET", f"/accounts/{account_id}"))
        return body.get("data", body)

    def update_account(self, account_id, fields):
        r = self._req("PATCH", f"/accounts/{account_id}", json=fields, tries=1)
        body = self._ok(r)
        return r.status_code, body.get("data", body)

    def create_account(self, fields):
        r = self._req("POST", "/accounts", json=fields, tries=1)
        body = self._ok(r)
        return r.status_code, body.get("data", body)
