"""Explicit revenue-pod pipeline: intent mining fan-out, join and approval gates."""

import logging
from collections.abc import Callable
from typing import Annotated, Any

from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Send

from ..config import PodSpec
from ..state import StaffState

logger = logging.getLogger(__name__)

REVENUE_REQUIRED = (
    "intent_miner",
    "persona_researcher",
    "partner_affiliate",
    "personalizer",
    "sdr",
    "deal_copilot",
)
REVENUE_BRANCHES = ("persona_researcher", "partner_affiliate")


def _latest(_current: Any, new: Any) -> Any:
    return new


class RevenuePodState(StaffState, total=False):
    """StaffState with last-wins reducers so parallel branches may write the same key."""

    result: Annotated[str, _latest]
    pending_approval: Annotated[dict | None, _latest]


def build_revenue_pod_graph(
    name: str, spec: PodSpec, member_nodes: dict[str, Callable]
) -> CompiledStateGraph:
    """Build the explicit revenue pod pipeline.

    intent_miner fans out to persona_researcher and partner_affiliate in
    parallel, which join at personalizer. personalizer proceeds to sdr and
    deal_copilot. A node that parks for human approval ends the subgraph so the
    parent graph can route to its approval node.
    """
    unknown = [role for role in REVENUE_REQUIRED if role not in member_nodes]
    if unknown:
        raise ValueError(
            f"pod {name!r} references unknown staff: {', '.join(unknown)}"
        )

    def fan_out(state: StaffState) -> list[Send] | str:
        if state.get("pending_approval"):
            return "POD_DONE"
        return [Send(branch, state) for branch in REVENUE_BRANCHES]

    def branch_route(state: StaffState) -> str:
        return "POD_DONE" if state.get("pending_approval") else "personalizer"

    def personalizer_route(state: StaffState) -> str:
        return "POD_DONE" if state.get("pending_approval") else "sdr"

    def sdr_route(state: StaffState) -> str:
        return "POD_DONE" if state.get("pending_approval") else "deal_copilot"

    g = StateGraph(RevenuePodState)
    for role in REVENUE_REQUIRED:
        g.add_node(role, member_nodes[role])

    g.add_edge(START, "intent_miner")
    g.add_conditional_edges(
        "intent_miner",
        fan_out,
        {**{branch: branch for branch in REVENUE_BRANCHES}, "POD_DONE": END},
    )
    for branch in REVENUE_BRANCHES:
        g.add_conditional_edges(
            branch,
            branch_route,
            {"personalizer": "personalizer", "POD_DONE": END},
        )
    g.add_conditional_edges(
        "personalizer",
        personalizer_route,
        {"sdr": "sdr", "POD_DONE": END},
    )
    g.add_conditional_edges(
        "sdr",
        sdr_route,
        {"deal_copilot": "deal_copilot", "POD_DONE": END},
    )
    g.add_edge("deal_copilot", END)
    return g.compile()
