"""Trigpoint's tools as a stdio MCP server, for agent backends that speak MCP (Claude Code).

Started by the backend with ``python -m trigpoint.mcp_server``. Same contract as
the pi extension: specs from ``TRIGPOINT_TOOL_SPECS``; read tools forward to the
local Trigpoint server (``TRIGPOINT_URL`` / ``TRIGPOINT_TOKEN``); submit tools
only acknowledge, since Trigpoint reads their arguments from the agent's event
stream. Newline-delimited JSON-RPC 2.0 on stdin/stdout, no dependencies.
"""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request

from trigpoint import __version__

PROTOCOL = "2025-06-18"


def _load_specs() -> list[dict]:
    path = os.environ.get("TRIGPOINT_TOOL_SPECS")
    if not path:
        return []
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _call_read_tool(name: str, args: dict) -> tuple[str, bool]:
    base = os.environ.get("TRIGPOINT_URL")
    if not base:
        return "TRIGPOINT_URL is not set; start the agent through trigpoint", True
    req = urllib.request.Request(f"{base}/api/agent/tool/{name}", data=json.dumps(args).encode(), method="POST",
                                 headers={"Content-Type": "application/json",
                                          "X-Trigpoint-Token": os.environ.get("TRIGPOINT_TOKEN", "")})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return r.read().decode("utf-8", "replace"), False
    except urllib.error.HTTPError as e:
        return f"trigpoint {e.code}: {e.read().decode('utf-8', 'replace')}", True
    except OSError as e:
        return f"trigpoint unreachable: {e}", True


def handle(req: dict, specs: dict[str, dict]) -> dict | None:
    method, rid = req.get("method"), req.get("id")
    if rid is None:
        return None  # a notification (e.g. notifications/initialized)
    if method == "initialize":
        version = (req.get("params") or {}).get("protocolVersion") or PROTOCOL
        result = {"protocolVersion": version, "capabilities": {"tools": {}},
                  "serverInfo": {"name": "trigpoint", "version": __version__}}
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": [{"name": s["name"], "description": s["description"], "inputSchema": s["parameters"]}
                            for s in specs.values()]}
    elif method == "tools/call":
        params = req.get("params") or {}
        spec = specs.get(params.get("name"))
        if spec is None:
            return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32602, "message": f"unknown tool {params.get('name')}"}}
        if spec.get("kind") == "submit":
            text, err = "Received.", False
        else:
            text, err = _call_read_tool(spec["name"], params.get("arguments") or {})
        result = {"content": [{"type": "text", "text": text}], "isError": err}
    else:
        return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": f"method not found: {method}"}}
    return {"jsonrpc": "2.0", "id": rid, "result": result}


def main() -> None:
    specs = {s["name"]: s for s in _load_specs()}
    out = sys.stdout
    for raw in sys.stdin:
        raw = raw.strip()
        if not raw:
            continue
        try:
            req = json.loads(raw)
        except ValueError:
            continue
        resp = handle(req, specs)
        if resp is not None:
            out.write(json.dumps(resp, ensure_ascii=False) + "\n")
            out.flush()


if __name__ == "__main__":
    main()
