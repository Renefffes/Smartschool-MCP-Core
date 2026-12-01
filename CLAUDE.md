# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Commands

```bash
uv sync --extra dev                 # install (including dev)
uv run pytest                       # all tests
uv run pytest tests/test_core.py::test_batch
uv run ruff check .                 # lint
uv run ruff format --check .        # format check (ruff format . to apply)
uv run mypy smartschool_mcp/        # type check
```

CI runs lint, typecheck, then tests (Python 3.10–3.13). All must pass.

## Architecture

A dependency-light MCP core with one tool. Runtime dependencies are `smartschool` and `lxml`, both imported lazily. Keep startup free of heavy imports: `tests/test_session.py::test_startup_does_not_import_heavy_libraries` enforces it.

- `core.py`: `Server`, the tool registry and JSON-RPC 2.0 dispatch (`initialize`, `ping`, `tools/list`, `tools/call`, empty `prompts/list` / `resources/list`, batches). `Server.handle(dict) -> dict | None`. `tools/list` is cached and invalidated on registration. Unknown tool is a `-32602` protocol error; bad arguments and exceptions are `isError` tool results; raise `ToolError` for a clean message.
- `stdio_transport.py`: newline-delimited JSON-RPC. Fast methods are answered inline; `tools/call` goes to a lazily created thread pool (`MCP_WORKERS`).
- `http_transport.py`: Streamable HTTP (stateless, JSON responses) on raw sockets, thread per keep-alive connection. `POST /mcp`, `GET /mcp` 405, `OPTIONS` CORS preflight, `GET /health`. Optional Bearer auth (`MCP_API_KEY`, constant-time compare) and Host allow-list (`MCP_ALLOWED_HOSTS`).
- `session.py`: `get_session()` builds a `GuardedSession` from the `SMARTSCHOOL_*` settings on first use, caches it for `SESSION_TTL_SECONDS`, and runs a one-off `GET /` liveness probe (memoised on the session) because the library's `ensure_authenticated()` trusts a cached user record even when the cookie expired, and the XML dispatcher answers unauthenticated POSTs with an empty 200.
- `guard.py`: `GuardedSession` posts a rejected password only once (writes `auth_failed` next to the cookie cache) and only to the school's host over https. Imports `smartschool`, so only `session.py` imports it, lazily.
- `settings.py`: validates and tidies `SMARTSCHOOL_*` before any login.
- `course_download.py`: the `download_course` tool. Matches the course (`match_course`), walks Documenten folders and downloads files concurrently on its own pool (`MCP_DOWNLOAD_WORKERS`) via `_fetch`, a raw `requests.Session.request` that skips the library's per-request cookie-file write and falls back to the library's login handling under a lock. Files are returned as embedded resources; nothing touches disk. `max_mb` is capped at 60 for the 512 MB target.
- `server.py`: the `mcp` instance and `session` helper; imports `course_download` at the bottom to register it. Tools are registered with `@mcp.tool(description=..., input_schema=...)`; import heavy modules inside the tool body.
- `__main__.py`: tiny argument parser (no argparse) and transport selection.

## Tests

No test touches the network. `conftest.py` resets the session cache around each test. `test_login_guard.py` drives the real `smartschool` login chain against a fake Smartschool mounted as a `requests` adapter.

## `main.py`

Top-level backward-compatibility shim for `smartschool_mcp.__main__.main`.
