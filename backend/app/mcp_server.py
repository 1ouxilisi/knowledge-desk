"""MCP server: the same four tools, spoken over the Model Context Protocol.

Why this exists: the agent path in this repo owns its tools. Anything else —
Claude Desktop, Cursor, another agent runtime — cannot use them. MCP is the
standard way to lend them out, and it is what the "Tool Calling / MCP" line in
most agent JDs actually means.

Transport: stdio, one JSON object per line (MCP's stdio framing). No SDK, no
extra dependency — the protocol surface a server needs is four methods.

Run:
    cd backend && python3 -m app.mcp_server

Client config (Claude Desktop style):
    {"mcpServers": {"knowledge-desk": {
        "command": "python3", "args": ["-m", "app.mcp_server"],
        "env": {"RAG_LOCAL_EMBEDDING": "BAAI/bge-small-zh-v1.5"}
    }}}
"""

from __future__ import annotations

import json
import os
import sys
from typing import Any, Dict, Optional

from .agent.tools import (
    ToolError,
    build_registry,
    make_list_notes_tool,
    make_list_tasks_tool,
    run_tool,
)
from .main import TASK_STORE, _default_workspace_id, store

PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "knowledge-desk", "version": "1.0.0"}

# Four document tools (read-only), the saved-note memory list, and the durable
# task history list. Writing notes and running tasks still go through the
# approval-gated HTTP task API, never through MCP.
MCP_WORKSPACE = os.environ.get("RAG_MCP_WORKSPACE", "").strip() or _default_workspace_id
TOOLS = {
    **build_registry(store),
    "list_notes": make_list_notes_tool(lambda: TASK_STORE.list_notes(MCP_WORKSPACE)),
    "list_tasks": make_list_tasks_tool(
        lambda limit=10, status="", query="": TASK_STORE.list_tasks(
            MCP_WORKSPACE, limit=limit, status=status, query=query
        ),
        count_callback=lambda status="", query="": TASK_STORE.count_tasks(
            MCP_WORKSPACE, status=status, query=query
        ),
    ),
}

# The registry declares args as human-readable strings. MCP needs JSON Schema,
# so the two numeric args are typed here rather than guessed at call time.
_NUMERIC_ARGS = {"top_k", "limit"}


def _input_schema(tool: Any) -> Dict[str, Any]:
    properties: Dict[str, Any] = {}
    required = []
    optional = set(getattr(tool, "optional_args", ()) or ())
    for name, description in tool.args.items():
        if name in _NUMERIC_ARGS:
            properties[name] = {"type": "integer", "description": description}
        else:
            properties[name] = {"type": "string", "description": description}
        if name not in optional:
            required.append(name)
    schema: Dict[str, Any] = {"type": "object", "properties": properties}
    if required:
        schema["required"] = required
    return schema


def _tool_list() -> list[Dict[str, Any]]:
    return [
        {
            "name": tool.name,
            "description": tool.description,
            "inputSchema": _input_schema(tool),
        }
        for tool in TOOLS.values()
    ]


def _coerce(name: str, args: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(args or {})
    for key in _NUMERIC_ARGS & out.keys():
        try:
            out[key] = int(out[key])
        except (TypeError, ValueError):
            raise ToolError(f"{key} 必须是整数")
    return out


def _call(name: str, args: Dict[str, Any]) -> Dict[str, Any]:
    try:
        result = run_tool(TOOLS, name, _coerce(name, args))
    except ToolError as exc:
        return {"content": [{"type": "text", "text": str(exc)}], "isError": True}
    text = result.summary
    if result.payload:
        text += "\n" + json.dumps(result.payload, ensure_ascii=False, indent=2)
    return {"content": [{"type": "text", "text": text}], "isError": False}


def handle(message: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """One request in, one response out. None means notification, no reply."""
    method = message.get("method")
    msg_id = message.get("id")
    if msg_id is None:  # notifications/initialized and friends
        return None

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": SERVER_INFO,
            },
        }
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {"tools": _tool_list()}}
    if method == "tools/call":
        params = message.get("params") or {}
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": _call(params.get("name", ""), params.get("arguments") or {}),
        }
    if method == "ping":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {}}
    return {
        "jsonrpc": "2.0",
        "id": msg_id,
        "error": {"code": -32601, "message": f"unknown method: {method}"},
    }


def main() -> None:
    # stdout is the protocol channel: nothing else may write to it.
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError:
            reply = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": "parse error"},
            }
        else:
            reply = handle(message)
        if reply is not None:
            sys.stdout.write(json.dumps(reply, ensure_ascii=False) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
