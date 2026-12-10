from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from .config import AppConfig
from .staff import ops
from .state import StaffState
from .supervisor import supervisor_node


def route(state: StaffState) -> str:
    return state.get("next", "FINISH")


def build_graph(cfg: AppConfig, checkpointer: BaseCheckpointSaver) -> CompiledStateGraph:
    g = StateGraph(StaffState)
    g.add_node("supervisor", supervisor_node)
    g.add_node("ops", ops.ops_node)
    g.add_edge(START, "supervisor")
    g.add_conditional_edges(
        "supervisor",
        route,
        {"ops": "ops", "researcher": END, "drafter": END, "FINISH": END},
    )
    g.add_edge("ops", "supervisor")
    return g.compile(checkpointer=checkpointer)
