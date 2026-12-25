import logging
from collections.abc import Callable

from langchain_core.messages import SystemMessage
from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from .config import AppConfig, PodSpec
from .models import invoke_with_resilience
from .state import StaffState

logger = logging.getLogger("staffd.pods")


def build_pod_graph(
    name: str, spec: PodSpec, member_nodes: dict[str, Callable]
) -> CompiledStateGraph:
    """Build a LangGraph subgraph for one pod.

    The pod supervisor picks exactly one member of the pod to act next, or
    FINISH when the pod's work is done. A member that sets ``pending_approval``
    bubbles straight to END so the parent graph can route to its approval node.
    """
    if not spec.members:
        raise ValueError(f"pod {name!r} has no members")
    unknown = [m for m in spec.members if m not in member_nodes]
    if unknown:
        raise ValueError(
            f"pod {name!r} references unknown staff: {', '.join(unknown)}"
        )

    def pod_supervisor(state: StaffState, config: RunnableConfig) -> dict:
        cfg: AppConfig = config["configurable"]["app_config"]
        lines = [
            f"You are the {name} pod supervisor inside staffd. Pod mission: {spec.mission}.",
            "You do NOT answer the user's request yourself. You only choose the next staff member.",
            f"Choose exactly one staff member to act next: {', '.join(spec.members)}.",
        ]
        for member in spec.members:
            mission = getattr(cfg.staff.get(member), "mission", "") or ""
            lines.append(f"{member} - {mission}")
        lines.append(
            "Reply with ONLY one staff name from the list above, exactly as written, or FINISH "
            "if the pod's work is done. Never answer the request, never explain, never add other words."
        )
        prompt = "\n".join(lines)
        messages = [SystemMessage(prompt), *state.get("messages", [])]
        reply = invoke_with_resilience(spec.model_role, cfg.models, messages)
        text = reply.content if isinstance(reply.content, str) else str(reply.content)
        first_line = text.splitlines()[0].strip().strip(".,:") if text else ""
        if first_line in spec.members:
            choice = first_line
        else:
            logger.warning(
                "pod %s supervisor reply is not an exact member: %r -> FINISH",
                name,
                text[:80],
            )
            choice = "FINISH"
        return {"next": choice}

    g = StateGraph(StaffState)
    g.add_node("pod_supervisor", pod_supervisor)
    for member in spec.members:
        g.add_node(member, member_nodes[member])
    g.add_edge(START, "pod_supervisor")
    g.add_conditional_edges(
        "pod_supervisor",
        lambda state: state.get("next", "FINISH"),
        {**{member: member for member in spec.members}, "FINISH": END},
    )
    for member in spec.members:
        g.add_conditional_edges(
            member,
            lambda state: "POD_DONE" if state.get("pending_approval") else "pod_supervisor",
            {"pod_supervisor": "pod_supervisor", "POD_DONE": END},
        )
    return g.compile()
