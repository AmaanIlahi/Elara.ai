"""TEST_CASES.md BOOK-16 to BOOK-18: only the latest read-back can be written."""

import pytest

from tests.v2.conftest import visitor_rows

ACTIONS = ["book", "reschedule", "cancel"]


def _state():
    return [visitor_rows("hudson-ortho", table) for table in ("appointments", "reviews", "patients")]


def _start(open_call, action):
    """A line ready to prepare `action`, and two ways to prepare it."""
    call = open_call("hudson-ortho")
    slots = [s["slot_id"] for s in call("find_slots", reason="knee")["slots"]]
    if action == "book":
        return call, lambda: call.prepare(slots[0]), lambda: call.prepare(slots[1])
    call.book(slots[0])
    assert call.verify()["status"] == "ok"
    if action == "cancel":
        prepare = lambda: call("prepare_change", action="cancel")
        return call, prepare, prepare
    return (
        call,
        lambda: call("prepare_change", action="reschedule", slot_id=slots[1]),
        lambda: call("prepare_change", action="reschedule", slot_id=slots[2]),
    )


def _read_back(prepare):
    prepared = prepare()
    assert prepared["status"] == "read_back", prepared
    return prepared["draft_id"]


@pytest.mark.parametrize("action", ACTIONS)
def test_book_16_new_times_after_a_read_back_end_the_old_draft(open_call, action):
    call, prepare, _ = _start(open_call, action)
    old = _read_back(prepare)
    before = _state()
    call("find_slots", reason="knee", day="Friday")
    assert call("confirm", draft_id=old)["status"] == "expired"
    assert _state() == before


@pytest.mark.parametrize("action", ACTIONS)
def test_book_17_a_second_prepare_ends_the_first(open_call, action):
    call, prepare, prepare_again = _start(open_call, action)
    first = _read_back(prepare)
    second = _read_back(prepare_again)
    before = _state()
    assert call("confirm", draft_id=first)["status"] == "expired"
    assert _state() == before
    assert call("confirm", draft_id=second)["status"] == "done"


@pytest.mark.parametrize("action", ACTIONS)
def test_book_18_a_confirmed_draft_keeps_its_answer(open_call, action):
    call, prepare, prepare_again = _start(open_call, action)
    draft = _read_back(prepare)
    result = call("confirm", draft_id=draft)
    assert result["status"] == "done"
    after = _state()
    call("find_slots", reason="knee")
    prepare_again()  # may or may not make a new draft; the old answer must survive
    assert call("confirm", draft_id=draft) == result
    assert _state() == after
    assert len(visitor_rows("hudson-ortho", "appointments")) == 1


def test_another_lines_drafts_are_left_alone(open_call):
    first, second = open_call("hudson-ortho"), open_call("hudson-ortho")
    draft = _read_back(lambda: first.prepare(first.slot("knee")))
    second("find_slots", reason="knee")
    assert first("confirm", draft_id=draft)["status"] == "done"
