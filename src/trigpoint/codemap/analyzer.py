"""The interface every language analyser implements (implementations live in adapters/)."""
from __future__ import annotations

from pathlib import Path
from typing import Protocol

from trigpoint.codemap.discovery import Layout
from trigpoint.codemap.model import CallAnalysis, ScanResult, Symbol


class LanguageAnalyzer(Protocol):
    languages: frozenset[str]

    def scan(self, root: Path, layout: Layout) -> ScanResult:
        """Layer 2 for every file of this analyser's languages: definitions and
        imports, from syntax alone (cheap enough to run on the whole repo)."""
        ...

    def analyze_calls(self, root: Path, layout: Layout, paths: list[str],
                      symbols: list[Symbol]) -> CallAnalysis:
        """Layer 3, on demand: call and inheritance edges whose source is in ``paths``.

        ``symbols`` are all known symbols of this analyser's languages from the
        last scan, for calls that only a name can resolve.
        """
        ...

    def close(self) -> None:
        """Release processes or caches."""
        ...
