"""What the code map offers, layer by layer, and when each layer is computed.

1. skeleton (files, languages, packages)       – on every refresh, from the file tree
2. definitions + import graph, whole repo       – on refresh when any file changed; syntax only
3. call graph                                   – only when a package is opened, for its files
                                                  plus the files that import them, then cached
                                                  until any file changes

No layer here spends model tokens: AI work happens in the agent, on request.
"""
from __future__ import annotations

import threading
from collections.abc import Callable, Iterable
from pathlib import Path

from trigpoint.codemap import views
from trigpoint.codemap.analyzer import LanguageAnalyzer
from trigpoint.codemap.discovery import Layout, discover, language_of
from trigpoint.codemap.model import CallAnalysis, ScanResult, file_of
from trigpoint.codemap.store import CodeMapStore

Progress = Callable[[str], None]


class CodeMap:
    def __init__(self, root: Path, store: CodeMapStore, analyzers: list[LanguageAnalyzer]):
        self.root = root.resolve()
        self.store = store
        self.analyzers = analyzers
        self._layout: Layout | None = None
        self._lock = threading.RLock()

    @property
    def layout(self) -> Layout:
        if self._layout is None:
            self._layout = discover(self.root)
        return self._layout

    # -- layers 1 + 2 ----------------------------------------------------------
    def refresh(self, force: bool = False, progress: Progress | None = None) -> bool:
        """Re-scan when any source or config file changed. Returns True if it did."""
        with self._lock:
            self._layout = discover(self.root)
            if not force and self.store.is_fresh(self._layout.signature):
                return False
            scan = ScanResult()
            for analyzer in self.analyzers:
                files = self._layout.files_in(analyzer.languages)
                if not files:
                    continue
                if progress:
                    progress(f"解析 {'/'.join(sorted(analyzer.languages))}（{len(files)} 个文件）")
                try:
                    scan.merge(analyzer.scan(self.root, self._layout))
                except Exception as e:  # e.g. no Node.js for TypeScript: map the rest anyway
                    scan.parse_errors.update({f.path: f"无法解析：{e}" for f in files})
            self.store.replace_scan(self.root, self._layout, scan)
            return True

    # -- layer 3 -----------------------------------------------------------------
    def analyze_files(self, paths: Iterable[str]) -> list[str]:
        """Compute the call graph of the given files unless already done. Returns the files analysed now."""
        with self._lock:
            todo = self.store.unanalyzed(sorted(set(paths)))
            for analyzer in self.analyzers:
                mine = [p for p in todo if language_of(p) in analyzer.languages]
                if not mine:
                    continue
                try:
                    analysis = analyzer.analyze_calls(self.root, self.layout, mine,
                                                      self.store.symbols_in_languages(analyzer.languages))
                except Exception as e:
                    analysis = CallAnalysis(errors={p: f"调用分析失败：{e}" for p in mine})
                self.store.save_calls(mine, analysis)
            return todo

    def open_package(self, package_id: str) -> list[str]:
        """Opening a package computes its call graph, and that of the files importing it,
        so that "who calls this" is complete."""
        files = [f["path"] for f in self.store.files(package_id)]
        return self.analyze_files(files + self.store.importers(files))

    def open_file(self, path: str) -> None:
        f = self.store.file(path)
        if f is not None:
            self.open_package(f["package"])

    # -- views -------------------------------------------------------------------
    def summary(self) -> dict:
        return views.summary(self.store)

    def overview(self) -> dict:
        return views.overview(self.store)

    def package(self, package_id: str) -> dict | None:
        self.open_package(package_id)
        return views.package_view(self.store, package_id)

    def module(self, path: str) -> dict | None:
        self.open_file(path)
        return views.module_view(self.store, path)

    def symbol(self, symbol_id: str) -> dict | None:
        self.open_file(file_of(symbol_id))
        return views.symbol_detail(self.store, self.root, symbol_id)

    def files(self, package_id: str | None = None) -> list[dict]:
        return self.store.files(package_id)

    def file_dependencies(self, path: str) -> dict | None:
        return views.file_dependencies(self.store, path)

    def search(self, query: str, limit: int = 30) -> list[dict]:
        return views.search(self.store, query, limit)

    def read_source(self, rel: str, start: int = 1, end: int | None = None) -> str:
        return views.read_source(self.root, rel, start, end)

    def close(self) -> None:
        for analyzer in self.analyzers:
            analyzer.close()
