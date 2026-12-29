"""OpenAPI contract: every 2xx response has a concrete schema (no `unknown`)."""

from pathlib import Path

import yaml
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import InMemorySaver

from staffd.api import create_app


def _config_dir(tmp_path: Path) -> Path:
    src = Path(__file__).parents[1] / "config"
    dst = tmp_path / "config"
    dst.mkdir()
    for name in ("models.yaml", "permissions.yaml"):
        (dst / name).write_text((src / name).read_text())
    staff = yaml.safe_load((src / "staff.yaml").read_text())
    staff["workspace"] = str(tmp_path / "workspace")
    (dst / "staff.yaml").write_text(yaml.safe_dump(staff))
    return dst


def _app(tmp_path: Path):
    return create_app(config_dir=_config_dir(tmp_path), checkpointer=InMemorySaver())


def _schema_refs(schema: dict) -> list[str]:
    if "$ref" in schema:
        return [schema["$ref"]]
    refs: list[str] = []
    for key in ("anyOf", "oneOf", "allOf"):
        for branch in schema.get(key, []):
            refs.extend(_schema_refs(branch))
    return refs


def test_all_2xx_responses_have_concrete_schemas(tmp_path):
    spec = _app(tmp_path).openapi()
    schemas = spec.get("components", {}).get("schemas", {})
    checked = 0

    for path, methods in spec["paths"].items():
        for method, operation in methods.items():
            if method.lower() not in {"get", "post", "put", "patch", "delete"}:
                continue
            for code, response in operation.get("responses", {}).items():
                if not code.startswith("2"):
                    continue
                content = response.get("content", {})
                assert content, f"{method.upper()} {path} {code}: no response content"
                for media_type, media in content.items():
                    schema = media.get("schema", {})
                    assert schema, f"{method.upper()} {path} {code} ({media_type}): unknown schema"
                    refs = _schema_refs(schema)
                    if media_type == "application/json":
                        assert refs or schema.get("type"), (
                            f"{method.upper()} {path} {code}: non-concrete JSON schema {schema}"
                        )
                        for ref in refs:
                            assert ref.startswith("#/components/schemas/")
                            assert ref.rsplit("/", 1)[-1] in schemas, (
                                f"{method.upper()} {path} {code}: missing component {ref}"
                            )
                    else:
                        assert schema.get("type"), (
                            f"{method.upper()} {path} {code} ({media_type}): missing type"
                        )
                    checked += 1

    assert checked >= 30


def test_known_response_shapes_are_documented(tmp_path):
    spec = _app(tmp_path).openapi()
    schemas = spec["components"]["schemas"]

    def response_schema(method: str, path: str, code: str) -> dict:
        return spec["paths"][path][method]["responses"][code]["content"]["application/json"]["schema"]

    assert response_schema("get", "/health", "200") == {
        "$ref": "#/components/schemas/HealthResponse"
    }
    assert response_schema("post", "/run", "202") == {
        "$ref": "#/components/schemas/RunAcceptedResponse"
    }
    assert response_schema("post", "/run", "200") == {
        "$ref": "#/components/schemas/RunSyncResponse"
    }
    assert "result" in schemas["RunSyncResponse"]["properties"]
    assert schemas["RunSyncResponse"]["properties"]["result"]["anyOf"][0]["type"] == "string"

    assert set(schemas["AgentsResponse"]["properties"]) >= {"staff", "pods", "opencode", "chat_models"}
    assert set(schemas["JobSummary"]["properties"]) >= {"id", "prompt", "status", "draft_slug"}
    assert set(schemas["SpendSummaryResponse"]["properties"]) >= {
        "budget", "today_usd", "month_usd", "by_role_today", "recent"
    }
    assert set(schemas["CrmDealDetailResponse"]["properties"]) == {"deal", "activities"}
    assert set(schemas["JobDetailResponse"]["properties"]) == {"job"}

    for path in ("/a2a/stream", "/chat/stream", "/run/stream"):
        assert "text/event-stream" in spec["paths"][path]["post"]["responses"]["200"]["content"]
    assert "text/plain" in spec["paths"]["/metrics"]["get"]["responses"]["200"]["content"]
    assert "audio/wav" in spec["paths"]["/audio/synthesize"]["post"]["responses"]["200"]["content"]


def test_response_models_do_not_drop_runtime_fields(tmp_path):
    client = TestClient(_app(tmp_path))

    agents = client.get("/agents").json()
    assert set(agents) == {"staff", "pods", "opencode", "chat_models"}

    spend = client.get("/spend").json()
    assert set(spend) == {"budget", "today_usd", "month_usd", "by_role_today", "recent"}

    card = client.get("/.well-known/agent-card.json").json()
    assert "supportedInterfaces" in card
    assert "skills" in card

    assert client.get("/voice/state").json() == {"state": "stopped", "control": {}}
