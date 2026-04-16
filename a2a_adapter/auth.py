"""A2A auth middleware — Bearer token verification for inbound requests."""

from __future__ import annotations

import hmac
import logging
import os
from typing import Optional

logger = logging.getLogger(__name__)


def get_a2a_auth_token() -> Optional[str]:
    token = os.getenv("A2A_AUTH_TOKEN", "").strip()
    if token:
        return token

    try:
        from hermes_cli.config import load_config
        config = load_config()
        return config.get("a2a", {}).get("server", {}).get("auth_token", "").strip() or None
    except (ImportError, Exception):
        return None


def verify_bearer_token(authorization_header: Optional[str]) -> bool:
    expected = get_a2a_auth_token()
    if not expected:
        return True

    if not authorization_header:
        return False

    parts = authorization_header.split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return False

    provided = parts[1].strip()
    return hmac.compare_digest(provided, expected)
