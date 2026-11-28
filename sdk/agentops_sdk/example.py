"""Run: python sdk/example.py   (needs the AgentOps backend running and an API key from Settings -> API keys)."""
import os

from agentops_sdk import AgentOps

ops = AgentOps(base_url=os.getenv("AGENTOPS_URL", "http://localhost:8000"), api_key=os.environ["AGENTOPS_API_KEY"], project="sdk-demo")


@ops.trace("retrieve", kind="retriever")
def retrieve(question: str) -> list[str]:
    return ["Contoso Enterprise costs 129 USD per user per month."]


@ops.trace("answer")
def answer(question: str) -> str:
    docs = retrieve(question)
    with ops.span("llm", kind="llm", input={"question": question, "docs": docs}) as sp:
        reply = f"Based on the docs: {docs[0]}"  # replace with a real LLM call
        sp.set_usage(model="openai/gpt-oss-120b", provider="groq", input_tokens=120, output_tokens=30)
        sp.set_output(reply)
    return reply


if __name__ == "__main__":
    print(answer("What does Contoso Enterprise cost?"))
    ops.flush()
    print("sent:", ops.sent, "dropped:", ops.dropped)