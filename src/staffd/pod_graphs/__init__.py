from .cs import build_cs_pod_graph
from .eng import build_eng_pod_graph
from .growth import build_growth_pod_graph
from .revenue import build_revenue_pod_graph

PIPELINES = {
    "cs": build_cs_pod_graph,
    "eng": build_eng_pod_graph,
    "growth": build_growth_pod_graph,
    "revenue": build_revenue_pod_graph,
}

__all__ = [
    "PIPELINES",
    "build_cs_pod_graph",
    "build_eng_pod_graph",
    "build_growth_pod_graph",
    "build_revenue_pod_graph",
]
