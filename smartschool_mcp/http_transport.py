"""Streamable HTTP transport (stateless, JSON responses) on plain sockets.

One thread per keep-alive connection, ``TCP_NODELAY``, no ASGI stack. Only
what MCP clients such as claude.ai use is implemented:

* ``POST /mcp``    JSON-RPC message or batch -> ``application/json``
                   (``202`` when it held only notifications)
* ``GET /mcp``     ``405`` (no server-initiated SSE stream)
* ``OPTIONS``      CORS preflight
* ``GET /health``  liveness for load balancers, never authenticated
"""

from __future__ import annotations

import hmac
import socket
import threading
from typing import Any

from smartschool_mcp.core import PARSE_ERROR, Server, dumps, loads

MAX_HEADER_BYTES = 64 * 1024
MAX_BODY_BYTES = 4 * 1024 * 1024
IDLE_TIMEOUT_SECONDS = 75.0

_REASONS = {
    200: "OK",
    202: "Accepted",
    204: "No Content",
    400: "Bad Request",
    401: "Unauthorized",
    404: "Not Found",
    405: "Method Not Allowed",
    411: "Length Required",
    413: "Payload Too Large",
    415: "Unsupported Media Type",
    421: "Misdirected Request",
    431: "Request Header Fields Too Large",
}
_CORS = (
    b"Access-Control-Allow-Origin: *\r\n"
    b"Access-Control-Allow-Methods: GET, POST, DELETE, OPTIONS\r\n"
    b"Access-Control-Allow-Headers: *\r\n"
    b"Access-Control-Expose-Headers: Mcp-Session-Id\r\n"
)
_HEALTH = b'{"status":"ok"}'


class _BadRequestError(Exception):
    def __init__(self, status: int) -> None:
        self.status = status


class App:
    """Routes one parsed request to a ``(status, body, extra_headers)``."""

    def __init__(
        self,
        server: Server,
        api_key: str | None = None,
        allowed_hosts: set[str] | None = None,
        path: str = "/mcp",
    ) -> None:
        self.server = server
        self.api_key = api_key.encode() if api_key else None
        self.allowed_hosts = {h.lower() for h in allowed_hosts or ()}
        self.path = path.rstrip("/") or "/"

    def __call__(
        self, method: str, target: str, headers: dict[str, str], body: bytes
    ) -> tuple[int, bytes, bytes]:
        path = target.split("?", 1)[0].rstrip("/") or "/"
        if method == "OPTIONS":
            return 204, b"", b"Access-Control-Max-Age: 86400\r\n"
        if path in ("/health", "/healthz"):
            return 200, _HEALTH, b""
        if path != self.path:
            return 404, b'{"error":"not found"}', b""
        if self.allowed_hosts and headers.get("host", "").lower() not in (
            self.allowed_hosts
        ):
            return 421, b'{"error":"invalid host"}', b""
        if self.api_key is not None and not self._authorized(headers):
            return (
                401,
                b'{"error":"Unauthorized"}',
                b'WWW-Authenticate: Bearer realm="Smartschool MCP"\r\n',
            )
        if method != "POST":
            return 405, b'{"error":"method not allowed"}', b"Allow: POST, OPTIONS\r\n"
        try:
            message = loads(body)
        except ValueError:
            error = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": PARSE_ERROR, "message": "parse error"},
            }
            return 400, dumps(error), b""
        reply = self.server.handle(message)
        if reply is None:
            return 202, b"", b""
        return 200, dumps(reply), b""

    def _authorized(self, headers: dict[str, str]) -> bool:
        assert self.api_key is not None
        value = headers.get("authorization", "").encode()
        return value[:7].lower() == b"bearer " and hmac.compare_digest(
            value[7:].strip(), self.api_key
        )


def _read_request(
    reader: Any,
) -> tuple[str, str, dict[str, str], bytes, bool] | None:
    line = reader.readline(MAX_HEADER_BYTES + 1)
    while line in (b"\r\n", b"\n"):  # tolerate stray CRLF between requests
        line = reader.readline(MAX_HEADER_BYTES + 1)
    if not line:
        return None
    if len(line) > MAX_HEADER_BYTES:
        raise _BadRequestError(431)
    parts = line.decode("latin-1").split()
    if len(parts) != 3:
        raise _BadRequestError(400)
    method, target, version = parts
    headers: dict[str, str] = {}
    total = len(line)
    while True:
        line = reader.readline(MAX_HEADER_BYTES + 1)
        total += len(line)
        if total > MAX_HEADER_BYTES:
            raise _BadRequestError(431)
        if line in (b"\r\n", b"\n", b""):
            break
        name, sep, value = line.decode("latin-1").partition(":")
        if not sep:
            raise _BadRequestError(400)
        headers[name.strip().lower()] = value.strip()

    if headers.get("transfer-encoding", "").lower() == "chunked":
        body = _read_chunked(reader)
    else:
        try:
            length = int(headers.get("content-length", "0"))
        except ValueError:
            raise _BadRequestError(400) from None
        if length < 0:
            raise _BadRequestError(400)
        if length > MAX_BODY_BYTES:
            raise _BadRequestError(413)
        body = reader.read(length) if length else b""
        if len(body) != length:
            return None

    connection = headers.get("connection", "").lower()
    keep_alive = (
        connection != "close" if version == "HTTP/1.1" else connection == "keep-alive"
    )
    return method.upper(), target, headers, body, keep_alive


def _read_chunked(reader: Any) -> bytes:
    chunks: list[bytes] = []
    size_total = 0
    while True:
        size_line = reader.readline(1024)
        try:
            size = int(size_line.split(b";", 1)[0].strip(), 16)
        except ValueError:
            raise _BadRequestError(400) from None
        if size == 0:
            while reader.readline(MAX_HEADER_BYTES) not in (b"\r\n", b"\n", b""):
                pass
            return b"".join(chunks)
        size_total += size
        if size_total > MAX_BODY_BYTES:
            raise _BadRequestError(413)
        chunks.append(reader.read(size))
        reader.readline(8)


def _response(status: int, body: bytes, extra: bytes, keep_alive: bool) -> bytes:
    head = (
        f"HTTP/1.1 {status} {_REASONS.get(status, 'OK')}\r\n"
        f"Content-Length: {len(body)}\r\n"
    ).encode()
    if body:
        head += b"Content-Type: application/json\r\n"
    if not keep_alive:
        head += b"Connection: close\r\n"
    return head + _CORS + extra + b"\r\n" + body


def _handle_connection(conn: socket.socket, app: App) -> None:
    conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    conn.settimeout(IDLE_TIMEOUT_SECONDS)
    reader = conn.makefile("rb", buffering=65536)
    try:
        while True:
            try:
                request = _read_request(reader)
            except _BadRequestError as exc:
                conn.sendall(_response(exc.status, b"", b"", False))
                return
            if request is None:
                return
            method, target, headers, body, keep_alive = request
            status, payload, extra = app(method, target, headers, body)
            conn.sendall(_response(status, payload, extra, keep_alive))
            if not keep_alive:
                return
    except (OSError, ValueError):
        return
    finally:
        reader.close()
        try:
            conn.close()
        except OSError:
            pass


def make_listener(host: str, port: int) -> socket.socket:
    infos = socket.getaddrinfo(
        host or None, port, type=socket.SOCK_STREAM, flags=socket.AI_PASSIVE
    )
    family, _, _, _, address = infos[0]
    sock = socket.socket(family, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(address)
    sock.listen(128)
    return sock


def serve(
    server: Server,
    host: str = "0.0.0.0",
    port: int = 8000,
    api_key: str | None = None,
    allowed_hosts: set[str] | None = None,
    listener: socket.socket | None = None,
    ready: threading.Event | None = None,
) -> None:
    """Accept connections until the listener is closed."""
    app = App(server, api_key=api_key, allowed_hosts=allowed_hosts)
    sock = listener or make_listener(host, port)
    threading.stack_size(512 * 1024)
    if ready is not None:
        ready.set()
    try:
        while True:
            try:
                conn, _ = sock.accept()
            except OSError:
                return
            threading.Thread(
                target=_handle_connection, args=(conn, app), daemon=True
            ).start()
    finally:
        sock.close()
