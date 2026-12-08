"""Scripted Anthropic Messages API (streaming) for end-to-end tests.

Turn 1 (no tool_result yet): call tp_search_symbols, then tp_get_symbol.
Turn 2: answer with text that mentions a qualified name.
"""
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

LOG: list[dict] = []

def sse(event, data):
    return f"event: {event}\ndata: {json.dumps(data)}\n\n".encode()

class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        LOG.append(body)
        n_results = sum(1 for m in body["messages"] if m["role"] == "user" and isinstance(m["content"], list)
                        and any(c.get("type") == "tool_result" for c in m["content"]))
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        w = self.wfile.write
        msg = {"id": "msg_1", "type": "message", "role": "assistant", "model": body["model"], "content": [],
               "stop_reason": None, "stop_sequence": None, "usage": {"input_tokens": 10, "output_tokens": 1}}
        w(sse("message_start", {"type": "message_start", "message": msg}))
        if n_results == 0:
            calls = [("tp_search_symbols", {"query": "charge"}), ("tp_get_symbol", {"qualname": "shop/payments/gateway.py::charge"})]
            for i, (name, args) in enumerate(calls):
                w(sse("content_block_start", {"type": "content_block_start", "index": i,
                      "content_block": {"type": "tool_use", "id": f"toolu_{i}", "name": name, "input": {}}}))
                w(sse("content_block_delta", {"type": "content_block_delta", "index": i,
                      "delta": {"type": "input_json_delta", "partial_json": json.dumps(args)}}))
                w(sse("content_block_stop", {"type": "content_block_stop", "index": i}))
            stop = "tool_use"
        else:
            w(sse("content_block_start", {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}}))
            for chunk in ["`shop/payments/gateway.py::charge` 先算总价，", "再调用 `shop/payments/fees.py::compute`（已解析）。"]:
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
