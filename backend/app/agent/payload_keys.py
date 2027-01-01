"""TEMPORARY: log the key names of the first webhook payloads, never the values,
to confirm where line_id and the latency numbers arrive. Remove this file and its
call in webhook.py once a real call has confirmed them."""

import logging

logger = logging.getLogger("elara.agent")

# Their keys come from the model, so they are not walked.
_OPAQUE = {"arguments", "parameters"}
_logged: set = set()


def key_paths(value, prefix: str = "") -> set:
    paths = set()
    if isinstance(value, dict):
        for key, item in value.items():
            path = f"{prefix}.{key}" if prefix else str(key)[:60]
            paths.add(path)
            if key not in _OPAQUE:
                paths |= key_paths(item, path)
    elif isinstance(value, list):
        for item in value[:3]:
            paths |= key_paths(item, f"{prefix}[]")
    return paths


def log_first(kind: str, payload: dict) -> None:
    if kind not in _logged:
        _logged.add(kind)
        logger.warning("[VOICE] first %s payload keys: %s", kind, " ".join(sorted(key_paths(payload))[:200]))
