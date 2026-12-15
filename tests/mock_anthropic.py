"""Scripted Anthropic Messages API (streaming) for end-to-end tests.

Turn 1 (no tool_result yet): call tp_search_symbols, then tp_get_symbol.
Turn 2: answer with text that mentions a qualified name.

A question with SLOW in it gets a long answer streamed slowly, to be stopped midway.

A question with TICKET in it uses the user's connector (tests/fake_connector.py): it calls
``tool_search`` while the connector's tools aren't declared yet (pi defers them), then both of
them, then answers.

When a submit tool is declared (the AI layer), the only turn calls it with
``SUBMIT[<bare tool name>]`` (or, for a list, its n-th entry on the turn after
n tool results, to script an invalid answer followed by a corrected one). Tool names are matched by suffix, since Claude Code
prefixes MCP tools (``mcp__trigpoint__tp_grep``). Requests without Trigpoint's
tools (an agent's own side requests) get a short text answer.
"""
import json
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

LOG: list[dict] = []
ALL: list[dict] = []  # every request, Trigpoint's tools or not
HEADERS: list[dict] = []  # request headers, alongside LOG
SUBMIT: dict[str, dict] = {}

def sse(event, data):
    return f"event: {event}\ndata: {json.dumps(data)}\n\n".encode()

class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if not self.path.split("?")[0].endswith("/v1/messages"):
            self.send_response(404)
            self.end_headers()
            return
        declared = [t.get("name", "") for t in body.get("tools") or []]
        # tools a tool search added mid-conversation (pi), as system messages
        declared += [c["tool"]["definition"]["name"] for m in body["messages"]
                     if m["role"] == "system" and isinstance(m.get("content"), list)
                     for c in m["content"] if c.get("type") == "tool_addition"]

        def named(bare):
            return next((d for d in declared if d == bare or d.endswith("__" + bare)), None)

        ALL.append(body)
        ours = [d for d in declared if "tp_" in d]
        if ours:
            LOG.append(body)
            HEADERS.append({k.lower(): v for k, v in self.headers.items()})
        n_results = sum(1 for m in body["messages"] if m["role"] == "user" and isinstance(m["content"], list)
                        and any(c.get("type") == "tool_result" for c in m["content"]))
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        w = self.wfile.write
        msg = {"id": "msg_1", "type": "message", "role": "assistant", "model": body["model"], "content": [],
               "stop_reason": None, "stop_sequence": None, "usage": {"input_tokens": 10, "output_tokens": 1}}
        w(sse("message_start", {"type": "message_start", "message": msg}))
        asked = [m for m in body["messages"] if m["role"] == "user"][-1:]  # Claude Code may add others after it
        if "SLOW" in json.dumps(asked):  # a long answer, still streaming when it is stopped
            w(sse("content_block_start", {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}}))
            try:
                for i in range(80):
                    w(sse("content_block_delta", {"type": "content_block_delta", "index": 0,
                                                  "delta": {"type": "text_delta", "text": f"part{i} "}}))
                    self.wfile.flush()
                    time.sleep(0.25)
            except OSError:
                return  # the client hung up: it was stopped
            w(sse("content_block_stop", {"type": "content_block_stop", "index": 0}))
            w(sse("message_delta", {"type": "message_delta", "delta": {"stop_reason": "end_turn", "stop_sequence": None},
                                    "usage": {"output_tokens": 20}}))
            w(sse("message_stop", {"type": "message_stop"}))
            return
        submit = next((b for b in SUBMIT if named(b)), None)
        results = json.dumps([c for m in body["messages"] if m["role"] == "user" and isinstance(m["content"], list)
                              for c in m["content"] if c.get("type") == "tool_result"])
        if not ours:
            calls = None
        elif "TICKET" in json.dumps(body["messages"]):  # asked in this conversation
            if "TICKET-RESULT" in results:
                calls = None
            elif named("read_ticket"):
                calls = [(named("read_ticket"), {"key": "PAY-1"}), (named("create_ticket"), {"key": "PAY-2"})]
            elif named("tool_search") and n_results == 0:
                calls = [(named("tool_search"), {"query": "ticket"})]
            else:
                calls = None
        elif submit:
            answers = SUBMIT[submit] if isinstance(SUBMIT[submit], list) else [SUBMIT[submit]]
            calls = [(named(submit), answers[min(n_results, len(answers) - 1)])]  # one attempt per turn
        elif n_results == 0:
            calls = [(named("tp_search_symbols"), {"query": "charge"}),
                     (named("tp_get_symbol"), {"qualname": "shop.payments.gateway.charge"})]
        else:
            calls = None
        if calls:
            for i, (name, args) in enumerate(calls):
                w(sse("content_block_start", {"type": "content_block_start", "index": i,
                      "content_block": {"type": "tool_use", "id": f"toolu_{i}", "name": name, "input": {}}}))
                w(sse("content_block_delta", {"type": "content_block_delta", "index": i,
                      "delta": {"type": "input_json_delta", "partial_json": json.dumps(args)}}))
                w(sse("content_block_stop", {"type": "content_block_stop", "index": i}))
            stop = "tool_use"
        else:
            chunks = ["`shop.payments.gateway.charge` 先算总价，", "再调用 `shop.payments.fees.compute`（已解析）。"] \
                if ours else ["ok"]
            if ours and "TICKET-RESULT" in results:
                chunks = ["TICKET-ANSWER"]
            w(sse("content_block_start", {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}}))
            for chunk in chunks:
                w(sse("content_block_delta", {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": chunk}}))
            w(sse("content_block_stop", {"type": "content_block_stop", "index": 0}))
            stop = "end_turn"
        w(sse("message_delta", {"type": "message_delta", "delta": {"stop_reason": stop, "stop_sequence": None},
                                "usage": {"output_tokens": 20}}))
        w(sse("message_stop", {"type": "message_stop"}))

def serve() -> ThreadingHTTPServer:
    """Start on a free port in a background thread; returns the server."""
    import threading
    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv
