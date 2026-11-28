"""Stand-in for `pi --mode rpc`: speaks the JSONL protocol with scripted events.

A prompt mentioning "fail" ends in a model error. When a submit tool
(``tp_submit_*``) is among ``--tools``, the fake answers by calling it, then waits
for Trigpoint's ``abort``, the way the real pi would sit in its next turn.
"""
import json
import sys

out = sys.stdout.buffer
argv = sys.argv[1:]
tools = argv[argv.index("--tools") + 1].split(",") if "--tools" in argv else []
submit = next((t for t in tools if t.startswith("tp_submit_")), None)
LOG = __import__("os").environ.get("FAKE_PI_LOG")


def emit(rec):
    out.write(json.dumps(rec, ensure_ascii=False).encode() + b"\n")
    out.flush()


def log(rec):
    if LOG:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")


usage = {"input": 100, "output": 20, "cacheRead": 5, "cacheWrite": 0, "cost": {"total": 0.0012}}
waiting_abort = False
for raw in sys.stdin.buffer:
    cmd = json.loads(raw)
    t, cid = cmd["type"], cmd.get("id")
    log({"type": t, "message": cmd.get("message")})
    if t == "prompt":
        emit({"id": cid, "type": "response", "command": "prompt", "success": True, "data": {"disposition": "started"}})
        emit({"type": "agent_start"})
        if "fail" in cmd["message"]:
            emit({"type": "message_end", "message": {"role": "assistant", "stopReason": "error",
                                                     "errorMessage": "401 invalid x-api-key"}})
            emit({"type": "agent_settled", "aborted": False})
        elif submit:
            args = {"summary": "Does things.", "symbols": [], "links": []} if submit == "tp_submit_module" \
                else {"groups": []}
            emit({"type": "message_end", "message": {"role": "assistant", "model": "claude-haiku-5-5",
                                                     "usage": usage, "stopReason": "toolUse"}})
            emit({"type": "tool_execution_start", "toolCallId": "s1", "toolName": submit, "args": args})
            waiting_abort = True
        else:
            emit({"type": "tool_execution_start", "toolCallId": "c1", "toolName": "tp_grep", "args": {"pattern": "x"}})
            for d in ["答案是 ", "`shop.api.checkout`"]:
                emit({"type": "message_update", "assistantMessageEvent": {"type": "text_delta", "contentIndex": 0, "delta": d}})
            emit({"type": "message_end", "message": {"role": "assistant", "usage": usage, "stopReason": "stop"}})
            emit({"type": "agent_settled", "aborted": False})
    else:
        emit({"id": cid, "type": "response", "command": t, "success": True, "data": {}})
        if t == "abort" and waiting_abort:
            waiting_abort = False
            emit({"type": "agent_settled", "aborted": True})
