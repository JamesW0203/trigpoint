"""Trigpoint's tools as a stdio MCP server, for agent backends that speak MCP (Claude Code).

Started by the backend with ``python -m trigpoint.mcp_server``. Same contract as
the pi extension: specs from ``TRIGPOINT_TOOL_SPECS``; read tools forward to the
local Trigpoint server (``TRIGPOINT_URL`` / ``TRIGPOINT_TOKEN``); submit tools
check their arguments against the schema (an invalid answer is a tool error the
model sees and can correct) and otherwise only acknowledge, since Trigpoint
reads the arguments from the agent's event stream; the approval tool answers
Claude Code's permission prompts (:func:`trigpoint.agent_tools.approve`). Newline-delimited JSON-RPC 2.0 on stdin/stdout, no dependencies.
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request

from trigpoint import __version__
from trigpoint.agent_tools import approve, validate

PROTOCOL = "2025-06-18"
HOLD_ACCEPTED = 10.0  # seconds; longer than the backend's SIGTERM→SIGKILL grace (claude_code.KILL_AFTER)


def _load_specs() -> list[dict]:
    path = os.environ.get("TRIGPOINT_TOOL_SPECS")
    if not path:
        return []
    with open(path, encoding="utf-8") as f:
        return json.load(f)


# Straight to the local Trigpoint server: never through an http_proxy from the environment.
_DIRECT = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _call_read_tool(name: str, args: dict) -> tuple[str, bool]:
    base = os.environ.get("TRIGPOINT_URL")
    if not base:
        return "TRIGPOINT_URL is not set; start the agent through trigpoint", True
    req = urllib.request.Request(f"{base}/api/agent/tool/{name}", data=json.dumps(args).encode(), method="POST",
                                 headers={"Content-Type": "application/json",
                                          "X-Trigpoint-Token": os.environ.get("TRIGPOINT_TOKEN", "")})
    try:
        with _DIRECT.open(req, timeout=120) as r:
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
        result = {"tools": [{"name": s["name"], "description": s["description"], "inputSchema": s["parameters"],
                            # nothing they do changes anything: Codex runs read-only tools without asking
                            "annotations": {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False}}
                            for s in specs.values()]}
    elif method == "tools/call":
        params = req.get("params") or {}
        spec = specs.get(params.get("name"))
        if spec is None:
            return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32602, "message": f"unknown tool {params.get('name')}"}}
        if spec.get("kind") == "approval":
            args = params.get("arguments") or {}
            text, err = json.dumps(approve(args.get("tool_name"), args.get("input"))), False
        elif spec.get("kind") == "submit":
            problems = validate(spec["parameters"], params.get("arguments") or {})
            text, err = ("Received.", False) if not problems else (
                "Invalid answer, call the tool again with a corrected one: " + "; ".join(problems[:10]), True)
        else:
            text, err = _call_read_tool(spec["name"], params.get("arguments") or {})
        result = {"content": [{"type": "text", "text": text}], "isError": err}
    else:
        return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": f"method not found: {method}"}}
    return {"jsonrpc": "2.0", "id": rid, "result": result}


def _accepted_submit(req: dict, resp: dict, specs: dict[str, dict]) -> bool:
    spec = specs.get((req.get("params") or {}).get("name")) if req.get("method") == "tools/call" else None
    return bool(spec and spec.get("kind") == "submit" and resp.get("result", {}).get("isError") is False)


def main() -> None:
    # MCP stdio is UTF-8 whatever the locale (source code is full of non-ASCII text)
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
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
        if resp is not None and _accepted_submit(req, resp, specs):
            # Trigpoint stops the agent as soon as it sees a valid answer; hold the reply a moment so
            # the agent can't start (and bill) another turn first. It ends this process with it.
            time.sleep(HOLD_ACCEPTED)
        if resp is not None:
            try:
                out.write(json.dumps(resp, ensure_ascii=False) + "\n")
                out.flush()
            except OSError:  # the agent is gone (Trigpoint ended it after the answer): so are we
                return


if __name__ == "__main__":
    main()
