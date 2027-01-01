"""Visitor ids separate browsers from each other. They are not a login.

The server issues a random token. A caller that sends a well-formed token back
keeps it; anything else gets a new one.
"""

import re
import secrets
from typing import Optional

from fastapi import Request

VISITOR_HEADER = "x-visitor-id"
_PATTERN = re.compile(r"[A-Za-z0-9_-]{32}")


def read_visitor_id(request: Request) -> Optional[str]:
    value = request.headers.get(VISITOR_HEADER, "")
    return value if _PATTERN.fullmatch(value) else None


def issue_visitor_id(request: Request) -> str:
    return read_visitor_id(request) or secrets.token_urlsafe(24)
