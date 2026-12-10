# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Routes stored webhook deliveries to handlers.

Handlers register with @on(provider, event, action=None). A handler with no
action receives every action of that event. Handlers must be idempotent: a
delivery can run more than once (retries, replays, GitHub redelivery).
"""

import logging
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

logger = logging.getLogger("plane.integrations")

Handler = Callable[["EventContext"], Any]

_REGISTRY: Dict[Tuple[str, str, Optional[str]], List[Handler]] = defaultdict(list)


@dataclass
class EventContext:
    delivery: Any  # WebhookDelivery
    provider: str
    host: str
    event: str
    action: str
    payload: Dict[str, Any]
    installation: Any = None  # IntegrationInstallation or None
    results: List[Any] = field(default_factory=list)
    # Data handlers pass along to later handlers of the same delivery (e.g. the PR entity).
    shared: Dict[str, Any] = field(default_factory=dict)


def on(provider: str, event: str, action: Optional[str] = None) -> Callable[[Handler], Handler]:
    def decorator(fn: Handler) -> Handler:
        # str() turns a TextChoices member into its value; enum hashes differ from str hashes.
        handlers = _REGISTRY[(str(provider), event, action)]
        if fn not in handlers:
            handlers.append(fn)
        return fn

    return decorator


def handlers_for(provider: str, event: str, action: str) -> List[Handler]:
    provider = str(provider)
    specific = _REGISTRY.get((provider, event, action), []) if action else []
    generic = _REGISTRY.get((provider, event, None), [])
    return [*generic, *specific]


def dispatch(ctx: EventContext) -> bool:
    """Run every matching handler. Returns False when nothing handles the event."""
    handlers = handlers_for(ctx.provider, ctx.event, ctx.action)
    if not handlers:
        return False
    for handler in handlers:
        ctx.results.append(handler(ctx))
    return True


def _clear_registry_for_tests() -> Dict:
    snapshot = {key: list(value) for key, value in _REGISTRY.items()}
    _REGISTRY.clear()
    return snapshot


def _restore_registry_for_tests(snapshot: Dict) -> None:
    _REGISTRY.clear()
    _REGISTRY.update(snapshot)
