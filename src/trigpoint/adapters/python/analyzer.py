"""Python analyser, built on the standard-library ``ast``.

Inside this module symbols are named the Python way (``shop.models.Order.total``),
because that is how imports refer to them. Only at the boundary are they turned
into the code map's ids (``shop/models.py::Order.total``).
"""
from __future__ import annotations

import ast
import builtins
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from trigpoint.codemap.discovery import Layout
from trigpoint.codemap.model import (
    CallAnalysis, CallStats, Edge, ScanResult, SourceFile, Symbol, classify_by_name, symbol_id,
)

BUILTIN_NAMES = set(dir(builtins))


@dataclass
class _PySymbol:
    dotted: str
    kind: str  # module | class | function | method
    name: str
    module: str  # dotted name of the defining module
    parent: str | None
    line: int
    end_line: int
    doc: str = ""
    signature: str = ""
    bases: list[str] = field(default_factory=list)  # raw base expressions (classes)


@dataclass
class ModuleInfo:
    name: str  # dotted module name
    file: str  # path relative to the repository root
    tree: ast.Module | None
    is_package: bool
    bindings: dict[str, str] = field(default_factory=dict)  # local name -> dotted target
    star_imports: list[str] = field(default_factory=list)
    import_lines: list[tuple[str, int]] = field(default_factory=list)  # (dotted target, line)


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


def _unique_module_name(name: str, rel: str, taken: dict[str, ModuleInfo]) -> str:
    """Two files can claim one dotted name (e.g. conftest.py in two test folders
    without __init__.py). Imports reach the first; the others are still mapped,
    under a name made from their path."""
    if name not in taken:
        return name
    base = rel.removesuffix("/__init__.py").removesuffix(".py").replace("/", ".")
    candidate, n = base, 2
    while candidate in taken:
        candidate, n = f"{base}#{n}", n + 1
    return candidate


# --------------------------------------------------------------------------- #
# definitions and import bindings
# --------------------------------------------------------------------------- #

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


def _collect_defs(mod: ModuleInfo, symbols: dict[str, _PySymbol]) -> None:
    tree = mod.tree
    assert tree is not None

    def visit_body(body, parent: str, parent_kind: str):
        for node in body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                dotted = f"{parent}.{node.name}"
                symbols[dotted] = _PySymbol(
                    dotted=dotted, kind="method" if parent_kind == "class" else "function",
                    name=node.name, module=mod.name, parent=parent, line=node.lineno,
                    end_line=getattr(node, "end_lineno", node.lineno),
                    doc=_first_doc_line(node), signature=_signature(node),
                )
            elif isinstance(node, ast.ClassDef):
                dotted = f"{parent}.{node.name}"
                bases = []
                for b in node.bases:
                    try:
                        bases.append(ast.unparse(b))
                    except Exception:
                        pass
                symbols[dotted] = _PySymbol(
                    dotted=dotted, kind="class", name=node.name, module=mod.name, parent=parent,
                    line=node.lineno, end_line=getattr(node, "end_lineno", node.lineno),
                    doc=_first_doc_line(node),
                    signature=f"class {node.name}({', '.join(bases)})" if bases else f"class {node.name}",
                    bases=bases,
                )
                visit_body(node.body, dotted, "class")
            elif isinstance(node, (ast.If, ast.Try)) and parent_kind == "module":
                # defs guarded by `if TYPE_CHECKING:` / try-import fallbacks
                for sub in (getattr(node, "body", []), getattr(node, "orelse", []),
                            getattr(node, "finalbody", [])):
                    visit_body(sub, parent, parent_kind)
                for h in getattr(node, "handlers", []):
                    visit_body(h.body, parent, parent_kind)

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
# call resolution
# --------------------------------------------------------------------------- #

class Resolver:
    def __init__(self, modules: dict[str, ModuleInfo], symbols: dict[str, _PySymbol]):
        self.modules = modules
        self.symbols = symbols
        self.by_name: dict[str, list[str]] = defaultdict(list)
        for s in symbols.values():
            if s.kind != "module":
                self.by_name[s.name].append(s.dotted)
        self.top_packages = {m.split(".")[0] for m in modules}

    # -- dotted targets ------------------------------------------------------
    def resolve_dotted(self, dotted: str) -> str | None:
        """Map an import target like ``pkg.mod.func`` to a repo symbol."""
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
        return classify_by_name(self.name_candidates(name, kinds))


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

    def __init__(self, mod: ModuleInfo, resolver: Resolver, symbols: dict[str, _PySymbol]):
        self.mod = mod
        self.r = resolver
        self.symbols = symbols
        self.stack: list[str] = [mod.name]
        self.class_stack: list[str | None] = [None]
        self.locals_stack: list[set[str]] = [set()]
        self.calls: dict[tuple[str, str, str], list[int]] = defaultdict(list)
        self.stats = CallStats()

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
        self.stats.count(tier)
        src = self.stack[-1]
        for t in targets:
            if t != src:
                self.calls[(src, t, tier)].append(node.lineno)
        self.generic_visit(node)


# --------------------------------------------------------------------------- #
# the whole repository, parsed once per change
# --------------------------------------------------------------------------- #

@dataclass
class _ParsedRepo:
    modules: dict[str, ModuleInfo]  # dotted name -> module
    module_of_file: dict[str, ModuleInfo]
    symbols: dict[str, _PySymbol]  # dotted name -> symbol
    resolver: Resolver
    parse_errors: dict[str, str]

    def map_id(self, dotted: str) -> str:
        """``shop.models.Order.total`` -> ``shop/models.py::Order.total``."""
        sym = self.symbols[dotted]
        mod = self.modules[sym.module]
        return symbol_id(mod.file, dotted[len(mod.name) + 1:] if dotted != mod.name else "")


def _parse_repo(root: Path, files: list[SourceFile]) -> _ParsedRepo:
    modules: dict[str, ModuleInfo] = {}
    symbols: dict[str, _PySymbol] = {}
    errors: dict[str, str] = {}
    for f in files:
        path = root / f.path
        try:
            source = path.read_text(encoding="utf-8", errors="replace")
        except OSError as e:
            errors[f.path] = f"unreadable: {e.strerror}"
            continue
        name = _unique_module_name(module_name_for(path), f.path, modules)
        tree = None
        try:
            tree = ast.parse(source, filename=f.path)
        except SyntaxError as e:
            errors[f.path] = f"SyntaxError line {e.lineno}: {e.msg}"
        info = ModuleInfo(name=name, file=f.path, tree=tree, is_package=path.name == "__init__.py")
        modules[name] = info
        symbols[name] = _PySymbol(
            dotted=name, kind="module", name=name.rpartition(".")[2], module=name, parent=None,
            line=1, end_line=source.count("\n") + 1, doc=_first_doc_line(tree) if tree else "",
        )
        if tree is not None:
            _collect_defs(info, symbols)
    return _ParsedRepo(modules=modules, module_of_file={m.file: m for m in modules.values()},
                       symbols=symbols, resolver=Resolver(modules, symbols), parse_errors=errors)


class PythonAnalyzer:
    languages = frozenset({"python"})

    def __init__(self) -> None:
        self._parsed: _ParsedRepo | None = None
        self._parsed_key: tuple | None = None

    def _repo(self, root: Path, layout: Layout) -> _ParsedRepo:
        files = layout.files_in(self.languages)
        key = (str(root), tuple((f.path, f.size, f.mtime_ns) for f in files))
        if self._parsed is None or key != self._parsed_key:
            self._parsed, self._parsed_key = _parse_repo(root, files), key
        return self._parsed

    def scan(self, root: Path, layout: Layout) -> ScanResult:
        repo = self._repo(root, layout)
        result = ScanResult(parse_errors=dict(repo.parse_errors))
        for s in repo.symbols.values():
            mod = repo.modules[s.module]
            result.symbols.append(Symbol(
                id=repo.map_id(s.dotted), kind=s.kind, name=s.name if s.kind != "module" else Path(mod.file).name,
                file=mod.file, parent=repo.map_id(s.parent) if s.parent else None,
                line=s.line, end_line=s.end_line, language="python", doc=s.doc, signature=s.signature,
            ))
        for mod in repo.modules.values():
            first_line: dict[str, int] = {}
            for target, line in mod.import_lines:
                tmod = repo.resolver.module_of_dotted(target)
                if tmod and tmod != mod.name and repo.resolver.is_repo_target(target):
                    first_line.setdefault(repo.modules[tmod].file, line)
            for target_file, line in first_line.items():
                result.edges.append(Edge(mod.file, target_file, "imports", "resolved", 1, line))
        return result

    def analyze_calls(self, root: Path, layout: Layout, paths: list[str],
                      symbols: list[Symbol]) -> CallAnalysis:
        repo = self._repo(root, layout)
        result = CallAnalysis()
        for path in paths:
            mod = repo.module_of_file.get(path)
            if mod is None:
                continue
            if mod.tree is None:
                result.stats[path] = CallStats()  # its parse error is already on the map
                continue
            collector = _CallCollector(mod, repo.resolver, repo.symbols)
            collector.visit(mod.tree)
            result.stats[path] = collector.stats
            for (src, dst, tier), lines in collector.calls.items():
                result.edges.append(Edge(repo.map_id(src), repo.map_id(dst), "calls", tier, len(lines), min(lines)))
            for s in repo.symbols.values():
                if s.kind != "class" or s.module != mod.name:
                    continue
                for base in s.bases:
                    base_id = repo.resolver.resolve_name_dotted(base, mod)
                    if base_id and repo.symbols.get(base_id) and repo.symbols[base_id].kind == "class":
                        result.edges.append(Edge(repo.map_id(s.dotted), repo.map_id(base_id),
                                                 "inherits", "resolved", 1, s.line))
        return result

    def close(self) -> None:
        self._parsed = self._parsed_key = None
