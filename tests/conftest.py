from pathlib import Path

import pytest

SAMPLE = Path(__file__).parent / "fixtures" / "sample"


@pytest.fixture
def sample_root() -> Path:
    return SAMPLE


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    monkeypatch.setenv("TRIGPOINT_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("TRIGPOINT_LANG", raising=False)  # nor the developer's language
    monkeypatch.delenv("TRIGPOINT_AI_LANG", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)  # the developer's own key must not reach the agents under test
    monkeypatch.setenv("TRIGPOINT_PI", "bundled")  # never the developer's own pi
    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(tmp_path / "pi-agent"))  # nor their pi config
    monkeypatch.delenv("TRIGPOINT_PI_AGENT_DIR", raising=False)
    monkeypatch.delenv("TRIGPOINT_CODEX", raising=False)  # nor their codex


WEBAPP = Path(__file__).parent / "fixtures" / "webapp"


@pytest.fixture(scope="session")
def webapp_root() -> Path:
    return WEBAPP


NATIVE = Path(__file__).parent / "fixtures" / "native"


@pytest.fixture(scope="session")
def native_root() -> Path:
    return NATIVE


CONNECTOR = Path(__file__).parent / "fake_connector.py"


def connector(log: Path) -> dict:
    """An MCP server entry, in the format the agents share, for the user's own connector
    (tests/fake_connector.py), which logs its calls to ``log``."""
    import sys

    return {"command": sys.executable, "args": [str(CONNECTOR)], "env": {"FAKE_CONNECTOR_LOG": str(log)}}


def ask_through_the_server(project, question: str) -> list[dict]:
    """Ask the Q&A agent of ``project`` the way the page does: with Trigpoint's server up for its tools."""
    import socket
    import threading
    import time

    import uvicorn

    from trigpoint import config
    from trigpoint.server import create_app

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
        return list(project.agent.ask(question))
    finally:
        project.agent.shutdown()
        server.should_exit = True
