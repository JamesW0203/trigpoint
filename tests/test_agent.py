import sys
from pathlib import Path

import pytest

from trigpoint import agent_tools, config
from trigpoint.agent import AgentUnavailable
from trigpoint.server import Project

FAKE_PI = Path(__file__).parent / "fake_pi.py"


@pytest.fixture
def project(sample_root, monkeypatch):
    p = Project(sample_root)
    p.ensure_index()
    # Point the runtime at a fake pi so the RPC glue is tested without Node.
    rt = p.agent.runtime
    rt.state, rt.node, rt.cli = "ready", Path(sys.executable), FAKE_PI
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    yield p
    p.agent.shutdown()


def test_requires_consent(project):
    with pytest.raises(AgentUnavailable):
        next(project.agent.ask("hi"))


def test_streams_tools_and_text(project):
    config.grant_consent(project.root)
    events = list(project.agent.ask("charge 做了什么？", focus="shop.api"))
    assert events[0] == {"type": "tool", "name": "tp_grep", "input": {"pattern": "x"}}
    text = "".join(e["delta"] for e in events if e["type"] == "text_delta")
    assert text == "答案是 `shop.api.checkout`"
    assert events[-1]["type"] == "done"
    # same pi process is reused for the follow-up (conversation keeps context)
    pid = project.agent._session.proc.proc.pid
    list(project.agent.ask("再说说"))
    assert project.agent._session.proc.proc.pid == pid
    project.agent.new_conversation()


def test_reports_model_errors(project):
    config.grant_consent(project.root)
    events = list(project.agent.ask("please fail"))
    assert {"type": "error", "message": "401 invalid x-api-key"} in events


def test_argv_locks_pi_down(project):
    argv = project.agent.backend.argv(system_file=Path("s.md"), tools=agent_tools.READ_TOOL_NAMES,
                                      thinking="medium", model=None)
    assert "--no-extensions" in argv and "--no-context-files" in argv and "--no-approve" in argv
    tools = argv[argv.index("--tools") + 1].split(",")
    assert tools and all(t.startswith("tp_") for t in tools)


def test_new_key_restarts_pi(project, monkeypatch):
    config.grant_consent(project.root)
    list(project.agent.ask("hi"))
    pid = project.agent._session.proc.proc.pid
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    project.agent.set_key("sk-ant-a-different-key-0000")
    list(project.agent.ask("again"))
    assert project.agent._session.proc.proc.pid != pid  # restarted with the new key in its env
    assert project.agent._session.key == "sk-ant-a-different-key-0000"
