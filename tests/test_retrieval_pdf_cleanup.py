from app.tools import retrieval


def test_dotless_number_lines_are_not_headings_but_real_ones_are():
    for not_heading in ("403 Forbidden", "2 API calls, DB and retrieval", "18 Core Questions + Scenario-Based Follow-ups"):
        assert not retrieval.is_heading(not_heading)
    for heading in ("2. Contoso Insights", "3.1 Pricing", "3) Security and compliance", "Q7. Thread ID vs State vs Checkpoint", "# Title", "SECURITY AND COMPLIANCE"):
        assert retrieval.is_heading(heading)


def _pdf_text(pages):
    return "\n".join(f"[page {i}] {p}" for i, p in enumerate(pages, 1))


def test_running_footer_and_page_markers_are_removed_and_split_sentence_is_rejoined():
    pages = [f"Guide | Edition 2\nPage {n}\n{body}" for n, body in enumerate([
        "Reducers matter when several nodes update the same key rather than",
        "replaced. Next sentence about checkpoints and threads.",
        "More text here about nodes.", "Even more text about edges."], 1)]
    chunks = retrieval.chunk_text(_pdf_text(pages), title="g.pdf")
    joined = " ".join(chunks)
    assert "Guide | Edition 2" not in joined and "Page 2" not in joined and "[page" not in joined
    assert "rather than replaced." in joined


def test_repeated_content_labels_are_kept_because_they_are_not_next_to_page_numbers():
    pages = [f"Intro text {n} about graphs.\nHinglish explanation\nText number {n} about nodes.\nPage {n}" for n in range(1, 6)]
    joined = " ".join(retrieval.chunk_text("\n".join(pages)))
    assert joined.count("Hinglish explanation") == 5


def test_question_headings_label_their_chunks():
    text = "Q4. What are reducers?\nA reducer merges updates.\nQ5. Normal edges vs conditional edges\nA normal edge always goes to one node."
    chunks = retrieval.chunk_text(text, title="g.pdf")
    assert chunks[0].startswith("[g.pdf] Q4.") and "Q5." in chunks[1] and "reducers" not in chunks[1]


def test_text_without_pages_chunks_exactly_as_before():
    text = "2. Contoso Insights\nBasic 19 USD per user per month.\n3. Feature comparison\nCheapest plan Basic."
    chunks = retrieval.chunk_text(text, title="p.pdf")
    assert len(chunks) == 2 and chunks[0].startswith("[p.pdf] 2. Contoso Insights") and chunks[1].startswith("[p.pdf] 3. Feature comparison")