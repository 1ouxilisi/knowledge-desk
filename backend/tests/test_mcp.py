"""MCP server over stdio: handshake, tool list, one real tool call.

The test speaks the protocol the way a client would — spawn the process, write
newline-delimited JSON, read the replies. No SDK on either side, which is the
point: the server must work with any MCP client, not only ours.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]


def _run(requests: list[dict]) -> list[dict]:
    payload = "\n".join(json.dumps(item, ensure_ascii=False) for item in requests) + "\n"
    proc = subprocess.run(
        [sys.executable, "-m", "app.mcp_server"],
        cwd=str(BACKEND),
        input=payload,
        capture_output=True,
        text=True,
        timeout=90,
    )
    assert proc.returncode == 0, proc.stderr[-800:]
    replies = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
    assert len(replies) == len(requests), (len(replies), len(requests), proc.stderr[-400:])
    return replies


def test_initialize_and_tool_list() -> None:
    init, listing = _run(
        [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        ]
    )

    assert init["result"]["protocolVersion"]
    assert init["result"]["serverInfo"]["name"] == "knowledge-desk"

    names = [tool["name"] for tool in listing["result"]["tools"]]
    assert names == ["search_knowledge", "doc_stats", "list_sources", "calc"]

    calc = next(t for t in listing["result"]["tools"] if t["name"] == "calc")
    assert calc["inputSchema"]["type"] == "object"
    assert "expression" in calc["inputSchema"]["properties"]


def test_tool_call_returns_text_and_payload() -> None:
    reply = _run(
        [
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "doc_stats", "arguments": {}},
            }
        ]
    )[0]

    assert reply["result"]["isError"] is False
    text = reply["result"]["content"][0]["text"]
    assert "篇文档" in text
    # The payload is appended after the one-line summary.
    assert '"documents"' in text


def test_unknown_method_is_a_protocol_error() -> None:
    reply = _run([{"jsonrpc": "2.0", "id": 9, "method": "tools/nope"}])[0]
    assert reply["error"]["code"] == -32601
