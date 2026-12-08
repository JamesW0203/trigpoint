"""Static analysis of a Python repository with the standard-library ``ast``.

Rules build the skeleton: every edge here comes from the source text, never
from a model. Each call site is classified into one tier:

* ``resolved``  – exactly one target, proven by scope/import/self rules
* ``ambiguous`` – a handful of same-named candidates in the repo (all kept)
* ``unresolved`` – could be repo code, but too many candidates to say
* ``external``  – cannot be repo code (builtin, third-party import, or no repo
  symbol carries that name); not drawn and not counted against coverage

AI-inferred edges (tier ``inferred``) are a separate, later pass and are never
produced here.
"""
from __future__ import annotations

import ast
import builtins
import os
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

MAX_CANDIDATES = 5

SKIP_DIRS = {
    ".git", ".hg", ".svn", ".venv", "venv", "env", ".env", "node_modules",
    "__pycache__", ".tox", ".nox", ".mypy_cache", ".pytest_cache", ".ruff_cache",
    "build", "dist", "site-packages", ".eggs", ".idea", ".vscode", ".trigpoint",
}

BUILTIN_NAMES = set(dir(builtins))


@dataclass
class Symbol:
    id: str
    kind: str  # module | class | function | method
    name: str
    module: str
    parent: str | None
    file: str
    line: int
    end_line: int
    doc: str = ""
    signature: str = ""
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


@dataclass
class IndexResult:
    root: Path
    symbols: dict[str, Symbol]
    edges: list[Edge]
    stats: dict[str, ModuleStats]
    files: dict[str, tuple[int, int]]  # relpath -> (size, mtime_ns)


# --------------------------------------------------------------------------- #
# discovery
# --------------------------------------------------------------------------- #

def iter_python_files(root: Path):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(
            d for d in dirnames
            if d not in SKIP_DIRS and not d.startswith(".") and not d.endswith(".egg-info")
        )
        for name in sorted(filenames):
            if name.endswith(".py"):
                yield Path(dirpath) / name


def module_name_for(path: Path) -> str:
    """Dotted module name: walk up while the directory is a package.

    The walk does not stop at the analysed root: when the root is itself a
    package (trigpoint started inside ``pkg/``), its modules are still named
    ``pkg.x``, so absolute imports like ``from pkg.x import y`` resolve.
    """
    parts = [] if path.name == "__init__.py" else [path.stem]
    directory = path.parent
    while (directory / "__init__.py").exists() and directory.parent != directory:
        parts.insert(0, directory.name)
        directory = directory.parent
    return ".".join(parts)


def file_signature(root: Path) -> dict[str, tuple[int, int]]:
    out = {}
    for p in iter_python_files(root):
        try:
            st = p.stat()
        except OSError:
            continue
        out[p.relative_to(root).as_posix()] = (st.st_size, st.st_mtime_ns)
    return out


# --------------------------------------------------------------------------- #
# pass 1: definitions and import bindings
# --------------------------------------------------------------------------- #

@dataclass
class ModuleInfo:
    name: str
    path: Path
    rel: str
    tree: ast.Module | None
    is_package: bool
    bindings: dict[str, str] = field(default_factory=dict)  # local name -> dotted target
    star_imports: list[str] = field(default_factory=list)
    import_lines: list[tuple[str, int]] = field(default_factory=list)  # (dotted target, line)


def _first_doc_line(node) -> str:
    doc = ast.get_docstring(node, clean=True) or ""
    return doc.strip().splitlines()[0][:200] if doc.strip() else ""


def _signature(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    try:
        args = ast.unparse(node.args)
    except Exception:  # pragma: no cover - very old/odd syntax
        args = "..."
    ret = ""
    if node.returns is not None:
        try:
            ret = " -> " + ast.unparse(node.returns)
        except Exception:
            pass
    prefix = "async def " if isinstance(node, ast.AsyncFunctionDef) else "def "
    return f"{prefix}{node.name}({args}){ret}"


def _resolve_relative(module: ModuleInfo, level: int, name: str | None) -> str:
    if level == 0:
        return name or ""
    parts = module.name.split(".")
    if not module.is_package:
        parts = parts[:-1]
    if level > 1:
        parts = parts[: len(parts) - (level - 1)] if level - 1 <= len(parts) else []
    base = ".".join(parts)
    if name:
        return f"{base}.{name}" if base else name
    return base


def _collect_defs(mod: ModuleInfo, symbols: dict[str, Symbol]) -> None:
    tree = mod.tree
    assert tree is not None

    def visit_body(body, parent_id: str, parent_kind: str):
        for node in body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                sid = f"{parent_id}.{node.name}"
                kind = "method" if parent_kind == "class" else "function"
                symbols[sid] = Symbol(
                    id=sid, kind=kind, name=node.name, module=mod.name, parent=parent_id,
                    file=mod.rel, line=node.lineno, end_line=getattr(node, "end_lineno", node.lineno),
                    doc=_first_doc_line(node), signature=_signature(node),
                )
            elif isinstance(node, ast.ClassDef):
                sid = f"{parent_id}.{node.name}"
                bases = []
                for b in node.bases:
                    try:
                        bases.append(ast.unparse(b))
                    except Exception:
                        pass
                symbols[sid] = Symbol(
                    id=sid, kind="class", name=node.name, module=mod.name, parent=parent_id,
                    file=mod.rel, line=node.lineno, end_line=getattr(node, "end_lineno", node.lineno),
                    doc=_first_doc_line(node), signature=f"class {node.name}({', '.join(bases)})" if bases else f"class {node.name}",
                    bases=bases,
                )
                visit_body(node.body, sid, "class")
            elif isinstance(node, (ast.If, ast.Try)) and parent_kind == "module":
                # defs guarded by `if TYPE_CHECKING:` / try-import fallbacks
                for sub in (getattr(node, "body", []), getattr(node, "orelse", []),
                            getattr(node, "finalbody", [])):
                    visit_body(sub, parent_id, parent_kind)
                for h in getattr(node, "handlers", []):
                    visit_body(h.body, parent_id, parent_kind)

    visit_body(tree.body, mod.name, "module")

    # import bindings (module-level and function-level imports both count)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                if a.asname:
                    mod.bindings[a.asname] = a.name
                else:
                    top = a.name.split(".")[0]
                    mod.bindings.setdefault(top, top)
                mod.import_lines.append((a.name, node.lineno))
        elif isinstance(node, ast.ImportFrom):
            base = _resolve_relative(mod, node.level or 0, node.module)
            for a in node.names:
                if a.name == "*":
                    mod.star_imports.append(base)
                    mod.import_lines.append((base, node.lineno))
                    continue
                target = f"{base}.{a.name}" if base else a.name
                mod.bindings[a.asname or a.name] = target
                mod.import_lines.append((target, node.lineno))


# --------------------------------------------------------------------------- #
# pass 2: call resolution
# --------------------------------------------------------------------------- #

class Resolver:
    def __init__(self, modules: dict[str, ModuleInfo], symbols: dict[str, Symbol]):
        self.modules = modules
        self.symbols = symbols
        self.by_name: dict[str, list[str]] = defaultdict(list)
        for s in symbols.values():
            if s.kind != "module":
                self.by_name[s.name].append(s.id)
        self.top_packages = {m.split(".")[0] for m in modules}

    # -- dotted targets ------------------------------------------------------
    def resolve_dotted(self, dotted: str) -> str | None:
        """Map an import target like ``pkg.mod.func`` to a repo symbol id."""
        return self._resolve_dotted(dotted, visited=set())

    def _resolve_dotted(self, dotted: str, visited: set[tuple[str, str]]) -> str | None:
        if not dotted:
            return None
        if dotted in self.symbols:
            return dotted
        module = self.module_of_dotted(dotted)
        if module is None:
            return None
        rest = dotted[len(module) + 1:]
        name, _, more = rest.partition(".")
        # A successful lookup ends the whole search, so meeting a (module, name)
        # pair again means it failed or loops: import cycles, or star imports of
        # modules missing from the repo, which would otherwise come back here
        # with an ever longer name (pkg.missing.missing.missing...).
        if (module, name) in visited:
            return None
        visited.add((module, name))
        # follow re-exports: `name` bound in `module` by an import or a star import
        target = self.modules[module].bindings.get(name)
        if target:
            return self._resolve_dotted(f"{target}.{more}" if more else target, visited)
        for star in self.modules[module].star_imports:
            found = self._resolve_dotted(f"{star}.{rest}", visited)
            if found:
                return found
        return None

    def is_repo_target(self, dotted: str) -> bool:
        return dotted.split(".")[0] in self.top_packages

    def module_of_dotted(self, dotted: str) -> str | None:
        d = dotted
        while d:
            if d in self.modules:
                return d
            d = d.rpartition(".")[0]
        return None

    # -- classes ---------------------------------------------------------------
    def class_mro(self, class_id: str, seen=None) -> list[str]:
        seen = seen or set()
        if class_id in seen or class_id not in self.symbols:
            return []
        seen.add(class_id)
        out = [class_id]
        cls = self.symbols[class_id]
        mod = self.modules.get(cls.module)
        for b in cls.bases:
            base_id = self.resolve_name_dotted(b, mod) if mod else None
            if base_id and self.symbols.get(base_id, None) and self.symbols[base_id].kind == "class":
                out.extend(self.class_mro(base_id, seen))
        return out

    def find_method(self, class_id: str, name: str) -> str | None:
        for c in self.class_mro(class_id):
            mid = f"{c}.{name}"
            if mid in self.symbols:
                return mid
        return None

    def resolve_name_dotted(self, expr_text: str, mod: ModuleInfo) -> str | None:
        """Resolve 'Name' or 'a.b.Name' written inside ``mod``."""
        first, _, rest = expr_text.partition(".")
        local = f"{mod.name}.{first}"
        if local in self.symbols:
            base = local
        elif first in mod.bindings:
            base = mod.bindings[first]
        else:
            return None
        return self.resolve_dotted(f"{base}.{rest}" if rest else base)

    # -- calls -----------------------------------------------------------------
    def name_candidates(self, name: str, kinds: tuple[str, ...]) -> list[str]:
        return [sid for sid in self.by_name.get(name, []) if self.symbols[sid].kind in kinds]

    def classify(self, func: ast.expr, mod: ModuleInfo, enclosing_class: str | None,
                 local_names: set[str]) -> tuple[str, list[str]]:
        """Return (tier, targets) for one call expression."""
        if isinstance(func, ast.Name):
            n = func.id
            if n in local_names:
                return self._by_name_fallback(n, ("function", "class"))
            local = f"{mod.name}.{n}"
            if local in self.symbols:
                return "resolved", [local]
            if n in mod.bindings:
                target = mod.bindings[n]
                sid = self.resolve_dotted(target)
                if sid:
                    return "resolved", [sid]
                if not self.is_repo_target(target):
                    return "external", []
                return self._by_name_fallback(n, ("function", "class"))
            for star in mod.star_imports:
                sid = self.resolve_dotted(f"{star}.{n}")
                if sid:
                    return "resolved", [sid]
            if n in BUILTIN_NAMES:
                return "external", []
            return self._by_name_fallback(n, ("function", "class"))

        if isinstance(func, ast.Attribute):
            attr = func.attr
            val = func.value
            # self.x() / cls.x()
            if isinstance(val, ast.Name) and val.id in ("self", "cls") and enclosing_class:
                mid = self.find_method(enclosing_class, attr)
                if mid:
                    return "resolved", [mid]
                return self._by_name_fallback(attr, ("method",))
            # super().x()
            if (isinstance(val, ast.Call) and isinstance(val.func, ast.Name)
                    and val.func.id == "super" and enclosing_class):
                for c in self.class_mro(enclosing_class)[1:]:
                    mid = f"{c}.{attr}"
                    if mid in self.symbols:
                        return "resolved", [mid]
                return "external", []
            # module.attr() / Class.attr() / pkg.mod.attr()
            dotted = _dotted(val)
            if dotted and dotted.split(".")[0] not in local_names:
                first = dotted.split(".")[0]
                if first in mod.bindings or f"{mod.name}.{first}" in self.symbols:
                    base = self.resolve_name_dotted(dotted, mod)
                    if base:
                        bsym = self.symbols[base]
                        if bsym.kind == "class":
                            mid = self.find_method(base, attr)
                            if mid:
                                return "resolved", [mid]
                        cand = f"{base}.{attr}"
                        if cand in self.symbols:
                            return "resolved", [cand]
                        sid = self.resolve_dotted(cand)
                        if sid:
                            return "resolved", [sid]
                    else:
                        target = mod.bindings.get(first)
                        if target is not None and not self.is_repo_target(target):
                            return "external", []
                        rest = dotted[len(first):]
                        full = f"{target}{rest}.{attr}" if target else None
                        if full:
                            sid = self.resolve_dotted(full)
                            if sid:
                                return "resolved", [sid]
            return self._by_name_fallback(attr, ("method", "function"))

        return "external", []  # calls on call results / subscripts: not tracked yet

    def _by_name_fallback(self, name: str, kinds: tuple[str, ...]) -> tuple[str, list[str]]:
        if name.startswith("__") and name.endswith("__"):
            return "external", []
        cands = self.name_candidates(name, kinds)
        if not cands:
            return "external", []
        if len(cands) <= MAX_CANDIDATES:
            return "ambiguous", cands
        return "unresolved", []


def _dotted(node: ast.expr) -> str | None:
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
        return ".".join(reversed(parts))
    return None


def _local_names(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> set[str]:
    names = set()
    a = fn.args
    for arg in [*a.posonlyargs, *a.args, *a.kwonlyargs]:
        names.add(arg.arg)
    if a.vararg:
        names.add(a.vararg.arg)
    if a.kwarg:
        names.add(a.kwarg.arg)
    for node in ast.walk(fn):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            names.add(node.id)
    names.discard("self")
    names.discard("cls")
    return names


class _CallCollector(ast.NodeVisitor):
    """Walk one module; attribute each call to its innermost indexed symbol."""

    def __init__(self, mod: ModuleInfo, resolver: Resolver, symbols: dict[str, Symbol]):
        self.mod = mod
        self.r = resolver
        self.symbols = symbols
        self.stack: list[str] = [mod.name]
        self.class_stack: list[str | None] = [None]
        self.locals_stack: list[set[str]] = [set()]
        self.calls: dict[tuple[str, str, str], list[int]] = defaultdict(list)
        self.stats = ModuleStats()

    def _visit_def(self, node):
        sid = f"{self.stack[-1]}.{node.name}"
        indexed = sid in self.symbols
        if indexed:
            self.stack.append(sid)
            self.class_stack.append(self.class_stack[-1] if self.symbols[sid].kind == "method" else None)
        self.locals_stack.append(self.locals_stack[-1] | _local_names(node))
        for d in node.decorator_list:
            self.visit(d)
        for stmt in node.body:
            self.visit(stmt)
        self.locals_stack.pop()
        if indexed:
            self.stack.pop()
            self.class_stack.pop()

    visit_FunctionDef = _visit_def
    visit_AsyncFunctionDef = _visit_def

    def visit_ClassDef(self, node):
        sid = f"{self.stack[-1]}.{node.name}"
        indexed = sid in self.symbols
        for b in node.bases:
            self.visit(b)
        if indexed:
            self.stack.append(sid)
            self.class_stack.append(sid)
        for stmt in node.body:
            self.visit(stmt)
        if indexed:
            self.stack.pop()
            self.class_stack.pop()

    def visit_Call(self, node: ast.Call):
        tier, targets = self.r.classify(node.func, self.mod, self.class_stack[-1], self.locals_stack[-1])
        setattr(self.stats, tier, getattr(self.stats, tier) + 1)
        src = self.stack[-1]
        for t in targets:
            if t != src:
                self.calls[(src, t, tier)].append(node.lineno)
        self.generic_visit(node)


# --------------------------------------------------------------------------- #
# entry point
# --------------------------------------------------------------------------- #

def index_repository(root: Path, progress=None) -> IndexResult:
    root = root.resolve()
    modules: dict[str, ModuleInfo] = {}
    symbols: dict[str, Symbol] = {}
    stats: dict[str, ModuleStats] = {}
    files: dict[str, tuple[int, int]] = {}

    paths = list(iter_python_files(root))
    for i, path in enumerate(paths):
        rel = path.relative_to(root).as_posix()
        try:
            st = path.stat()
            files[rel] = (st.st_size, st.st_mtime_ns)
            source = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        name = module_name_for(path)
        if name in modules:  # two roots define the same module name; keep the first
            continue
        tree, err = None, ""
        try:
            tree = ast.parse(source, filename=rel)
        except SyntaxError as e:
            err = f"SyntaxError line {e.lineno}: {e.msg}"
        info = ModuleInfo(name=name, path=path, rel=rel, tree=tree, is_package=path.name == "__init__.py")
        modules[name] = info
        n_lines = source.count("\n") + 1
        symbols[name] = Symbol(
            id=name, kind="module", name=name.rpartition(".")[2], module=name, parent=None,
            file=rel, line=1, end_line=n_lines, doc=_first_doc_line(tree) if tree else "",
        )
        stats[name] = ModuleStats(parse_error=err)
        if tree is not None:
            _collect_defs(info, symbols)
        if progress:
            progress("parse", i + 1, len(paths))

    resolver = Resolver(modules, symbols)
    edges: list[Edge] = []

    for s in symbols.values():
        if s.parent:
            edges.append(Edge(s.parent, s.id, "contains", "resolved", 1, s.line))
        if s.kind == "class":
            mod = modules.get(s.module)
            for b in s.bases:
                bid = resolver.resolve_name_dotted(b, mod) if mod else None
                if bid and symbols.get(bid) and symbols[bid].kind == "class":
                    edges.append(Edge(s.id, bid, "inherits", "resolved", 1, s.line))

    for i, mod in enumerate(modules.values()):
        if mod.tree is None:
            continue
        seen_imports: dict[str, int] = {}
        for target, line in mod.import_lines:
            tmod = resolver.module_of_dotted(target)
            if tmod and tmod != mod.name and resolver.is_repo_target(target):
                seen_imports.setdefault(tmod, line)
        for tmod, line in seen_imports.items():
            edges.append(Edge(mod.name, tmod, "imports", "resolved", 1, line))

        cc = _CallCollector(mod, resolver, symbols)
        cc.visit(mod.tree)
        stats[mod.name].resolved += cc.stats.resolved
        stats[mod.name].ambiguous += cc.stats.ambiguous
        stats[mod.name].unresolved += cc.stats.unresolved
        stats[mod.name].external += cc.stats.external
        for (src, dst, tier), lines in cc.calls.items():
            edges.append(Edge(src, dst, "calls", tier, len(lines), min(lines)))
        if progress:
            progress("resolve", i + 1, len(modules))

    return IndexResult(root=root, symbols=symbols, edges=edges, stats=stats, files=files)
