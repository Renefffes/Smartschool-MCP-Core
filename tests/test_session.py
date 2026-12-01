"""Lazy, TTL-cached Smartschool session."""

from __future__ import annotations

import subprocess
import sys
from unittest.mock import MagicMock, patch

import pytest

from smartschool_mcp import session as ss


def _live_session(url: str = "https://school.smartschool.be/") -> MagicMock:
    session = MagicMock()
    session.get.return_value = MagicMock(url=url)
    # MagicMock auto-creates attributes, so the probe marker must start unset.
    session._mcp_liveness_probe = None
    return session


def test_startup_does_not_import_heavy_libraries() -> None:
    code = (
        "import sys, smartschool_mcp.__main__, smartschool_mcp.server, "
        "smartschool_mcp.stdio_transport, smartschool_mcp.http_transport\n"
        "heavy = {'smartschool', 'requests', 'mcp', 'pydantic', 'anyio'}\n"
        "print(sorted(heavy & set(sys.modules)))"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )
    assert out.stdout.strip() == "[]"


def test_session_is_built_once_and_reused() -> None:
    live = _live_session()
    with patch.object(ss, "_new_session", return_value=live) as new:
        assert ss.get_session() is live
        assert ss.get_session() is live

    new.assert_called_once_with()
    live.get.assert_called_once_with("/")


def test_session_is_rebuilt_after_the_ttl(monkeypatch: pytest.MonkeyPatch) -> None:
    now = [1000.0]
    monkeypatch.setattr(ss.time, "monotonic", lambda: now[0])
    first, second = _live_session(), _live_session()
    with patch.object(ss, "_new_session", side_effect=[first, second]):
        assert ss.get_session() is first
        now[0] += ss.SESSION_TTL_SECONDS
        assert ss.get_session() is second


def test_reset_session() -> None:
    first, second = _live_session(), _live_session()
    with patch.object(ss, "_new_session", side_effect=[first, second]):
        assert ss.get_session() is first
        ss.reset_session()
        assert ss.get_session() is second


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://school.smartschool.be/", False),
        ("https://school.smartschool.be/login", True),
        ("https://school.smartschool.be/account-verification", True),
        ("https://school.smartschool.be/2fa", True),
        ("https://school.smartschool.be/logins-overview", False),
    ],
)
def test_is_auth_url(url: str, expected: bool) -> None:
    assert ss.is_auth_url(url) is expected


def test_dead_session_fails_loudly_and_is_not_retried() -> None:
    session = _live_session("https://school.smartschool.be/login")

    for _ in range(2):
        with pytest.raises(ss.AuthenticationError, match="not authenticated"):
            ss.ensure_live_session(session)
    session.get.assert_called_once_with("/")


def test_probe_exception_is_remembered() -> None:
    session = _live_session()
    session.get.side_effect = ConnectionError("down")

    for _ in range(2):
        with pytest.raises(ConnectionError):
            ss.ensure_live_session(session)
    session.get.assert_called_once_with("/")


def test_missing_settings_surface_as_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("USERNAME", "PASSWORD", "MAIN_URL", "MFA"):
        monkeypatch.delenv(f"SMARTSCHOOL_{name}", raising=False)
    from smartschool_mcp.settings import SettingsError

    with pytest.raises(SettingsError, match="Missing Smartschool settings"):
        ss.get_session()


def test_new_session_uses_the_guarded_session(monkeypatch: pytest.MonkeyPatch) -> None:
    with (
        patch("smartschool_mcp.settings.env_credentials", return_value="creds"),
        patch("smartschool_mcp.guard.GuardedSession", return_value="s") as guarded,
    ):
        assert ss._new_session() == "s"
    guarded.assert_called_once_with("creds")


def test_prewarm_swallows_errors() -> None:
    with patch.object(ss, "get_session", side_effect=RuntimeError("x")):
        ss.prewarm()


def test_server_exposes_the_session_helper() -> None:
    from smartschool_mcp import server

    assert server.session is ss.get_session
    assert list(server.mcp.tools) == ["download_course"]


def test_prewarm_runs_the_warmers_after_login(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    monkeypatch.setattr(ss, "_warmers", [lambda: calls.append("warm")])
    with patch.object(ss, "_new_session", return_value=_live_session()):
        ss.prewarm()
    assert calls == ["warm"]


def test_prewarm_skips_the_warmers_when_login_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    monkeypatch.setattr(ss, "_warmers", [lambda: calls.append("warm")])
    with patch.object(ss, "_new_session", side_effect=RuntimeError("no")):
        ss.prewarm()
    assert calls == []
