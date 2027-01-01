"""TEST_CASES.md, "Routing and switching" (unit cases)."""

from app.agent.events import events_after
from app.clinics.store import PlatformStore


def _status(line_id):
    with PlatformStore() as platform:
        return platform.one("SELECT status FROM lines WHERE id = ?", (line_id,))["status"]


def test_sw_01_switch_ends_the_line_and_names_the_clinic(open_call):
    call = open_call("hudson-ortho")
    result = call("switch_line", clinic_name="Clearview")
    assert result["status"] == "switching" and result["to"] == "clearview-derm"
    assert _status(call.line_id) == "ended"
    switches = [e for e in events_after(call.line_id) if e["kind"] == "switch"]
    assert [e["summary"] for e in switches] == ["clearview-derm"]


def test_sw_02_unknown_clinic(open_call):
    call = open_call("hudson-ortho")
    assert call("switch_line", clinic_name="Mount Example Hospital")["status"] == "unknown_clinic"
    assert call("switch_line", clinic_name="")["status"] == "unknown_clinic"
    assert _status(call.line_id) == "active"


def test_sw_03_already_here(open_call):
    call = open_call("hudson-ortho")
    assert call("switch_line", clinic_name="Hudson Orthopedics")["status"] == "already_here"
    assert _status(call.line_id) == "active"


def test_sw_04_the_old_line_is_closed(open_call):
    call = open_call("hudson-ortho")
    call("switch_line", clinic_name="Park Family")
    assert call("find_slots", reason="knee")["status"] == "line_closed"


def test_calls_after_a_switch_in_the_same_batch_are_refused(open_call):
    from app.agent.runner import run_tool_calls

    call = open_call("hudson-ortho")
    results = run_tool_calls(
        call.line_id,
        [
            {"id": "1", "name": "switch_line", "arguments": {"clinic_name": "Clearview"}},
            {"id": "2", "name": "find_slots", "arguments": {"reason": "knee"}},
        ],
    )
    assert [r["result"]["status"] for r in results] == ["switching", "line_closed"]
