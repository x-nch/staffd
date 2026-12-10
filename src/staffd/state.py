from typing import Annotated, TypedDict

from langchain_core.messages import BaseMessage
from langgraph.graph.message import add_messages


class StaffState(TypedDict, total=False):
    messages: Annotated[list[BaseMessage], add_messages]
    next: str
    task: str
    result: str
    pending_approval: dict | None
