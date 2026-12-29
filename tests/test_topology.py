"""Topology of the staff graph: GET /graph and build_topology."""

from pathlib import Path

import yaml
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import InMemorySaver

from staffd.api import create_app
from staffd.config import load_config
from staffd.topology import build_topology


def _config_dir(tmp_path: Path) -> Path:
    src = Path(__file__).parents[1] / "config"
    dst = tmp_path / "config"
    dst.mkdir(exist_ok=True)
    for name in ("models.yaml", "permissions.yaml"):
        (dst / name).write_text((src / name).read_text())
    staff = yaml.safe_load((src / "staff.yaml").read_text())
    staff["workspace"] = str(tmp_path / "workspace")
    (dst / "staff.yaml").write_text(yaml.safe_dump(staff))
    return dst


def _topology(tmp_path: Path) -> dict:
    return build_topology(load_config(_config_dir(tmp_path)))


def test_nodes_cover_staff_pods_and_reserved_nodes(tmp_path):
    topo = _topology(tmp_path)
    by_id = {n["id"]: n for n in topo["nodes"]}

    kinds = {}
    for n in topo["nodes"]:
        kinds[n["kind"]] = kinds.get(n["kind"], 0) + 1

    assert kinds["supervisor"] == 1
    assert kinds["pod"] == 4
    assert kinds["assistant"] == 1
    assert kinds["approval"] == 1
    # Every staff role except supervisor is a "staff" node.
    staff_count = len(load_config(_config_dir(tmp_path)).staff) - 1
    assert kinds["staff"] == staff_count

    # Pod nodes carry their pipeline and members; staff members carry their pod.
    assert by_id["eng_pod"]["pipeline"] == "eng"
    assert "architect" in by_id["eng_pod"]["members"]
    assert by_id["architect"]["pod"] == "eng_pod"
    # supervisor and post-ideator are not pod members.
    assert by_id["supervisor"]["pod"] is None
    assert by_id["post-ideator"]["pod"] is None


def test_edges_route_supervisor_to_staff_and_pods_to_members(tmp_path):
    topo = _topology(tmp_path)
    pod_ids = {n["id"] for n in topo["nodes"] if n["kind"] == "pod"}

    routes = {(e["source"], e["target"]) for e in topo["edges"] if e["kind"] == "route"}
    members = {(e["source"], e["target"]) for e in topo["edges"] if e["kind"] == "member"}

    # supervisor routes directly to staff and to every pod.
    assert ("supervisor", "ops") in routes
    for pod_id in pod_ids:
        assert ("supervisor", pod_id) in routes
    # post-ideator is entry-only: supervisor does not route to it.
    assert all(target != "post-ideator" for _, target in routes)

    # Every pod member has a member edge from its pod.
    assert ("eng_pod", "architect") in members
    assert ("cs_pod", "onboarding") in members
    assert all(source in pod_ids for source, _ in members)


def test_model_roles_expose_chains_and_local_only(tmp_path):
    topo = _topology(tmp_path)
    roles = topo["model_roles"]

    # Every staff role's model_role resolves to a model spec.
    cfg = load_config(_config_dir(tmp_path))
    for spec in cfg.staff.values():
        assert spec.model_role in roles

    assert roles["supervisor"]["model"] == "qwen3-14b"
    assert "supervisor-local" in roles["supervisor"]["fallback"]
    assert roles["intent_miner"]["local_only"] is True
    assert roles["free-glm"]["cost_tier"] == 0
    assert roles["free-glm"]["provider"] == "cloud"
    # Every role exposes the fields the console joins on.
    for info in roles.values():
        assert {"model", "provider", "local_only", "cost_tier", "fallback"} <= set(info)


def test_get_graph_endpoint_returns_topology(tmp_path):
    app = create_app(config_dir=_config_dir(tmp_path), checkpointer=InMemorySaver())
    client = TestClient(app)

    r = client.get("/graph")
    assert r.status_code == 200
    body = r.json()
    assert set(body) == {"nodes", "edges", "model_roles"}
    assert len(body["nodes"]) >= 40
    assert any(n["kind"] == "pod" for n in body["nodes"])
    assert any(e["kind"] == "route" for e in body["edges"])
