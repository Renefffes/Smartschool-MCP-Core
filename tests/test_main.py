"""Command-line entry point."""

from __future__ import annotations

import json
import subprocess
import sys
from unittest.mock import patch

import pytest

import smartschool_mcp.__main__ as entry


def test_defaults_to_stdio(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MCP_TRANSPORT", raising=False)
    with patch("smartschool_mcp.stdio_transport.serve") as serve:
        entry.main([])
    serve.assert_called_once()


def test_http_arguments(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MCP_API_KEY", "k")
    monkeypatch.setenv("MCP_ALLOWED_HOSTS", "a.example, b.example")
    with patch("smartschool_mcp.http_transport.serve") as serve:
        entry.main(
            ["--transport", "streamable-http", "--host=127.0.0.1", "--port", "9001"]
        )
    kwargs = serve.call_args.kwargs
    assert kwargs == {
        "host": "127.0.0.1",
        "port": 9001,
        "api_key": "k",
        "allowed_hosts": {"a.example", "b.example"},
    }


def test_env_selects_transport(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MCP_TRANSPORT", "streamable-http")
    monkeypatch.setenv("MCP_PORT", "7000")
    monkeypatch.delenv("MCP_API_KEY", raising=False)
    with patch("smartschool_mcp.http_transport.serve") as serve:
        entry.main([])
    assert serve.call_args.kwargs["port"] == 7000
    assert serve.call_args.kwargs["api_key"] is None


@pytest.mark.parametrize(
    "argv",
    [["--bogus", "1"], ["--transport", "sse"], ["--port", "x"], ["--port"], ["x"]],
)
def test_bad_arguments_exit(argv: list[str]) -> None:
    with pytest.raises(SystemExit):
        entry.main(argv)


def test_help_and_version(capsys: pytest.CaptureFixture[str]) -> None:
    for flag in ("--help", "--version"):
        with pytest.raises(SystemExit) as exc:
            entry.main([flag])
        assert exc.value.code == 0
    out = capsys.readouterr().out
    assert "streamable-http" in out
    assert entry.__name__ == "smartschool_mcp.__main__"


def test_prewarm_starts_in_the_background(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SMARTSCHOOL_PREWARM", "1")
    with (
        patch("smartschool_mcp.session.prewarm") as prewarm,
        patch("smartschool_mcp.stdio_transport.serve"),
    ):
        entry.main(["--transport", "stdio"])
    prewarm.assert_called_once_with()


@pytest.mark.parametrize(
    ("env", "expected"),
    [
        ({}, False),
        ({"SMARTSCHOOL_USERNAME": "u"}, True),
        ({"SMARTSCHOOL_USERNAME": "u", "SMARTSCHOOL_PREWARM": "0"}, False),
        ({"SMARTSCHOOL_PREWARM": "1"}, True),
    ],
)
def test_prewarm_is_on_by_default_with_credentials(
    monkeypatch: pytest.MonkeyPatch, env: dict[str, str], expected: bool
) -> None:
    for name in ("SMARTSCHOOL_USERNAME", "SMARTSCHOOL_PREWARM"):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    assert entry._should_prewarm() is expected


def test_process_end_to_end_over_stdio() -> None:
    lines = "\n".join(
        json.dumps(m)
        for m in (
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2025-06-18"},
            },
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        )
    )
    out = subprocess.run(
        [sys.executable, "-m", "smartschool_mcp"],
        input=lines + "\n",
        capture_output=True,
        text=True,
        timeout=20,
        check=True,
    )
    replies = [json.loads(line) for line in out.stdout.splitlines()]
    assert replies[0]["result"]["serverInfo"]["name"] == "Smartschool MCP"
    assert [t["name"] for t in replies[1]["result"]["tools"]] == ["download_course"]
