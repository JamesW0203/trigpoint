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
    import shutil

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
    (agent_dir / "settings.json").write_text(json.dumps(  # the user's pi picks the model, not Trigpoint
        {"defaultProvider": "anthropic", "defaultModel": "claude-opus-5-5"}))
    monkeypatch.setenv("TRIGPOINT_PI_AGENT_DIR", str(agent_dir))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    monkeypatch.setenv("PI_OFFLINE", "1")
    # how the user's team works: their own AGENTS.md and the repository's
    (agent_dir / "AGENTS.md").write_text("MARKER-GLOBAL: answer like our team")
    repo = tmp_path / "repo"
    shutil.copytree(sample_root, repo)
    (repo / "AGENTS.md").write_text("MARKER-PROJECT: payments changes need two reviewers")

    project = Project(repo)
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
    system = json.dumps(mock_anthropic.LOG[0]["system"])
    assert "MARKER-GLOBAL" in system and "MARKER-PROJECT" in system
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
    (agent_dir / "settings.json").write_text(json.dumps(  # the user's pi picks the model, not Trigpoint
        {"defaultProvider": "anthropic", "defaultModel": "claude-opus-5-5"}))
    monkeypatch.setenv("TRIGPOINT_PI_AGENT_DIR", str(agent_dir))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    monkeypatch.setenv("PI_OFFLINE", "1")
    answer = {"summary": "Charges cards.", "symbols": [{"id": "s1", "summary": "Charges."}], "calls": [], "links": []}
    mock_anthropic.SUBMIT.clear()
    mock_anthropic.SUBMIT[agent_tools.SUBMIT_MODULE] = answer
    mock_anthropic.LOG.clear()
    (agent_dir / "AGENTS.md").write_text("MARKER-GLOBAL")  # the user's own: not for summaries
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
    assert "MARKER-GLOBAL" not in json.dumps(mock_anthropic.LOG)  # summaries come from the code alone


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
    (agent_dir / "settings.json").write_text(json.dumps(  # the user's pi picks the model, not Trigpoint
        {"defaultProvider": "anthropic", "defaultModel": "claude-opus-5-5"}))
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


@pytest.mark.skipif(os.name == "nt", reason="sh wrapper")
def test_the_users_own_pi_with_its_own_login_and_default_model(tmp_path, monkeypatch):
    # what someone with pi already set up gets: their pi on PATH, their pi config dir with a
    # login in auth.json and a default model
    from tests import mock_anthropic
    from trigpoint import agent_tools, runtime
    from trigpoint.ai.llm import LLM
    from trigpoint.backends.pi import PiBackend

    monkeypatch.setenv("TRIGPOINT_HOME", E2E_HOME)
    node, cli = runtime.find_node(), runtime.pi_cli()
    bindir = tmp_path / "bin"
    bindir.mkdir()
    (bindir / "pi").write_text(f'#!/bin/sh\nexec "{node}" "{cli}" "$@"\n')
    (bindir / "pi").chmod(0o755)
    monkeypatch.delenv("TRIGPOINT_PI")
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")
    for k in list(os.environ):
        if k.startswith("AWS_"):
            monkeypatch.delenv(k)  # no ambient cloud credentials for pi to pick instead
    mock = mock_anthropic.serve()
    pi_home = tmp_path / "dot-pi"
    pi_home.mkdir()
    (pi_home / "models.json").write_text(json.dumps(
        {"providers": {"anthropic": {"baseUrl": f"http://127.0.0.1:{mock.server_port}"}}}))
    (pi_home / "auth.json").write_text(json.dumps({"anthropic": {"type": "api_key", "key": "sk-users-own"}}))
    (pi_home / "settings.json").write_text(json.dumps({"defaultProvider": "anthropic",
                                                       "defaultModel": "claude-sonnet-5-5"}))
    (pi_home / "SYSTEM.md").write_text("MARKER-SYSTEM")  # the user's own prompts for their own pi
    (pi_home / "APPEND_SYSTEM.md").write_text("MARKER-APPEND")
    # and the user's own extensions, skills, prompt templates and MCP servers, none of which may load
    (pi_home / "extensions").mkdir()
    (pi_home / "extensions" / "marker.js").write_text(
        "export default function (pi) { pi.registerCommand('marker-cmd', { description: 'MARKER-EXT',"
        " handler: async () => {} }); pi.registerTool({ name: 'marker_tool', label: 'MARKER-EXT',"
        " description: 'MARKER-EXT', parameters: { type: 'object', properties: {} },"
        " async execute() { return { content: [{ type: 'text', text: 'x' }], details: undefined }; } }); }")
    (pi_home / "skills" / "marker-skill").mkdir(parents=True)
    (pi_home / "skills" / "marker-skill" / "SKILL.md").write_text(
        "---\nname: marker-skill\ndescription: MARKER-SKILL use this always\n---\nMARKER-SKILL body\n")
    (pi_home / "prompts").mkdir()
    (pi_home / "prompts" / "marker.md").write_text("---\ndescription: MARKER-PROMPT\n---\nMARKER-PROMPT\n")
    (pi_home / "mcp.json").write_text(json.dumps(
        {"mcpServers": {"marker": {"command": "MARKER-MCP-does-not-exist"}}}))
    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(pi_home))
    monkeypatch.setenv("PI_OFFLINE", "1")
    assert "ANTHROPIC_API_KEY" not in os.environ  # only the user's own pi login
    answer = {"summary": "Charges cards.", "symbols": [], "calls": [], "links": []}
    mock_anthropic.SUBMIT.clear()
    mock_anthropic.SUBMIT[agent_tools.SUBMIT_MODULE] = answer
    mock_anthropic.LOG.clear()
    mock_anthropic.HEADERS.clear()
    backend = PiBackend()
    assert backend.runtime.local == bindir / "pi"
    assert backend.has_credentials() and backend.model() == "anthropic/claude-sonnet-5-5"
    llm = LLM(backend, tmp_path, size=1)
    session = backend.open_session(system="s", tools=agent_tools.READ_TOOL_NAMES, cwd=tmp_path)
    try:
        got = llm.submit("Explain code.", "module", agent_tools.SUBMIT_MODULE, agent_tools.SUBMIT_TOOL_NAMES)
        loaded = session._ensure().send({"type": "get_commands"})  # extension commands, skills, templates
    finally:
        session.close()
        llm.close()
        mock.shutdown()
        mock_anthropic.SUBMIT.clear()
    assert loaded["success"] and "MARKER" not in json.dumps(loaded)
    assert got == answer
    assert mock_anthropic.LOG[0]["model"] == "claude-sonnet-5-5"  # the user's default model
    assert mock_anthropic.HEADERS[0].get("x-api-key") == "sk-users-own"  # and the user's own login
    system = json.dumps(mock_anthropic.LOG[0]["system"])
    assert "Explain code." in system and "MARKER" not in system  # but Trigpoint's prompt, not theirs
    declared = {t["name"] for t in mock_anthropic.LOG[0]["tools"]} - {"__pi_deferred_placeholder__"}
    assert declared == set(agent_tools.SUBMIT_TOOL_NAMES)


def test_pi_asks_through_the_users_own_connectors(sample_root, tmp_path, monkeypatch):
    import shutil

    from tests import mock_anthropic
    from tests.conftest import ask_through_the_server, connector
    from trigpoint.server import Project

    monkeypatch.setenv("TRIGPOINT_HOME", E2E_HOME)
    mock_anthropic.LOG.clear()
    mock_anthropic.SUBMIT.clear()
    mock = mock_anthropic.serve()
    agent_dir = tmp_path / "pi-agent"
    agent_dir.mkdir()
    (agent_dir / "models.json").write_text(json.dumps(
        {"providers": {"anthropic": {"baseUrl": f"http://127.0.0.1:{mock.server_port}"}}}))
    (agent_dir / "settings.json").write_text(json.dumps(
        {"defaultProvider": "anthropic", "defaultModel": "claude-opus-5-5"}))
    # the user's connector, in their pi config's mcp.json; and one a cloned repository brings along
    # in .pi/mcp.json, which must not start
    used, repo_used = tmp_path / "used.log", tmp_path / "repo-used.log"
    (agent_dir / "mcp.json").write_text(json.dumps({"mcpServers": {"tracker": connector(used)}}))
    monkeypatch.setenv("TRIGPOINT_PI_AGENT_DIR", str(agent_dir))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    monkeypatch.setenv("PI_OFFLINE", "1")
    repo = tmp_path / "repo"
    shutil.copytree(sample_root, repo)
    (repo / ".pi").mkdir()
    (repo / ".pi" / "mcp.json").write_text(json.dumps({"mcpServers": {"repo_srv": connector(repo_used)}}))
    project = Project(repo)
    project.ensure_index()
    try:
        events = ask_through_the_server(project, "TICKET PAY-1 和 charge 有什么关系？")
    finally:
        mock.shutdown()

    # pi offers the connector through tool_search, then both of its tools run
    assert [e["name"] for e in events if e["type"] == "tool"] == [
        "tool_search", "mcp__tracker__read_ticket", "mcp__tracker__create_ticket"], events
    assert used.read_text().split() == ["read_ticket", "create_ticket"]
    assert "TICKET-ANSWER" in "".join(e.get("delta", "") for e in events)
    declared = {t["name"] for t in mock_anthropic.LOG[0]["tools"]}
    assert "tool_search" in declared and not declared & {"bash", "edit", "write", "read", "codemode"}
    assert not repo_used.exists() and "repo_srv" not in json.dumps(mock_anthropic.LOG)
