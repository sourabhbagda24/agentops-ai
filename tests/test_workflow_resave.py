"""A workflow can be edited and saved many times (regression: the 2nd Save used to fail with an internal server error)."""


def _body(instructions: str) -> dict:
    def step(key, role, deps, text="do it"):
        return {"key": key, "agent_role": role, "instructions": text, "depends_on": deps}

    return {"name": "wf-resave", "steps": [step("plan", "planner", []), step("write", "writer", ["plan"], instructions)]}


def test_workflow_can_be_saved_many_times_and_leaves_no_temp_rows(org):
    wid = org.post("/api/v1/workflows", _body("a")).json()["id"]
    assert org.post(f"/api/v1/workflows/{wid}/execute", {"input_text": "Explain what an agent is"}).status_code == 200
    for i in range(3):
        r = org.put(f"/api/v1/workflows/{wid}", _body(f"v{i}"))
        assert r.status_code == 200, r.text
    got = org.get("/api/v1/workflows").json()
    assert [w["version"] for w in got if w["id"] == wid] == [4]
    assert not any(w["name"].startswith("__tmp_") for w in got)
    assert org.post(f"/api/v1/workflows/{wid}/execute", {"input_text": "Explain what an agent is"}).status_code == 200