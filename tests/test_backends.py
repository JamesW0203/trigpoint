"""The agent backends (pi, Claude Code) behind one interface, with scripted stand-ins."""
import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from trigpoint import agent_tools, backends, config, mcp_server
from trigpoint.ai.llm import LLM, AuthError
from trigpoint.backends.claude_code import ClaudeCodeBackend
from trigpoint.backends.pi import PiBackend
from trigpoint.runtime import Runtime

HERE = Path(__file__).parent
SUBMIT_TOOLS = agent_tools.SUBMIT_TOOL_NAMES


def fake_pi_backend() -> PiBackend:
    rt = Runtime()
    rt.state, rt.node, rt.cli = "ready", Path(sys.executable), HERE / "fake_pi.py"
    return PiBackend(rt)


@pytest.fixture
def claude_cli(tmp_path, monkeypatch):
    script = tmp_path / "claude"
    script.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{HERE / "fake_claude.py"}" "$@"\n')
    script.chmod(0o755)
    log = tmp_path / "claude.log"
    monkeypatch.setenv("TRIGPOINT_CLAUDE", str(script))
    monkeypatch.setenv("FAKE_CLAUDE_LOG", str(log))
    return log


def read_log(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


# -- choosing a backend ----------------------------------------------------------

def test_pi_is_the_default_and_claude_code_is_one_setting_away(monkeypatch):
    assert backends.make().name == "pi"
    monkeypatch.setenv("TRIGPOINT_AGENT", "claude-code")
    assert backends.make().name == "claude-code"
    monkeypatch.delenv("TRIGPOINT_AGENT")
    config.save_config({**config.load_config(), "agent_backend": "claude"})
    assert backends.make().name == "claude-code"
    with pytest.raises(backends.BackendUnavailable):
        backends.make("opencode")


# -- pi ----------------------------------------------------------------------------

def test_pi_answers_through_the_submit_tool_and_keeps_its_process(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    monkeypatch.setenv("FAKE_PI_LOG", str(tmp_path / "pi.log"))
    llm = LLM(fake_pi_backend(), tmp_path, size=1)
    try:
        a = llm.submit("sys", "explain a", agent_tools.SUBMIT_MODULE, SUBMIT_TOOLS)
        pid = llm._all[0].proc.proc.pid
        b = llm.submit("sys", "explain b", agent_tools.SUBMIT_MODULE, SUBMIT_TOOLS)
        assert a == b == {"summary": "Does things.", "symbols": [], "links": []}
        assert llm._all[0].proc.proc.pid == pid  # one long-lived pi process, reused
    finally:
        llm.close()
    cmds = [c["type"] for c in read_log(tmp_path / "pi.log")]
    # each answer stops pi straight away, and each question starts a fresh conversation
    assert cmds == ["get_state", "prompt", "abort", "new_session", "prompt", "abort", "new_session"]
    assert llm.usage.calls == 2 and llm.usage.cost_usd == pytest.approx(0.0024)  # pi's reported cost
    assert llm.usage.input_tokens == 210


def test_pi_errors_are_classified(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    llm = LLM(fake_pi_backend(), tmp_path, size=1)
    try:
        with pytest.raises(AuthError):
            llm.submit("sys", "please fail", agent_tools.SUBMIT_MODULE, SUBMIT_TOOLS)
    finally:
        llm.close()


def test_the_pool_runs_questions_in_parallel_up_to_its_size(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    llm = LLM(fake_pi_backend(), tmp_path, size=2)
    results = []
    try:
        threads = [threading.Thread(target=lambda: results.append(
            llm.submit("sys", "explain", agent_tools.SUBMIT_MODULE, SUBMIT_TOOLS))) for _ in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(30)
        assert len(results) == 6
        assert len(llm._all) == 2
    finally:
        llm.close()


def test_the_pool_does_not_mix_up_setups(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    llm = LLM(fake_pi_backend(), tmp_path, size=1)
    try:
        assert "summary" in llm.submit("sys", "m", agent_tools.SUBMIT_MODULE, SUBMIT_TOOLS)
        # a different system prompt gets its own session, not the idle one
        assert "summary" in llm.submit("other", "m", agent_tools.SUBMIT_MODULE, SUBMIT_TOOLS)
        assert len(llm._all) == 1
    finally:
        llm.close()


# -- Claude Code -------------------------------------------------------------------

def test_claude_code_is_locked_down_to_trigpoints_tools(tmp_path, claude_cli):
    backend = ClaudeCodeBackend()
    s = backend.open_session(system="sys", tools=agent_tools.READ_TOOL_NAMES, cwd=tmp_path)
    try:
        events = list(s.prompt("hi", timeout=30))
    finally:
        s.close()
    assert events[-1] == {"type": "done", "aborted": False}
    [run] = read_log(claude_cli)
    argv = run["argv"]
    assert argv[argv.index("--tools") + 1] == ""  # no shell, no file edits
    assert "--strict-mcp-config" in argv and "--no-session-persistence" in argv
    assert argv[argv.index("--allowedTools") + 1] == "mcp__trigpoint"
    assert sorted(run["tools"]) == sorted(agent_tools.READ_TOOL_NAMES)
    assert Path(run["cwd"]).resolve() != tmp_path.resolve() and not any(Path(run["cwd"]).iterdir())


def test_claude_code_answers_questions(tmp_path, claude_cli):
    s = ClaudeCodeBackend().open_session(system="sys", tools=agent_tools.READ_TOOL_NAMES, cwd=tmp_path)
    try:
        events = list(s.prompt("charge 做了什么？", timeout=30))
        again = list(s.prompt("再说说", timeout=30))
    finally:
        s.close()
    assert {"type": "tool", "name": "tp_grep", "input": {"pattern": "x"}} in events  # prefix stripped
    assert "".join(e["delta"] for e in events if e["type"] == "text_delta") == "答案是 `shop.api.checkout`"
    [usage] = [e for e in events if e["type"] == "usage"]
    assert usage["input_tokens"] == 100 and usage["cost_usd"] == 0.0021
    assert again[-1]["type"] == "done"
    assert len(read_log(claude_cli)) == 1  # the follow-up stayed in the same conversation


def test_claude_code_answers_through_the_submit_tool(tmp_path, claude_cli):
    llm = LLM(ClaudeCodeBackend(), tmp_path, size=1)
    try:
        a = llm.submit("sys", "explain a", agent_tools.SUBMIT_MODULE, SUBMIT_TOOLS)
        b = llm.submit("sys", "explain b", agent_tools.SUBMIT_MODULE, SUBMIT_TOOLS)
    finally:
        llm.close()
    assert a == b == {"summary": "Does things.", "symbols": [], "links": []}
    runs = read_log(claude_cli)
    # stopped after each answer; a fresh conversation (process) is started while the session is idle
    assert len(runs) >= 2
    assert sorted(runs[0]["tools"]) == sorted(SUBMIT_TOOLS)
    assert llm.usage.calls == 2 and llm.usage.input_tokens == 200


def test_claude_code_errors_are_classified(tmp_path, claude_cli):
    llm = LLM(ClaudeCodeBackend(), tmp_path, size=1)
    try:
        with pytest.raises(AuthError):
            llm.submit("sys", "please fail", agent_tools.SUBMIT_MODULE, SUBMIT_TOOLS)
    finally:
        llm.close()


def test_claude_code_missing_is_reported(monkeypatch, tmp_path):
    monkeypatch.setenv("TRIGPOINT_CLAUDE", "")
    monkeypatch.setenv("PATH", str(tmp_path))
    b = ClaudeCodeBackend()
    assert not b.ready() and "Claude Code" in b.runtime_snapshot()["detail"]
    with pytest.raises(backends.BackendUnavailable):
        b.open_session(system="s", tools=[], cwd=tmp_path)


# -- the MCP server ------------------------------------------------------------------

class _Tools(BaseHTTPRequestHandler):
    calls: list = []

    def log_message(self, *a):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.calls.append((self.path, self.headers.get("X-Trigpoint-Token"), body))
        ok = self.headers.get("X-Trigpoint-Token") == "tok"
        self.send_response(200 if ok else 403)
        self.end_headers()
        self.wfile.write(b"3 matches" if ok else b"bad token")


def test_mcp_server_lists_forwards_and_acknowledges(tmp_path, monkeypatch):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Tools)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setenv("TRIGPOINT_URL", f"http://127.0.0.1:{srv.server_port}")
    monkeypatch.setenv("TRIGPOINT_TOKEN", "tok")
    specs = {s["name"]: s for s in agent_tools.specs(["tp_grep", agent_tools.SUBMIT_MODULE])}
    try:
        init = mcp_server.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                                  "params": {"protocolVersion": "2025-03-26"}}, specs)
        assert init["result"]["protocolVersion"] == "2025-03-26"
        assert mcp_server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}, specs) is None
        listed = mcp_server.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, specs)["result"]["tools"]
        assert {t["name"] for t in listed} == {"tp_grep", "tp_submit_module"}
        assert all(t["inputSchema"]["type"] == "object" for t in listed)

        grep = mcp_server.handle({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                                  "params": {"name": "tp_grep", "arguments": {"pattern": "def"}}}, specs)
        assert grep["result"] == {"content": [{"type": "text", "text": "3 matches"}], "isError": False}
        assert _Tools.calls[-1] == ("/api/agent/tool/tp_grep", "tok", {"pattern": "def"})

        n = len(_Tools.calls)
        sub = mcp_server.handle({"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                                 "params": {"name": "tp_submit_module", "arguments": {"summary": "x"}}}, specs)
        assert sub["result"]["isError"] is False and len(_Tools.calls) == n  # nothing forwarded

        monkeypatch.setenv("TRIGPOINT_TOKEN", "wrong")
        denied = mcp_server.handle({"jsonrpc": "2.0", "id": 5, "method": "tools/call",
                                    "params": {"name": "tp_grep", "arguments": {}}}, specs)
        assert denied["result"]["isError"] is True and "403" in denied["result"]["content"][0]["text"]

        unknown = mcp_server.handle({"jsonrpc": "2.0", "id": 6, "method": "tools/call",
                                     "params": {"name": "bash", "arguments": {}}}, specs)
        assert unknown["error"]["code"] == -32602
    finally:
        srv.shutdown()


def test_tool_specs_are_shared_by_both_backends():
    names = [s["name"] for s in agent_tools.specs(agent_tools.READ_TOOL_NAMES)]
    assert names == agent_tools.READ_TOOL_NAMES
    sub = agent_tools.specs([agent_tools.SUBMIT_MODULE])[0]
    assert sub["kind"] == "submit" and "summary" in sub["parameters"]["properties"]
    with pytest.raises(KeyError):
        agent_tools.specs(["bash"])
