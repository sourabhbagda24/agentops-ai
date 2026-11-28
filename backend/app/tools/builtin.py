"""Built-in tools. Each tool is a pure function over (ctx, args); permission/approval is enforced by the executor."""
import ast
import csv
import io
import ipaddress
import math
import operator
import re
import socket
import sqlite3
from dataclasses import dataclass
from html import unescape
from urllib.parse import urlparse

import httpx
from sqlalchemy import select

from ..config import get_settings
from ..database import db_lock, session_scope
from ..models_platform import Document, DocumentChunk, OutboxMessage
from ..util import mean, stdev
from . import embeddings, rag_llm, rerank, retrieval
from .sandbox import run_python


@dataclass
class ToolContext:
    org_id: str
    execution_id: str | None = None
    user_id: str | None = None
    step_key: str | None = None
    allow_confidential: bool = False
    http_transport: httpx.BaseTransport | None = None  # injectable for tests


@dataclass
class ToolSpec:
    name: str
    description: str
    fn: callable
    side_effect: bool = False
    risk: str = "low"
    required: tuple[str, ...] = ()


class ToolError(Exception):
    pass


def document_search(ctx: ToolContext, args: dict) -> dict:
    """Hybrid search (BM25 + embeddings, RRF). Optional per-call overrides: args["rewrite"] (bool) and args["reranker"] ('none'|'heuristic'|'llm'); default from settings."""
    query, top_k = str(args["query"]), min(int(args.get("top_k", 5)), 20)
    cfg = get_settings()
    rewrite = bool(args["rewrite"]) if args.get("rewrite") is not None else cfg.query_rewrite
    reranker = str(args.get("reranker") or cfg.reranker)
    variants = rag_llm.expand(ctx, query) if rewrite else [query]  # LLM call happens before any DB session is opened
    pool_size = top_k
    if reranker == "heuristic":
        pool_size = max(top_k, cfg.rerank_candidates)
    elif reranker == "llm":
        pool_size = max(top_k, cfg.llm_rerank_candidates)
    with session_scope(ctx.org_id) as db:
        stmt = select(DocumentChunk, Document).join(Document, Document.id == DocumentChunk.document_id).where(DocumentChunk.organization_id == ctx.org_id)
        rows = [(c, d) for c, d in db.execute(stmt).all() if ctx.allow_confidential or d.sensitivity != "confidential"]
        texts = [c.text for c, _ in rows]
        bm = retrieval.bm25_rank(query, texts, k=len(texts) or 1)
        bm_idx = [i for i, _ in bm]
        extra_bm = [[i for i, _ in retrieval.bm25_rank(v, texts, k=len(texts) or 1)] for v in variants[1:]]
        mode, vec_lists = "bm25", []
        mid = embeddings.model_id()
        if any(c.embedding and c.embedding_model == mid for c, _ in rows):
            try:
                qvecs = embeddings.embed(variants)
                floor = cfg.embedding_min_similarity
                for qv in qvecs:
                    sims = [(i, embeddings.cosine(qv, c.embedding)) for i, (c, _) in enumerate(rows) if c.embedding and c.embedding_model == mid]
                    vec_lists.append([i for i, sim in sorted(sims, key=lambda x: -x[1]) if sim >= floor])
                mode = "hybrid" if any(vec_lists) else "bm25 (no embedding match above similarity floor)"
            except Exception:  # noqa: BLE001 - provider outage must not break retrieval
                mode, vec_lists = "bm25 (embedding unavailable)", []
        vec_lists = [v for v in vec_lists if v]
        if len(variants) == 1:
            fused = embeddings.rrf([bm_idx, vec_lists[0]]) if vec_lists else {i: sc for i, sc in bm}
        else:
            fused = embeddings.rrf([bm_idx, *extra_bm, *vec_lists])
            mode += " + rewrite"
        ranked = sorted(fused.items(), key=lambda x: -x[1])[:pool_size]
        pool = [(i, s, {"document_id": rows[i][1].id, "filename": rows[i][1].filename, "chunk_id": rows[i][0].id, "text": rows[i][0].text}) for i, s in ranked]
    # second stage, outside the DB session (the LLM variant makes a network call)
    if reranker in ("heuristic", "llm") and pool:
        first_stage = [p[2]["text"] for p in pool]  # best first
        if reranker == "heuristic":
            new_scores, mode = rerank.rerank(query, first_stage), mode + " + rerank"
        else:
            graded = rag_llm.llm_scores(ctx, query, first_stage)
            if graded is None:
                new_scores, mode = None, mode + " + rerank (llm unavailable: first-stage order kept)"
            else:
                n = len(first_stage)
                new_scores = [rerank.FIRST_STAGE_WEIGHT * (1.0 - i / max(n, 1)) + (1.0 - rerank.FIRST_STAGE_WEIGHT) * g for i, g in enumerate(graded)]
                mode += " + rerank (llm)"
        if new_scores is not None:
            order = sorted(range(len(pool)), key=lambda j: -new_scores[j])
            pool = [(pool[j][0], new_scores[j], pool[j][2]) for j in order]
    return {"mode": mode, "queries": variants if len(variants) > 1 else None,
            "results": [{**d, "score": round(s, 6)} for _, s, d in pool[:top_k]]}


def _read_table(ctx: ToolContext, document_id: str) -> tuple[list[str], list[dict]]:
    with session_scope(ctx.org_id) as db:
        doc = db.scalar(select(Document).where(Document.id == document_id, Document.organization_id == ctx.org_id))
        if not doc:
            raise ToolError("document not found")
        if doc.sensitivity == "confidential" and not ctx.allow_confidential:
            raise ToolError("document is confidential and this agent has no access")
        reader = csv.DictReader(io.StringIO(doc.text))
        return list(reader.fieldnames or []), list(reader)


def csv_analyze(ctx: ToolContext, args: dict) -> dict:
    columns, rows = _read_table(ctx, str(args["document_id"]))
    stats, anomalies = {}, []
    for col in columns:
        values = []
        for r in rows:
            try:
                values.append(float(str(r[col]).replace(",", "")))
            except (ValueError, TypeError):
                pass
        if len(values) >= max(3, len(rows) * 0.6):
            m, s = mean(values), stdev(values)
            stats[col] = {"count": len(values), "mean": round(m, 4), "min": min(values), "max": max(values), "stdev": round(s, 4)}
            if s > 0:
                anomalies += [{"column": col, "row": i, "value": v, "z": round((v - m) / s, 2)} for i, v in enumerate(values) if abs((v - m) / s) >= 2.5]
        else:
            vals = [r[col] for r in rows if r.get(col) not in (None, "")]
            stats[col] = {"count": len(vals), "distinct": len(set(vals))}
    return {"rows": len(rows), "columns": columns, "stats": stats, "anomalies": anomalies[:50]}


def sql_query(ctx: ToolContext, args: dict) -> dict:
    """Read-only SQL over the organisation's table documents, loaded into an in-memory SQLite copy."""
    query = str(args["query"]).strip().rstrip(";")
    if not re.match(r"(?is)^\s*(select|with)\b", query) or ";" in query:
        raise ToolError("only a single SELECT statement is allowed")
    conn = sqlite3.connect(":memory:")
    try:
        with session_scope(ctx.org_id) as db:
            for doc in db.scalars(select(Document).where(Document.organization_id == ctx.org_id, Document.kind == "table")):
                if doc.sensitivity == "confidential" and not ctx.allow_confidential:
                    continue
                name = re.sub(r"\W+", "_", doc.filename.rsplit(".", 1)[0]).strip("_").lower() or "table"
                reader = csv.reader(io.StringIO(doc.text))
                header = next(reader, None)
                if not header:
                    continue
                cols = [re.sub(r"\W+", "_", h).strip("_").lower() or f"c{i}" for i, h in enumerate(header)]
                conn.execute(f'CREATE TABLE "{name}" ({", ".join(f"{c!r} TEXT" for c in cols)})'.replace("'", '"'))
                conn.executemany(f'INSERT INTO "{name}" VALUES ({", ".join("?" * len(cols))})', [r for r in reader if len(r) == len(cols)])
        conn.set_authorizer(lambda action, *_: sqlite3.SQLITE_OK if action in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION, sqlite3.SQLITE_RECURSIVE) else sqlite3.SQLITE_DENY)
        cur = conn.execute(query)
        cols = [d[0] for d in cur.description or []]
        return {"columns": cols, "rows": [list(r) for r in cur.fetchmany(200)]}
    except sqlite3.Error as exc:
        raise ToolError(f"sql error: {exc}") from exc
    finally:
        conn.close()


_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv, ast.Pow: operator.pow, ast.Mod: operator.mod, ast.USub: operator.neg, ast.FloorDiv: operator.floordiv}
_FUNCS = {"sqrt": math.sqrt, "log": math.log, "abs": abs, "round": round, "min": min, "max": max}


def calculator(ctx: ToolContext, args: dict) -> dict:
    def ev(node):
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return node.value
        if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
            right = ev(node.right)
            if isinstance(node.op, ast.Pow) and abs(right) > 100:
                raise ToolError("exponent too large")
            return _OPS[type(node.op)](ev(node.left), right)
        if isinstance(node, ast.UnaryOp) and type(node.op) in _OPS:
            return _OPS[type(node.op)](ev(node.operand))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _FUNCS:
            return _FUNCS[node.func.id](*[ev(a) for a in node.args])
        raise ToolError("unsupported expression")
    try:
        return {"result": ev(ast.parse(str(args["expression"]), mode="eval").body)}
    except (SyntaxError, ZeroDivisionError, ValueError) as exc:
        raise ToolError(f"calculation error: {exc}") from exc


def _is_public_host(host: str) -> bool:
    try:
        for info in socket.getaddrinfo(host, None):
            ip = ipaddress.ip_address(info[4][0])
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
                return False
        return True
    except (socket.gaierror, ValueError):
        return False


def web_fetch(ctx: ToolContext, args: dict) -> dict:
    """Fetch an allow-listed public web page (SSRF-protected) and return its text with the source URL."""
    url = str(args["url"])
    parsed = urlparse(url)
    allowed = get_settings().web_domain_list
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ToolError("only http(s) URLs are allowed")
    host = parsed.hostname.lower()
    if not any(host == d or host.endswith("." + d) for d in allowed):
        raise ToolError(f"domain '{host}' is not on the web allowlist")
    if ctx.http_transport is None and not _is_public_host(host):
        raise ToolError("host resolves to a non-public address")
    try:
        with httpx.Client(transport=ctx.http_transport, timeout=10, follow_redirects=False) as client:
            response = client.get(url, headers={"User-Agent": "AgentOpsBot/1.0"})
    except httpx.HTTPError as exc:
        raise ToolError(f"fetch failed: {type(exc).__name__}") from exc
    if response.status_code >= 400:
        raise ToolError(f"upstream returned {response.status_code}")
    text = re.sub(r"(?is)<(script|style).*?</\1>", " ", response.text[:500_000])
    text = unescape(re.sub(r"<[^>]+>", " ", text))
    return {"url": url, "text": re.sub(r"\s+", " ", text).strip()[:20000]}


def python_sandbox(ctx: ToolContext, args: dict) -> dict:
    return run_python(str(args["code"]))


def send_email(ctx: ToolContext, args: dict) -> dict:
    """Records the message in the outbox. No SMTP is configured: nothing is actually sent."""
    with db_lock, session_scope(ctx.org_id) as db:
        msg = OutboxMessage(organization_id=ctx.org_id, execution_id=ctx.execution_id, recipient=str(args["to"]), subject=str(args.get("subject", ""))[:300], body=str(args.get("body", "")))
        db.add(msg)
        db.flush()
        return {"outbox_id": msg.id, "status": msg.status}


REGISTRY: dict[str, ToolSpec] = {t.name: t for t in [
    ToolSpec("document_search", "BM25 search over uploaded documents", document_search, required=("query",)),
    ToolSpec("csv_analyze", "Statistics and anomaly detection for an uploaded table", csv_analyze, required=("document_id",)),
    ToolSpec("sql_query", "Read-only SQL over uploaded tables", sql_query, risk="medium", required=("query",)),
    ToolSpec("calculator", "Safe arithmetic", calculator, required=("expression",)),
    ToolSpec("web_fetch", "Fetch an allow-listed web page", web_fetch, risk="medium", required=("url",)),
    ToolSpec("python_sandbox", "Run restricted Python", python_sandbox, risk="high", required=("code",)),
    ToolSpec("send_email", "Send an email (recorded to outbox)", send_email, side_effect=True, risk="high", required=("to",)),
]}