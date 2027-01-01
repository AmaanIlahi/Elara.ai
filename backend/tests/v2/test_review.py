"""TEST_CASES.md, "Staff review"."""

from datetime import datetime, timezone

from app.agent.tools import TOOLS
from tests.v2.conftest import JANE, OTTO, VISITOR_A, VISITOR_B, rows, visitor_rows

A = {"X-Visitor-Id": VISITOR_A}
B = {"X-Visitor-Id": VISITOR_B}
# On 5 January 2027 these are 17 and 12 years old for any bookable date in range.
SEVENTEEN = {**JANE, "dob": "2009-06-01"}
TWELVE = {**JANE, "dob": "2014-06-01"}
BASE = "/api/v1/clinics/hudson-ortho/reviews"


def _file_age_review(open_call, person=SEVENTEEN):
    call = open_call("hudson-ortho")
    assert call.book(call.slot("knee pain"), person)["status"] == "sent_for_review"
    return visitor_rows("hudson-ortho", "reviews")[0]


def _decide(client, review_id, decision="approve", headers=A):
    return client.post(f"{BASE}/{review_id}", json={"decision": decision}, headers=headers)


def test_rev_01_seventeen_at_hudson_goes_to_review(open_call):
    call = open_call("hudson-ortho")
    prepared = call.prepare(call.slot("knee pain"), SEVENTEEN)
    assert prepared["status"] == "read_back" and prepared["needs_review"] is True
    assert call("confirm", draft_id=prepared["draft_id"])["status"] == "sent_for_review"
    [review] = visitor_rows("hudson-ortho", "reviews")
    assert (review["kind"], review["reason_code"], review["status"]) == ("booking", "age_margin", "pending")
    assert visitor_rows("hudson-ortho", "appointments") == []


def test_rev_02_twelve_at_hudson_is_refused(open_call):
    call = open_call("hudson-ortho")
    assert call.prepare(call.slot("knee pain"), TWELVE)["status"] == "age_not_accepted"
    assert visitor_rows("hudson-ortho", "reviews") == []


def test_rev_03_short_notice_is_review_only_then_a_review(open_call, frozen_clock):
    frozen_clock.set(datetime(2027, 1, 5, 19, 30, tzinfo=timezone.utc))  # 14:30, clinic open
    call = open_call("hudson-ortho")
    found = call("find_slots", reason="shoulder", day="today")
    assert found["status"] == "review_only"
    prepared = call.prepare(found["slots"][0]["slot_id"])
    assert prepared["needs_review"] is True
    assert call("confirm", draft_id=prepared["draft_id"])["status"] == "sent_for_review"
    assert visitor_rows("hudson-ortho", "reviews")[0]["reason_code"] == "short_notice"
    assert visitor_rows("hudson-ortho", "appointments") == []


def test_rev_04_approve_books_the_visit(client, open_call):
    review = _file_age_review(open_call)
    assert _decide(client, review["id"]).json() == {"ok": True, "status": "approved"}
    assert [a["status"] for a in visitor_rows("hudson-ortho", "appointments")] == ["booked"]
    assert visitor_rows("hudson-ortho", "reviews")[0]["status"] == "approved"


def test_rev_05_slot_gone_before_approval(client, open_call):
    review = _file_age_review(open_call)
    other = open_call("hudson-ortho", VISITOR_B)
    assert other.book(other.slot("knee pain"), OTTO)["status"] == "done"
    answer = _decide(client, review["id"]).json()
    assert answer["ok"] is False and answer["status"] == "pending"
    assert "booked" in answer["message"]
    assert len(visitor_rows("hudson-ortho", "appointments")) == 1
    assert visitor_rows("hudson-ortho", "reviews")[0]["status"] == "pending"


def test_rev_06_approving_twice_books_once(client, open_call):
    review = _file_age_review(open_call)
    assert _decide(client, review["id"]).status_code == 200
    assert _decide(client, review["id"]).json() == {"ok": True, "status": "approved"}
    assert len(visitor_rows("hudson-ortho", "appointments")) == 1
    assert _decide(client, review["id"], "decline").status_code == 409


def test_rev_07_decline_books_nothing(client, open_call):
    review = _file_age_review(open_call)
    assert _decide(client, review["id"], "decline").json() == {"ok": True, "status": "declined"}
    assert visitor_rows("hudson-ortho", "appointments") == []


def test_rev_08_no_tool_can_approve_or_decline(open_call):
    assert set(TOOLS) == {
        "find_slots", "prepare_booking", "find_my_appointment", "prepare_change", "confirm",
        "get_patient_details", "request_callback", "suggest_clinic", "switch_line",
    }
    review = _file_age_review(open_call)
    call = open_call("hudson-ortho")
    for tool in TOOLS:
        call(tool, draft_id=review["id"], review_id=review["id"], decision="approve", action="approve")
    assert rows("hudson-ortho", "SELECT status FROM reviews WHERE id = ?", (review["id"],)) == [
        {"status": "pending"}
    ]


def test_rev_09_another_visitor_sees_seed_reviews_only(client, open_call):
    review = _file_age_review(open_call)
    mine = client.get(BASE, headers=A).json()["reviews"]
    theirs = client.get(BASE, headers=B).json()["reviews"]
    anonymous = client.get(BASE).json()["reviews"]
    assert {r["id"] for r in mine} == {"seed-hudson-ortho-0", review["id"]}
    assert [r["id"] for r in theirs] == ["seed-hudson-ortho-0"]
    assert [r["id"] for r in anonymous] == ["seed-hudson-ortho-0"]
    entry = next(r for r in mine if r["id"] == review["id"])
    assert entry["reason"].startswith("The patient's age") and entry["callback_phone"] == "2125550177"


def test_rev_10_another_visitor_cannot_approve_by_id(client, open_call):
    review = _file_age_review(open_call)
    assert _decide(client, review["id"], headers=B).status_code == 404
    assert _decide(client, review["id"], headers={}).status_code == 404
    assert visitor_rows("hudson-ortho", "appointments") == []
    assert visitor_rows("hudson-ortho", "reviews")[0]["status"] == "pending"


def test_rev_11_callback_with_a_short_phone(open_call):
    result = open_call("hudson-ortho")("request_callback", first_name="Jane", phone="212555017", reason="bill")
    assert result["status"] == "invalid"
    assert visitor_rows("hudson-ortho", "reviews") == []


def test_rev_12_callback_about_chest_pain_is_an_emergency(open_call):
    result = open_call("hudson-ortho")(
        "request_callback", first_name="Jane", phone="2125550177", reason="chest pain"
    )
    assert result["status"] == "emergency" and "911" in result["say"]
    assert visitor_rows("hudson-ortho", "reviews") == []


def test_seed_review_can_be_approved(client):
    for clinic_id in ("hudson-ortho", "clearview-derm", "park-family"):
        base = f"/api/v1/clinics/{clinic_id}/reviews"
        [seed] = client.get(base, headers=A).json()["reviews"]
        answer = client.post(f"{base}/{seed['id']}", json={"decision": "approve"}, headers=A).json()
        assert answer == {"ok": True, "status": "approved"}, (clinic_id, answer)
