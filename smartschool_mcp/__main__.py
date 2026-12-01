"""Entry point: ``smartschool-mcp`` or ``python -m smartschool_mcp``.

Transports (``--transport`` or ``MCP_TRANSPORT``):
  stdio             (default) Claude Desktop and other local MCP clients
  streamable-http   remote clients such as claude.ai, at http://HOST:PORT/mcp

Environment:
  MCP_HOST, MCP_PORT     HTTP bind address (default 0.0.0.0:8000)
  MCP_API_KEY            require ``Authorization: Bearer <key>`` over HTTP
  MCP_ALLOWED_HOSTS      comma-separated Host header allow-list over HTTP
  MCP_WORKERS            stdio tool-call threads (default 4)
  SMARTSCHOOL_PREWARM    0 = do not log in to Smartschool in the background
                         at start (on by default when credentials are set)
  SESSION_TTL_SECONDS    rebuild the Smartschool session after this (3600)
"""

from __future__ import annotations

import os
import sys


def _env_flag(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes")


def _should_prewarm() -> bool:
    """Prewarm when asked to, or by default when credentials are configured."""
    value = os.environ.get("SMARTSCHOOL_PREWARM", "").strip().lower()
    if value in ("0", "false", "no"):
        return False
    return _env_flag("SMARTSCHOOL_PREWARM") or bool(
        os.environ.get("SMARTSCHOOL_USERNAME")
    )


def _parse_args(argv: list[str]) -> dict[str, str]:
    """Tiny ``--name value`` / ``--name=value`` parser (argparse costs ~10 ms)."""
    options = {
        "transport": os.environ.get("MCP_TRANSPORT", "stdio"),
        "host": os.environ.get("MCP_HOST", "0.0.0.0"),
        "port": os.environ.get("MCP_PORT", "8000"),
    }
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg in ("-h", "--help"):
            print(__doc__)
            raise SystemExit(0)
        if arg in ("-V", "--version"):
            from smartschool_mcp import __version__

            print(__version__)
            raise SystemExit(0)
        name, sep, value = arg.partition("=")
        key = name[2:] if name.startswith("--") else ""
        if key not in options:
            raise SystemExit(f"smartschool-mcp: unknown argument {arg!r} (see --help)")
        if not sep:
            i += 1
            if i >= len(argv):
                raise SystemExit(f"smartschool-mcp: {name} needs a value")
            value = argv[i]
        options[key] = value
        i += 1
    if options["transport"] not in ("stdio", "streamable-http"):
        raise SystemExit(
            "smartschool-mcp: --transport must be stdio or streamable-http"
        )
    if not options["port"].isdigit():
        raise SystemExit("smartschool-mcp: --port must be a number")
    return options


def main(argv: list[str] | None = None) -> None:
    options = _parse_args(sys.argv[1:] if argv is None else argv)

    from smartschool_mcp.server import mcp

    if _should_prewarm():
        import threading

        from smartschool_mcp.session import prewarm

        threading.Thread(target=prewarm, daemon=True).start()

    if options["transport"] == "streamable-http":
        from smartschool_mcp import http_transport

        allowed = {
            h.strip()
            for h in os.environ.get("MCP_ALLOWED_HOSTS", "").split(",")
            if h.strip()
        }
        host, port = options["host"], int(options["port"])
        api_key = os.environ.get("MCP_API_KEY") or None
        print(
            f"[smartschool-mcp] Listening on http://{host}:{port}/mcp"
            + (" (Bearer auth)" if api_key else ""),
            file=sys.stderr,
            flush=True,
        )
        http_transport.serve(
            mcp, host=host, port=port, api_key=api_key, allowed_hosts=allowed
        )
    else:
        from smartschool_mcp import stdio_transport

        stdio_transport.serve(mcp)


if __name__ == "__main__":
    main()
