"""Scripted OpenAI Responses API (streaming) for end-to-end tests through Codex.

Codex offers tools two ways, depending on the model's metadata: as plain function tools (a model it
doesn't know), or, for its current models, in "code mode": one ``exec`` tool that runs JavaScript in
which every other tool, MCP ones included, is ``await tools.<name>(args)``. The script plays both.

Same script as :mod:`tests.mock_anthropic`: turn 1 (no tool output yet) calls tp_search_symbols,
then tp_get_symbol; turn 2 answers with text that mentions a qualified name. When a submit tool is
declared (the AI layer), the only turn calls it with ``SUBMIT[<bare tool name>]`` (a list scripts an
invalid answer followed by a corrected one). Tool names are matched by suffix, wherever Codex puts
MCP tools (``mcp__trigpoint__tp_grep``, or a ``trigpoint`` namespace). Requests without Trigpoint's
tools (Codex's own side requests, e.g. titles) get a short text answer.

A question with TICKET in it uses the user's connector (tests/fake_connector.py, configured as
``tracker``): turn 1 calls both of its tools, turn 2 answers.
"""
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

LOG: list[dict] = []
SUBMIT: dict[str, dict] = {}
CODE_MODE = False  # what the test expects Codex to use; the script follows what Codex offers


def offered(body: dict) -> list[dict]:
    """The tools of a request: top-level, and those sent as an ``additional_tools`` input item."""
    extra = [t for i in body.get("input") or [] if i.get("type") == "additional_tools" for t in i.get("tools") or []]
    return (body.get("tools") or []) + extra


def tool_names(body: dict) -> list[tuple[str, str | None]]:
    """(name, namespace) of every tool, including those nested in namespaces."""
    out = []
    for t in offered(body):
        if t.get("type") == "namespace":
            out += [(c.get("name", ""), t.get("name")) for c in t.get("tools") or []]
        elif t.get("name"):
            out.append((t["name"], None))
    return out


def sse(data):
    return f"event: {data['type']}\ndata: {json.dumps(data)}\n\n".encode()


class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass

    def do_GET(self):  # /models and the like: nothing to offer
        self.send_response(404)
        self.end_headers()

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if not self.path.split("?")[0].endswith("/responses"):
            self.send_response(404)
            self.end_headers()
            return
        declared = tool_names(body)
        if any(n == "exec" for n, _ in declared):
            return self.code_mode(body)

        def named(bare):
            return next(((n, ns) for n, ns in declared if n == bare or n.endswith("__" + bare)), None)

        ours = [d for d in declared if "tp_" in d[0]]
        if ours:
            LOG.append(body)
        n_results = sum(1 for i in body.get("input") or [] if i.get("type") == "function_call_output")
        submit = next((b for b in SUBMIT if named(b)), None)
        ticket = "TICKET" in json.dumps(body.get("input"))
        if not ours:
            calls = None
        elif ticket:
            calls = [(named("read_ticket"), {"key": "PAY-1"}), (named("create_ticket"), {"key": "PAY-2"})] \
                if n_results == 0 and named("read_ticket") else None
        elif submit:
            answers = SUBMIT[submit] if isinstance(SUBMIT[submit], list) else [SUBMIT[submit]]
            calls = [(named(submit), answers[min(n_results, len(answers) - 1)])]
        elif n_results == 0:
            calls = [(named("tp_search_symbols"), {"query": "charge"}),
                     (named("tp_get_symbol"), {"qualname": "shop.payments.gateway.charge"})]
        else:
            calls = None
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        w = self.wfile.write
        resp = {"id": "resp_1", "object": "response", "status": "in_progress", "model": body.get("model"), "output": []}
        w(sse({"type": "response.created", "response": resp}))
        items = []
        if calls:
            for i, ((name, ns), args) in enumerate(calls):
                item = {"type": "function_call", "id": f"fc_{i}", "call_id": f"call_{n_results}_{i}",
                        "name": name, "arguments": json.dumps(args), **({"namespace": ns} if ns else {})}
                w(sse({"type": "response.output_item.added", "output_index": i, "item": item}))
                w(sse({"type": "response.output_item.done", "output_index": i, "item": item}))
                items.append(item)
        else:
            text = "`shop.payments.gateway.charge` charges a card." if ours else "ok"
            if ours and "TICKET-RESULT" in json.dumps(body.get("input")):
                text = "TICKET-ANSWER"
            item = {"type": "message", "id": "msg_1", "role": "assistant", "status": "in_progress", "content": []}
            w(sse({"type": "response.output_item.added", "output_index": 0, "item": item}))
            for part in (text[:10], text[10:]):
                w(sse({"type": "response.output_text.delta", "item_id": "msg_1", "output_index": 0,
                       "content_index": 0, "delta": part}))
            item = {**item, "status": "completed", "content": [{"type": "output_text", "text": text, "annotations": []}]}
            w(sse({"type": "response.output_item.done", "output_index": 0, "item": item}))
            items.append(item)
        usage = {"input_tokens": 10, "input_tokens_details": {"cached_tokens": 0}, "output_tokens": 5,
                 "output_tokens_details": {"reasoning_tokens": 0}, "total_tokens": 15}
        w(sse({"type": "response.completed", "response": {**resp, "status": "completed", "output": items, "usage": usage}}))
        self.wfile.flush()


    def code_mode(self, body: dict):
        """Everything goes through ``exec``: our tools aren't even listed (Codex defers them)."""
        LOG.append(body)
        n_results = sum(1 for i in body.get("input") or [] if i.get("type") == "custom_tool_call_output")
        call = "tools.mcp__trigpoint__"
        # the script looks for the tools itself, as a model in code mode does (ALL_TOOLS)
        read = (f'text(JSON.stringify(await {call}tp_search_symbols({{query: "charge"}})));\n'
                f'text(JSON.stringify(await {call}tp_get_symbol({{qualname: "shop.payments.gateway.charge"}})));\n'
                'text("READ-DONE");')
        js = None
        done = [i for i in body.get("input") or [] if i.get("type") == "custom_tool_call_output"
                and "READ-DONE" in json.dumps(i.get("output"))]
        if "TICKET" in json.dumps(body.get("input")):  # the user's connector, found through ALL_TOOLS too
            read = ('text(JSON.stringify(ALL_TOOLS.filter(t => t.name.startsWith("mcp__tracker__")).map(t => t.name)));\n'
                    'text(JSON.stringify(await tools.mcp__tracker__read_ticket({key: "PAY-1"})));\n'
                    'text(JSON.stringify(await tools.mcp__tracker__create_ticket({key: "PAY-2"})));\n'
                    'text("READ-DONE");')
        if not done:
            js = read
            for tool, answers in SUBMIT.items():
                answers = answers if isinstance(answers, list) else [answers]
                args = json.dumps(answers[min(n_results, len(answers) - 1)])
                js = (f'if (ALL_TOOLS.some(t => t.name === "mcp__trigpoint__{tool}")) '
                      f'{{ text(JSON.stringify(await {call}{tool}({args}))); }} else {{ {read} }}')
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        w = self.wfile.write
        resp = {"id": "resp_1", "object": "response", "status": "in_progress", "model": body.get("model"), "output": []}
        w(sse({"type": "response.created", "response": resp}))
        if js:
            item = {"type": "custom_tool_call", "id": "ctc_1", "call_id": f"call_{n_results}", "name": "exec",
                    "input": js, "status": "completed"}
        else:
            text = "TICKET-ANSWER" if "TICKET-RESULT" in json.dumps(body.get("input")) \
                else "`shop.payments.gateway.charge` charges a card."
            item = {"type": "message", "id": "msg_1", "role": "assistant", "status": "completed",
                    "content": [{"type": "output_text", "text": text, "annotations": []}]}
        w(sse({"type": "response.output_item.added", "output_index": 0, "item": item}))
        if not js:
            w(sse({"type": "response.output_text.delta", "item_id": "msg_1", "output_index": 0, "content_index": 0,
                   "delta": item["content"][0]["text"]}))
        w(sse({"type": "response.output_item.done", "output_index": 0, "item": item}))
        usage = {"input_tokens": 10, "input_tokens_details": {"cached_tokens": 0}, "output_tokens": 5,
                 "output_tokens_details": {"reasoning_tokens": 0}, "total_tokens": 15}
        w(sse({"type": "response.completed", "response": {**resp, "status": "completed", "output": [item], "usage": usage}}))
        self.wfile.flush()


def serve() -> ThreadingHTTPServer:
    import threading

    server = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server
