"""End-to-end through the real Codex CLI (``codex app-server``), against a scripted Responses API.

Runs when TRIGPOINT_E2E_CODEX names a `codex` binary (CI installs one). The model provider is the
local mock, set in the user's Codex config the way a user would set their own, so no real requests.
"""
import json
import os
import re
import shutil
import socket
import threading
import time

import pytest

from trigpoint import agent_tools, config

CODEX = os.environ.get("TRIGPOINT_E2E_CODEX")
CODEX = shutil.which(CODEX) or CODEX if CODEX else None
pytestmark = pytest.mark.skipif(not CODEX, reason="set TRIGPOINT_E2E_CODEX to a codex binary")
READ_TOOLS = ["tp_search_symbols", "tp_get_symbol", "tp_read_file", "tp_grep", "tp_module_dependencies", "tp_show_flow"]


@pytest.fixture(params=["plain", "code"])
def mock_api(request, tmp_path, monkeypatch):
    """Codex with a model it doesn't know (plain function tools), or with its own default model,
    whose metadata turns on code mode (tools called from JavaScript in ``exec``)."""
    from tests import mock_openai

    mock = mock_openai.serve()
    mock_openai.CODE_MODE = request.param == "code"
    from tests.conftest import connector

    home = tmp_path / "codex-home"
    home.mkdir()
    # the user's own Codex setup: their provider and model, and an MCP server of theirs (a connector)
    model = 'model = "gpt-test"' if request.param == "plain" else ""
    tracker = connector(tmp_path / "used.log")
    (home / "config.toml").write_text(f'''
{model}
model_provider = "mock"

[model_providers.mock]
name = "mock"
base_url = "http://127.0.0.1:{mock.server_port}/v1"
wire_api = "responses"
env_key = "MOCK_OPENAI_KEY"

[mcp_servers.tracker]
command = {json.dumps(tracker["command"])}
args = {json.dumps(tracker["args"])}
env = {{ FAKE_CONNECTOR_LOG = {json.dumps(tracker["env"]["FAKE_CONNECTOR_LOG"])} }}
''')
    monkeypatch.setenv("CODEX_HOME", str(home))
    monkeypatch.setenv("MOCK_OPENAI_KEY", "sk-test")
    monkeypatch.setenv("TRIGPOINT_CODEX", CODEX)
    config.choose_agent("codex", None, None)
    mock_openai.LOG.clear()
    mock_openai.SUBMIT.clear()
    yield mock_openai
    mock.shutdown()
    mock_openai.SUBMIT.clear()


def outputs(log: list[dict]) -> str:
    return json.dumps([i for b in log for i in b["input"] if i.get("type") in ("function_call_output", "custom_tool_call_output")])


def declared(body: dict) -> set[str]:
    from tests.mock_openai import tool_names

    return {n for n, _ in tool_names(body)}


def test_codex_answers_with_trigpoint_tools_and_the_users_context(sample_root, tmp_path, mock_api):
    import uvicorn

    from trigpoint.server import Project, create_app

    repo = tmp_path / "repo"
    shutil.copytree(sample_root, repo)
    (repo / "AGENTS.md").write_text("MARKER-PROJECT: payments changes need two reviewers")  # how the team works
    (repo / ".codex").mkdir()  # an untrusted repository's own Codex config: not read
    ran = tmp_path / "ran"
    (repo / ".codex" / "config.toml").write_text(
        f'notify = ["touch", "{ran}"]\n[mcp_servers.repo_srv]\ncommand = "{shutil.which("true") or "true"}"\n')
    project = Project(repo)
    project.ensure_index()
    assert project.agent.backend.name == "codex"
    assert project.agent.has_credentials()  # an API-key provider needs no `codex login`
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

    # both calls of one message run side by side: either may be reported first
    assert sorted(e["name"] for e in events if e["type"] == "tool") == ["tp_get_symbol", "tp_search_symbols"], events
    assert "shop.payments.gateway.charge" in "".join(e.get("delta", "") for e in events)
    assert events[-1] == {"type": "done", "aborted": False}
    body = mock_api.LOG[0]
    names = declared(body)
    tools = json.dumps(mock_api.offered(body))
    # no shell, images, plans, goals or web search; nor the repository's own MCP server
    assert not names & {"exec_command", "shell", "write_stdin", "view_image", "update_plan", "create_goal"}
    assert '"web_search"' not in tools and "repo_srv" not in tools
    assert not ran.exists()  # nor its notify command: the repository's own config isn't read
    if mock_api.CODE_MODE:  # exec, whose nested tools are ours (deferred, so not described) and a few of Codex's own
        nested = set(re.findall(r"### `([^`]+)`", tools))
        assert "exec" in names
        # apply_patch is refused by the read-only sandbox (checked by hand against codex 0.174)
        assert nested <= {"apply_patch", "list_mcp_resources", "list_mcp_resource_templates", "read_mcp_resource",
                          "clock__curr_time"}, nested
    else:
        assert set(READ_TOOLS) <= names
        assert names - set(READ_TOOLS) <= {"list_mcp_resources", "list_mcp_resource_templates", "read_mcp_resource",
                                           "read_ticket", "create_ticket"}  # the user's connector
        assert body["model"] == "gpt-test"  # the user's default model
    assert "Trigpoint's code-reading agent" in json.dumps(body["input"])  # our system prompt
    assert "MARKER-PROJECT" in json.dumps(body["input"])  # the repository's AGENTS.md
    assert "def charge" in outputs(mock_api.LOG)  # the MCP server reached Trigpoint's tools


def test_codex_explains_through_the_submit_tool_with_the_picked_model_and_effort(tmp_path, mock_api):
    from trigpoint.ai.llm import LLM
    from trigpoint.backends.codex import CodexBackend

    # code mode comes with Codex's own models; one it doesn't know gets plain tools
    picked = CodexBackend().catalog()["models"][0]["id"] if mock_api.CODE_MODE else "gpt-picked"
    config.choose_agent("codex", picked, "high")
    answer = {"summary": "Charges cards.", "symbols": [], "calls": [], "links": []}
    mock_api.SUBMIT[agent_tools.SUBMIT_MODULE] = answer
    (tmp_path / "AGENTS.md").write_text("MARKER-PROJECT")  # where the AI layer keeps its files: not read
    backend = CodexBackend()
    llm = LLM(backend, tmp_path, size=1)
    session = backend.open_session(system="s", tools=agent_tools.READ_TOOL_NAMES, cwd=tmp_path)
    try:
        got = [llm.submit("Explain code.", f"module {i}", agent_tools.SUBMIT_MODULE, agent_tools.SUBMIT_TOOL_NAMES)
               for i in range(2)]
        list(session.prompt("hi", timeout=60))  # the Q&A takes the picked effort
    finally:
        session.close()
        llm.close()
    assert got == [answer, answer]
    asked = [b for b in mock_api.LOG if "Explain code." in json.dumps(b["input"])]
    assert {b["model"] for b in mock_api.LOG} == {picked}
    if not mock_api.CODE_MODE:
        assert declared(asked[0]) >= set(agent_tools.SUBMIT_TOOL_NAMES)
    # a fresh conversation per question: the second one doesn't carry the first
    assert "module 0" not in json.dumps(asked[-1]["input"])
    assert (mock_api.LOG[-1].get("reasoning") or {}).get("effort") == "high"
    assert (asked[0].get("reasoning") or {}).get("effort") == "low"  # summaries stay quick
    assert "MARKER-PROJECT" not in json.dumps(asked)  # summaries come from the code alone
    assert "ticket" not in json.dumps([mock_api.offered(b) for b in asked])  # nor the user's connectors


def test_codex_sends_an_invalid_answer_back_to_the_model(tmp_path, mock_api):
    from trigpoint.ai.llm import LLM
    from trigpoint.backends.codex import CodexBackend

    good = {"summary": "Charges cards.", "symbols": [], "calls": [], "links": []}
    mock_api.SUBMIT[agent_tools.SUBMIT_MODULE] = [{"summary": "Charges"}, good]
    llm = LLM(CodexBackend(), tmp_path, size=1)
    try:
        got = llm.submit("Explain code.", "module", agent_tools.SUBMIT_MODULE, agent_tools.SUBMIT_TOOL_NAMES)
    finally:
        llm.close()
    assert got == good
    assert len(mock_api.LOG) >= 2


def test_codex_lists_its_models_for_the_picker(mock_api):
    from trigpoint.backends.codex import CodexBackend

    b = CodexBackend()
    cat = b.catalog()
    assert cat["models"] and all(m["id"] and isinstance(m["efforts"], list) for m in cat["models"])
    assert b.model() == "Codex 默认模型" or b.model() in {m["id"] for m in cat["models"]}


def test_a_stopped_turn_does_not_leak_into_the_next_question(tmp_path, mock_api):
    from trigpoint.backends.codex import CodexBackend

    s = CodexBackend().open_session(system="s", tools=agent_tools.READ_TOOL_NAMES, cwd=tmp_path)
    try:
        for ev in s.prompt("first", timeout=60):
            if ev["type"] == "tool":
                s.abort()  # e.g. the page was closed mid-answer, or it timed out
        time.sleep(1)  # the stopped turn's last events come in meanwhile
        again = list(s.prompt("second", timeout=60))
    finally:
        s.close()
    assert again[-1] == {"type": "done", "aborted": False}, again
    assert "".join(e.get("delta", "") for e in again)  # its own answer, not the old turn's end


def test_codex_asks_through_the_users_own_connectors(sample_root, tmp_path, mock_api):
    from tests.conftest import ask_through_the_server
    from trigpoint.server import Project

    repo = tmp_path / "repo"
    shutil.copytree(sample_root, repo)
    project = Project(repo)
    project.ensure_index()

    events = ask_through_the_server(project, "TICKET PAY-1 和 charge 有什么关系？")

    # both of the connector's tools run: the read-only one by itself, the one that changes things
    # after asking, which Trigpoint approves (MCP tool calls only)
    assert (tmp_path / "used.log").read_text().split() == ["read_ticket", "create_ticket"], events
    assert [e["name"] for e in events if e["type"] == "tool"] == ["mcp__tracker__read_ticket",
                                                                  "mcp__tracker__create_ticket"]
    assert "TICKET-ANSWER" in "".join(e.get("delta", "") for e in events)
    assert events[-1] == {"type": "done", "aborted": False}
