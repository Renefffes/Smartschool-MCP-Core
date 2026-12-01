"""Lazy, TTL-cached Smartschool session for the ``SMARTSCHOOL_*`` credentials.

Nothing here touches the network or imports the ``smartschool`` library until
a tool first asks for a session, so the server starts in milliseconds.
"""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

if TYPE_CHECKING:
    from smartschool import Smartschool

SESSION_TTL_SECONDS = int(os.environ.get("SESSION_TTL_SECONDS", "3600"))

# Path segments Smartschool redirects to when a session is not authenticated.
_AUTH_PATH_SEGMENTS = frozenset({"login", "account-verification", "2fa"})
_PROBE_RESULT_ATTR = "_mcp_liveness_probe"

_lock = threading.Lock()
_cached: tuple[float, Any] | None = None
_warmers: list[Callable[[], None]] = []


class AuthenticationError(RuntimeError):
    """Authentication state is present but credentials are no longer valid."""


def is_auth_url(url: str) -> bool:
    """Return True if *url* is one of Smartschool's authentication pages."""
    return bool(_AUTH_PATH_SEGMENTS & set(urlparse(url).path.split("/")))


def _new_session() -> Smartschool:
    # Settings are validated first (a typo must not cost a login attempt);
    # the guarded session never re-posts a rejected password.
    from smartschool_mcp.guard import GuardedSession
    from smartschool_mcp.settings import env_credentials

    return GuardedSession(env_credentials())


def ensure_live_session(session: Smartschool) -> Smartschool:
    """Verify *session* is really authenticated, re-logging in if it is not.

    ``Smartschool.ensure_authenticated()`` only checks for a cached
    ``authenticated_user`` record, which survives an expired cookie, and the
    XML dispatcher answers an unauthenticated POST with an empty 200. One
    ``GET /`` drives a real re-login or fails loudly. The outcome is memoised
    on the session so a failure is not retried on every call: repeated failed
    logins can lock a real Smartschool account.
    """
    probe = getattr(session, _PROBE_RESULT_ATTR, None)
    if probe is None:
        try:
            response = session.get("/")
            probe = (
                AuthenticationError(
                    "Smartschool session is not authenticated; check the "
                    f"SMARTSCHOOL_* credentials (landed on {response.url!r})"
                )
                if is_auth_url(response.url)
                else False
            )
        except Exception as exc:
            probe = exc
        try:
            setattr(session, _PROBE_RESULT_ATTR, probe)
        except AttributeError:
            pass
    if isinstance(probe, BaseException):
        raise probe
    return session


def get_session() -> Smartschool:
    """The live Smartschool session, built on first use and every TTL.

    The lock is held while logging in so concurrent tool calls share one
    login instead of racing several credential POSTs.
    """
    global _cached
    with _lock:
        now = time.monotonic()
        if _cached is None or now - _cached[0] >= SESSION_TTL_SECONDS:
            _cached = (now, _new_session())
        return ensure_live_session(_cached[1])


def reset_session() -> None:
    """Drop the cached session (tests, credential changes)."""
    global _cached
    with _lock:
        _cached = None


def add_warmer(fn: Callable[[], None]) -> None:
    """Run *fn* after the prewarm login (imports, caches a tool needs)."""
    _warmers.append(fn)


def prewarm() -> None:
    """Import the Smartschool library and log in ahead of the first tool call."""
    try:
        get_session()
    except Exception:
        return
    for warmer in _warmers:
        try:
            warmer()
        except Exception:
            pass
