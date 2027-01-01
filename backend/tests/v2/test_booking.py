"""TEST_CASES.md, "Booking" (unit cases)."""

from datetime import timedelta

from tests.v2.conftest import JANE, OTTO, visitor_rows


def _booked(clinic_id="hudson-ortho"):
    return [r for r in visitor_rows(clinic_id, "appointments") if r["status"] == "booked"]


def test_book_01_prepare_writes_nothing(open_call):
    call = open_call("hudson-ortho")
    assert call.prepare(call.slot("knee"))["status"] == "read_back"
    assert visitor_rows("hudson-ortho", "appointments") == []
    assert visitor_rows("hudson-ortho", "patients") == []


def test_book_02_prepare_then_confirm(open_call):
    call = open_call("hudson-ortho")
    slot = call.slot("knee")
    prepared = call.prepare(slot)
    for expected in ("Jane Rowe", "March 4, 1990", "Dr. Sarah Chen", "at "):
        assert expected in prepared["say"]
    assert call("confirm", draft_id=prepared["draft_id"])["status"] == "done"
    [row] = _booked()
    assert f"{row['doctor_id']}@{row['start_at']}" == slot


def test_book_03_same_batch_is_too_soon(open_call):
    call = open_call("hudson-ortho")
    draft = call("prepare_booking", batch="one", slot_id=call.slot("knee"), reason="knee", **JANE)["draft_id"]
    assert call("confirm", batch="one", draft_id=draft)["status"] == "too_soon"
    assert _booked() == []
    assert call("confirm", batch="two", draft_id=draft)["status"] == "done"


def test_book_04_two_lines_one_slot(open_call):
    first, second = open_call("hudson-ortho"), open_call("hudson-ortho")
    slot = first.slot("knee")
    one = first.prepare(slot)["draft_id"]
    two = second.prepare(slot, OTTO)["draft_id"]
    assert first("confirm", draft_id=one)["status"] == "done"
    lost = second("confirm", draft_id=two)
    assert lost["status"] == "slot_taken" and lost["slots"]
    assert slot not in {s["slot_id"] for s in lost["slots"]}
    assert len(_booked()) == 1


def test_book_05_confirm_twice(open_call):
    call = open_call("hudson-ortho")
    draft = call.prepare(call.slot("knee"))["draft_id"]
    assert call("confirm", draft_id=draft) == call("confirm", draft_id=draft)
    assert len(_booked()) == 1


def test_book_06_second_slot_with_the_same_doctor(open_call):
    call = open_call("hudson-ortho")
    slots = call("find_slots", reason="knee")["slots"]
    assert call.book(slots[0]["slot_id"])["status"] == "done"
    again = call.prepare(slots[1]["slot_id"])
    assert again["status"] == "already_booked" and "reschedule" in again["say"]
    assert len(_booked()) == 1


def test_book_06_two_drafts_confirmed_one_after_the_other(open_call):
    # Two lines: one line only ever has one unconfirmed draft.
    one, two = open_call("hudson-ortho"), open_call("hudson-ortho")
    slots = one("find_slots", reason="knee")["slots"]
    first = one.prepare(slots[0]["slot_id"])["draft_id"]
    second = two.prepare(slots[1]["slot_id"])["draft_id"]
    assert one("confirm", draft_id=first)["status"] == "done"
    assert two("confirm", draft_id=second)["status"] == "already_booked"
    assert len(_booked()) == 1


def test_book_07_last_name_missing(open_call):
    call = open_call("hudson-ortho")
    result = call.prepare(call.slot("knee"), {**JANE, "last_name": ""})
    assert result["status"] == "invalid" and "last name" in result["say"]
    assert visitor_rows("hudson-ortho", "drafts") == []


def test_book_08_a_slot_the_config_never_produces(open_call):
    call = open_call("hudson-ortho")
    for slot_id in ("chen@2027-01-06T03:00", "chen@2027-01-07T09:00", "nobody@2027-01-06T09:00", "junk"):
        assert call.prepare(slot_id)["status"] == "invalid", slot_id


def test_book_09_forty_at_a_childrens_clinic(open_call, add_clinic, little_oaks):
    add_clinic(little_oaks)
    call = open_call("little-oaks-pediatrics")
    result = call.prepare(call.slot("fever"), {**JANE, "dob": "1986-03-04"})
    assert result["status"] == "age_not_accepted"


def test_book_10_failed_reschedule_keeps_the_old_visit(open_call):
    call = open_call("hudson-ortho")
    slots = call("find_slots", reason="knee")["slots"]
    call.book(slots[0]["slot_id"])
    assert call.verify()["status"] == "ok"
    prepared = call("prepare_change", action="reschedule", slot_id=slots[1]["slot_id"])
    assert prepared["status"] == "read_back"
    other = open_call("hudson-ortho")
    assert other.book(slots[1]["slot_id"], OTTO)["status"] == "done"
    before = _booked()
    assert call("confirm", draft_id=prepared["draft_id"])["status"] == "slot_taken"
    assert _booked() == before


def test_reschedule_moves_the_one_row(open_call):
    call = open_call("hudson-ortho")
    slots = call("find_slots", reason="knee")["slots"]
    call.book(slots[0]["slot_id"])
    call.verify()
    draft = call("prepare_change", action="reschedule", slot_id=slots[1]["slot_id"])["draft_id"]
    assert call("confirm", draft_id=draft)["status"] == "done"
    [row] = visitor_rows("hudson-ortho", "appointments")
    assert f"{row['doctor_id']}@{row['start_at']}" == slots[1]["slot_id"]


def test_book_11_cancel_frees_the_slot(open_call):
    call = open_call("hudson-ortho")
    slot = call.slot("knee")
    call.book(slot)
    call.verify()
    draft = call("prepare_change", action="cancel")["draft_id"]
    assert call("confirm", draft_id=draft)["status"] == "done"
    other = open_call("hudson-ortho")
    assert other.book(slot, OTTO)["status"] == "done"


def test_book_12_expired_draft(open_call, frozen_clock):
    call = open_call("hudson-ortho")
    draft = call.prepare(call.slot("knee"))["draft_id"]
    frozen_clock.set(frozen_clock.now + timedelta(minutes=6))
    assert call("confirm", draft_id=draft)["status"] == "expired"
    assert _booked() == []


def test_a_doctor_closed_to_new_bookings_is_not_offered(open_call, add_clinic, little_oaks):
    little_oaks["doctors"][0]["accepts_new_patients"] = False
    add_clinic(little_oaks)
    assert open_call("little-oaks-pediatrics")("find_slots", reason="fever")["status"] == "none"
