from pathlib import Path

import pytest

from trigpoint import runtime

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def sample_root() -> Path:
    """A small Python repository."""
    return FIXTURES / "sample"


@pytest.fixture
def ts_root() -> Path:
    """A small TypeScript/JavaScript monorepo: workspace packages, path aliases, JSX, CommonJS."""
    return FIXTURES / "ts_monorepo"


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    monkeypatch.setenv("TRIGPOINT_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)


@pytest.fixture(scope="session")
def shared_runtime_dir(tmp_path_factory) -> Path:
    # TypeScript is installed once per test session, not once per test.
    return tmp_path_factory.mktemp("runtime")


@pytest.fixture
def typescript_runtime(shared_runtime_dir, monkeypatch):
    """Lets a test run the TypeScript analyser (needs Node.js, and the npm registry on first use)."""
    monkeypatch.setattr(runtime, "runtime_dir", lambda: shared_runtime_dir)
    if runtime.find_node(runtime.MIN_NODE_FOR_TYPESCRIPT) is None:
        pytest.skip("needs Node.js >= 14.17")
    runtime.ensure_typescript()
