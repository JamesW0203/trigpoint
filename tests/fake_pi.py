"""Stand-in for `pi --mode rpc`: speaks the JSONL protocol with scripted events.

A prompt mentioning "fail" ends in a model error. When a submit tool
(``tp_submit_*``) is among ``--tools``, the fake answers by calling it, the way
pi 1.7 does: ``tool_execution_start``, then ``tool_execution_end`` (an error when
the arguments don't fit the schema, which pi checks before running the tool),
and a valid call ends the run (the tool returns ``terminate``). "retry" in the
prompt makes the first answer invalid; "garbage" makes every answer invalid.

Also answers ``--version`` (FAKE_PI_VERSION) and ``auth check`` (ready when
FAKE_PI_AUTH=1, as if the user had logged in to pi). ``get_state`` reports the
``--model`` it was given, else FAKE_PI_MODEL, else none ("unknown"), as pi does.
"""
import json
import os
import sys
import time

out = sys.stdout.buffer
argv = sys.argv[1:]
tools = argv[argv.index("--tools") + 1].split(",") if "--tools" in argv else []
submit = next((t for t in tools if t.startswith("tp_submit_")), None)
LOG = __import__("os").environ.get("FAKE_PI_LOG")
MODEL = argv[argv.index("--model") + 1] if "--model" in argv else os.environ.get("FAKE_PI_MODEL", "unknown/unknown")


def emit(rec):
    out.write(json.dumps(rec, ensure_ascii=False).encode() + b"\n")
    out.flush()


def log(rec):
    if LOG:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")


if "--version" in argv:
    print(os.environ.get("FAKE_PI_VERSION", "1.7.0"))
    sys.exit(0)
if argv[:2] == ["auth", "check"] or argv[2:4] == ["auth", "check"]:  # maybe after --agent-dir X
    log({"type": "auth", "argv": argv, "agent_dir": os.environ.get("PI_CODING_AGENT_DIR")})
    ready = os.environ.get("FAKE_PI_AUTH") == "1"
    print(json.dumps({"status": "ready" if ready else "not_ready"}))
    sys.exit(0 if ready else 1)
PROBE = "--extension" not in argv  # Trigpoint asking pi which model it will use
log({"type": "probe" if PROBE else "start", "argv": argv,
     "agent_dir": os.environ.get("PI_CODING_AGENT_DIR")})
if PROBE and os.environ.get("FAKE_PI_SLOW_PROBE"):
    time.sleep(float(os.environ["FAKE_PI_SLOW_PROBE"]))
usage = {"input": 100, "output": 20, "cacheRead": 5, "cacheWrite": 0, "cost": {"total": 0.0012}}  # as pi reports it
for raw in sys.stdin.buffer:
    cmd = json.loads(raw)
    t, cid = cmd["type"], cmd.get("id")
    if not PROBE:
        log({"type": t, "message": cmd.get("message")})
    if t == "get_state" and os.environ.get("FAKE_PI_SLOW_START"):
        time.sleep(float(os.environ["FAKE_PI_SLOW_START"]))  # pi still booting
    if t == "prompt":
        emit({"id": cid, "type": "response", "command": "prompt", "success": True, "data": {"disposition": "started"}})
        emit({"type": "agent_start"})
        if "hang" in cmd["message"]:
            continue  # a slow model: settles only when aborted
        if "fail" in cmd["message"]:
            emit({"type": "message_end", "message": {"role": "assistant", "stopReason": "error",
                                                     "errorMessage": "401 invalid x-api-key"}})
            emit({"type": "agent_settled", "aborted": False})
        elif submit:
            good = {"summary": "Does things.", "symbols": [], "calls": [], "links": []} \
                if submit == "tp_submit_module" else {"groups": []}
            bad = {"summary": "Does thi"}  # e.g. cut off by the token limit
            attempts = [bad] * 5 if "garbage" in cmd["message"] else [bad, good] if "retry" in cmd["message"] else [good]
            for n, args in enumerate(attempts):
                emit({"type": "message_end", "message": {"role": "assistant", "provider": "anthropic",
                                                         "model": "claude-haiku-5-5",
                                                         "usage": usage, "stopReason": "toolUse"}})
                emit({"type": "tool_execution_start", "toolCallId": f"s{n}", "toolName": submit, "args": args})
                ok = args is good
                emit({"type": "tool_execution_end", "toolCallId": f"s{n}", "toolName": submit, "isError": not ok,
                      "result": {"content": [{"type": "text", "text": "Received." if ok else "Validation failed"}],
                                 "details": {"answer": args} if ok else None}})
                if ok:
                    break
            emit({"type": "agent_settled", "aborted": False})
        else:
            emit({"type": "tool_execution_start", "toolCallId": "c1", "toolName": "tp_grep", "args": {"pattern": "x"}})
            for d in ["答案是 ", "`shop.api.checkout`"]:
                emit({"type": "message_update", "assistantMessageEvent": {"type": "text_delta", "contentIndex": 0, "delta": d}})
            emit({"type": "message_end", "message": {"role": "assistant", "usage": usage, "stopReason": "stop"}})
            emit({"type": "agent_settled", "aborted": False})
    else:
        provider, _, mid = MODEL.partition("/")
        data = {"model": {"provider": provider, "id": mid}} if t == "get_state" else {}
        if t == "get_available_models":  # what the user's pi has set up
            data = {"models": [{"provider": "zai", "id": "glm-5.4", "name": "GLM-5.4", "reasoning": True},
                               {"provider": "openai", "id": "gpt-6", "name": "GPT-6", "reasoning": True,
                                "thinkingLevelMap": {"xhigh": "xhigh", "off": None}},
                               {"provider": "local", "id": "tiny", "name": "Tiny", "reasoning": False}]}
        emit({"id": cid, "type": "response", "command": t, "success": True, "data": data})
        if t == "abort":
            emit({"type": "agent_settled", "aborted": True})
