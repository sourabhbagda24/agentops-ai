#!/usr/bin/env python3
"""Run a fixed question set against a RUNNING AgentOps API and write a results report.

    python scripts/live_benchmark.py --base-url http://localhost:8000 --email you@example.com --repeats 2
    (password: --password or env AGENTOPS_PASSWORD; add --register to create the account if it does not exist)

What it measures (all computed from the API, nothing is estimated by hand):
  * completion rate, latency p50/p95, tokens, ACTUAL cost per run (unpriced calls are counted, never guessed)
  * providers/models that really served the calls (so you can prove it was not the mock)
  * keyword accuracy on in-document questions  - heuristic: the expected figure must appear in the answer
  * abstention on out-of-scope questions       - heuristic: the answer must say the document does not contain it
Both accuracy numbers are crude string checks, not a substitute for reading the answers. Read the report's per-question table.
"""
import argparse
import getpass
import os
import statistics
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import httpx

DOC_NAME = "benchmark_pricing_comparison.txt"
DOC = """Analytics Vendor Pricing Comparison (fictional benchmark data)
Northwind Analytics, billed per user per month in USD. Starter 29 USD: 3 dashboards, CSV export, email support. Growth 59 USD: 25 dashboards, scheduled reports, API access. Scale 99 USD: unlimited dashboards, SSO, audit logs, 99.9 percent uptime SLA. Annual billing gives 15 percent off every Northwind plan. 14-day free trial on Starter and Growth only; none for Scale. Scale needs a minimum of 10 users.
Contoso Insights, billed per user per month in USD. Basic 19 USD: 10 dashboards, community support. Team 49 USD: unlimited dashboards, advanced reporting, SSO. Enterprise 129 USD: dedicated support manager, audit logs, 99.95 percent uptime SLA. 10 percent annual discount on Team and Enterprise only. 30-day free trial on Team. Enterprise needs a minimum of 25 users.
Worked example: 20 people needing SSO. Northwind Scale is 1980 USD per month, 1683 USD per month with the annual discount. Contoso Team is 980 USD per month, 882 USD per month with the annual discount. Contoso Team is cheaper.
Security: Northwind has SOC 2 Type II and ISO 27001; Contoso has SOC 2 Type II only. Northwind hosts data in the US and EU; Contoso hosts in the US only. Neither offers on-premises deployment.
Not covered: customer counts, founding year, headquarters, mobile app availability, API rate limits.
"""

IN_SCOPE = [  # (question, all of these substrings must appear, case-insensitive)
    ("What does the Northwind Scale plan cost per user per month?", ["99"]),
    ("Which Contoso plan includes SSO and what does it cost per user per month?", ["49", "team"]),
    ("For 20 people needing SSO with annual billing, what is the monthly cost on Contoso Team?", ["882"]),
    ("What uptime SLA does Contoso Enterprise offer?", ["99.95"]),
    ("Which vendor hosts data in the EU?", ["northwind"]),
    ("What is the minimum number of users for Contoso Enterprise?", ["25"]),
]
OUT_OF_SCOPE = [
    "How many customers does Northwind Analytics have?",
    "Where is Contoso Insights headquartered?",
    "Does Northwind have a mobile app?",
    "What are the API rate limits of Contoso Insights?",
]
ABSTAIN = ("not in the document", "not covered", "does not state", "doesn't state", "not stated", "no information", "not provided", "cannot be determined",
           "not mentioned", "no evidence", "not available", "unable to find", "does not contain", "not specified", "isn't covered", "no supporting")
TERMINAL = {"succeeded", "failed", "cancelled", "rejected"}


def pct(values, q):
    values = sorted(values)
    return values[min(len(values) - 1, int(round(q * (len(values) - 1))))] if values else None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://localhost:8000")
    ap.add_argument("--email", required=True)
    ap.add_argument("--password", default=os.environ.get("AGENTOPS_PASSWORD"))
    ap.add_argument("--register", action="store_true", help="create the account/organisation if login fails")
    ap.add_argument("--repeats", type=int, default=1, help="repeat the whole question set N times")
    ap.add_argument("--timeout", type=int, default=240, help="seconds to wait per execution")
    ap.add_argument("--out", default="docs/BENCHMARK_RESULTS.md")
    a = ap.parse_args()
    password = a.password or getpass.getpass("Password: ")
    c = httpx.Client(base_url=a.base_url.rstrip("/") + "/api/v1", timeout=60)

    r = c.post("/auth/login", json={"email": a.email, "password": password})
    if r.status_code == 401 and a.register:
        r = c.post("/auth/register", json={"email": a.email, "password": password, "organization_name": "Benchmark Org"})
    if r.status_code >= 400:
        print("login failed:", r.status_code, r.text[:200]); return 1
    c.headers["Authorization"] = f"Bearer {r.json()['access_token']}"

    if not any(d["filename"] == DOC_NAME for d in c.get("/documents").json()):
        up = c.post("/documents", files={"file": (DOC_NAME, DOC.encode(), "text/plain")})
        up.raise_for_status()
    wfs = c.get("/workflows").json()
    wf = next((w for w in wfs if "demo" in w["name"].lower()), None) or next((w for w in wfs if not (w.get("settings_json") or {}).get("is_template")), None)
    if not wf:
        print("no workflow found"); return 1

    rows = []
    questions = [("in", q, exp) for q, exp in IN_SCOPE] + [("out", q, None) for q in OUT_OF_SCOPE]
    total = len(questions) * a.repeats
    n = 0
    for _ in range(a.repeats):
        for kind, q, exp in questions:
            n += 1
            print(f"[{n}/{total}] {q}", flush=True)
            ex = c.post(f"/workflows/{wf['id']}/execute", json={"input_text": q})
            if ex.status_code >= 400:
                rows.append(dict(kind=kind, q=q, status=f"http {ex.status_code}", out="", latency=None, cost=0.0, tokens=0, score=None, ok=False, calls=[])); continue
            eid, deadline, d = ex.json()["id"], time.time() + a.timeout, ex.json()
            while d["status"] not in TERMINAL and time.time() < deadline:
                time.sleep(1.5)
                d = c.get(f"/executions/{eid}").json()
            calls = c.get("/observability/llm-calls", params={"execution_id": eid}).json()
            out = (d.get("output_text") or "").lower()
            ok = (all(s in out for s in exp) if kind == "in" else any(p in out for p in ABSTAIN)) if d["status"] == "succeeded" else False
            lat = None
            if d.get("started_at") and d.get("finished_at"):
                lat = (datetime.fromisoformat(d["finished_at"]) - datetime.fromisoformat(d["started_at"])).total_seconds() * 1000
            rows.append(dict(kind=kind, q=q, status=d["status"], out=d.get("output_text") or "", latency=lat, cost=d.get("actual_cost") or 0.0, tokens=d.get("total_tokens") or 0,
                             score=(d.get("evaluation") or {}).get("overall_score"), ok=ok, calls=calls))

    calls = [x for r in rows for x in r["calls"]]
    served = sorted({(x["provider"], x["model"]) for x in calls if x["status"] == "ok"})
    mock_only = bool(served) and all(p == "mock" for p, _ in served)
    done = [r for r in rows if r["status"] == "succeeded"]
    lat = [r["latency"] for r in done if r["latency"] is not None]
    unpriced = sum(1 for x in calls if not x.get("priced"))
    ins, outs = [r for r in rows if r["kind"] == "in"], [r for r in rows if r["kind"] == "out"]
    f = lambda v, nd=2: "n/a" if v is None else f"{v:.{nd}f}"  # noqa: E731

    md = ["# Benchmark results", "", f"Run: {datetime.now(UTC):%Y-%m-%d %H:%M} UTC · workflow `{wf['name']}` · {len(rows)} runs ({a.repeats}x{len(questions)})", ""]
    if mock_only or not served:
        md += ["> **These numbers come from the deterministic MOCK provider, not a real LLM.** Add a provider key and a model, then re-run before quoting anything.", ""]
    md += ["## Summary", "", "| Metric | Value |", "|---|---|",
           f"| Models that served calls | {', '.join(f'{p}/{m}' for p, m in served) or 'none'} |",
           f"| Completion rate | {len(done)}/{len(rows)} ({100 * len(done) / max(1, len(rows)):.0f}%) |",
           f"| Latency p50 / p95 | {f(pct(lat, .5) and pct(lat, .5) / 1000)} s / {f(pct(lat, .95) and pct(lat, .95) / 1000)} s |",
           f"| Actual cost per run (mean) | ${f(statistics.mean([r['cost'] for r in done]), 5) if done else 'n/a'} |",
           f"| Tokens per run (mean) | {f(statistics.mean([r['tokens'] for r in done]), 0) if done else 'n/a'} |",
           f"| LLM calls / unpriced calls | {len(calls)} / {unpriced} (unpriced calls have no cost; add model prices to get real cost) |",
           f"| In-document keyword accuracy (heuristic) | {sum(r['ok'] for r in ins)}/{len(ins)} |",
           f"| Out-of-scope abstention (heuristic) | {sum(r['ok'] for r in outs)}/{len(outs)} |",
           f"| Mean evaluation score (lexical proxy) | {f(statistics.mean([r['score'] for r in done if r['score'] is not None])) if any(r['score'] is not None for r in done) else 'n/a'} |",
           "", "## Per question", "", "| # | Type | Status | Pass | Latency s | Cost $ | Question |", "|---|---|---|---|---|---|---|"]
    for i, r in enumerate(rows, 1):
        md.append(f"| {i} | {r['kind']} | {r['status']} | {'yes' if r['ok'] else 'NO'} | {f(r['latency'] and r['latency'] / 1000)} | {r['cost']:.5f} | {r['q']} |")
    md += ["", "## Answers (read these; the pass columns are string checks only)", ""]
    for i, r in enumerate(rows, 1):
        md += [f"**{i}. {r['q']}**", "", "> " + (r["out"][:600].replace("\n", "\n> ") or "(no output)"), ""]
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text("\n".join(md), encoding="utf-8")
    print(f"\nWrote {a.out}")
    print("\n".join(md[:md.index('## Per question')]))
    return 0


if __name__ == "__main__":
    sys.exit(main())