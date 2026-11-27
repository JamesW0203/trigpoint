"""The language-neutral index: what every language frontend produces.

The store, the map views and the agent only ever see these types, so adding a
language means writing one frontend that fills them in. Symbol ids are opaque
strings: Python keeps dotted names (``pkg.mod.Class.method``); file-based
languages use ``path/to/file.ts#Class.method`` with the file path as the
module id.

Every call site is classified into one tier:

* ``resolved``   – exactly one target, proven by scope/import rules (or SCIP)
* ``ambiguous``  – a handful of same-named candidates in the repo (all kept)
* ``unresolved`` – could be repo code, but too many candidates to say
* ``external``   – cannot be repo code (builtin, third-party import, or no repo
  symbol carries that name); not drawn and not counted against coverage

AI-inferred edges (tier ``inferred``) come from a separate pass, never from a
frontend.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

MAX_CANDIDATES = 5


@dataclass
class Symbol:
    id: str
    kind: str  # module | class | function | method | object
    name: str
    module: str
    parent: str | None
    file: str
    line: int
    end_line: int
    doc: str = ""
    signature: str = ""
    lang: str = "python"
    bases: list[str] = field(default_factory=list)  # raw base expressions (classes)

    @property
    def loc(self) -> int:
        return max(0, self.end_line - self.line + 1)


@dataclass
class Edge:
    src: str
    dst: str
    kind: str  # contains | imports | calls | inherits
    tier: str  # resolved | ambiguous | inferred
    count: int = 1
    line: int = 0


@dataclass
class ModuleStats:
    resolved: int = 0
    ambiguous: int = 0
    unresolved: int = 0
    external: int = 0
    parse_error: str = ""
    lang: str = "python"

    def add(self, tier: str) -> None:
        setattr(self, tier, getattr(self, tier) + 1)


@dataclass
class IndexResult:
    root: Path
    symbols: dict[str, Symbol] = field(default_factory=dict)
    edges: list[Edge] = field(default_factory=list)
    stats: dict[str, ModuleStats] = field(default_factory=dict)
    files: dict[str, tuple[int, int]] = field(default_factory=dict)  # relpath -> (size, mtime_ns)

    def merge(self, other: IndexResult) -> None:
        for sid, s in other.symbols.items():
            self.symbols.setdefault(sid, s)
        self.edges.extend(other.edges)
        self.stats.update(other.stats)
        self.files.update(other.files)


def fallback_tier(candidates: list[str]) -> tuple[str, list[str]]:
    """Tier for a call that could only be matched by name."""
    if not candidates:
        return "external", []
    if len(candidates) <= MAX_CANDIDATES:
        return "ambiguous", candidates
    return "unresolved", []
