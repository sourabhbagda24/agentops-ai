"""Optional RAGAS integration (pip install ragas datasets). RAGAS needs a configured LLM + embeddings, so it is not
part of the default test suite. The built-in lexical metrics and LLM judge work without it."""


def ragas_available() -> bool:
    try:
        import ragas  # noqa: F401
        return True
    except ImportError:
        return False


def run_ragas(samples: list[dict], llm=None, embeddings=None) -> dict:
    """samples: [{question, answer, contexts: [str], ground_truth}]. Returns mean RAGAS metric scores."""
    if not ragas_available():
        raise RuntimeError("ragas is not installed. Install the optional extra: pip install ragas datasets")
    from datasets import Dataset  # type: ignore
    from ragas import evaluate  # type: ignore
    from ragas.metrics import answer_relevancy, context_precision, context_recall, faithfulness  # type: ignore

    data = Dataset.from_list([{"question": s["question"], "answer": s["answer"], "contexts": s["contexts"], "ground_truth": s.get("ground_truth", "")} for s in samples])
    result = evaluate(data, metrics=[faithfulness, answer_relevancy, context_precision, context_recall], llm=llm, embeddings=embeddings)
    return {k: float(v) for k, v in result.items()} if hasattr(result, "items") else {"result": str(result)}
