from staffd.dispatch import MAX_DISPATCH_DEPTH, make_dispatch_tool


def _runner(calls):
    def run(agent, prompt, config):
        calls.append((agent, prompt, config))
        return f"ran {agent}: {prompt}"

    return run


def test_dispatch_runs_known_agent_and_forwards_depth():
    calls = []
    tool = make_dispatch_tool(["ops", "researcher"], _runner(calls), depth=0,
                              parent_config={"thread_id": "t1"})
    out = tool.invoke({"agent": "ops", "prompt": "check disk"})
    assert out == "ran ops: check disk"
    assert len(calls) == 1
    agent, prompt, cfg = calls[0]
    assert (agent, prompt) == ("ops", "check disk")
    assert cfg["dispatch_depth"] == 1
    assert cfg["thread_id"] == "t1"


def test_dispatch_refuses_unknown_agent_without_calling_runner():
    calls = []
    tool = make_dispatch_tool(["ops"], _runner(calls), depth=0, parent_config={})
    out = tool.invoke({"agent": "nope", "prompt": "x"})
    assert out.startswith("unknown agent: nope")
    assert calls == []


def test_dispatch_refuses_at_max_depth():
    calls = []
    tool = make_dispatch_tool(["ops"], _runner(calls), depth=MAX_DISPATCH_DEPTH,
                              parent_config={})
    out = tool.invoke({"agent": "ops", "prompt": "x"})
    assert out == "dispatch refused: max depth reached"
    assert calls == []


def test_dispatch_depth_accumulates():
    calls = []
    tool = make_dispatch_tool(["ops"], _runner(calls), depth=1,
                              parent_config={"dispatch_depth": 1})
    tool.invoke({"agent": "ops", "prompt": "x"})
    assert calls[0][2]["dispatch_depth"] == 2


def _skills():
    from staffd.skills import SkillInfo

    return {
        "demo": SkillInfo("demo", "A demo skill", __import__("pathlib").Path("/x/SKILL.md"), "# Demo\n\nDo the thing."),
    }


def test_dispatch_loads_requested_skills_into_prompt():
    calls = []
    tool = make_dispatch_tool(["ops"], _runner(calls), depth=0, parent_config={}, skills=_skills())
    out = tool.invoke({"agent": "ops", "prompt": "check disk", "skills": ["demo"]})
    assert "ran ops:" in out
    agent, prompt, _ = calls[0]
    assert agent == "ops"
    assert "# Skill: demo" in prompt
    assert "Do the thing." in prompt
    assert prompt.endswith("check disk")


def test_dispatch_ignores_unknown_skills_with_note():
    calls = []
    tool = make_dispatch_tool(["ops"], _runner(calls), depth=0, parent_config={}, skills=_skills())
    tool.invoke({"agent": "ops", "prompt": "check disk", "skills": ["demo", "nope"]})
    prompt = calls[0][1]
    assert "unknown skills ignored: nope" in prompt
    assert "available: demo" in prompt
    assert "# Skill: demo" in prompt
