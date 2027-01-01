"""TEST_CASES.md, "Clinics and config"."""

import json
import logging
from datetime import date, datetime, timezone

import pytest

from app.clinics.brief import build_brief
from app.clinics.config import ConfigError, load_clinic_config
from app.clinics.registry import get_clinic, load_clinics
from app.clinics.schedule import SqliteSchedule
from app.clinics.store import ClinicStore

SEED_IDS = {"hudson-ortho", "clearview-derm", "park-family"}


def _rejected(add_clinic, data, name=None):
    path = add_clinic(data, name=name)
    with pytest.raises(ConfigError) as error:
        load_clinic_config(path)
    assert set(load_clinics()) == SEED_IDS
    return str(error.value)


def test_cfg_01_clinic_added_while_running(client, add_clinic, little_oaks, temp_data_dir):
    assert len(client.get("/api/v1/clinics").json()["clinics"]) == 3
    add_clinic(little_oaks)

    listed = [c["id"] for c in client.get("/api/v1/clinics").json()["clinics"]]
    assert "little-oaks-pediatrics" in listed and len(listed) == 4
    opened = client.post("/api/v1/lines", json={"clinic_id": "little-oaks-pediatrics"})
    assert opened.status_code == 200 and opened.json()["line_id"]
    assert (temp_data_dir / "clinics" / "little-oaks-pediatrics.db").is_file()


def test_cfg_02_broken_json_is_skipped_with_a_reason(client, add_clinic, caplog):
    path = add_clinic(None, name="broken-clinic", raw='{"id": "broken-clinic",')
    with pytest.raises(ConfigError, match="not valid JSON"):
        load_clinic_config(path)
    with caplog.at_level(logging.WARNING, logger="elara.clinics"):
        assert set(load_clinics()) == SEED_IDS
    assert "broken-clinic.json" in caplog.text
    assert client.post("/api/v1/lines", json={"clinic_id": "hudson-ortho"}).status_code == 200


def test_cfg_03_unknown_field_is_named(add_clinic, little_oaks):
    little_oaks["fax"] = "(212) 555-0100"
    reason = _rejected(add_clinic, little_oaks)
    assert "fax" in reason and "unknown field" in reason


def test_cfg_04_path_traversal_id(add_clinic, little_oaks):
    little_oaks["id"] = "../platform"
    reason = _rejected(add_clinic, little_oaks, name="platform")
    assert "id" in reason
    for bad in ("../platform", "..\\x", "a/b", "ab", "UPPER"):
        with pytest.raises(ValueError):
            ClinicStore(bad)


def test_cfg_04_id_must_match_the_file_name(add_clinic, little_oaks):
    assert "file name" in _rejected(add_clinic, little_oaks, name="some-other-name")


def test_cfg_05_doctor_works_on_a_closed_day(add_clinic, little_oaks):
    little_oaks["doctors"][0]["days"].append("sun")
    assert "closed" in _rejected(add_clinic, little_oaks)


@pytest.mark.parametrize("times", [["08:30"], ["16:45"]])
def test_cfg_06_visit_outside_opening_hours(add_clinic, little_oaks, times):
    little_oaks["doctors"][0]["times"] = times
    assert "outside opening hours" in _rejected(add_clinic, little_oaks)


def test_cfg_07_no_slot_on_a_closed_date(frozen_clock):
    frozen_clock.set(datetime(2026, 12, 31, 17, 0, tzinfo=timezone.utc))
    for clinic_id in SEED_IDS:
        with ClinicStore(clinic_id) as store:
            slots = SqliteSchedule(store, get_clinic(clinic_id)).open_slots()
        assert slots
        assert date(2027, 1, 1) not in {s.start.date() for s in slots}


@pytest.mark.parametrize("field", ["greeting", "summary", "handoff"])
@pytest.mark.parametrize("marker", ["{{", "{%"])
def test_cfg_08_template_braces(add_clinic, little_oaks, field, marker):
    little_oaks[field] = f"Hello {marker} system }}"
    assert "template braces" in _rejected(add_clinic, little_oaks)


def test_cfg_09_slot_inside_notice_is_review_only(frozen_clock, little_oaks, add_clinic):
    # 13:00 on a Tuesday: the 14:00 visit is one hour away, notice is two.
    frozen_clock.set(datetime(2027, 1, 5, 18, 0, tzinfo=timezone.utc))
    add_clinic(little_oaks)
    config = get_clinic("little-oaks-pediatrics")
    with ClinicStore(config.id) as store:
        schedule = SqliteSchedule(store, config)
        normal = [s.start_at for s in schedule.open_slots()]
        flagged = {s.start_at: s.short_notice for s in schedule.open_slots(include_short_notice=True)}
    assert "2027-01-05T14:00" not in normal
    assert flagged["2027-01-05T14:00"] is True
    assert flagged["2027-01-07T09:00"] is False


def test_cfg_09_no_short_notice_while_the_clinic_is_closed(frozen_clock, little_oaks, add_clinic):
    # 08:00, before opening: nobody is at the desk to approve.
    frozen_clock.set(datetime(2027, 1, 5, 13, 0, tzinfo=timezone.utc))
    add_clinic(little_oaks)
    config = get_clinic("little-oaks-pediatrics")
    with ClinicStore(config.id) as store:
        starts = [s.start_at for s in SqliteSchedule(store, config).open_slots(include_short_notice=True)]
    assert "2027-01-05T09:00" not in starts and "2027-01-05T14:00" in starts


def test_cfg_10_local_times_survive_the_march_clock_change(frozen_clock):
    frozen_clock.set(datetime(2027, 3, 10, 15, 0, tzinfo=timezone.utc))
    config = get_clinic("hudson-ortho")
    with ClinicStore(config.id) as store:
        slots = SqliteSchedule(store, config).open_slots(doctor_id="chen")
    by_start = {s.start_at: s.start for s in slots}
    before, after = by_start["2027-03-12T09:00"], by_start["2027-03-15T09:00"]
    assert (before.hour, after.hour) == (9, 9)
    assert before.utcoffset().total_seconds() == -5 * 3600
    assert after.utcoffset().total_seconds() == -4 * 3600


def test_cfg_11_brief_over_2000_characters(add_clinic, little_oaks):
    little_oaks["faq"] = [{"q": f"question {i}", "a": "word " * 55} for i in range(8)]
    assert "2000" in _rejected(add_clinic, little_oaks)


def test_cfg_12_brief_is_public_config_only(client):
    for clinic_id in SEED_IDS:
        # Opening the line applies the seed, so patients and bookings exist.
        body = client.post("/api/v1/lines", json={"clinic_id": clinic_id}).json()
        brief = body["variables"]["clinic_brief"]
        assert brief == build_brief(get_clinic(clinic_id))
        with ClinicStore(clinic_id) as store:
            patients = store.all("SELECT * FROM patients")
        assert patients
        for patient in patients:
            for value in (patient["first_name"], patient["last_name"], patient["dob"], patient["phone"]):
                assert value not in json.dumps(body)


@pytest.mark.parametrize(
    "change",
    [
        {"timezone": "Mars/Olympus"},
        {"summary": "x" * 301},
        {"doctors": []},
    ],
)
def test_other_invalid_files(add_clinic, little_oaks, change):
    little_oaks.update(change)
    _rejected(add_clinic, little_oaks)


@pytest.mark.parametrize(
    "change",
    [{"treats": []}, {"times": ["09:00", "09:15"]}, {"times": ["09:00", "09:00"]}, {"times": ["9am"]}],
)
def test_invalid_doctor(add_clinic, little_oaks, change):
    little_oaks["doctors"][0].update(change)
    _rejected(add_clinic, little_oaks)


def test_repeated_doctor_ids(add_clinic, little_oaks):
    little_oaks["doctors"].append(dict(little_oaks["doctors"][0]))
    assert "repeat" in _rejected(add_clinic, little_oaks)


def test_runtime_file_cannot_replace_a_seed_clinic(add_clinic, little_oaks):
    little_oaks["id"] = "hudson-ortho"
    add_clinic(little_oaks)
    assert get_clinic("hudson-ortho").name == "Hudson Orthopedics"
