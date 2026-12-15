"""A user's own MCP server (a "connector", like an issue tracker) for end-to-end tests.

Two tools: ``read_ticket``, marked read-only, and ``create_ticket``, which changes things and isn't.
Each call is appended to the file in ``FAKE_CONNECTOR_LOG``. Newline-delimited JSON-RPC on stdio.
"""
import json
import os
import sys

TOOLS = [
    {"name": "read_ticket", "description": "Read an issue-tracker ticket by its key",
     "inputSchema": {"type": "object", "properties": {"key": {"type": "string"}}},
     "annotations": {"readOnlyHint": True}},
    {"name": "create_ticket", "description": "Create an issue-tracker ticket",
     "inputSchema": {"type": "object", "properties": {"key": {"type": "string"}}},
     "annotations": {"readOnlyHint": False, "destructiveHint": False}},
]

for line in sys.stdin:
    try:
        req = json.loads(line)
    except ValueError:
        continue
    if req.get("id") is None:
        continue
    method = req.get("method")
    if method == "initialize":
        result = {"protocolVersion": (req.get("params") or {}).get("protocolVersion") or "2025-06-18",
                  "capabilities": {"tools": {}}, "serverInfo": {"name": "fake-tracker", "version": "1"}}
    elif method == "tools/list":
        result = {"tools": TOOLS}
    elif method == "tools/call":
        name = req["params"]["name"]
        with open(os.environ["FAKE_CONNECTOR_LOG"], "a", encoding="utf-8") as f:
            f.write(name + "\n")
        result = {"content": [{"type": "text", "text": f"TICKET-RESULT from {name}"}]}
    else:
        result = {}
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": req["id"], "result": result}) + "\n")
    sys.stdout.flush()
