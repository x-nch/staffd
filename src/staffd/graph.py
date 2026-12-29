from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from .approvals import approval_node
from .config import AppConfig
from .pod_graphs import PIPELINES
from .pods import build_pod_graph
from .staff import (
    assistant,
    cs,
    drafter,
    eng,
    executor,
    fixer,
    growth,
    ops,
    planner,
    post_ideator,
    recon,
    researcher,
    revenue,
    reviewer,
)
from .staff import exec as exec_staff
from .state import StaffState
from .supervisor import supervisor_node


def route(state: StaffState) -> str:
    return state.get("next", "FINISH")


def route_staff(state: StaffState) -> str:
    return "approval" if state.get("pending_approval") else "supervisor"


def build_graph(cfg: AppConfig, checkpointer: BaseCheckpointSaver | None) -> CompiledStateGraph:
    g = StateGraph(StaffState)
    g.add_node("supervisor", supervisor_node)
    staff_nodes = {
        "ops": ops.ops_node,
        "researcher": researcher.researcher_node,
        "drafter": drafter.drafter_node,
        "executor": executor.executor_node,
        "reviewer": reviewer.reviewer_node,
        "planner": planner.planner_node,
        "recon": recon.recon_node,
        "fixer": fixer.fixer_node,
        "architect": eng.architect_node,
        "frontend": eng.frontend_node,
        "backend": eng.backend_node,
        "ml_prompt": eng.ml_prompt_node,
        "qa": eng.qa_node,
        "secops": eng.secops_node,
        "sre": eng.sre_node,
        "market_intel": growth.market_intel_node,
        "seo_docs": growth.seo_docs_node,
        "media": growth.media_node,
        "brand_guard": growth.brand_guard_node,
        "social": growth.social_node,
        "growth_paid": growth.growth_paid_node,
        "intent_miner": revenue.intent_miner_node,
        "persona_researcher": revenue.persona_researcher_node,
        "partner_affiliate": revenue.partner_affiliate_node,
        "personalizer": revenue.personalizer_node,
        "sdr": revenue.sdr_node,
        "deal_copilot": revenue.deal_copilot_node,
        "onboarding": cs.onboarding_node,
        "support": cs.support_node,
        "health_upsell": cs.health_upsell_node,
        "strategist": exec_staff.strategist_node,
        "finops": exec_staff.finops_node,
        "compliance": exec_staff.compliance_node,
    }
    for name, node in staff_nodes.items():
        g.add_node(name, node)
    g.add_node("approval", approval_node)
    g.add_node("post-ideator", post_ideator.post_ideator_node)
    g.add_node("assistant", assistant.assistant_node)

    # Pod names must not collide with staff roles or reserved graph nodes, and
    # every pod member must be a registered staff node. Raise before compiling.
    reserved = {"supervisor", "approval", "assistant"}
    for pod_name in cfg.pods.pods:
        if pod_name in cfg.staff or pod_name in reserved:
            raise ValueError(
                f"pod name {pod_name!r} collides with a staff role or reserved name"
            )
    for pod_name, pod_spec in cfg.pods.pods.items():
        builder = PIPELINES.get(pod_spec.pipeline) if pod_spec.pipeline else None
        if pod_spec.pipeline and builder is None:
            raise ValueError(
                f"pod {pod_name!r} references unknown pipeline {pod_spec.pipeline!r}"
            )
        if builder is not None:
            g.add_node(pod_name, builder(pod_name, pod_spec, staff_nodes))
        else:
            g.add_node(pod_name, build_pod_graph(pod_name, pod_spec, staff_nodes))

    nodes = {name: name for name in ("supervisor", *staff_nodes, "post-ideator")}
    entry_nodes = {**nodes, "assistant": "assistant", **{p: p for p in cfg.pods.pods}}

    def entry(state: StaffState) -> str:
        direct = state.get("direct_agent")
        return direct if direct in entry_nodes else "supervisor"

    g.add_conditional_edges(START, entry, entry_nodes)
    g.add_conditional_edges(
        "supervisor",
        route,
        {
            **{name: name for name in staff_nodes},
            **{p: p for p in cfg.pods.pods},
            "FINISH": END,
        },
    )
    for name in (*staff_nodes, "post-ideator", *cfg.pods.pods):
        g.add_conditional_edges(
            name, route_staff, {"approval": "approval", "supervisor": "supervisor"}
        )
    g.add_edge("approval", "supervisor")
    g.add_edge("assistant", END)
    return g.compile(checkpointer=checkpointer)
