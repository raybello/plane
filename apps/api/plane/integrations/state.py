# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""One-time `state` tokens for browser round-trips through GitHub (OAuth,
app installation, app manifest). The token is random; its context lives in
Redis for 15 minutes and is deleted on first use, so a callback URL can't be
replayed or forged."""

import json
import secrets
from typing import Any, Dict, Optional

STATE_TTL_SECONDS = 15 * 60
_PREFIX = "integrations:state:"


def _redis():
    from plane.settings.redis import redis_instance

    return redis_instance()


def issue_state(purpose: str, **context: Any) -> str:
    token = secrets.token_urlsafe(32)
    _redis().set(_PREFIX + token, json.dumps({"purpose": purpose, **context}, default=str), ex=STATE_TTL_SECONDS)
    return token


def consume_state(token: str, purpose: str) -> Optional[Dict[str, Any]]:
    """Return the context for a valid token of the given purpose, deleting it. None when unknown or expired."""
    if not token or len(token) > 128:
        return None
    key = _PREFIX + token
    cache = _redis()
    raw = cache.get(key)
    if raw is None:
        return None
    cache.delete(key)
    data = json.loads(raw.decode() if isinstance(raw, bytes) else raw)
    if data.get("purpose") != purpose:
        return None
    return data


def store_state(token: str, data: Dict[str, Any]) -> None:
    """Re-store a consumed context under the same token (used to chain install -> OAuth)."""
    _redis().set(_PREFIX + token, json.dumps(data, default=str), ex=STATE_TTL_SECONDS)


_PENDING_INSTALL_PREFIX = "integrations:pending_install:"


def remember_pending_install(user_id: str, **context: Any) -> None:
    """Fallback context when GitHub drops `state` while saving an already-installed App."""
    payload = {"user_id": str(user_id), **context}
    _redis().set(_PENDING_INSTALL_PREFIX + str(user_id), json.dumps(payload, default=str), ex=STATE_TTL_SECONDS)


def consume_pending_install(user_id: str) -> Optional[Dict[str, Any]]:
    key = _PENDING_INSTALL_PREFIX + str(user_id)
    cache = _redis()
    raw = cache.get(key)
    if raw is None:
        return None
    cache.delete(key)
    return json.loads(raw.decode() if isinstance(raw, bytes) else raw)
