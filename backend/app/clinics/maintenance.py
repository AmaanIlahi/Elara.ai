"""Expiry of visitor data and the daily seed refresh."""

import logging
from datetime import timedelta

from app.clinics import clock
from app.clinics.config import ClinicConfig
from app.clinics.registry import load_clinics
from app.clinics.schedule import SqliteSchedule
from app.clinics.seed import apply_seed
from app.clinics.store import ClinicStore, PlatformStore

logger = logging.getLogger("elara.clinics")

VISITOR_DATA_TTL = timedelta(hours=24)
# Calls are capped by the assistant. A line still open after this was never closed
# properly, and no tool may run on it.
MAX_LINE_AGE = timedelta(minutes=10)


def _cutoff() -> str:
    return clock.stamp(clock.utcnow() - VISITOR_DATA_TTL)


def refresh_clinic(store: ClinicStore, config: ClinicConfig) -> None:
    store.delete_old_visitor_data(_cutoff())
    SqliteSchedule(store, config).mark_past_done()
    apply_seed(store, config)


def delete_old_platform_data(platform: PlatformStore) -> None:
    cutoff = _cutoff()
    with platform.transaction():
        # A line that was never closed must not keep its caller ID.
        platform.execute(
            "UPDATE lines SET caller_first_name = NULL, caller_last_name = NULL, caller_phone = NULL "
            "WHERE started_at < ?",
            (clock.stamp(clock.utcnow() - MAX_LINE_AGE),),
        )
        platform.execute("DELETE FROM events WHERE created_at < ?", (cutoff,))
        platform.execute(
            "DELETE FROM call_metrics WHERE line_id IN (SELECT id FROM lines WHERE started_at < ?)", (cutoff,)
        )
        platform.execute("DELETE FROM faults WHERE created_at < ?", (cutoff,))
        platform.execute("DELETE FROM lines WHERE started_at < ?", (cutoff,))


def run_startup_maintenance() -> None:
    """Clean every clinic once. One broken database must not stop the app."""
    try:
        with PlatformStore() as platform:
            delete_old_platform_data(platform)
    except Exception as error:
        logger.warning("[CLINICS] platform cleanup failed: %s", type(error).__name__)
    for config in load_clinics().values():
        try:
            with ClinicStore(config.id) as store:
                refresh_clinic(store, config)
        except Exception as error:
            logger.warning("[CLINICS] startup refresh failed for %s: %s", config.id, type(error).__name__)
