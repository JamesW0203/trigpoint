"""TypeScript and JavaScript analyser: the TypeScript compiler, run in a Node child process.

worker.mjs does the parsing and type checking; this side starts it, sends it
the repository layout, and turns what the compiler found into code-map tiers.
"""
from __future__ import annotations

import json
import subprocess
import threading
from collections import defaultdict
from collections.abc import Callable
from importlib import resources
from pathlib import Path

from trigpoint import runtime
from trigpoint.codemap.discovery import Layout
from trigpoint.codemap.model import (
    CallAnalysis, CallStats, Edge, ScanResult, Symbol, classify_by_name, symbol_id,
)

# Which kinds of repo symbol a call can only be matched to by name, per call form.
NAME_MATCH_KINDS = {
    "call": ("function", "class"),
    "method": ("method", "function"),
    "new": ("class",),
    "jsx": ("function", "class"),
}


class WorkerError(RuntimeError):
    pass


class _Worker:
    """One ``node worker.mjs`` child: a JSON request per line in, a JSON response per line out."""

    def __init__(self, node: Path, typescript: Path):
        script = Path(str(resources.files("trigpoint").joinpath("adapters/typescript/worker.mjs")))
        self.proc = subprocess.Popen([str(node), str(script), str(typescript)], stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.stderr_tail: list[str] = []
        self._next_id = 0
        threading.Thread(target=self._read_stderr, daemon=True).start()

    def _read_stderr(self) -> None:
        assert self.proc.stderr
        for raw in iter(self.proc.stderr.readline, b""):
            self.stderr_tail = (self.stderr_tail + [raw.decode("utf-8", "replace").rstrip()])[-10:]

    @property
    def alive(self) -> bool:
        return self.proc.poll() is None

    def request(self, method: str, params: dict) -> dict:
        assert self.proc.stdin and self.proc.stdout
        self._next_id += 1
        try:
            self.proc.stdin.write(json.dumps({"id": self._next_id, "method": method, "params": params}).encode() + b"\n")
            self.proc.stdin.flush()
        except OSError as e:
            raise WorkerError(f"TypeScript 解析进程已退出：{' / '.join(self.stderr_tail[-3:]) or e}") from e
        for raw in iter(self.proc.stdout.readline, b""):
            try:
                response = json.loads(raw)
            except ValueError:
                continue
            if response.get("id") != self._next_id:
                continue
            if "error" in response:
                raise WorkerError(response["error"].splitlines()[0])
            return response["result"]
        raise WorkerError(f"TypeScript 解析进程已退出：{' / '.join(self.stderr_tail[-3:])}")

    def close(self) -> None:
        if self.alive:
            try:
                self.proc.stdin.close()
                self.proc.wait(5)
            except Exception:
                self.proc.kill()


class TypeScriptAnalyzer:
    languages = frozenset({"typescript", "javascript"})

    def __init__(self, progress: Callable[[str], None] | None = None):
        self.progress = progress
        self._worker: _Worker | None = None
        self._opened: tuple | None = None  # the layout the worker currently holds

    def _ready_worker(self, root: Path, layout: Layout) -> _Worker:
        if self._worker is None or not self._worker.alive:
            node, typescript = runtime.ensure_typescript(self.progress)
            self._worker, self._opened = _Worker(node, typescript), None
        files = [f.path for f in layout.files_in(self.languages)]
        key = (str(root), tuple(sorted(layout.signature.items())))
        if self._opened != key:
            self._worker.request("open", {"root": str(root), "files": files, "tsconfigs": layout.tsconfigs,
                                          "workspaces": layout.workspaces})
            self._opened = key
        return self._worker

    # -- layer 2 -----------------------------------------------------------------
    def scan(self, root: Path, layout: Layout) -> ScanResult:
        language_of = {f.path: f.language for f in layout.files_in(self.languages)}
        found = self._ready_worker(root, layout).request("scan", {})["files"]
        result = ScanResult()
        for path, data in found.items():
            language = language_of.get(path, "typescript")
            if data.get("error"):
                result.parse_errors[path] = data["error"]
            result.symbols.append(Symbol(id=path, kind="module", name=path.rpartition("/")[2], file=path,
                                         parent=None, line=1, end_line=max(1, data.get("lines", 1)),
                                         language=language))
            for s in data["symbols"]:
                result.symbols.append(Symbol(
                    id=symbol_id(path, s["qual"]), kind=s["kind"], name=s["name"], file=path,
                    parent=symbol_id(path, s["parent"]) if s["parent"] else path,
                    line=s["line"], end_line=s["end_line"], language=language,
                    doc=s["doc"], signature=s["signature"],
                ))
            for imp in data["imports"]:
                result.edges.append(Edge(path, imp["file"], "imports", "resolved", 1, imp["line"]))
        return result

    # -- layer 3 -----------------------------------------------------------------
    def analyze_calls(self, root: Path, layout: Layout, paths: list[str],
                      symbols: list[Symbol]) -> CallAnalysis:
        found = self._ready_worker(root, layout).request("calls", {"files": paths})["files"]
        known = {s.id: s for s in symbols}
        by_name: dict[str, list[Symbol]] = defaultdict(list)
        for s in symbols:
            if s.kind != "module":
                by_name[s.name].append(s)

        result = CallAnalysis()
        for path, data in found.items():
            if data.get("error"):
                result.errors[path] = data["error"]
            stats = result.stats[path] = CallStats()
            lines: dict[tuple[str, str, str], list[int]] = defaultdict(list)
            for site in data["sites"]:
                tier, targets = _classify(site, known, by_name)
                stats.count(tier)
                caller = _caller_id(path, site["callers"], known)
                for target in targets:
                    if target != caller:
                        lines[(caller, target, tier)].append(site["line"])
            for (src, dst, tier), at in lines.items():
                result.edges.append(Edge(src, dst, "calls", tier, len(at), min(at)))
            for inherit in data["inherits"]:
                cls = symbol_id(path, inherit["cls"])
                base = symbol_id(inherit["base"]["file"], inherit["base"]["qual"])
                if cls in known and base in known:
                    result.edges.append(Edge(cls, base, "inherits", "resolved", 1, inherit["line"]))
        return result

    def close(self) -> None:
        if self._worker:
            self._worker.close()
        self._worker = self._opened = None


def _caller_id(path: str, chain: list[str], known: dict[str, Symbol]) -> str:
    """The innermost enclosing symbol that is on the map, else the file itself."""
    for qual in chain:
        sid = symbol_id(path, qual)
        if sid in known:
            return sid
    return path


def _target_id(target: dict, known: dict[str, Symbol]) -> str | None:
    """The map symbol a checker target stands for, if it is on the map."""
    file = target["file"]
    if "qual" in target:
        sid = symbol_id(file, target["qual"])
        return sid if sid in known else None
    for qual in target.get("owners", []):  # a local function: the innermost symbol that owns it
        sid = symbol_id(file, qual)
        if sid in known:
            return sid
    return file if file in known else None


def _classify(site: dict, known: dict[str, Symbol], by_name: dict[str, list[Symbol]]) -> tuple[str, list[str]]:
    """Tier for one call site. The checker's answer wins; only without one does the name decide."""
    target = site.get("target")
    sid = target and _target_id(target, known)
    if sid:
        return "resolved", [sid]
    candidates = list(dict.fromkeys(
        sid for c in site.get("candidates", []) if (sid := _target_id(c, known))))
    if len(candidates) == 1:
        return "resolved", candidates
    if candidates:
        return classify_by_name(candidates)
    if site.get("external"):
        return "external", []
    name = site.get("name")
    if not name:
        return "external", []  # calls on call results or computed members: not tracked
    kinds = NAME_MATCH_KINDS.get(site.get("form", "call"), ("function", "class"))
    return classify_by_name([s.id for s in by_name.get(name, []) if s.kind in kinds])
