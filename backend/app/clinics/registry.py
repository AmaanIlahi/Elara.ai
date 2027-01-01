"""Finds clinic files. Both directories are read on every call, so a new file is
live without a restart."""

import logging
from pathlib import Path
from typing import Dict, Optional

from app.clinics.config import ClinicConfig, ConfigError, load_clinic_config
from app.core.config import settings

logger = logging.getLogger("elara.clinics")

SEED_CLINICS_DIR = Path(__file__).resolve().parents[2] / "clinics"

# Problems already logged, so a bad file is reported once per change, not per request.
_reported: set = set()


def _report(path: Path, reason: str) -> None:
    try:
        changed = path.stat().st_mtime_ns
    except OSError:
        changed = 0
    key = (str(path), changed, reason)
    if key not in _reported:
        _reported.add(key)
        logger.warning("[CLINICS] skipped %s: %s", path.name, reason)


def clinic_dirs():
    return [SEED_CLINICS_DIR, Path(settings.data_dir) / "clinics"]


def load_clinics() -> Dict[str, ClinicConfig]:
    """All valid clinics by id. A bad file is skipped; it never affects the others."""
    clinics: Dict[str, ClinicConfig] = {}
    for directory in clinic_dirs():
        for path in sorted(directory.glob("*.json")):
            try:
                config = load_clinic_config(path)
            except ConfigError as error:
                _report(path, str(error))
                continue
            except Exception as error:  # never let one file take the rest down
                _report(path, f"unexpected {type(error).__name__}")
                continue
            if config.id in clinics:
                _report(path, f"a clinic with id '{config.id}' already exists")
                continue
            clinics[config.id] = config
    return clinics


def get_clinic(clinic_id: str) -> Optional[ClinicConfig]:
    return load_clinics().get(clinic_id)
