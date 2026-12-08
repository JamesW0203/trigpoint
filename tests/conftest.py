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
    monkeypatch.delenv("TRIGPOINT_MODEL", raising=False)
    monkeypatch.delenv("TRIGPOINT_CLAUDE_MODEL", raising=False)


WEBAPP = Path(__file__).parent / "fixtures" / "webapp"


@pytest.fixture(scope="session")
def webapp_root() -> Path:
    return WEBAPP


NATIVE = Path(__file__).parent / "fixtures" / "native"


@pytest.fixture(scope="session")
def native_root() -> Path:
    return NATIVE
