"""stdio transport: newline-delimited JSON-RPC on stdin/stdout.

Fast messages are answered inline on the reader thread. Tool calls go to a
small thread pool so a slow Smartschool request never delays a ``ping``.
"""

from __future__ import annotations

import os
import sys
import threading
from typing import IO, Any

from smartschool_mcp.core import PARSE_ERROR, Server, dumps, loads


def serve(
    server: Server,
    stdin: IO[bytes] | None = None,
    stdout: IO[bytes] | None = None,
    workers: int | None = None,
) -> None:
    inp = stdin if stdin is not None else sys.stdin.buffer
    out = stdout if stdout is not None else sys.stdout.buffer
    lock = threading.Lock()
    max_workers = workers or int(os.environ.get("MCP_WORKERS", "4"))
    pool: Any = None

    def write(reply: Any) -> None:
        if reply is None:
            return
        data = dumps(reply) + b"\n"
        with lock:
            out.write(data)
            out.flush()

    def run(message: Any) -> None:
        write(server.handle(message))

    for line in inp:
        line = line.strip()
        if not line:
            continue
        try:
            message = loads(line)
        except ValueError:
            write(
                {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": PARSE_ERROR, "message": "parse error"},
                }
            )
            continue
        if server.is_slow(message):
            if pool is None:
                from concurrent.futures import ThreadPoolExecutor

                pool = ThreadPoolExecutor(max_workers, thread_name_prefix="tool")
            pool.submit(run, message)
        else:
            write(server.handle(message))

    if pool is not None:
        pool.shutdown(wait=True)
