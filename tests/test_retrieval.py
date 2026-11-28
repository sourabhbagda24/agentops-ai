from app.tools import embeddings


def upload(org, text, name="doc.txt"):
    r = org.client.post("/api/v1/documents", headers=org.h, files={"file": (name, text.encode(), "text/plain")})
    assert r.status_code == 201, r.text


def search(org, q):
    return org.get("/api/v1/documents/search", params={"q": q}).json()


def test_local_embeddings_are_deterministic_unit_vectors_and_rank_similar_text_higher():
    a, b, c = embeddings.embed(["northwind analytics pricing plan", "pricing plan of northwind analytics", "quantum gluon lattice theory"])
    assert a == embeddings.embed(["northwind analytics pricing plan"])[0]
    assert abs(sum(x * x for x in a) - 1) < 1e-9
    assert embeddings.cosine(a, b) > embeddings.cosine(a, c)


def test_rrf_prefers_items_ranked_well_by_both_lists():
    fused = embeddings.rrf([[1, 2, 3], [2, 1, 4]])
    assert fused[1] > fused[3] and fused[2] > fused[4]


def test_uploaded_chunks_store_embeddings_and_search_reports_mode(org):
    upload(org, "Northwind Analytics costs 29 USD per user per month. Contoso Insights costs 49 USD.")
    from app.database import session_scope
    from app.models_platform import DocumentChunk
    from sqlalchemy import select
    with session_scope(bypass_rls=True) as db:
        chunks = list(db.scalars(select(DocumentChunk).where(DocumentChunk.organization_id == org.get('/api/v1/auth/me').json()['organization']['id'])))
    assert chunks and all(c.embedding and c.embedding_model == embeddings.model_id() for c in chunks)
    res = search(org, "Northwind pricing per user")
    assert res and "Northwind" in str(res)


def test_unrelated_query_retrieves_nothing(org):
    upload(org, "Northwind Analytics costs 29 USD per user per month.")
    res = search(org, "quantum chromodynamics lattice gauge theory")
    assert not (res.get("results") if isinstance(res, dict) else res)


def test_embedding_failure_falls_back_to_bm25(org, monkeypatch):
    monkeypatch.setattr(embeddings, "embed", lambda texts: (_ for _ in ()).throw(RuntimeError("down")))
    upload(org, "Contoso Insights offers single sign on for the Team plan.")
    assert "Contoso" in str(search(org, "Contoso single sign on"))


def test_chunking_keeps_a_table_row_together_and_never_exceeds_limit():
    from app.tools.retrieval import chunk_text
    filler = " ".join(f"Sentence number {i} talks about general product features." for i in range(40))
    text = filler + "\nEnterprise 129 USD per user per month, minimum 25 users, SLA 99.95 percent.\n" + filler
    chunks = chunk_text(text, max_words=60, overlap=10)
    assert all(len(c.split()) <= 60 + 10 for c in chunks)
    assert sum("Enterprise 129 USD per user per month, minimum 25 users" in c for c in chunks) >= 1
    assert chunk_text("") == []
    assert chunk_text("one short sentence.") == ["one short sentence."]


def test_chunking_splits_a_single_huge_sentence_by_words():
    from app.tools.retrieval import chunk_text
    chunks = chunk_text("word " * 500, max_words=100, overlap=10)
    assert len(chunks) >= 5 and all(len(c.split()) <= 100 for c in chunks)


# ----------------------------------------------------------------------------- section-aware chunks with context prefix
SECTIONED = """1. Northwind Analytics
Plan
Starter
29
Scale
99
Annual billing gives a 15 percent discount.
2. Contoso Insights
Plan
Basic
19
Enterprise
129
Dedicated support manager, audit logs, 99.95% uptime SLA
Enterprise requires a minimum of 25 users.
"""


def test_headings_are_detected_but_table_cells_and_sentences_are_not():
    from app.tools.retrieval import is_heading
    for h in ["2. Contoso Insights", "3.1 Support channels", "# Pricing", "SECURITY AND COMPLIANCE", "Plans:"]:
        assert is_heading(h), h
    for not_h in ["Starter", "Enterprise", "129", "Plan", "Price (USD / user / month)", "Contoso offers a 30-day free trial on the Team plan.", "1. 2. 3.", "", "x " * 30]:
        assert not is_heading(not_h), not_h


def test_each_chunk_belongs_to_one_section_and_says_which_document_and_section():
    from app.tools.retrieval import chunk_text
    chunks = chunk_text(SECTIONED, title="prices.pdf")
    assert len(chunks) == 2  # a heading always starts a new chunk
    assert chunks[0].startswith("[prices.pdf] 1. Northwind Analytics") and "Contoso" not in chunks[0]
    assert chunks[1].startswith("[prices.pdf] 2. Contoso Insights") and "Enterprise 129" in chunks[1] and "Northwind" not in chunks[1]


def test_a_long_section_keeps_its_heading_on_every_chunk_without_leaking_into_the_next_section():
    from app.tools.retrieval import chunk_text
    body = " ".join(f"Sentence number {i} talks about Contoso billing." for i in range(60))
    chunks = chunk_text(f"2. Contoso Insights\n{body}\n3. Other\nUnrelated text here.", max_words=50, overlap=10, title="d.pdf")
    contoso = [c for c in chunks if "Sentence number" in c]
    assert len(contoso) >= 3 and all("2. Contoso Insights" in c.split("]")[0] or c.startswith("[d.pdf] 2. Contoso Insights") for c in contoso)
    assert chunks[-1].startswith("[d.pdf] 3. Other") and "Sentence number" not in chunks[-1]  # nothing carried across the section boundary


def test_text_without_headings_or_title_chunks_as_before():
    from app.tools.retrieval import chunk_text
    assert chunk_text("one short sentence.") == ["one short sentence."]
    assert chunk_text("Plain text. Another sentence here.", title="a.txt") == ["[a.txt] Plain text. Another sentence here."]


def test_a_question_about_a_company_finds_its_price_row_after_upload(org):
    upload(org, SECTIONED, "prices.txt")
    res = search(org, "What does the Contoso Enterprise plan cost?")
    top = (res["results"] if isinstance(res, dict) else res)[0]
    assert "2. Contoso Insights" in top["text"] and "Enterprise 129" in top["text"] and top["text"].startswith("[prices.txt]")