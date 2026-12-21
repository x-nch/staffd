from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from .config import AppConfig
from .approvals import approval_node
from .staff import drafter, executor, ops, researcher, reviewer
from .state import StaffState
from .supervisor import supervisor_node


def route(state: StaffState) -> str:
    return state.get("next", "FINISH")


def route_staff(state: StaffState) -> str:
    return "approval" if state.get("pending_approval") else "supervisor"


def build_graph(cfg: AppConfig, checkpointer: BaseCheckpointSaver) -> CompiledStateGraph:
    g = StateGraph(StaffState)
    g.add_node("supervisor", supervisor_node)
    g.add_node("ops", ops.ops_node)
    g.add_node("researcher", researcher.researcher_node)
    g.add_node("drafter", drafter.drafter_node)
    g.add_node("executor", executor.executor_node)
    g.add_node("reviewer", reviewer.reviewer_node)
    g.add_node("approval", approval_node)
    g.add_edge(START, "supervisor")
    g.add_conditional_edges(
        "supervisor",
        route,
        {
            "ops": "ops",
            "researcher": "researcher",
            "drafter": "drafter",
            "executor": "executor",
            "reviewer": "reviewer",
            "FINISH": END,
        },
    )
    for name in ("ops", "researcher", "drafter", "executor", "reviewer"):
        g.add_conditional_edges(
            name, route_staff, {"approval": "approval", "supervisor": "supervisor"}
        )
    g.add_edge("approval", "supervisor")
    return g.compile(checkpointer=checkpointer)
