import os
import sys
import tempfile

# Make `app` importable and keep tests hermetic: no real LLM/VAPI config.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["LLM_ENABLED"] = "false"
os.environ.pop("GEMINI_API_KEY", None)
# Never the real data directory. Each test also gets its own (see below).
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="elara-test-data-")

import pytest

from app.services import session_service


@pytest.fixture(autouse=True)
def temp_data_dir(tmp_path, monkeypatch):
    from app.core.config import settings

    data_dir = tmp_path / "data"
    monkeypatch.setattr(settings, "data_dir", str(data_dir))
    return data_dir


@pytest.fixture(autouse=True)
def clean_state():
    from app.core.limiter import limiter
    from app.data import provider_data

    session_service.SESSION_STORE.clear()
    provider_data.BOOKED_SLOTS.clear()
    limiter.reset()
    yield
    session_service.SESSION_STORE.clear()
    provider_data.BOOKED_SLOTS.clear()
