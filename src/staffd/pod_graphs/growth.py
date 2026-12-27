"""Explicit growth-pod pipeline: parallel fan-out, join, brand gate and retry cap."""

import logging
from collections.abc import Callable
from typing import Annotated, Any

from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Send

from ..config import PodSpec
from ..state import StaffState

logger = logging.getLogger(__name__)

GROWTH_REQUIRED = (
    "market_intel",
    "seo_docs",
    "media",
    "brand_guard",
    "social",
    "growth_paid",
)
GROWTH_BRANCHES = ("seo_docs", "media")
MAX_GROWTH_ATTEMPTS = 2


def _latest(_current: Any, new: Any) -> Any:
    return new


class GrowthPodState(StaffState, total=False):
    """StaffState with last-wins reducers so parallel branches may write the same key."""

    result: Annotated[str, _latest]
    pending_approval: Annotated[dict | None, _latest]


def _attempts(state: StaffState) -> int:
    return int(state.get("growth_attempts", 0) or 0)


def build_growth_pod_graph(
    name: str, spec: PodSpec, member_nodes: dict[str, Callable]
) -> CompiledStateGraph:
    """Build the explicit growth pod pipeline.

    market_intel fans out to seo_docs/media in parallel, which join at
    brand_guard. A passing brand_guard proceeds to social and growth_paid. A
    failing gate loops back to market_intel up to ``MAX_GROWTH_ATTEMPTS``
    times. A node that parks for human approval ends the subgraph so the parent
    graph can route to its approval node.
    """
    unknown = [role for role in GROWTH_REQUIRED if role not in member_nodes]
    if unknown:
        raise ValueError(
            f"pod {name!r} references unknown staff: {', '.join(unknown)}"
        )

    def fan_out(state: StaffState) -> list[Send] | str:
        if state.get("pending_approval"):
            return "POD_DONE"
        return [Send(branch, state) for branch in GROWTH_BRANCHES]

    def branch_route(state: StaffState) -> str:
        return "POD_DONE" if state.get("pending_approval") else "brand_guard"

    def brand_guard_route(state: StaffState) -> str:
        if state.get("pending_approval"):
            return "POD_DONE"
        if state.get("brand_status") == "pass":
            return "social"
        if _attempts(state) < MAX_GROWTH_ATTEMPTS:
            return "retry"
        return "POD_DONE"

    def social_route(state: StaffState) -> str:
        return "POD_DONE" if state.get("pending_approval") else "growth_paid"

    def retry(state: StaffState) -> dict:
        attempts = _attempts(state) + 1
        logger.info("growth_pod %s: retry %s/%s", name, attempts, MAX_GROWTH_ATTEMPTS)
        return {
            "growth_attempts": attempts,
            "brand_status": "",
        }

    g = StateGraph(GrowthPodState)
    for role in GROWTH_REQUIRED:
        g.add_node(role, member_nodes[role])
    g.add_node("retry", retry)

    g.add_edge(START, "market_intel")
    g.add_conditional_edges(
        "market_intel",
        fan_out,
        {**{branch: branch for branch in GROWTH_BRANCHES}, "POD_DONE": END},
    )
    for branch in GROWTH_BRANCHES:
        g.add_conditional_edges(
            branch,
            branch_route,
            {"brand_guard": "brand_guard", "POD_DONE": END},
        )
    g.add_conditional_edges(
        "brand_guard",
        brand_guard_route,
        {"social": "social", "retry": "retry", "POD_DONE": END},
    )
    g.add_edge("retry", "market_intel")
    g.add_conditional_edges(
        "social",
        social_route,
        {"growth_paid": "growth_paid", "POD_DONE": END},
    )
    g.add_edge("growth_paid", END)
    return g.compile()
