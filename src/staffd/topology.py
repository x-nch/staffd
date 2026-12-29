"""Read-only topology of the staff graph for the operator console.

Derives the runtime graph (supervisor -> staff + pods -> members) and the
model-routing chains (role -> model -> fallback) from ``AppConfig`` as plain
JSON, without touching live model, circuit-breaker or checkpoint state.
"""

from .config import AppConfig, fallback_names

_KIND_SUPERVISOR = "supervisor"
_KIND_STAFF = "staff"
_KIND_POD = "pod"
_KIND_ASSISTANT = "assistant"
_KIND_APPROVAL = "approval"


def _node(
    id: str,
    kind: str,
    label: str,
    mission: str | None,
    *,
    pod: str | None = None,
    model_role: str | None = None,
    pipeline: str | None = None,
    members: list[str] | None = None,
) -> dict:
    return {
        "id": id,
        "kind": kind,
        "label": label,
        "mission": mission,
        "pod": pod,
        "model_role": model_role,
        "pipeline": pipeline,
        "members": members or [],
    }


def build_topology(cfg: AppConfig) -> dict:
    """Build the {nodes, edges, model_roles} view of the staff graph.

    Nodes cover every staff role (``supervisor`` and ``post-ideator`` are
    special-cased), every pod, and the two reserved graph nodes (``assistant``,
    ``approval``). Edges are ``route`` (supervisor -> staff/pod) and ``member``
    (pod -> member). Model routing is exposed per model role, not as edges, so
    the console can render it as a second layer without cluttering the runtime
    graph with fallback hairballs.
    """
    # member name -> pod name, from the operator's pod config.
    pod_of = {
        member: pod_name
        for pod_name, spec in cfg.pods.pods.items()
        for member in spec.members
    }

    nodes: list[dict] = []
    for name, spec in cfg.staff.items():
        kind = _KIND_SUPERVISOR if name == "supervisor" else _KIND_STAFF
        nodes.append(
            _node(
                name,
                kind,
                name,
                spec.mission,
                pod=pod_of.get(name),
                model_role=spec.model_role,
            )
        )

    for name, spec in cfg.pods.pods.items():
        nodes.append(
            _node(
                name,
                _KIND_POD,
                name,
                spec.mission or "",
                model_role=spec.model_role,
                pipeline=spec.pipeline or None,
                members=list(spec.members),
            )
        )

    nodes.append(
        _node(
            "assistant",
            _KIND_ASSISTANT,
            "assistant",
            "Direct chat-model path - no staff routing.",
        )
    )
    nodes.append(
        _node(
            "approval",
            _KIND_APPROVAL,
            "approval",
            "Human approval gate for approval-classified tools.",
        )
    )

    edges: list[dict] = []
    for node in nodes:
        # supervisor routes to every staff role except itself and post-ideator
        # (post-ideator is an entry-only node, not a supervisor route target).
        if node["kind"] == _KIND_STAFF and node["id"] != "post-ideator":
            edges.append({"source": "supervisor", "target": node["id"], "kind": "route"})
        elif node["kind"] == _KIND_POD:
            edges.append({"source": "supervisor", "target": node["id"], "kind": "route"})
            for member in node["members"]:
                edges.append({"source": node["id"], "target": member, "kind": "member"})

    model_roles: dict[str, dict] = {
        role: {
            "model": spec.model,
            "provider": spec.provider.value,
            "local_only": spec.requires.local_only,
            "cost_tier": spec.capabilities.cost_tier,
            "fallback": fallback_names(spec),
        }
        for role, spec in cfg.models.roles.items()
    }

    return {"nodes": nodes, "edges": edges, "model_roles": model_roles}
