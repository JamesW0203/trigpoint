"""The code map's language-neutral model.

Every language analyser produces these, and everything above the analysers
(storage, views, the agent) only ever sees these.

Identity:

* a file's id is its path relative to the repository root (``shop/models.py``)
* a symbol inside a file is ``<path>::<qualified name>`` (``shop/models.py::Order.total``)
* a package's id is its directory relative to the root, ``.`` for the root itself

Call-edge tiers (rules build the skeleton, AI only explains):

* ``resolved``   – exactly one target, proven by imports, scopes or types
* ``ambiguous``  – a handful of same-named candidates in the repo, all kept
* ``unresolved`` – could be repo code, but too many candidates to say
* ``external``   – cannot be repo code (builtin, library, or no repo symbol has
  that name); never drawn and not counted against coverage
* ``inferred``   – reserved for AI-inferred edges, never produced by analysers
"""
from __future__ import annotations

from dataclasses import dataclass, field

LANGUAGES = ("python", "typescript", "javascript")
MAX_CANDIDATES = 5
ROOT_PACKAGE = "."


def symbol_id(file: str, qualname: str) -> str:
    return f"{file}::{qualname}" if qualname else file


def file_of(symbol_or_file_id: str) -> str:
    return symbol_or_file_id.partition("::")[0]


@dataclass(frozen=True)
class SourceFile:
    path: str  # posix path relative to the repository root
    language: str  # one of LANGUAGES
    size: int
    mtime_ns: int
    package: str  # id of the package that owns the file


@dataclass(frozen=True)
class Package:
    """The unit the map is opened by: call graphs are computed one package at a time."""

    id: str  # directory relative to the root; ROOT_PACKAGE for the root
    name: str  # package.json / pyproject name, Python package name, or directory name
    kind: str  # npm | python | root


@dataclass
class Symbol:
    id: str
    kind: str  # module | class | function | method | object
    name: str
    file: str
    parent: str | None
    line: int
    end_line: int
    language: str
    doc: str = ""
    signature: str = ""

    @property
    def loc(self) -> int:
        return max(0, self.end_line - self.line + 1)


@dataclass
class Edge:
    src: str
    dst: str
    kind: str  # imports (file -> file) | calls | inherits (symbol -> symbol)
    tier: str  # resolved | ambiguous | inferred
    count: int = 1
    line: int = 0


@dataclass
class CallStats:
    """How the call sites of one file were classified."""

    resolved: int = 0
    ambiguous: int = 0
    unresolved: int = 0
    external: int = 0

    def count(self, tier: str) -> None:
        setattr(self, tier, getattr(self, tier) + 1)

    @property
    def coverage(self) -> float | None:
        return coverage(self.resolved, self.ambiguous, self.unresolved)


def coverage(resolved: int, ambiguous: int, unresolved: int) -> float | None:
    """Share of call sites that could be repo code and were resolved to one target."""
    internal = resolved + ambiguous + unresolved
    return round(resolved / internal, 3) if internal else None


def classify_by_name(candidates: list[str]) -> tuple[str, list[str]]:
    """Tier for a call that only its name can resolve, given the repo symbols with that name."""
    if not candidates:
        return "external", []  # no repo symbol has that name: cannot be repo code
    if len(candidates) <= MAX_CANDIDATES:
        return "ambiguous", candidates  # even a single name match is not proof
    return "unresolved", []


@dataclass
class ScanResult:
    """Layer 2: definitions and imports, from syntax alone. Cheap enough for the whole repo."""

    symbols: list[Symbol] = field(default_factory=list)
    edges: list[Edge] = field(default_factory=list)  # imports, file -> file
    parse_errors: dict[str, str] = field(default_factory=dict)  # file -> message

    def merge(self, other: ScanResult) -> None:
        self.symbols.extend(other.symbols)
        self.edges.extend(other.edges)
        self.parse_errors.update(other.parse_errors)


@dataclass
class CallAnalysis:
    """Layer 3: call and inheritance edges of the files that were asked for."""

    edges: list[Edge] = field(default_factory=list)  # calls + inherits, sources inside those files
    stats: dict[str, CallStats] = field(default_factory=dict)  # file -> stats
    errors: dict[str, str] = field(default_factory=dict)  # file -> why it could not be analysed
