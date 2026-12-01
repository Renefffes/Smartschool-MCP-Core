"""JSON-RPC dispatch and the tool registry."""

from __future__ import annotations

from typing import Any

import pytest

from smartschool_mcp.core import (
    INVALID_PARAMS,
    INVALID_REQUEST,
    LATEST_PROTOCOL_VERSION,
    METHOD_NOT_FOUND,
    Server,
    ToolError,
)


def _req(method: str, params: Any = None, msg_id: Any = 1) -> dict[str, Any]:
    message: dict[str, Any] = {"jsonrpc": "2.0", "id": msg_id, "method": method}
    if params is not None:
        message["params"] = params
    return message


@pytest.fixture
def server() -> Server:
    return Server("Test", version="1.2.3", instructions="be nice")


def test_initialize_echoes_a_supported_protocol_version(server: Server) -> None:
    reply = server.handle(_req("initialize", {"protocolVersion": "2025-03-26"}))

    result = reply["result"]
    assert reply["id"] == 1
    assert result["protocolVersion"] == "2025-03-26"
    assert result["serverInfo"] == {"name": "Test", "version": "1.2.3"}
    assert result["capabilities"] == {"tools": {"listChanged": False}}
    assert result["instructions"] == "be nice"


def test_initialize_falls_back_to_the_latest_version(server: Server) -> None:
    reply = server.handle(_req("initialize", {"protocolVersion": "1999-01-01"}))

    assert reply["result"]["protocolVersion"] == LATEST_PROTOCOL_VERSION


def test_ping_and_empty_lists(server: Server) -> None:
    assert server.handle(_req("ping"))["result"] == {}
    assert server.handle(_req("tools/list"))["result"] == {"tools": []}
    assert server.handle(_req("prompts/list"))["result"] == {"prompts": []}
    assert server.handle(_req("resources/list"))["result"] == {"resources": []}
    assert server.handle(_req("resources/templates/list"))["result"] == {
        "resourceTemplates": []
    }


def test_notifications_and_client_responses_get_no_reply(server: Server) -> None:
    assert server.handle({"jsonrpc": "2.0", "method": "notifications/x"}) is None
    assert server.handle({"jsonrpc": "2.0", "id": 5, "result": {}}) is None


def test_unknown_method(server: Server) -> None:
    reply = server.handle(_req("nope/nope", msg_id="a"))

    assert reply == {
        "jsonrpc": "2.0",
        "id": "a",
        "error": {"code": METHOD_NOT_FOUND, "message": "method not found: nope/nope"},
    }


@pytest.mark.parametrize("message", [{"id": 1, "method": "ping"}, "x", 3])
def test_invalid_request(server: Server, message: Any) -> None:
    assert server.handle(message)["error"]["code"] == INVALID_REQUEST


def test_batch(server: Server) -> None:
    replies = server.handle(
        [
            _req("ping", msg_id=1),
            {"jsonrpc": "2.0", "method": "n"},
            _req("ping", msg_id=2),
        ]
    )

    assert [r["id"] for r in replies] == [1, 2]
    assert server.handle([{"jsonrpc": "2.0", "method": "n"}]) is None
    assert server.handle([])["error"]["code"] == INVALID_REQUEST


def test_tool_from_signature(server: Server) -> None:
    @server.tool()
    def add(a: int, b: int = 2, note: str | None = None) -> dict[str, int]:
        """Add two numbers."""
        return {"sum": a + b}

    (spec,) = server.handle(_req("tools/list"))["result"]["tools"]
    assert spec["name"] == "add"
    assert spec["description"] == "Add two numbers."
    assert spec["inputSchema"] == {
        "type": "object",
        "properties": {
            "a": {"type": "integer"},
            "b": {"type": "integer", "default": 2},
            "note": {"type": ["string", "null"], "default": None},
        },
        "required": ["a"],
    }

    result = server.handle(
        _req("tools/call", {"name": "add", "arguments": {"a": 1, "b": 4}})
    )["result"]
    assert result["isError"] is False
    assert result["structuredContent"] == {"sum": 5}
    assert result["content"] == [{"type": "text", "text": '{"sum":5}'}]


def test_tools_list_cache_is_refreshed_on_registration(server: Server) -> None:
    assert server.handle(_req("tools/list"))["result"]["tools"] == []
    server.add_tool(lambda: "hi", name="hello", input_schema={"type": "object"})

    tools = server.handle(_req("tools/list"))["result"]["tools"]
    assert [t["name"] for t in tools] == ["hello"]

    server.remove_tool("hello")
    assert server.handle(_req("tools/list"))["result"]["tools"] == []


def test_explicit_schema_and_annotations(server: Server) -> None:
    schema = {"type": "object", "properties": {"q": {"type": "string"}}}
    server.add_tool(
        lambda q="": f"got {q}",
        name="search",
        description="Search.",
        input_schema=schema,
        annotations={"readOnlyHint": True},
    )

    (spec,) = server.handle(_req("tools/list"))["result"]["tools"]
    assert spec["inputSchema"] is schema
    assert spec["annotations"] == {"readOnlyHint": True}
    result = server.handle(
        _req("tools/call", {"name": "search", "arguments": {"q": "x"}})
    )["result"]
    assert result == {"content": [{"type": "text", "text": "got x"}], "isError": False}


def test_unknown_tool_is_a_protocol_error(server: Server) -> None:
    reply = server.handle(_req("tools/call", {"name": "ghost"}))

    assert reply["error"]["code"] == INVALID_PARAMS


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        ({}, "missing required argument: a"),
        ({"a": "1"}, "argument a must be integer"),
        ({"a": True}, "argument a must be integer"),
        ({"a": 1, "zzz": 1}, "unknown argument: zzz"),
        ([1], "arguments must be an object"),
    ],
)
def test_bad_arguments_are_tool_errors(
    server: Server, arguments: Any, message: str
) -> None:
    server.add_tool(
        lambda a: a,
        name="echo",
        input_schema={
            "type": "object",
            "properties": {"a": {"type": "integer"}},
            "required": ["a"],
        },
    )

    result = server.handle(
        _req("tools/call", {"name": "echo", "arguments": arguments})
    )["result"]
    assert result == {"content": [{"type": "text", "text": message}], "isError": True}


def test_tool_exceptions_become_error_results(server: Server) -> None:
    def boom() -> None:
        raise RuntimeError("kaput")

    def refuse() -> None:
        raise ToolError("not allowed")

    server.add_tool(boom, input_schema={"type": "object"})
    server.add_tool(refuse, input_schema={"type": "object"})

    boom_result = server.handle(_req("tools/call", {"name": "boom"}))["result"]
    refuse_result = server.handle(_req("tools/call", {"name": "refuse"}))["result"]
    assert boom_result["isError"] is True
    assert boom_result["content"][0]["text"] == "Error in boom: kaput"
    assert refuse_result["content"][0]["text"] == "not allowed"


def test_list_results_have_no_structured_content(server: Server) -> None:
    server.add_tool(lambda: [1, "é"], name="items", input_schema={"type": "object"})

    result = server.handle(_req("tools/call", {"name": "items"}))["result"]
    assert result == {
        "content": [{"type": "text", "text": '[1,"é"]'}],
        "isError": False,
    }


def test_is_slow_only_for_tool_calls() -> None:
    assert Server.is_slow(_req("tools/call"))
    assert not Server.is_slow(_req("ping"))
    assert not Server.is_slow([_req("tools/call")])
