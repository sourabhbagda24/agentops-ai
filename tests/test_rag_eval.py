from app.evaluation import rag_eval as r

CHUNKS = [
    "Skills: Pinecone, W eaviate, FAISS and Scikit -learn.",
    "Real Estate WhatsApp AI Agent built with Groq Llama 3.3.",
    "Unrelated text about hobbies.",
]


def test_matching_ignores_case_and_pdf_whitespace():
    assert r.contains_any("built with Scikit -learn", ["scikit-learn"])
    assert r.contains_any("W eaviate", ["Weaviate"])
    assert not r.contains_any("nothing here", ["Pinecone"])


def test_retrieval_metrics_perfect_and_partial():
    facts = [["Pinecone"], ["Weaviate"], ["FAISS"]]
    m = r.retrieval_metrics(CHUNKS, facts, 3)
    assert m["hit"] == 1.0 and m["recall"] == 1.0 and m["mrr"] == 1.0 and m["facts_found"] == 3
    partial = r.retrieval_metrics(CHUNKS, [["Pinecone"], ["Kubernetes"]], 3)
    assert partial["recall"] == 0.5 and partial["precision"] == round(1 / 3, 4)


def test_mrr_uses_rank_of_first_relevant_chunk():
    m = r.retrieval_metrics(CHUNKS, [["Llama 3.3"]], 3)
    assert m["mrr"] == 0.5 and m["hit"] == 1.0
    assert 0 < m["ndcg"] < 1  # relevant chunk is at rank 2, not rank 1


def test_miss_is_zero_and_unanswerable_is_none():
    m = r.retrieval_metrics(CHUNKS, [["Kubernetes"]], 3)
    assert m["hit"] == 0.0 and m["mrr"] == 0.0 and m["recall"] == 0.0 and m["ndcg"] == 0.0
    assert r.retrieval_metrics(CHUNKS, [], 3) is None


def test_answer_checks():
    assert r.answer_correct("Jaipur, Rajasthan", [["Jaipur"]]) is True
    assert r.answer_correct("Delhi", [["Jaipur"]]) is False
    assert r.abstained("NOT_FOUND") and not r.abstained("Jaipur")
    assert r.citation_ok("Llama 3.3 [2]", CHUNKS, [["Llama 3.3"]]) is True
    assert r.citation_ok("Llama 3.3 [3]", CHUNKS, [["Llama 3.3"]]) is False  # cites an irrelevant chunk
    assert r.citation_ok("Llama 3.3 [9]", CHUNKS, [["Llama 3.3"]]) is False  # cites a chunk that does not exist
    assert r.citation_ok("no cite", CHUNKS, [["Llama 3.3"]]) is None


def test_run_eval_end_to_end_with_fakes():
    data = [
        {"id": "a", "question": "Which vector dbs?", "facts": [["Pinecone"], ["FAISS"]], "answer_must_include": [["Pinecone"], ["FAISS"]], "answerable": True},
        {"id": "b", "question": "Salary?", "answerable": False},
    ]

    def gen(prompt):
        return "Pinecone and FAISS [1]" if "vector dbs" in prompt else r.NOT_FOUND

    res = r.run_eval(data, lambda q, k: [{"text": c, "score": 1.0} for c in CHUNKS][:k], 3, gen, lambda p: {"supported": True})
    s = res["summary"]
    assert s["recall"] == 1.0 and s["answer_correctness"] == 1.0 and s["citation_accuracy"] == 1.0
    assert s["abstention_accuracy"] == 1.0 and s["false_refusal_rate"] == 0.0 and s["faithfulness_judge"] == 1.0


def test_retrieval_only_mode_has_no_answer_metrics():
    data = [{"id": "a", "question": "q", "facts": [["Pinecone"]], "answer_must_include": [["x"]], "answerable": True}]
    s = r.run_eval(data, lambda q, k: [{"text": CHUNKS[0], "score": 2.0}], 3)["summary"]
    assert s["recall"] == 1.0 and "answer_correctness" not in s


def test_false_refusal_and_wrong_answer_are_counted():
    data = [{"id": "a", "question": "q", "facts": [["Pinecone"]], "answer_must_include": [["Pinecone"]], "answerable": True},
            {"id": "b", "question": "unanswerable", "answerable": False}]
    res = r.run_eval(data, lambda q, k: [{"text": CHUNKS[0], "score": 1}], 3, lambda p: r.NOT_FOUND if "Question: q\n" in p else "It is 42")
    assert res["summary"]["false_refusal_rate"] == 1.0 and res["summary"]["abstention_accuracy"] == 0.0


def test_ndcg_never_exceeds_one_when_many_chunks_are_relevant():
    chunks = ["Pinecone here", "Pinecone again", "Pinecone third"]
    m = r.retrieval_metrics(chunks, [["Pinecone"]], 3)
    assert m["ndcg"] == 1.0 and m["precision"] == 1.0


def test_auto_dataset_keeps_only_labels_that_really_occur_in_the_passage():
    passage = "The Growth plan costs 59 USD per user per month and includes API access and 50 GB storage for every team."
    good = {"question": "How much does the Growth plan cost per user?", "snippet": "Growth plan costs 59 USD per user", "keywords": ["59 USD"]}
    assert r.validate_generated(good, passage, 1)["facts"] == [["Growth plan costs 59 USD per user"]]
    assert r.validate_generated({**good, "snippet": "Growth plan costs 99 USD per user"}, passage, 1) is None  # invented snippet
    assert r.validate_generated({**good, "keywords": ["100"]}, passage, 1) is None  # keyword not in snippet
    assert r.validate_generated({"question": "short?"}, passage, 1) is None
    assert r.validate_generated(None, passage, 1) is None


def test_make_passages_spreads_samples_and_drops_tiny_tails():
    text = " ".join(f"w{i}" for i in range(1000))
    ps = r.make_passages(text, 4, words=150)
    assert len(ps) == 4 and all(len(p.split()) >= 40 for p in ps) and ps[0] != ps[-1]
    assert r.make_passages("too short", 4) == []


def test_unanswerable_items():
    items = r.unanswerable_items({"questions": ["What is the CEO's salary?", "x", 5]}, 1)
    assert len(items) == 1 and items[0]["answerable"] is False and items[0]["id"] == "u01"


def test_parse_json_object_handles_fences_and_garbage():
    assert r.parse_json_object('```json\n{"a": 1}\n```') == {"a": 1}
    assert r.parse_json_object("no json here") is None
    assert r.parse_json_object("{broken") is None
    assert r.parse_json_object("[1, 2]") is None


DOC_CHUNKS = [
    "Plan Growth costs 59 USD per user per month and includes API access and 50 GB of storage for every single team that subscribes to it today.",
    "Annual billing gives a fifteen percent discount on every plan, and the free trial lasts fourteen days for the Starter and the Growth plans only.",
    "short",
]


def _fake_llm(prompt: str) -> str:
    import json
    if "PASSAGE:" in prompt:
        passage = prompt.split("PASSAGE:\n")[-1]
        words = passage.split()
        return json.dumps({"question": f"What does it say about {words[1]}?", "snippet": " ".join(words[2:9]), "keywords": [words[4]]})
    return json.dumps({"questions": ["What is the CEO's yearly salary?"]})


def test_generate_dataset_end_to_end_with_fake_llm():
    out = r.generate_dataset(DOC_CHUNKS, 5, 2, _fake_llm)
    assert out["answerable"] == 2 and out["unanswerable"] == 1  # 'short' chunk skipped; one unanswerable returned by the fake
    first = out["items"][0]
    assert first["facts"] and r.contains_any(DOC_CHUNKS[0], first["facts"][0])  # label is literally in its chunk
    assert out["errors"] == []


def test_generate_dataset_surfaces_the_real_reason_when_every_call_fails():
    def boom(prompt):
        raise ValueError("No model available: enable a provider")
    import pytest
    with pytest.raises(RuntimeError, match="No model available"):
        r.generate_dataset(DOC_CHUNKS, 3, 1, boom)


def test_generate_dataset_rejects_a_document_without_text():
    import pytest
    with pytest.raises(RuntimeError, match="no chunk"):
        r.generate_dataset(["tiny", "also tiny"], 3, 1, _fake_llm)