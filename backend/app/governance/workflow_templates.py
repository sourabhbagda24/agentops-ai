"""Built-in workflow templates. Steps use keys + depends_on; tools are least-privilege grants."""
def _s(key, role, instructions, deps=None, **kw):
    return {"key": key, "agent_role": role, "instructions": instructions, "depends_on": deps if deps is not None else None, **kw}


TEMPLATES: dict[str, dict] = {
    "market-research": {"name": "Market research", "description": "Plan, research internal sources and a second angle in parallel, analyse, write and review.",
        "steps": [_s("plan", "planner", "Break the market question into sub-questions.", []), _s("research", "researcher", "Collect evidence from uploaded documents.", ["plan"], tools=["document_search"]),
                  _s("trends", "analyst", "Identify trends in the plan context.", ["plan"]), _s("write", "writer", "Write a sourced market report.", ["research", "trends"]),
                  _s("review", "reviewer", "Check for unsupported claims.", ["write"])]},
    "competitor-analysis": {"name": "Competitor analysis", "description": "Compare competitors using documents; sequential five-agent flow.",
        "steps": [_s("plan", "planner", "Define comparison criteria.", []), _s("research", "researcher", "Gather competitor facts from documents.", ["plan"], tools=["document_search"]),
                  _s("analyse", "analyst", "Compare competitors on the criteria.", ["research"]), _s("write", "writer", "Write a concise comparison.", ["analyse"]), _s("review", "reviewer", "Review the comparison.", ["write"])]},
    "customer-support": {"name": "Customer support", "description": "Triage, retrieve policy documents, draft a reply; refund replies need human approval.",
        "steps": [_s("triage", "analyst", "Classify the customer request.", []), _s("lookup", "researcher", "Find the relevant policy.", ["triage"], tools=["document_search"]),
                  _s("draft", "writer", "Draft a polite reply grounded in policy.", ["lookup"]), _s("approve", "reviewer", "Check tone and policy compliance.", ["draft"], condition="input_contains:refund", requires_approval=True)]},
    "business-reporting": {"name": "Business reporting", "description": "Analyse figures and produce an executive report.",
        "steps": [_s("analyse", "analyst", "Summarise the numbers.", [], tools=["csv_analyze", "calculator"]), _s("write", "writer", "Write the executive summary.", ["analyse"]), _s("review", "reviewer", "Review for accuracy.", ["write"])]},
    "data-analysis": {"name": "Data analysis", "description": "Statistical analysis of uploaded tables.",
        "steps": [_s("plan", "planner", "Plan the analysis.", []), _s("analyse", "data_analyst", "Analyse the data and flag anomalies.", ["plan"], tools=["csv_analyze", "sql_query", "calculator"]),
                  _s("write", "writer", "Summarise findings.", ["analyse"]), _s("review", "reviewer", "Validate conclusions.", ["write"])]},
    "document-processing": {"name": "Document processing", "description": "Retrieve, summarise and review uploaded documents.",
        "steps": [_s("extract", "researcher", "Extract the key passages.", [], tools=["document_search"]), _s("write", "writer", "Summarise the passages.", ["extract"]), _s("review", "reviewer", "Check the summary against the passages.", ["write"])]},
    "software-dev-assistance": {"name": "Software development assistance", "description": "Plan a change, analyse with a sandboxed calculation, draft and review.",
        "steps": [_s("plan", "planner", "Plan the change.", []), _s("analyse", "analyst", "Assess complexity and risks.", ["plan"], tools=["calculator", "python_sandbox"]),
                  _s("write", "writer", "Draft the implementation notes.", ["analyse"]), _s("review", "reviewer", "Review notes for gaps.", ["write"])]},
}
