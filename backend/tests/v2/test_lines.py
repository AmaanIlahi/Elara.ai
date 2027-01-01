"""POST /lines, visitor ids, limits, seeds and cleanup."""

from datetime import timedelta

import pytest

from app.clinics.maintenance import run_startup_maintenance
from app.clinics.registry import get_clinic
from app.clinics.store import ClinicStore, PlatformStore
from app.core.limiter import limiter
from app.lines.routes import router as lines_router

SEED_IDS = ["clearview-derm", "hudson-ortho", "park-family"]


def _open(client, clinic_id="hudson-ortho", **headers):
    return client.post("/api/v1/lines", json={"clinic_id": clinic_id}, headers=headers)


def _count(clinic_id, table, where="1 = 1"):
    with ClinicStore(clinic_id) as store:
        return store.one(f"SELECT count(*) AS n FROM {table} WHERE {where}")["n"]


def test_clinic_list_is_public_fields_only(client):
    body = client.get("/api/v1/clinics").json()
    assert [c["id"] for c in body["clinics"]] == SEED_IDS
    assert set(body["clinics"][0]) == {"id", "name", "summary", "specialties"}


def test_open_line_returns_variables_and_visitor(client):
    body = _open(client).json()
    assert len(body["line_id"]) == 32
    assert set(body["variables"]) == {"clinic_name", "greeting", "clinic_brief", "today", "caller_first_name"}
    assert body["variables"]["today"] == "Tuesday, January 5, 2027"
    again = _open(client, **{"X-Visitor-Id": body["visitor_id"]}).json()
    assert again["visitor_id"] == body["visitor_id"]
    assert again["line_id"] != body["line_id"]
    assert _open(client, **{"X-Visitor-Id": "made-up"}).json()["visitor_id"] != "made-up"


def test_unknown_clinic_is_404(client):
    assert _open(client, "mount-example").status_code == 404
    assert _open(client, "../platform").status_code == 404


def test_opening_a_line_touches_only_that_clinic(client, temp_data_dir):
    _open(client, "clearview-derm")
    assert [p.name for p in (temp_data_dir / "clinics").glob("*.db")] == ["clearview-derm.db"]


def test_startup_creates_one_database_per_clinic(temp_data_dir):
    run_startup_maintenance()
    names = sorted(p.name for p in (temp_data_dir / "clinics").glob("*.db"))
    assert names == [f"{i}.db" for i in SEED_IDS]
    assert (temp_data_dir / "platform.db").is_file()


@pytest.mark.parametrize("clinic_id", SEED_IDS)
def test_seed_has_the_three_kinds_of_patient_and_one_review(clinic_id):
    run_startup_maintenance()
    with ClinicStore(clinic_id) as store:
        kinds = set()
        for patient in store.all("SELECT * FROM patients"):
            statuses = sorted(
                r["status"] for r in store.all("SELECT status FROM appointments WHERE patient_id = ?", (patient["id"],))
            )
            kinds.add((patient["visited"], tuple(statuses)))
        reviews = store.all("SELECT status, is_seed FROM reviews")
        doctors = {r["doctor_id"] for r in store.all("SELECT doctor_id FROM appointments")}
    assert kinds == {(1, ("done",)), (0, ("booked",)), (1, ("booked", "done"))}
    assert [(r["status"], r["is_seed"]) for r in reviews] == [("pending", 1)]
    assert doctors <= {d.id for d in get_clinic(clinic_id).doctors}


def test_seed_is_rebuilt_the_next_day_without_duplicates(frozen_clock):
    run_startup_maintenance()
    with ClinicStore("hudson-ortho") as store:
        before = [r["start_at"] for r in store.all("SELECT start_at FROM appointments ORDER BY id")]
    run_startup_maintenance()
    assert _count("hudson-ortho", "appointments") == len(before)

    frozen_clock.set(frozen_clock.now + timedelta(days=10))
    run_startup_maintenance()
    assert _count("hudson-ortho", "patients") == 3
    assert _count("hudson-ortho", "reviews") == 1
    assert _count("hudson-ortho", "appointments", "status = 'booked' AND start_at > '2027-01-15'") == 2


def test_visitor_data_older_than_a_day_is_deleted(client, frozen_clock):
    _open(client)
    with ClinicStore("hudson-ortho") as store:
        patient = store.add_patient("Visitor", "Person", "1990-01-01", "2125550188")
        store.execute(
            "INSERT INTO appointments (patient_id, doctor_id, start_at, created_at) VALUES (?, 'chen', "
            "'2027-02-01T09:00', '2027-01-05T15:00:00Z')",
            (patient,),
        )
    frozen_clock.set(frozen_clock.now + timedelta(hours=23))
    _open(client)
    assert _count("hudson-ortho", "patients", "is_seed = 0") == 1

    frozen_clock.set(frozen_clock.now + timedelta(hours=2))
    _open(client)
    assert _count("hudson-ortho", "patients", "is_seed = 0") == 0
    assert _count("hudson-ortho", "appointments", "is_seed = 0") == 0
    assert _count("hudson-ortho", "patients") == 3


def test_ending_a_line_clears_drafts_and_verification(client):
    line_id = _open(client).json()["line_id"]
    with PlatformStore() as platform:
        platform.execute("UPDATE lines SET verified_patient_id = 1 WHERE id = ?", (line_id,))
    with ClinicStore("hudson-ortho") as store:
        store.execute(
            "INSERT INTO drafts (id, line_id, action, payload_json, expires_at) VALUES ('d1', ?, 'book', '{}', "
            "'2027-01-05T15:10:00Z')",
            (line_id,),
        )
    appointments = _count("hudson-ortho", "appointments")

    assert client.post(f"/api/v1/lines/{line_id}/end").json() == {"ok": True}
    assert client.post(f"/api/v1/lines/{line_id}/end").status_code == 200
    assert client.post("/api/v1/lines/nope/end").status_code == 404
    with PlatformStore() as platform:
        row = platform.one("SELECT * FROM lines WHERE id = ?", (line_id,))
    assert row["status"] == "ended" and row["verified_patient_id"] is None and row["ended_at"]
    assert _count("hudson-ortho", "drafts") == 0
    assert _count("hudson-ortho", "appointments") == appointments


def test_hook_06_13th_line_in_an_hour_is_refused(client):
    codes = [_open(client, **{"Fly-Client-IP": "203.0.113.20"}).status_code for _ in range(13)]
    assert codes == [200] * 12 + [429]
    assert _open(client, **{"Fly-Client-IP": "203.0.113.21"}).status_code == 200


def test_daily_cap_of_60_lines_survives_a_restart(client):
    for index in range(60):
        assert _open(client, **{"Fly-Client-IP": f"198.51.100.{index // 12}"}).status_code == 200
    limiter.reset()  # what a restart does to the in-memory counters
    refused = _open(client, **{"Fly-Client-IP": "198.51.100.200"})
    assert refused.status_code == 429


def test_every_lines_route_has_a_limit():
    covered = set(limiter._route_limits) | set(limiter._exempt_routes)
    for route in lines_router.routes:
        assert f"{route.endpoint.__module__}.{route.endpoint.__name__}" in covered, route.path
