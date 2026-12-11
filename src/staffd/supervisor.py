from langchain_core.messages import HumanMessage, SystemMessage
from langchain_core.runnables import RunnableConfig

from .config import AppConfig
from .models import build_chat_model, invoke_with_resilience
from .state import StaffState

ROSTER = ("ops", "researcher", "drafter")

PROMPT = (
    "You are the supervisor of a staff of agents. Choose which staff member handles the user's request: "
    f"{ROSTER}. Reply with exactly one staff name, or FINISH if the work is done."
)


def supervisor_node(state: StaffState, config: RunnableConfig) -> dict:
    cfg: AppConfig = config["configurable"]["app_config"]
    model = build_chat_model("supervisor", cfg.models)
    last = state["messages"][-1].content if state.get("messages") else ""
    reply = invoke_with_resilience(
        "supervisor",
        cfg.models,
        [SystemMessage(PROMPT), HumanMessage(str(last))],
        model=model,
    )
    choice = reply.content.strip().split()[0].strip(".,:") if reply.content else "FINISH"
    return {"next": choice if choice in ROSTER else "FINISH"}
