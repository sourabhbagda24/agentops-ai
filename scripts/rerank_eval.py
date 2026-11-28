"""Measure whether the reranker helps on retrieval: top-1 accuracy of BM25 alone vs BM25 + rerank.

Run from the project root:  PYTHONPATH=backend python scripts/rerank_eval.py   (Windows PowerShell: $env:PYTHONPATH="backend"; python scripts/rerank_eval.py)
Edit P (your passages) and Q (question, id of the passage that answers it) to test on your own documents. Needs no server, no key.
"""
from app.tools import rerank, retrieval

P = {
 "n_scale": "Northwind Scale plan costs 99 USD per user per month and includes SSO, audit logs and a 99.9% SLA.",
 "n_growth": "Northwind Growth plan costs 59 USD per user per month. Northwind offers a 14-day trial on Starter and Growth.",
 "n_start": "Northwind Starter plan costs 29 USD per user per month for small teams.",
 "n_disc": "Northwind gives a 15% discount when you pay annually. Annual billing applies to every Northwind plan.",
 "c_ent": "Enterprise 129 USD per user per month, minimum 25 users, SLA 99.95%.",
 "c_team": "Contoso Team plan costs 49 USD per user per month and includes a 30-day trial.",
 "c_over": "Contoso Insights pricing overview. Contoso offers Basic, Team and Enterprise plans. Contoso pricing is per user and per month.",
 "c_disc": "Contoso gives a 10% annual discount on Team and Enterprise only. Basic has no annual discount.",
 "c_basic": "Contoso Basic plan costs 19 USD per user per month.",
 "sla": "Uptime SLA: Northwind promises 99.9% and Contoso promises 99.95% availability each month.",
}
Q = [("How much is the Enterprise plan per user?", "c_ent"), ("Which plan has a 25 user minimum?", "c_ent"), ("What is the annual discount for Contoso?", "c_disc"),
     ("Does Northwind give a discount for annual billing?", "n_disc"), ("How long is the Northwind trial?", "n_growth"), ("What does the Northwind Scale plan cost?", "n_scale"),
     ("Which plan includes SSO?", "n_scale"), ("What is the cheapest Contoso plan?", "c_basic"), ("Contoso Team trial length?", "c_team"), ("Which company has the better uptime SLA?", "sla"),
     ("What is the Contoso Enterprise price?", "c_ent"), ("How much does Starter cost?", "n_start")]
keys = list(P); texts = [P[k] for k in keys]
b = r = 0
for q, gold in Q:
    bm = retrieval.bm25_rank(q, texts, k=len(texts)); order = [i for i, _ in bm]
    cand = order[:30]
    sc = rerank.rerank(q, [texts[i] for i in cand]); rr = [i for _, i in sorted(zip(sc, cand), key=lambda x: -x[0])]
    t_b, t_r = keys[order[0]] if order else None, keys[rr[0]] if rr else None
    b += t_b == gold; r += t_r == gold
    print(f"{'OK ' if t_b==gold else 'bad'} -> {'OK ' if t_r==gold else 'bad'}  {q}   bm25={t_b} rerank={t_r}")
print(f"top-1 correct: bm25 {b}/{len(Q)}  with rerank {r}/{len(Q)}")