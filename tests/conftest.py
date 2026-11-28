from pathlib import Path

import pytest

SAMPLE = Path(__file__).parent / "fixtures" / "sample"


@pytest.fixture
def sample_root() -> Path:
    return SAMPLE


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    monkeypatch.setenv("TRIGPOINT_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)


WEBAPP = Path(__file__).parent / "fixtures" / "webapp"


@pytest.fixture(scope="session")
def webapp_root() -> Path:
    return WEBAPP


NATIVE = Path(__file__).parent / "fixtures" / "native"


@pytest.fixture(scope="session")
def native_root() -> Path:
    return NATIVE
