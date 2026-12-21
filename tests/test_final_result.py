from langchain_core.messages import HumanMessage
from staffd.state import final_result


def test_explicit_result_wins():
    assert final_result({"result": "done", "messages": [HumanMessage("x")]}) == "done"


def test_falls_back_to_last_meaningful_message():
    msgs = [HumanMessage("task"), HumanMessage("Tool result: disk 20%"), HumanMessage("FINISH")]
    assert final_result({"messages": msgs}) == "Tool result: disk 20%"


def test_empty_when_nothing_meaningful():
    assert final_result({"messages": []}) == ""
    assert final_result({}) == ""
