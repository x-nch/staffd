"""Explicit customer-success pod pipeline: onboarding, support triage, health/upsell."""

import logging
from collections.abc import Callable
from typing import Annotated, Any

from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from ..config import PodSpec
from ..state import StaffState

logger = logging.getLogger(__name__)

CS_REQUIRED = ("onboarding", "support", "health_upsell")


def _latest(_current: Any, new: Any) -> Any:
    return new


class CsPodState(StaffState, total=False):
    """StaffState with last-wins reducers so any node may write the same key."""

    result: Annotated[str, _latest]
    pending_approval: Annotated[dict | None, _latest]


def build_cs_pod_graph(
    name: str, spec: PodSpec, member_nodes: dict[str, Callable]
) -> CompiledStateGraph:
    """Build the explicit customer-success pod pipeline.

    onboarding feeds support, which feeds health_upsell. A node that parks for
    human approval ends the subgraph so the parent graph can route to its
    approval node.
    """
    unknown = [role for role in CS_REQUIRED if role not in member_nodes]
    if unknown:
        raise ValueError(
            f"pod {name!r} references unknown staff: {', '.join(unknown)}"
        )

    def onboarding_route(state: StaffState) -> str:
        return "POD_DONE" if state.get("pending_approval") else "support"

    def support_route(state: StaffState) -> str:
        return "POD_DONE" if state.get("pending_approval") else "health_upsell"

    g = StateGraph(CsPodState)
    for role in CS_REQUIRED:
        g.add_node(role, member_nodes[role])

    g.add_edge(START, "onboarding")
    g.add_conditional_edges(
        "onboarding",
        onboarding_route,
        {"support": "support", "POD_DONE": END},
    )
    g.add_conditional_edges(
        "support",
        support_route,
        {"health_upsell": "health_upsell", "POD_DONE": END},
    )
    g.add_edge("health_upsell", END)
    return g.compile()
