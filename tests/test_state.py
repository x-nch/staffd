"""StaffState declared keys for the Phase 3-6 pods, plus final_result behavior."""

from langchain_core.messages import HumanMessage

from staffd.state import StaffState, final_result


def test_staff_state_declares_phase_keys():
    expected = {
        "brand_status": str,
        "growth_attempts": int,
        "compliance_status": str,
        "revenue_attempts": int,
        "cs_status": str,
    }
    for key, kind in expected.items():
        assert key in StaffState.__annotations__
        assert StaffState.__annotations__[key] is kind


def test_final_result_still_works():
    assert final_result({"result": "done"}) == "done"
    assert final_result({"messages": [HumanMessage("hello")]}) == "hello"
    assert final_result({"messages": [HumanMessage("FINISH")]}) == ""
    assert final_result({}) == ""
