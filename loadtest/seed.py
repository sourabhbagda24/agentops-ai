"""Prepare an organisation for the load test: account, enterprise plan (no monthly cap), a knowledge document, and N API keys.

    python loadtest/seed.py --base-url http://localhost:8000 --email load@example.com --password '...' --keys 30

Writes loadtest/keys.json (secrets: it is git-ignored, do not share it). Each virtual user in the load test uses its own key, so every one
gets its own rate-limit bucket, like separate clients would. Use only against a server you own.
"""
import argparse
import json
import sys
from pathlib import Path

import httpx

DOC = """1. Northwind Analytics
Starter costs 29 USD per user per month. Growth costs 59 USD. Scale costs 99 USD and includes SSO and a 99.9% SLA.
Annual billing gives a 15 percent discount. The free trial is 14 days on Starter and Growth.
2. Contoso Insights
Basic costs 19 USD per user per month. Team costs 49 USD and includes SSO. Enterprise costs 129 USD with a 99.95% SLA.
Contoso gives a 10 percent annual discount on Team and Enterprise. Enterprise requires a minimum of 25 users.
"""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://localhost:8000")
    ap.add_argument("--email", required=True)
    ap.add_argument("--password", required=True)
    ap.add_argument("--keys", type=int, default=30)
    ap.add_argument("--no-workflows", action="store_true", help="do not run workflows during the load test (no LLM calls: use this with an account that has a paid provider such as Groq enabled)")
    ap.add_argument("--out", default=str(Path(__file__).with_name("keys.json")))
    a = ap.parse_args()
    c = httpx.Client(base_url=a.base_url.rstrip("/") + "/api/v1", timeout=60)
    r = c.post("/auth/login", json={"email": a.email, "password": a.password})
    if r.status_code == 401:
        r = c.post("/auth/register", json={"email": a.email, "password": a.password, "organization_name": "Load Test Org"})
    if r.status_code >= 400:
        print("login/register failed:", r.status_code, r.text[:200])
        return 1
    c.headers["Authorization"] = f"Bearer {r.json()['access_token']}"
    c.put("/billing/subscription", json={"plan": "enterprise"}).raise_for_status()
    if not any(d["filename"] == "load_doc.txt" for d in c.get("/documents").json()):
        c.post("/documents", files={"file": ("load_doc.txt", DOC.encode(), "text/plain")}).raise_for_status()
    wfs = [] if a.no_workflows else c.get("/workflows").json()
    wf = next((w for w in wfs if "demo" in w["name"].lower()), None) or next((w for w in wfs if not (w.get("settings_json") or {}).get("is_template")), None)
    if not wf and not a.no_workflows:
        print("no runnable workflow found (open the dashboard once, or run the demo, so the demo workflow exists)")
        return 1
    keys = []
    for i in range(a.keys):
        k = c.post("/api-keys", json={"name": f"load-{i}", "role": "member"})
        k.raise_for_status()
        keys.append(k.json()["api_key"])
    Path(a.out).write_text(json.dumps({"base_url": a.base_url, "workflow_id": wf["id"] if wf else None, "keys": keys}))
    print(f"ok: workflow '{wf['name'] if wf else 'none (workflow runs disabled)'}', {len(keys)} keys written to {a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())