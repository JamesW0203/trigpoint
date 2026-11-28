"""End-to-end through the real pi binary, against a scripted Anthropic API.

Needs Node + pi installed (`trigpoint setup-agent`). Runs when
TRIGPOINT_E2E_HOME points at a Trigpoint home that has them; CI sets it.
"""
import json
import os
import socket
import threading
import time

import pytest

E2E_HOME = os.environ.get("TRIGPOINT_E2E_HOME")
pytestmark = pytest.mark.skipif(not E2E_HOME, reason="set TRIGPOINT_E2E_HOME to a home with pi installed")


def test_pi_answers_with_codemap_tools(sample_root, tmp_path, monkeypatch):
    import uvicorn

    from tests import mock_anthropic
    from trigpoint import config
    from trigpoint.server import Project, create_app

    monkeypatch.setenv("TRIGPOINT_HOME", E2E_HOME)
    mock_anthropic.LOG.clear()
    mock_anthropic.SUBMIT.clear()
    mock = mock_anthropic.serve()
    agent_dir = tmp_path / "pi-agent"
    agent_dir.mkdir()
    (agent_dir / "models.json").write_text(json.dumps(
        {"providers": {"anthropic": {"baseUrl": f"http://127.0.0.1:{mock.server_port}"}}}))
    monkeypatch.setenv("TRIGPOINT_PI_AGENT_DIR", str(agent_dir))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    monkeypatch.setenv("PI_OFFLINE", "1")

    project = Project(sample_root)
    project.ensure_index()
    assert project.agent.runtime.state == "ready", project.agent.runtime.snapshot()
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    project.agent.base_url = f"http://127.0.0.1:{port}"
    server = uvicorn.Server(uvicorn.Config(create_app(project), host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    while not server.started:
        time.sleep(0.05)
    try:
        config.grant_consent(project.root)
        events = list(project.agent.ask("charge 做了什么？"))
    finally:
        project.agent.shutdown()
        server.should_exit = True
        mock.shutdown()

    assert [e["name"] for e in events if e["type"] == "tool"] == ["tp_search_symbols", "tp_get_symbol"]
    assert "shop.payments.gateway.charge" in "".join(e.get("delta", "") for e in events)
    assert events[-1]["type"] == "done"
    # the model only ever saw Trigpoint's read-only tools, and their real results
    declared = {t["name"] for t in mock_anthropic.LOG[0]["tools"]}
    assert {"tp_search_symbols", "tp_get_symbol", "tp_read_file", "tp_grep"} <= declared
    assert not declared & {"bash", "edit", "write", "read"}
    results = [c for m in mock_anthropic.LOG[-1]["messages"] if isinstance(m["content"], list)
               for c in m["content"] if c.get("type") == "tool_result"]
    assert any("def charge" in json.dumps(r) for r in results)


def test_pi_explains_through_the_submit_tool(tmp_path, monkeypatch):
    from tests import mock_anthropic
    from trigpoint import agent_tools
    from trigpoint.ai.llm import LLM
    from trigpoint.backends.pi import PiBackend

    monkeypatch.setenv("TRIGPOINT_HOME", E2E_HOME)
    mock = mock_anthropic.serve()
    agent_dir = tmp_path / "pi-agent"
    agent_dir.mkdir()
    (agent_dir / "models.json").write_text(json.dumps(
        {"providers": {"anthropic": {"baseUrl": f"http://127.0.0.1:{mock.server_port}"}}}))
    monkeypatch.setenv("TRIGPOINT_PI_AGENT_DIR", str(agent_dir))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    monkeypatch.setenv("PI_OFFLINE", "1")
    answer = {"summary": "Charges cards.", "symbols": [{"id": "s1", "summary": "Charges."}], "calls": [], "links": []}
    mock_anthropic.SUBMIT.clear()
    mock_anthropic.SUBMIT[agent_tools.SUBMIT_MODULE] = answer
    mock_anthropic.LOG.clear()
    backend = PiBackend()
    assert backend.ready(), backend.runtime_snapshot()
    llm = LLM(backend, tmp_path, size=1)
    try:
        got = [llm.submit("Explain code.", f"module {i}", agent_tools.SUBMIT_MODULE, agent_tools.SUBMIT_TOOL_NAMES)
               for i in range(2)]
    finally:
        llm.close()
        mock.shutdown()
        mock_anthropic.SUBMIT.clear()
    assert got == [answer, answer]
    declared = {t["name"] for t in mock_anthropic.LOG[0]["tools"]} - {"__pi_deferred_placeholder__"}  # pi's own
    assert declared == set(agent_tools.SUBMIT_TOOL_NAMES)  # nothing else: no shell, no files
    # each question is its own conversation: the second request carries no trace of the first
    assert [sum(m["role"] == "user" for m in b["messages"]) for b in mock_anthropic.LOG] == [1, 1]
    assert llm.usage.calls == 2


def test_pi_sends_an_invalid_answer_back_to_the_model(tmp_path, monkeypatch):
    from tests import mock_anthropic
    from trigpoint import agent_tools
    from trigpoint.ai.llm import LLM
    from trigpoint.backends.pi import PiBackend

    monkeypatch.setenv("TRIGPOINT_HOME", E2E_HOME)
    mock = mock_anthropic.serve()
    agent_dir = tmp_path / "pi-agent"
    agent_dir.mkdir()
    (agent_dir / "models.json").write_text(json.dumps(
        {"providers": {"anthropic": {"baseUrl": f"http://127.0.0.1:{mock.server_port}"}}}))
    monkeypatch.setenv("TRIGPOINT_PI_AGENT_DIR", str(agent_dir))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    monkeypatch.setenv("PI_OFFLINE", "1")
    good = {"summary": "Charges cards.", "symbols": [], "calls": [], "links": []}
    mock_anthropic.SUBMIT.clear()
    mock_anthropic.SUBMIT[agent_tools.SUBMIT_MODULE] = [{"summary": "Charges"}, good]  # first one cut off
    mock_anthropic.LOG.clear()
    llm = LLM(PiBackend(), tmp_path, size=1)
    try:
        got = llm.submit("Explain code.", "module", agent_tools.SUBMIT_MODULE, agent_tools.SUBMIT_TOOL_NAMES)
    finally:
        llm.close()
        mock.shutdown()
        mock_anthropic.SUBMIT.clear()
    assert got == good
    assert len(mock_anthropic.LOG) == 2  # the rejected answer, then the fixed one; nothing after it
    results = [c for m in mock_anthropic.LOG[1]["messages"] if isinstance(m["content"], list)
               for c in m["content"] if c.get("type") == "tool_result"]
    assert results and results[0].get("is_error")
