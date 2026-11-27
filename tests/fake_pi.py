"""Stand-in for `pi --mode rpc`: speaks the JSONL protocol with scripted events."""
import json
import sys

out = sys.stdout.buffer


def emit(rec):
    out.write(json.dumps(rec, ensure_ascii=False).encode() + b"\n")
    out.flush()


for raw in sys.stdin.buffer:
    cmd = json.loads(raw)
    t, cid = cmd["type"], cmd.get("id")
    if t == "prompt":
        emit({"id": cid, "type": "response", "command": "prompt", "success": True, "data": {"disposition": "started"}})
        emit({"type": "agent_start"})
        emit({"type": "tool_execution_start", "toolCallId": "c1", "toolName": "tp_grep", "args": {"pattern": "x"}})
        if "fail" in cmd["message"]:
            emit({"type": "message_end", "message": {"role": "assistant", "stopReason": "error", "errorMessage": "401 invalid x-api-key"}})
        else:
            for d in ["答案是 ", "`shop.api.checkout`"]:
                emit({"type": "message_update", "assistantMessageEvent": {"type": "text_delta", "contentIndex": 0, "delta": d}})
        emit({"type": "agent_settled", "aborted": False})
    else:
        emit({"id": cid, "type": "response", "command": t, "success": True, "data": {}})
