"""The Smartschool MCP server instance.

Register tools on ``mcp``; inside a tool, call ``session()`` for the live,
authenticated Smartschool session::

    from smartschool_mcp.server import mcp, session

    @mcp.tool(
        description="List enrolled courses.",
        input_schema={"type": "object", "properties": {}},
    )
    def get_courses():
        from smartschool import Courses

        return {"courses": [c.name for c in Courses(session())]}

Import heavy libraries inside the tool body so startup stays instant.
"""

from __future__ import annotations

from smartschool_mcp import __version__
from smartschool_mcp.core import Server, ToolError
from smartschool_mcp.session import AuthenticationError, get_session

mcp = Server("Smartschool MCP", version=__version__)
session = get_session

__all__ = ["AuthenticationError", "ToolError", "mcp", "session"]

from smartschool_mcp import course_download as _course_download  # noqa: E402, F401
