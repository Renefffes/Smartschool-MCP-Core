"""stdio transport."""

from __future__ import annotations

import io
import json
import threading

from smartschool_mcp import stdio_transport
from smartschool_mcp.core import PARSE_ERROR, Server


def _run(server: Server, *lines: str) -> list[dict]:
    stdin = io.BytesIO(("\n".join(lines) + "\n").encode())
    stdout = io.BytesIO()
    stdio_transport.serve(server, stdin=stdin, stdout=stdout, workers=2)
    return [json.loads(line) for line in stdout.getvalue().splitlines()]


def test_answers_each_request_on_its_own_line() -> None:
    replies = _run(
        Server("T", "1"),
        '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}',
        '{"jsonrpc":"2.0","method":"notifications/initialized"}',
        "",
        '{"jsonrpc":"2.0","id":2,"method":"ping"}',
        "not json",
    )

    assert [r["id"] for r in replies] == [1, 2, None]
    assert replies[2]["error"]["code"] == PARSE_ERROR


def test_a_slow_tool_does_not_delay_ping() -> None:
    server = Server("T", "1")
    release = threading.Event()
    server.add_tool(
        lambda: "done" if release.wait(5) else "timeout",
        name="slow",
        input_schema={"type": "object"},
    )

    class Input(io.RawIOBase):
        """Releases the slow tool only after ping has been answered."""

        def __init__(self, out: io.BytesIO) -> None:
            self.lines = [
                b'{"jsonrpc":"2.0","id":1,"method":"tools/call",'
                b'"params":{"name":"slow"}}\n',
                b'{"jsonrpc":"2.0","id":2,"method":"ping"}\n',
            ]
            self.out = out

        def readable(self) -> bool:
            return True

        def __iter__(self):  # type: ignore[override]
            yield from self.lines
            assert b'"id":2' in self.out.getvalue()
            release.set()

    stdout = io.BytesIO()
    stdio_transport.serve(server, stdin=Input(stdout), stdout=stdout, workers=2)
    replies = [json.loads(line) for line in stdout.getvalue().splitlines()]

    assert [r["id"] for r in replies] == [2, 1]
    assert replies[1]["result"]["content"][0]["text"] == "done"
