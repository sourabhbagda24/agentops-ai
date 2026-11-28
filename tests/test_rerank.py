"""Second-stage reranker: what each signal does, that it never drops or invents candidates, and the on/off switch in document_search."""
import pytest
from app.config import get_settings
from app.tools import rerank

OVERVIEW = "Contoso Insights pricing overview. Contoso offers Basic, Team and Enterprise plans for teams of every size and billing style."
ENTERPRISE = "Enterprise 129 USD per user per month, minimum 25 users, SLA 99.95%."
TEAM = "Team 49 USD per user per month, 30 day free trial."


def test_number_in_the_question_lifts_the_chunk_that_contains_it():
    q = "Which plan has a 25 user minimum?"
    scores = rerank.rerank(q, [OVERVIEW, TEAM, ENTERPRISE])  # first stage put the wrong chunks first
    assert scores.index(max(scores)) == 2
    assert rerank.feature_score(q, ENTERPRISE) > rerank.feature_score(q, OVERVIEW)


def test_phrase_match_beats_scattered_terms():
    q = "annual billing discount"
    together = "Pay annual billing and get a 15% discount."
    scattered = "Billing is monthly. Our discount code is rare. Annual events are held in May."
    assert rerank.feature_score(q, together) > rerank.feature_score(q, scattered)


def test_coverage_prefers_chunks_with_more_distinct_question_terms():
    q = "Northwind SLA uptime guarantee"
    assert rerank.feature_score(q, "Northwind SLA uptime guarantee is 99.9 percent.") > rerank.feature_score(q, "Northwind Northwind Northwind headquarters.")


def test_first_stage_rank_still_counts_and_empty_inputs_are_safe():
    same = ["alpha beta gamma"] * 3
    scores = rerank.rerank("alpha beta", same)
    assert scores[0] > scores[1] > scores[2]  # identical text: the first-stage order is kept
    assert rerank.rerank("anything", []) == []
    assert rerank.feature_score("the of and", "some text") == 0.0  # only stopwords in the question


@pytest.fixture
def docs(org):
    # one document per paragraph so each is its own chunk (the chunker packs short text into a single chunk)
    for i, text in enumerate([OVERVIEW, TEAM, ENTERPRISE, "Contoso Insights was founded to help analysts. Contoso support hours are weekdays."]):
        r = org.client.post("/api/v1/documents", headers=org.h, files={"file": (f"contoso{i}.txt", text.encode(), "text/plain")})
        assert r.status_code == 201
    return org


def search(org, q, top_k=3):
    r = org.get("/api/v1/documents/search", params={"q": q, "top_k": top_k})
    assert r.status_code == 200, r.text
    return r.json()


def test_document_search_reports_rerank_when_enabled_and_keeps_the_answer_chunk(docs, monkeypatch):
    monkeypatch.setattr(get_settings(), "reranker", "heuristic")
    res = search(docs, "Which plan has a 25 user minimum?")
    assert "rerank" in res["mode"]
    assert "129" in res["results"][0]["text"]  # the chunk with the 25-user minimum is first


def test_reranker_is_off_by_default(docs):
    assert get_settings().reranker == "none"
    res = search(docs, "Which plan has a 25 user minimum?")
    assert "rerank" not in res["mode"] and res["results"]