# agentops-sdk

Send traces from any Python app to AgentOps. No dependencies.

1. In the dashboard: **Settings -> API keys -> Create key** (role `member` or higher). Copy the key, it is shown once.
2. Install: `pip install ./sdk` (from the project root).
3. Use:

```python
from agentops_sdk import AgentOps
ops = AgentOps(base_url="http://localhost:8000", api_key="aop_...", project="my-app")

@ops.trace("answer")                      # records args, return value, errors, duration
def answer(q): ...

with ops.span("llm", kind="llm") as sp:   # manual span
    sp.set_usage(model="openai/gpt-oss-120b", provider="groq", input_tokens=120, output_tokens=30)
    sp.set_output("...")

ops.wrap_openai(openai_or_groq_client, provider="groq")   # auto-records chat.completions.create (no streaming)
ops.flush()                                # optional; also runs at exit
```

Open the **Traces** page to see them. Cost is computed on the server from the prices set in **Models & Routing**; a model without a price
shows cost as "unpriced" instead of a guess. Secrets (API keys, tokens) are redacted by the server before storage.