"""Stand-in for `claude -p --input-format stream-json --output-format stream-json`.

Starts the MCP server from ``--mcp-config`` the way Claude Code would and lists
its tools (logged to ``FAKE_CLAUDE_LOG`` with the argv). A message mentioning
"fail" ends in an auth error. With a submit tool on offer, it calls it (first
with an invalid answer if the message says "retry"), passes the MCP server's
verdict on as a tool result, and waits to be stopped. "flow" in the message calls
``tp_show_flow`` (first with an unknown id) through the MCP server; otherwise it
calls ``tp_grep`` and answers in two text chunks.
"""
import json
import os
import subprocess
import sys

argv = sys.argv[1:]
out = sys.stdout


def emit(rec):
    out.write(json.dumps(rec, ensure_ascii=False) + "\n")
    out.flush()


def opt(name):
    return argv[argv.index(name) + 1] if name in argv else None


with open(opt("--mcp-config"), encoding="utf-8") as f:  # a file: the token stays off the command line
    server = json.load(f)["mcpServers"]["trigpoint"]
mcp = subprocess.Popen([server["command"], *server["args"]], env={**os.environ, **server["env"]},
                       stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)


def rpc(i, method, params=None):
    mcp.stdin.write(json.dumps({"jsonrpc": "2.0", "id": i, "method": method, "params": params or {}}) + "\n")
    mcp.stdin.flush()
    return json.loads(mcp.stdout.readline())


rpc(1, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "fake"}})
tools = [t["name"] for t in rpc(2, "tools/list")["result"]["tools"]]
if os.environ.get("FAKE_CLAUDE_LOG"):
    with open(os.environ["FAKE_CLAUDE_LOG"], "a", encoding="utf-8") as f:
        f.write(json.dumps({"argv": argv, "tools": tools, "cwd": os.getcwd(),
                            "env": {k: v for k, v in os.environ.items()
                                    if k.startswith(("CLAUDE_CODE_DISABLE", "CLAUDE_CODE_ADDITIONAL"))}}) + "\n")
submit = next((t for t in tools if t.startswith("tp_submit_")), None)
model = opt("--model") or "claude-sonnet-5-5"  # Claude Code's own default unless told
emit({"type": "system", "subtype": "init", "tools": [f"mcp__trigpoint__{t}" for t in tools], "model": model})
usage = {"input_tokens": 90, "output_tokens": 30, "cache_read_input_tokens": 10, "cache_creation_input_tokens": 0}

busy = False  # a turn that is still going (a slow model, or one waiting after its submit)
for line in sys.stdin:
    rec = json.loads(line)
    if rec.get("type") == "control_request":  # Trigpoint's stop: Claude Code's interrupt
        emit({"type": "control_response", "response": {"subtype": "success", "request_id": rec["request_id"]}})
        if busy and "IGNORE_INTERRUPT" not in os.environ:
            emit({"type": "user", "message": {"role": "user", "content": [
                {"type": "text", "text": "[Request interrupted by user]"}]}})
            emit({"type": "result", "subtype": "error_during_execution", "is_error": True, "usage": {}})
            busy = False
        continue
    msg = rec["message"]["content"]
    if os.environ.get("FAKE_CLAUDE_LOG"):
        with open(os.environ["FAKE_CLAUDE_LOG"] + ".prompts", "a", encoding="utf-8") as f:
            f.write(json.dumps(msg, ensure_ascii=False) + "\n")
    if "hang" in msg:
        busy = True
        continue  # a slow model: Trigpoint has to stop it
    if "fail" in msg:
        emit({"type": "result", "subtype": "success", "is_error": True,
              "result": "Invalid API key · Please run /login", "usage": {}, "total_cost_usd": 0})
        continue
    if submit:
        good = {"summary": "Does things.", "symbols": [], "calls": [], "links": []} \
            if submit == "tp_submit_module" else {"groups": []}
        bad = {"summary": "Does thi"}
        attempts = [bad] * 4 if "garbage" in msg else [bad, good] if "retry" in msg else [good]
        for n, args in enumerate(attempts):
            # as with --include-partial-messages: the final output count comes after the tool call
            emit({"type": "stream_event", "event": {"type": "message_start", "message": {
                "id": f"m{n}", "model": model, "usage": {**usage, "output_tokens": 1}}}})
            emit({"type": "assistant", "message": {"id": f"m{n}", "model": model,
                                                   "usage": {**usage, "output_tokens": 1}, "content": [
                {"type": "tool_use", "id": f"t{n}", "name": f"mcp__trigpoint__{submit}", "input": args}]}})
            emit({"type": "stream_event", "event": {"type": "message_delta", "usage": {"output_tokens": 30}}})
            res = rpc(3 + n, "tools/call", {"name": submit, "arguments": args})["result"]
            emit({"type": "user", "message": {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": f"t{n}", "is_error": res["isError"], "content": res["content"]}]}})
        busy = True
        continue  # a real Claude Code would go on to its next turn; Trigpoint stops it first
    if "flow" in msg and "tp_show_flow" in tools:  # shows a flow card (first with a wrong id), then answers
        steps = [{"id": "shop.api.checkout", "note": "收到购物车，建订单"},
                 {"id": "shop.payments.gateway.charge", "note": "算金额并扣款"},
                 {"id": "shop.payments.fees.compute", "note": "加手续费"},
                 {"id": "shop.payments.gateway.record", "note": "记下支付结果"}]
        wrong = [dict(steps[0]), {"id": "shop.gateway.charge", "note": "x"}]
        for n, args in enumerate([{"title": "一次结账", "steps": wrong}, {"title": "一次结账", "steps": steps}]):
            emit({"type": "assistant", "message": {"id": f"f{n}", "model": model, "usage": usage, "content": [
                {"type": "tool_use", "id": f"f{n}", "name": "mcp__trigpoint__tp_show_flow", "input": args}]}})
            res = rpc(10 + n, "tools/call", {"name": "tp_show_flow", "arguments": args})["result"]
            emit({"type": "user", "message": {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": f"f{n}", "is_error": res["isError"], "content": res["content"]}]}})
        text = os.environ.get("FAKE_CLAUDE_FLOW_TEXT", "关键在 `shop.payments.gateway.charge`。")
        emit({"type": "stream_event", "event": {"type": "content_block_delta", "index": 0,
                                                "delta": {"type": "text_delta", "text": text}}})
        emit({"type": "result", "subtype": "success", "is_error": False, "result": text, "usage": usage})
        continue
    emit({"type": "assistant", "message": {"id": "m1", "model": model, "usage": usage, "content": [
        {"type": "tool_use", "id": "t1", "name": "mcp__trigpoint__tp_grep", "input": {"pattern": "x"}}]}})
    for d in ["答案是 ", "`shop.api.checkout`"]:
        emit({"type": "stream_event", "event": {"type": "content_block_delta", "index": 0,
                                                "delta": {"type": "text_delta", "text": d}}})
    emit({"type": "result", "subtype": "success", "is_error": False, "result": "答案是 `shop.api.checkout`",
          "usage": usage, "total_cost_usd": 0.0021})
