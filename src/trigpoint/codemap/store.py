"""The storage interface of the code map (the implementation lives in adapters/sqlite).

Reads return plain rows (dicts of basic values), so nothing above the store
knows which database is behind it.
"""
from __future__ import annotations

from pathlib import Path
from typing import Protocol

from trigpoint.codemap.discovery import Layout
from trigpoint.codemap.model import CallAnalysis, ScanResult, Symbol


class CodeMapStore(Protocol):
    # -- layers 1 + 2 ----------------------------------------------------------
    def is_fresh(self, signature: dict[str, tuple[int, int]]) -> bool:
        """True when the stored scan was made from exactly these files."""
        ...

    def replace_scan(self, root: Path, layout: Layout, scan: ScanResult) -> None:
        """Store a new skeleton and import graph. Drops every call analysis,
        since a change in one file can change how calls in others resolve."""
        ...

    # -- layer 3 -----------------------------------------------------------------
    def unanalyzed(self, paths: list[str]) -> list[str]:
        """Those of ``paths`` whose calls have not been analysed yet."""
        ...

    def save_calls(self, paths: list[str], analysis: CallAnalysis) -> None:
        """Replace the call and inheritance edges that start in ``paths``."""
        ...

    def importers(self, paths: list[str]) -> list[str]:
        """Files that import any of ``paths`` (from the import graph)."""
        ...

    def symbols_in_languages(self, languages: frozenset[str]) -> list[Symbol]:
        ...

    # -- reads for the views -------------------------------------------------------
    def meta(self, key: str) -> str | None: ...

    def packages(self) -> list[dict]:
        """Packages with their files' totals (files, loc, languages, call sites)."""
        ...

    def files(self, package: str | None = None) -> list[dict]:
        """Source files (with loc, doc, class/function counts and call stats)."""
        ...

    def file(self, path: str) -> dict | None: ...

    def symbols_in_file(self, path: str) -> list[dict]: ...

    def symbol(self, symbol_id: str) -> dict | None: ...

    def file_edges(self, kinds: tuple[str, ...]) -> list[dict]:
        """Edges of these kinds summed per (src_file, dst_file, kind, tier)."""
        ...

    def symbol_edges(self, path: str) -> list[dict]:
        """Call and inheritance edges starting or ending in this file, summed per (src, dst, kind, tier)."""
        ...

    def neighbors(self, symbol_id: str) -> tuple[list[dict], list[dict]]:
        """(callers, callees) of a symbol or file: calls, inherits and imports."""
        ...

    def search(self, query: str, limit: int) -> list[dict]: ...

    def totals(self) -> dict:
        """Counts for the summary: symbols per kind, files per language, call sites, parse errors."""
        ...
