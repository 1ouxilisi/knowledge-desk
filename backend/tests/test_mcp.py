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
    assert names == [
        "search_knowledge", "doc_stats", "list_sources", "calc", "list_notes", "list_tasks",
    ]

    calc = next(t for t in listing["result"]["tools"] if t["name"] == "calc")
    assert calc["inputSchema"]["type"] == "object"
    assert "expression" in calc["inputSchema"]["properties"]
    notes = next(t for t in listing["result"]["tools"] if t["name"] == "list_notes")
    assert notes["inputSchema"]["properties"]["limit"]["type"] == "integer"
    assert "query" in notes["inputSchema"]["properties"]
    assert "required" not in notes["inputSchema"]
    tasks = next(t for t in listing["result"]["tools"] if t["name"] == "list_tasks")
    assert tasks["inputSchema"]["properties"]["limit"]["type"] == "integer"
    assert set(tasks["inputSchema"]["properties"]) == {"limit", "status", "query"}
    assert "required" not in tasks["inputSchema"]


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


def test_list_notes_tool_via_protocol_and_in_process() -> None:
    reply = _run(
        [
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "list_notes", "arguments": {"limit": 5}},
            }
        ]
    )[0]
    assert reply["result"]["isError"] is False
    text = reply["result"]["content"][0]["text"]
    assert "条笔记" in text
    assert '"items"' in text

    from app import mcp_server, main

    task = main.AGENT_TASKS.create(
        main.store,
        "记一条笔记：MCP 只读笔记验证",
        workspace_id=main._default_workspace_id,
    )
    assert task["status"] == "awaiting_approval"
    assert main.AGENT_TASKS.approve(task["task_id"], main.store, approved=True)[
        "status"
    ] == "completed"
    handled = mcp_server.handle({
        "jsonrpc": "2.0",
        "id": 2,
        "method": "tools/call",
        "params": {"name": "list_notes", "arguments": {"limit": 20}},
    })
    content = handled["result"]["content"][0]["text"]
    assert handled["result"]["isError"] is False
    assert "MCP 只读笔记验证" in content


def test_list_notes_query_filters_and_limits() -> None:
    from app import mcp_server, main

    for message in ("记一条笔记：MCP 检索 唯一目标", "记一条笔记：MCP 检索 另一个"):
        task = main.AGENT_TASKS.create(
            main.store, message, workspace_id=main._default_workspace_id
        )
        assert main.AGENT_TASKS.approve(task["task_id"], main.store, approved=True)[
            "status"
        ] == "completed"
    handled = mcp_server.handle({
        "jsonrpc": "2.0",
        "id": 3,
        "method": "tools/call",
        "params": {"name": "list_notes", "arguments": {"query": "唯一目标", "limit": 5}},
    })
    assert handled["result"]["isError"] is False
    content = handled["result"]["content"][0]["text"]
    assert "匹配 1 条笔记" in content
    assert "唯一目标" in content and "另一个" not in content


def test_list_tasks_tool_filters_status_and_query() -> None:
    from app import mcp_server, main

    marker = f"MCP任务列表{__import__('time').time_ns()}"
    done = main.AGENT_TASKS.create(
        main.store, f"记一条笔记：{marker} 已完成", workspace_id=main._default_workspace_id
    )
    main.AGENT_TASKS.approve(done["task_id"], main.store, approved=True)
    pending = main.AGENT_TASKS.create(
        main.store, f"记一条笔记：{marker} 待审批", workspace_id=main._default_workspace_id
    )
    handled = mcp_server.handle({
        "jsonrpc": "2.0",
        "id": 4,
        "method": "tools/call",
        "params": {
            "name": "list_tasks",
            "arguments": {"query": marker, "status": "awaiting_approval", "limit": 5},
        },
    })
    assert handled["result"]["isError"] is False
    content = handled["result"]["content"][0]["text"]
    assert "共 1 个任务" in content
    assert pending["task_id"] in content
    assert done["task_id"] not in content
    bad = mcp_server.handle({
        "jsonrpc": "2.0",
        "id": 5,
        "method": "tools/call",
        "params": {"name": "list_tasks", "arguments": {"status": "bogus"}},
    })
    assert bad["result"]["isError"] is True
    assert "status" in bad["result"]["content"][0]["text"]
