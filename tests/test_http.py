"""Streamable HTTP transport over a real socket."""

from __future__ import annotations

import http.client
import json
import socket
import threading
from collections.abc import Iterator
from typing import Any

import pytest

from smartschool_mcp import http_transport
from smartschool_mcp.core import Server


def _start(**kwargs: Any) -> tuple[int, socket.socket]:
    server = Server("T", "1")
    server.add_tool(lambda: {"ok": True}, name="hi", input_schema={"type": "object"})
    listener = http_transport.make_listener("127.0.0.1", 0)
    ready = threading.Event()
    threading.Thread(
        target=http_transport.serve,
        args=(server,),
        kwargs={"listener": listener, "ready": ready, **kwargs},
        daemon=True,
    ).start()
    ready.wait(5)
    return listener.getsockname()[1], listener


@pytest.fixture
def port() -> Iterator[int]:
    port, listener = _start()
    yield port
    listener.close()


def _request(
    port: int,
    method: str,
    path: str = "/mcp",
    body: Any = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], bytes]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    data = body if isinstance(body, bytes) or body is None else json.dumps(body)
    conn.request(method, path, body=data, headers=headers or {})
    response = conn.getresponse()
    payload = response.read()
    result = response.status, {k.lower(): v for k, v in response.getheaders()}, payload
    conn.close()
    return result


def test_post_returns_json(port: int) -> None:
    status, headers, body = _request(
        port, "POST", body={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    )

    assert status == 200
    assert headers["content-type"] == "application/json"
    assert headers["access-control-allow-origin"] == "*"
    assert "Mcp-Session-Id" in headers["access-control-expose-headers"]
    assert json.loads(body)["result"]["tools"][0]["name"] == "hi"


def test_tool_call(port: int) -> None:
    _, _, body = _request(
        port,
        "POST",
        body={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "hi"},
        },
    )

    assert json.loads(body)["result"]["structuredContent"] == {"ok": True}


def test_notification_is_accepted_without_body(port: int) -> None:
    status, _, body = _request(
        port, "POST", body={"jsonrpc": "2.0", "method": "notifications/initialized"}
    )

    assert (status, body) == (202, b"")


def test_bad_json_is_a_parse_error(port: int) -> None:
    status, _, body = _request(port, "POST", body=b"{nope")

    assert status == 400
    assert json.loads(body)["error"]["code"] == -32700


@pytest.mark.parametrize(
    ("method", "path", "status"),
    [
        ("GET", "/mcp", 405),
        ("DELETE", "/mcp", 405),
        ("OPTIONS", "/mcp", 204),
        ("GET", "/health", 200),
        ("GET", "/other", 404),
        ("POST", "/mcp/", 200),
    ],
)
def test_routes(port: int, method: str, path: str, status: int) -> None:
    body = {"jsonrpc": "2.0", "id": 1, "method": "ping"} if method == "POST" else None

    assert _request(port, method, path, body)[0] == status


def test_keep_alive_serves_many_requests_on_one_connection(port: int) -> None:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    for i in range(20):
        conn.request(
            "POST",
            "/mcp",
            body=json.dumps({"jsonrpc": "2.0", "id": i, "method": "ping"}),
        )
        response = conn.getresponse()
        assert json.loads(response.read())["id"] == i
    conn.close()


def test_chunked_body(port: int) -> None:
    with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
        payload = b'{"jsonrpc":"2.0","id":7,"method":"ping"}'
        sock.sendall(
            b"POST /mcp HTTP/1.1\r\nHost: x\r\nTransfer-Encoding: chunked\r\n"
            b"Connection: close\r\n\r\n"
            + f"{len(payload):x}\r\n".encode()
            + payload
            + b"\r\n0\r\n\r\n"
        )
        data = b""
        while chunk := sock.recv(4096):
            data += chunk

    assert data.startswith(b"HTTP/1.1 200")
    assert data.endswith(b'{"jsonrpc":"2.0","id":7,"result":{}}')


def test_oversized_body_is_refused(port: int) -> None:
    status, _, _ = _request(
        port,
        "POST",
        body=b"x",
        headers={"Content-Length": str(http_transport.MAX_BODY_BYTES + 1)},
    )

    assert status == 413


def test_garbage_request_line(port: int) -> None:
    with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
        sock.sendall(b"HELLO\r\n\r\n")
        assert sock.recv(4096).startswith(b"HTTP/1.1 400")


def test_bearer_auth() -> None:
    port, listener = _start(api_key="s3cret")
    ping = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
    try:
        status, headers, _ = _request(port, "POST", body=ping)
        assert status == 401
        assert headers["www-authenticate"].startswith("Bearer")
        assert (
            _request(port, "POST", body=ping, headers={"Authorization": "Bearer nope"})[
                0
            ]
            == 401
        )
        assert (
            _request(
                port, "POST", body=ping, headers={"Authorization": "bearer s3cret"}
            )[0]
            == 200
        )
        # Preflight and health checks stay open.
        assert _request(port, "OPTIONS")[0] == 204
        assert _request(port, "GET", "/health")[0] == 200
    finally:
        listener.close()


def test_allowed_hosts() -> None:
    port, listener = _start(allowed_hosts={"mcp.example.com"})
    ping = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
    try:
        assert _request(port, "POST", body=ping)[0] == 421
        assert (
            _request(port, "POST", body=ping, headers={"Host": "MCP.example.com"})[0]
            == 200
        )
    finally:
        listener.close()
