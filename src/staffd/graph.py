from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from .config import AppConfig
from .approvals import approval_node
from .staff import assistant, drafter, executor, ops, planner, post_ideator, recon, researcher, reviewer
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
    g.add_node("planner", planner.planner_node)
    g.add_node("recon", recon.recon_node)
    g.add_node("approval", approval_node)
    g.add_node("post-ideator", post_ideator.post_ideator_node)
    g.add_node("assistant", assistant.assistant_node)
    nodes = {name: name for name in ("supervisor", "ops", "researcher", "drafter", "executor", "reviewer", "planner", "recon", "post-ideator")}
    entry_nodes = {**nodes, "assistant": "assistant"}

    def entry(state: StaffState) -> str:
        direct = state.get("direct_agent")
        return direct if direct in entry_nodes else "supervisor"

    g.add_conditional_edges(START, entry, entry_nodes)
    g.add_conditional_edges(
        "supervisor",
        route,
        {
            "ops": "ops",
            "researcher": "researcher",
            "drafter": "drafter",
            "executor": "executor",
            "reviewer": "reviewer",
            "planner": "planner",
            "recon": "recon",
            "FINISH": END,
        },
    )
    for name in ("ops", "researcher", "drafter", "executor", "reviewer", "planner", "recon", "post-ideator"):
        g.add_conditional_edges(
            name, route_staff, {"approval": "approval", "supervisor": "supervisor"}
        )
    g.add_edge("approval", "supervisor")
    g.add_edge("assistant", END)
    return g.compile(checkpointer=checkpointer)
