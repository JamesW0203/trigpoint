"""Composition root: the one place that knows which storage and analysers back a repository."""
from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from trigpoint import config
from trigpoint.adapters.python.analyzer import PythonAnalyzer
from trigpoint.adapters.sqlite.store import SqliteCodeMapStore
from trigpoint.adapters.typescript.analyzer import TypeScriptAnalyzer
from trigpoint.agent import Agent
from trigpoint.codemap.use_cases import CodeMap


class Project:
    """One analysed repository: its code map and the agent over it."""

    def __init__(self, root: Path, progress: Callable[[str], None] | None = None):
        self.root = root.resolve()
        store = SqliteCodeMapStore(config.project_dir(self.root) / "index.db")
        self.codemap = CodeMap(self.root, store, [PythonAnalyzer(), TypeScriptAnalyzer(progress)])
        self.agent = Agent(self.codemap)
        if config.has_consent(self.root):
            self.agent.runtime.prepare_async()  # no-op once Node + pi are installed

    def close(self) -> None:
        self.agent.shutdown()
        self.codemap.close()
