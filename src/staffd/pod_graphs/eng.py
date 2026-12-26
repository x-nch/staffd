"""Explicit engineering-pod pipeline: parallel fan-out, join and retry cap."""

import logging
from collections.abc import Callable
from typing import Annotated, Any

from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Send

from ..config import PodSpec
from ..state import StaffState

logger = logging.getLogger(__name__)

ENG_REQUIRED = (
    "architect",
    "frontend",
    "backend",
    "ml_prompt",
    "qa",
    "secops",
    "sre",
    "reviewer",
)
ENG_BRANCHES = ("frontend", "backend", "ml_prompt")
MAX_FIX_ATTEMPTS = 2


def _latest(_current: Any, new: Any) -> Any:
    return new


class EngPodState(StaffState, total=False):
    """StaffState with last-wins reducers so parallel branches may write the same key."""

    result: Annotated[str, _latest]
    pending_approval: Annotated[dict | None, _latest]


def _attempts(state: StaffState) -> int:
    return int(state.get("eng_attempts", 0) or 0)


def build_eng_pod_graph(
    name: str, spec: PodSpec, member_nodes: dict[str, Callable]
) -> CompiledStateGraph:
    """Build the explicit engineering pod pipeline.

    architect fans out to frontend/backend/ml_prompt in parallel, which join at
    qa, then secops, sre and reviewer. A failing qa or secops gate loops back
    to architect up to ``MAX_FIX_ATTEMPTS`` times. A node that parks for human
    approval ends the subgraph so the parent graph can route to its approval
    node.
    """
    unknown = [role for role in ENG_REQUIRED if role not in member_nodes]
    if unknown:
        raise ValueError(
            f"pod {name!r} references unknown staff: {', '.join(unknown)}"
        )

    def fan_out(state: StaffState) -> list[Send] | str:
        if state.get("pending_approval"):
            return "POD_DONE"
        return [Send(branch, state) for branch in ENG_BRANCHES]

    def branch_route(state: StaffState) -> str:
        return "POD_DONE" if state.get("pending_approval") else "qa"

    def qa_route(state: StaffState) -> str:
        if state.get("pending_approval"):
            return "POD_DONE"
        if state.get("qa_status") == "pass":
            return "secops"
        if _attempts(state) < MAX_FIX_ATTEMPTS:
            return "retry"
        return "POD_DONE"

    def secops_route(state: StaffState) -> str:
        if state.get("pending_approval"):
            return "POD_DONE"
        if state.get("secops_status") == "pass":
            return "sre"
        if _attempts(state) < MAX_FIX_ATTEMPTS:
            return "retry"
        return "POD_DONE"

    def sre_route(state: StaffState) -> str:
        return "POD_DONE" if state.get("pending_approval") else "reviewer"

    def retry(state: StaffState) -> dict:
        attempts = _attempts(state) + 1
        logger.info("eng_pod %s: retry %s/%s", name, attempts, MAX_FIX_ATTEMPTS)
        return {
            "eng_attempts": attempts,
            "qa_status": "",
            "secops_status": "",
        }

    g = StateGraph(EngPodState)
    for role in ENG_REQUIRED:
        g.add_node(role, member_nodes[role])
    g.add_node("retry", retry)

    g.add_edge(START, "architect")
    g.add_conditional_edges(
        "architect",
        fan_out,
        {**{branch: branch for branch in ENG_BRANCHES}, "POD_DONE": END},
    )
    for branch in ENG_BRANCHES:
        g.add_conditional_edges(
            branch,
            branch_route,
            {"qa": "qa", "POD_DONE": END},
        )
    g.add_conditional_edges(
        "qa",
        qa_route,
        {"secops": "secops", "retry": "retry", "POD_DONE": END},
    )
    g.add_conditional_edges(
        "secops",
        secops_route,
        {"sre": "sre", "retry": "retry", "POD_DONE": END},
    )
    g.add_edge("retry", "architect")
    g.add_conditional_edges(
        "sre",
        sre_route,
        {"reviewer": "reviewer", "POD_DONE": END},
    )
    g.add_edge("reviewer", END)
    return g.compile()
