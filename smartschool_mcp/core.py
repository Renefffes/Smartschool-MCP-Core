"""Minimal MCP (JSON-RPC 2.0) server core.

No pydantic, no anyio, no web framework: a message is a ``dict`` in and a
``dict`` out. ``initialize``, ``ping`` and ``tools/list`` are answered from
pre-built objects, so the hot path is a dictionary lookup.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
LATEST_PROTOCOL_VERSION = PROTOCOL_VERSIONS[0]

PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603

_JSON_TYPES = {
    "str": "string",
    "int": "integer",
    "float": "number",
    "bool": "boolean",
    "list": "array",
    "dict": "object",
}
_PY_TYPES: dict[str, type | tuple[type, ...]] = {
    "string": str,
    "integer": int,
    "number": (int, float),
    "boolean": bool,
    "array": list,
    "object": dict,
}

_dumps = json.JSONEncoder(ensure_ascii=False, separators=(",", ":")).encode


def dumps(obj: Any) -> bytes:
    """Compact UTF-8 JSON."""
    return _dumps(obj).encode()


def loads(data: bytes | str) -> Any:
    return json.loads(data)


class ToolError(Exception):
    """Raise from a tool to return a clean ``isError`` result to the client."""


class Tool:
    __slots__ = ("description", "fn", "input_schema", "name", "spec")

    def __init__(
        self,
        name: str,
        fn: Callable[..., Any],
        description: str,
        input_schema: dict[str, Any],
        annotations: dict[str, Any] | None = None,
    ) -> None:
        self.name = name
        self.fn = fn
        self.description = description
        self.input_schema = input_schema
        self.spec: dict[str, Any] = {
            "name": name,
            "description": description,
            "inputSchema": input_schema,
        }
        if annotations:
            self.spec["annotations"] = annotations


def _schema_from_signature(fn: Callable[..., Any]) -> dict[str, Any]:
    """A JSON schema from plain ``int``/``str``/``bool``/... parameters."""
    import inspect

    properties: dict[str, Any] = {}
    required: list[str] = []
    for param in inspect.signature(fn).parameters.values():
        if param.kind in (param.VAR_POSITIONAL, param.VAR_KEYWORD):
            continue
        annotation = param.annotation
        text = (
            annotation
            if isinstance(annotation, str)
            else getattr(annotation, "__name__", "")
        )
        nullable = "None" in text or "Optional" in text
        base = text.replace("Optional[", "").split("|")[0].split("[")[0].strip()
        prop: dict[str, Any] = {}
        json_type = _JSON_TYPES.get(base)
        if json_type:
            prop["type"] = [json_type, "null"] if nullable else json_type
        if param.default is param.empty:
            required.append(param.name)
        else:
            prop["default"] = param.default
        properties[param.name] = prop
    schema: dict[str, Any] = {"type": "object", "properties": properties}
    if required:
        schema["required"] = required
    return schema


def _check_arguments(schema: dict[str, Any], args: Any) -> str | None:
    if not isinstance(args, dict):
        return "arguments must be an object"
    for name in schema.get("required", ()):
        if name not in args:
            return f"missing required argument: {name}"
    properties = schema.get("properties", {})
    for name, value in args.items():
        prop = properties.get(name)
        if prop is None:
            if schema.get("additionalProperties", False) is False and properties:
                return f"unknown argument: {name}"
            continue
        if value is None:
            continue
        wanted = prop.get("type")
        types = wanted if isinstance(wanted, list) else [wanted] if wanted else []
        if types and not any(
            isinstance(value, _PY_TYPES[t])
            and not (t in ("integer", "number") and isinstance(value, bool))
            for t in types
            if t in _PY_TYPES
        ):
            return f"argument {name} must be {' or '.join(types)}"
    return None


def _tool_result(value: Any) -> dict[str, Any]:
    if isinstance(value, dict) and "content" in value and "isError" in value:
        return value
    if isinstance(value, str):
        return {"content": [{"type": "text", "text": value}], "isError": False}
    text = _dumps(value)
    result: dict[str, Any] = {
        "content": [{"type": "text", "text": text}],
        "isError": False,
    }
    if isinstance(value, dict):
        result["structuredContent"] = value
    return result


def _error_result(message: str) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": message}], "isError": True}


def _error(msg_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}


class Server:
    """Tool registry plus JSON-RPC dispatch, shared by every transport."""

    def __init__(
        self, name: str, version: str, instructions: str | None = None
    ) -> None:
        self.name = name
        self.version = version
        self.instructions = instructions
        self._tools: dict[str, Tool] = {}
        self._tools_list: dict[str, Any] | None = None

    # -- registration ---------------------------------------------------------

    def tool(
        self,
        name: str | None = None,
        description: str | None = None,
        input_schema: dict[str, Any] | None = None,
        annotations: dict[str, Any] | None = None,
    ) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        """Register ``fn`` as an MCP tool.

        Pass ``input_schema`` to skip signature inspection at import time.
        """

        def decorator(fn: Callable[..., Any]) -> Callable[..., Any]:
            self.add_tool(
                fn,
                name=name,
                description=description,
                input_schema=input_schema,
                annotations=annotations,
            )
            return fn

        return decorator

    def add_tool(
        self,
        fn: Callable[..., Any],
        *,
        name: str | None = None,
        description: str | None = None,
        input_schema: dict[str, Any] | None = None,
        annotations: dict[str, Any] | None = None,
    ) -> Tool:
        tool_name = name or fn.__name__
        doc = description if description is not None else (fn.__doc__ or "")
        schema = input_schema or _schema_from_signature(fn)
        tool = Tool(tool_name, fn, doc.strip(), schema, annotations)
        self._tools[tool_name] = tool
        self._tools_list = None
        return tool

    def remove_tool(self, name: str) -> None:
        self._tools.pop(name, None)
        self._tools_list = None

    @property
    def tools(self) -> dict[str, Tool]:
        return self._tools

    # -- dispatch -------------------------------------------------------------

    @staticmethod
    def is_slow(message: Any) -> bool:
        """True for messages that may block on the network (tool calls)."""
        return isinstance(message, dict) and message.get("method") == "tools/call"

    def handle(self, message: Any) -> Any:
        """Handle one JSON-RPC message or batch; ``None`` means no reply."""
        if isinstance(message, list):
            if not message:
                return _error(None, INVALID_REQUEST, "empty batch")
            replies = [r for r in map(self._handle_one, message) if r is not None]
            return replies or None
        return self._handle_one(message)

    def _handle_one(self, message: Any) -> dict[str, Any] | None:
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
            return _error(None, INVALID_REQUEST, "invalid request")
        method = message.get("method")
        msg_id = message.get("id")
        if method is None:
            return None  # a response from the client: nothing to do
        if "id" not in message:
            return None  # notification
        params = message.get("params") or {}
        if method == "ping":
            return {"jsonrpc": "2.0", "id": msg_id, "result": {}}
        if method == "tools/list":
            if self._tools_list is None:
                self._tools_list = {"tools": [t.spec for t in self._tools.values()]}
            return {"jsonrpc": "2.0", "id": msg_id, "result": self._tools_list}
        if method == "tools/call":
            name = params.get("name") if isinstance(params, dict) else None
            tool = self._tools.get(name) if isinstance(name, str) else None
            if tool is None:
                return _error(msg_id, INVALID_PARAMS, f"unknown tool: {name!r}")
            result = self._call(tool, params.get("arguments") or {})
            return {"jsonrpc": "2.0", "id": msg_id, "result": result}
        if method == "initialize":
            return {"jsonrpc": "2.0", "id": msg_id, "result": self._initialize(params)}
        if method in ("prompts/list", "resources/list", "resources/templates/list"):
            key = method.split("/")[0]
            if key == "resources" and method.endswith("templates/list"):
                key = "resourceTemplates"
            return {"jsonrpc": "2.0", "id": msg_id, "result": {key: []}}
        if method == "logging/setLevel":
            return {"jsonrpc": "2.0", "id": msg_id, "result": {}}
        return _error(msg_id, METHOD_NOT_FOUND, f"method not found: {method}")

    def _initialize(self, params: Any) -> dict[str, Any]:
        requested = params.get("protocolVersion") if isinstance(params, dict) else None
        version = (
            requested if requested in PROTOCOL_VERSIONS else LATEST_PROTOCOL_VERSION
        )
        result: dict[str, Any] = {
            "protocolVersion": version,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": self.name, "version": self.version},
        }
        if self.instructions:
            result["instructions"] = self.instructions
        return result

    @staticmethod
    def _call(tool: Tool, args: Any) -> dict[str, Any]:
        problem = _check_arguments(tool.input_schema, args)
        if problem:
            return _error_result(problem)
        try:
            return _tool_result(tool.fn(**args))
        except ToolError as exc:
            return _error_result(str(exc))
        except Exception as exc:
            return _error_result(f"Error in {tool.name}: {exc!s}")
