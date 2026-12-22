"""Agent Card: shape, skill generation, no leaks, and the public route."""

import json
from pathlib import Path

import yaml
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import InMemorySaver

from staffd.a2a.card import agent_card
from staffd.api import create_app
from staffd.config import A2aConfig

CARD_PATH = "/.well-known/agent-card.json"

REQUIRED_KEYS = {
    "name",
    "description",
    "version",
    "supportedInterfaces",
    "capabilities",
    "defaultInputModes",
    "defaultOutputModes",
    "skills",
    "securitySchemes",
    "securityRequirements",
}


def _cfg(**overrides) -> A2aConfig:
    return A2aConfig(**overrides)


def test_card_has_the_required_shape():
    card = agent_card(_cfg())
    assert REQUIRED_KEYS <= set(card)
    assert card["name"] == "staffd"
    assert card["description"] == "Research, review and drafting agents."
    assert card["version"] == "0.1.0"
    assert card["capabilities"] == {"streaming": True, "pushNotifications": False}
    assert card["defaultInputModes"] == ["text/plain"]
    assert card["defaultOutputModes"] == ["text/markdown"]
    assert card["supportedInterfaces"] == [
        {
            "url": "http://127.0.0.1:4700/a2a",
            "protocolBinding": "JSONRPC",
            "protocolVersion": "1.0",
        }
    ]


def test_streaming_capability_is_config_driven():
    assert agent_card(_cfg())["capabilities"]["streaming"] is True
    assert agent_card(_cfg(streaming=False))["capabilities"]["streaming"] is False


def test_card_metadata_comes_from_config():
    card = agent_card(
        _cfg(card_name="helper", card_description="A helper.", card_version="2.5.0")
    )
    assert (card["name"], card["description"], card["version"]) == (
        "helper",
        "A helper.",
        "2.5.0",
    )


def test_skills_match_exposed_skills_in_order():
    card = agent_card(_cfg(exposed_skills=["reviewer", "researcher"]))
    assert [skill["id"] for skill in card["skills"]] == ["reviewer", "researcher"]
    for skill in card["skills"]:
        assert skill["name"]
        assert skill["description"]


def test_default_skills_are_researcher_reviewer_and_drafter():
    card = agent_card(_cfg())
    assert [skill["id"] for skill in card["skills"]] == [
        "researcher",
        "reviewer",
        "drafter",
    ]


def test_drafter_skill_metadata():
    card = agent_card(_cfg())
    by_id = {skill["id"]: skill for skill in card["skills"]}
    assert "drafter" in by_id
    drafter = by_id["drafter"]
    assert drafter["name"] == "Draft"
    assert drafter["description"] == "Writes drafts and briefings for approval."
    assert drafter["tags"] == ["drafting"]


def test_unknown_role_still_gets_a_skill():
    card = agent_card(_cfg(exposed_skills=["mystery-role"]))
    skill = card["skills"][0]
    assert skill["id"] == "mystery-role"
    assert skill["name"]
    assert skill["description"]


def test_no_host_tool_or_path_leaks_beyond_the_interface_url():
    public_url = "https://a2a.example.test/staffd"
    card = agent_card(_cfg(public_url=public_url))
    body = json.dumps(card)
    assert body.count("a2a.example.test") == 1
    for fragment in (
        "127.0.0.1",
        "localhost",
        "/Users",
        "~/",
        "file://",
        "shell",
        "gmail",
        "ddg",
        "mcp__",
    ):
        assert fragment not in body


def test_security_declares_a_bearer_scheme():
    card = agent_card(_cfg())
    schemes = card["securitySchemes"]
    assert list(schemes) == ["bearerAuth"]
    assert schemes["bearerAuth"]["httpAuthSecurityScheme"]["scheme"] == "bearer"
    assert card["securityRequirements"] == [{"bearerAuth": []}]


def _app(tmp_path) -> object:
    src = Path(__file__).parents[1] / "config"
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    for name in ("models.yaml", "permissions.yaml"):
        (config_dir / name).write_text((src / name).read_text())
    staff = yaml.safe_load((src / "staff.yaml").read_text())
    staff["workspace"] = str(tmp_path / "workspace")
    staff["a2a"] = {"card": {"exposed_skills": ["researcher"]}}
    (config_dir / "staff.yaml").write_text(yaml.safe_dump(staff))
    return create_app(config_dir=config_dir, checkpointer=InMemorySaver())


def test_card_route_is_public_and_uncached(tmp_path):
    app = _app(tmp_path)
    resp = TestClient(app).get(CARD_PATH)
    assert resp.status_code == 200
    assert resp.headers["cache-control"] == "no-store"
    assert resp.json() == agent_card(app.state.config.a2a.card)


def test_card_route_needs_no_token(monkeypatch, tmp_path):
    monkeypatch.setenv("STAFFD_API_TOKEN", "op-secret")
    monkeypatch.setenv("STAFFD_A2A_TOKEN", "a2a-secret")
    assert TestClient(_app(tmp_path)).get(CARD_PATH).status_code == 200
