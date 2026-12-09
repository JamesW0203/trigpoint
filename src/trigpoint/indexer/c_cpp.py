"""Static analysis of C and C++ with tree-sitter.

There is no import system to follow, so the rules lean on what a C/C++
compiler and linker would see:

* ``#include`` builds a file graph. Quoted includes resolve next to the
  including file, then against include roots (``-I`` flags from
  ``compile_commands.json`` when present, directories named ``include``,
  ``src`` and the repo root), then by unique path suffix.
* A free function call ``f()`` is **resolved** when ``f`` is declared or
  defined in the calling file or something it (transitively) includes and the
  repository has exactly one matching definition (static functions only count
  in their own file). Namespaces narrow the candidates.
* ``Foo::bar()``, ``ns::f()``, ``this->m()``, implicit-``this`` calls inside
  methods (searching base classes), and ``obj.m()`` / ``p->m()`` where the
  local's declared type is a repository class are resolved by scope.
* Everything else that names a repository function is a name match
  (**ambiguous** / **unresolved**); names the repository never defines (libc,
  the STL, other libraries) are **external**.

Methods defined outside their class (``void Foo::bar() {}``) are indexed in
the file that defines them; their id carries the class (``a.cpp#ns::Foo::bar``).
Macros are not expanded, so calls hidden in macros are not seen; decoration
macros (``SPDLOG_API``, ``FMT_INLINE``, namespace BEGIN/END macros) are blanked
first so the declarations behind them still parse (see ``c_macros``).
"""
from __future__ import annotations

import json
import os
import re
import shlex
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from trigpoint.i18n import tr
from trigpoint.indexer.c_macros import Macros
from trigpoint.indexer.model import (
    CallSite,
    Edge,
    IndexResult,
    ModuleStats,
    Symbol,
    fallback_tier,
)

MAX_FILE_BYTES = 2_000_000
MAX_INCLUDE_DEPTH = 64

_PARSERS: dict[str, object] = {}


def _parser(lang: str):
    if lang not in _PARSERS:
        from tree_sitter import Language, Parser

        if lang == "c":
            import tree_sitter_c as g
        else:
            import tree_sitter_cpp as g
        _PARSERS[lang] = Parser(Language(g.language()))
    return _PARSERS[lang]


def _text(node) -> str:
    return node.text.decode("utf-8", errors="replace") if node is not None else ""


def _line(node) -> int:
    return node.start_point[0] + 1


CONTAINERS = {"preproc_if", "preproc_ifdef", "preproc_else", "preproc_elif", "preproc_elifdef",
              "linkage_specification", "declaration_list", "export_declaration"}
CLASS_TYPES = {"class_specifier", "struct_specifier", "union_specifier"}
DECLARATOR_WRAPPERS = {"pointer_declarator", "reference_declarator", "parenthesized_declarator",
                       "attributed_declarator", "init_declarator", "array_declarator"}


def _function_declarator(node):
    """The function_declarator inside a declarator chain, if any."""
    while node is not None:
        if node.type == "function_declarator":
            return node
        if node.type in DECLARATOR_WRAPPERS:
            node = node.child_by_field_name("declarator")
            continue
        return None
    return None


def _declared_name(fdecl) -> str:
    """``Foo::bar`` / ``bar`` / ``operator==`` / ``~Foo`` from a function_declarator."""
    d = fdecl.child_by_field_name("declarator")
    return re.sub(r"\s+", "", _text(d))


def _plain(name: str) -> str:
    """Strip template arguments: ``Base<int>`` → ``Base``."""
    out, depth = [], 0
    for ch in name:
        if ch == "<":
            depth += 1
        elif ch == ">":
            depth = max(0, depth - 1)
        elif depth == 0:
            out.append(ch)
    return "".join(out).strip()


def _comment_text(node, raw: bytes) -> str:
    """A comment as written: from the original bytes, not the macro-blanked ones."""
    if raw:
        return raw[node.start_byte:node.end_byte].decode("utf-8", errors="replace")
    return _text(node)


def _doc_before(node, raw: bytes = b"") -> str:
    prev = node.prev_sibling
    if prev is None or prev.type != "comment" or prev.end_point[0] < node.start_point[0] - 1:
        return ""
    for raw_line in _comment_text(prev, raw).splitlines():
        line = raw_line.strip().lstrip("/*!<").strip().rstrip("*/").strip()
        if line and not line.startswith(("@", "\\")):
            return line[:200]
    return ""


def _signature(node) -> str:
    body = node.child_by_field_name("body")
    end = body.start_byte if body is not None else node.end_byte
    raw = node.text[: end - node.start_byte].decode("utf-8", errors="replace")
    return re.sub(r"\s+", " ", raw).strip()[:200]


# --------------------------------------------------------------------------- #
# include roots from compile_commands.json
# --------------------------------------------------------------------------- #

def find_compdb(root: Path) -> Path | None:
    """The user's compilation database: $TRIGPOINT_COMPDB, the repo root, or a
    build directory up to two levels down (build/, out/Debug/, cmake-build-*/…).
    Shared by the include rules here and by scip-clang."""
    env = os.environ.get("TRIGPOINT_COMPDB")
    if env:
        p = Path(env).expanduser()
        p = p / "compile_commands.json" if p.is_dir() else p
        return p if p.is_file() else None
    if (root / "compile_commands.json").is_file():
        return root / "compile_commands.json"
    found: list[Path] = []
    for pattern in ("*/compile_commands.json", "*/*/compile_commands.json"):
        for p in root.glob(pattern):
            if not ({".git", "node_modules"} & set(p.relative_to(root).parts)):
                found.append(p)
    return max(found, key=lambda p: p.stat().st_mtime) if found else None


def _compile_db_includes(root: Path) -> list[str]:
    """``-I`` directories (repo-relative) from the repository's compile_commands.json."""
    out: list[str] = []
    found = find_compdb(root)
    for db in [found] if found else []:
        try:
            entries = json.loads(db.read_text())
        except (OSError, ValueError):
            continue
        for e in entries if isinstance(entries, list) else []:
            args = e.get("arguments") or shlex.split(e.get("command", ""), posix=True)
            cwd = Path(e.get("directory") or root)
            for i, a in enumerate(args):
                inc = None
                if a in ("-I", "-isystem", "-iquote") and i + 1 < len(args):
                    inc = args[i + 1]
                elif a.startswith("-I") and len(a) > 2:
                    inc = a[2:]
                if inc:
                    p = (cwd / inc).resolve()
                    try:
                        rel = p.relative_to(root).as_posix()
                    except ValueError:
                        continue
                    rel = "" if rel == "." else rel
                    if rel not in out:
                        out.append(rel)
    return out


# --------------------------------------------------------------------------- #
# the indexer
# --------------------------------------------------------------------------- #

@dataclass
class FuncDef:
    sid: str
    qual: str  # ns::Class::name
    name: str
    scope: str  # ns::Class (or ns)
    file: str
    static: bool
    node: object


@dataclass
class CModule:
    rel: str
    lang: str
    root_node: object
    includes: list[tuple[str, int]] = field(default_factory=list)  # (repo file, line)
    def_nodes: dict[tuple[int, int], tuple[str, str, str]] = field(default_factory=dict)  # -> (sid, scope, ns)
    raw: bytes = b""  # the source before macro blanking, for comments


class CIndexer:
    def __init__(self, root: Path, files: set[str]):
        self.root = root
        self.files = files
        self.modules: dict[str, CModule] = {}
        self.symbols: dict[str, Symbol] = {}
        self.stats: dict[str, ModuleStats] = {}
        self.edges: list[Edge] = []
        self.sites: list[CallSite] = []
        self.funcs: list[FuncDef] = []
        self.funcs_by_qual: dict[str, list[FuncDef]] = defaultdict(list)
        self.funcs_by_name: dict[str, list[FuncDef]] = defaultdict(list)
        self.declared_in: dict[str, set[str]] = defaultdict(set)  # function name -> files declaring it
        self.classes: dict[str, str] = {}  # qual -> sid (first definition wins)
        self.classes_by_name: dict[str, list[str]] = defaultdict(list)
        self.class_bases: dict[str, list[str]] = {}
        self.class_ns: dict[str, str] = {}
        self.class_fields: dict[str, dict[str, str | None]] = defaultdict(dict)  # class qual -> field -> type
        self.include_roots: list[str] = []
        self.by_suffix: dict[str, list[str]] = defaultdict(list)
        self._visible: dict[str, frozenset[str]] = {}

    # -- pass 1: definitions -----------------------------------------------------
    def add_symbol(self, mod: CModule, node, qual: str, name: str, kind: str, parent: str, doc: str,
                   sig: str) -> str | None:
        sid = f"{mod.rel}#{qual}"
        if sid in self.symbols:
            return None
        self.symbols[sid] = Symbol(id=sid, kind=kind, name=name, module=mod.rel, parent=parent, file=mod.rel,
                                   line=_line(node), end_line=node.end_point[0] + 1, doc=doc, signature=sig,
                                   lang=mod.lang)
        return sid

    def collect(self, mod: CModule) -> None:
        self._walk_decls(mod, mod.root_node, ns="", cls=None)

    def _walk_decls(self, mod: CModule, node, ns: str, cls: tuple[str, str] | None) -> None:
        """Walk declarations at namespace/class level (not into function bodies)."""
        for child in node.named_children:
            t = child.type
            if t == "preproc_include":
                path = child.child_by_field_name("path")
                if path is not None:
                    spec = _text(path)[1:-1] if path.type in ("string_literal", "system_lib_string") else ""
                    target = self.resolve_include(spec, mod.rel, quoted=path.type == "string_literal")
                    if target and target != mod.rel:
                        mod.includes.append((target, _line(child)))
            elif t in CONTAINERS:
                self._walk_decls(mod, child, ns, cls)
            elif t == "namespace_definition":
                name = _text(child.child_by_field_name("name"))
                body = child.child_by_field_name("body")
                if body is not None:
                    self._walk_decls(mod, body, f"{ns}::{name}".strip(":") if name else ns, cls)
            elif t == "template_declaration":
                self._walk_decls(mod, child, ns, cls)
            elif t == "function_definition":
                self._function(mod, child, ns, cls)
            elif t in CLASS_TYPES:
                self._class(mod, child, ns, cls)
            elif t in ("declaration", "field_declaration"):
                tspec = child.child_by_field_name("type")
                if tspec is not None and tspec.type in CLASS_TYPES:
                    self._class(mod, tspec, ns, cls)  # `struct S { … } s;` / `typedef struct {…} T;`
                for d in child.children_by_field_name("declarator"):
                    fd = _function_declarator(d)
                    if fd is not None:
                        name = _declared_name(fd).rsplit("::", 1)[-1]
                        if name and cls is None:
                            self.declared_in[name].add(mod.rel)
                    elif cls is not None and t == "field_declaration":
                        for fname in _decl_names(d):
                            self.class_fields[cls[1]][fname] = _type_name(tspec)
            elif t == "type_definition":
                tspec = child.child_by_field_name("type")
                if tspec is not None and tspec.type in CLASS_TYPES:
                    alias = next((_text(d) for d in child.children_by_field_name("declarator")
                                  if d.type == "type_identifier"), "")
                    self._class(mod, tspec, ns, cls, alias=alias)

    def _class(self, mod: CModule, node, ns: str, cls, alias: str = "") -> None:
        body = node.child_by_field_name("body")
        name = _text(node.child_by_field_name("name")) or alias
        if body is None or not name:
            return
        name = _plain(name)
        scope = cls[1] if cls else ns
        qual = f"{scope}::{name}" if scope else name
        parent = cls[0] if cls else mod.rel
        kw = {"class_specifier": "class", "struct_specifier": "struct", "union_specifier": "union"}[node.type]
        sid = self.add_symbol(mod, node, qual, name, "class", parent, _doc_before(node.parent if
                              node.parent is not None and node.parent.type in ("declaration", "type_definition")
                              else node, mod.raw), _signature(node) or f"{kw} {name}")
        if sid is None:
            return
        self.classes.setdefault(qual, sid)
        self.classes_by_name[name].append(sid)
        self.class_ns[qual] = ns
        bases = []
        for c in node.named_children:
            if c.type == "base_class_clause":
                for b in c.named_children:
                    if b.type in ("type_identifier", "qualified_identifier", "template_type"):
                        bases.append(_plain(re.sub(r"\s+", "", _text(b))))
        self.class_bases[qual] = bases
        self._walk_decls(mod, body, ns, (sid, qual))

    def _function(self, mod: CModule, node, ns: str, cls) -> None:
        fd = _function_declarator(node.child_by_field_name("declarator"))
        if fd is None:
            return
        declared = _plain(_declared_name(fd))
        if not declared or "(" in declared:
            return
        if cls is not None:
            scope, qual_name = cls[1], declared
        elif "::" in declared:
            head, _, tail = declared.rpartition("::")
            scope = f"{ns}::{head}".strip(":") if ns else head
            qual_name = tail
        else:
            scope, qual_name = ns, declared
        name = qual_name.rsplit("::", 1)[-1]
        qual = f"{scope}::{name}" if scope else name
        static = any(c.type == "storage_class_specifier" and _text(c) == "static" for c in node.children)
        fdef = FuncDef("", qual, name, scope, mod.rel, static and cls is None, node)
        fdef.sid = f"{mod.rel}#{qual}"
        if fdef.sid in self.symbols:
            return
        self.funcs.append(fdef)
        mod.def_nodes[(node.start_byte, node.end_byte)] = (fdef.sid, scope, ns)
        if cls is None:
            self.declared_in[name].add(mod.rel)
        # kind/parent are settled in finish_defs(), once every class is known
        self.symbols[fdef.sid] = Symbol(
            id=fdef.sid, kind="method" if cls else "function", name=name, module=mod.rel,
            parent=cls[0] if cls else mod.rel, file=mod.rel, line=_line(node), end_line=node.end_point[0] + 1,
            doc=_doc_before(node.parent if node.parent is not None and node.parent.type == "template_declaration"
                            else node, mod.raw), signature=_signature(node), lang=mod.lang)

    def finish_defs(self) -> None:
        for f in self.funcs:
            sym = self.symbols[f.sid]
            if sym.kind == "function" and f.scope and self.class_of(f.scope, f.scope.rpartition("::")[0]):
                cls_sid = self.class_of(f.scope, f.scope.rpartition("::")[0])
                sym.kind = "method"
                if self.symbols[cls_sid].module == f.file:
                    sym.parent = cls_sid
            self.funcs_by_qual[f.qual].append(f)
            self.funcs_by_name[f.name].append(f)

    # -- includes ------------------------------------------------------------------
    def setup_includes(self, extra_roots: list[str]) -> None:
        roots = list(extra_roots)
        dirs = {PurePosixPath(f).parent.as_posix() for f in self.files}
        for d in sorted(dirs):
            parts = d.split("/")
            for i, p in enumerate(parts):
                if p in ("include", "inc", "src", "source", "lib"):
                    r = "/".join(parts[: i + 1])
                    if r not in roots:
                        roots.append(r)
        roots.append("")
        self.include_roots = roots
        for f in self.files:
            parts = f.split("/")
            for i in range(len(parts)):
                self.by_suffix["/".join(parts[i:])].append(f)

    def resolve_include(self, spec: str, from_rel: str, quoted: bool) -> str | None:
        if not spec:
            return None
        if quoted:
            here = PurePosixPath(from_rel).parent / spec
            cand = _norm(here.as_posix())
            if cand in self.files:
                return cand
        for r in self.include_roots:
            cand = _norm(f"{r}/{spec}" if r else spec)
            if cand in self.files:
                return cand
        hits = self.by_suffix.get(_norm(spec), [])
        if len(hits) == 1:
            return hits[0]
        if hits and quoted:  # several: prefer the one closest to the including file
            base = PurePosixPath(from_rel).parent.as_posix()
            return max(hits, key=lambda h: len(_common_prefix(h, base)))
        return None

    def visible(self, rel: str) -> frozenset[str]:
        if rel not in self._visible:
            seen = {rel}
            frontier = [rel]
            depth = 0
            while frontier and depth < MAX_INCLUDE_DEPTH:
                nxt = []
                for f in frontier:
                    m = self.modules.get(f)
                    for inc, _ in m.includes if m else []:
                        if inc not in seen:
                            seen.add(inc)
                            nxt.append(inc)
                frontier = nxt
                depth += 1
            self._visible[rel] = frozenset(seen)
        return self._visible[rel]

    # -- resolution ----------------------------------------------------------------
    def class_of(self, name: str, ns: str) -> str | None:
        """Class sid for a (possibly qualified) name used inside namespace ``ns``."""
        name = _plain(name).lstrip(":")
        if not name:
            return None
        scope = ns
        while True:
            q = f"{scope}::{name}" if scope else name
            if q in self.classes:
                return self.classes[q]
            if not scope:
                break
            scope = scope.rpartition("::")[0]
        simple = name.rsplit("::", 1)[-1]
        cands = self.classes_by_name.get(simple, [])
        return cands[0] if len(cands) == 1 else None

    def class_mro(self, class_sid: str, seen=None) -> list[str]:
        seen = seen or set()
        if class_sid in seen:
            return []
        seen.add(class_sid)
        out = [class_sid]
        qual = class_sid.split("#", 1)[1]
        for b in self.class_bases.get(qual, []):
            bsid = self.class_of(b, self.class_ns.get(qual, ""))
            if bsid:
                out.extend(self.class_mro(bsid, seen))
        return out

    def methods_named(self, class_sid: str, name: str) -> list[FuncDef]:
        for c in self.class_mro(class_sid):
            qual = c.split("#", 1)[1]
            found = self.funcs_by_qual.get(f"{qual}::{name}")
            if found:
                return found
        return []

    def _pick(self, defs: list[FuncDef], rel: str) -> tuple[str, list[str]]:
        defs = [d for d in defs if not d.static or d.file == rel]
        if not defs:
            return "external", []
        if len(defs) == 1:
            return "resolved", [defs[0].sid]
        same = [d for d in defs if d.file == rel]
        if len(same) == 1:
            return "resolved", [same[0].sid]
        return fallback_tier([d.sid for d in defs])

    def classify(self, callee, mod: CModule, scope: str, ns: str, locals_: dict[str, str | None]):
        t = callee.type
        if t == "template_function":
            callee = callee.child_by_field_name("name") or callee
            t = callee.type
        if t == "parenthesized_expression" and callee.named_children:
            return self.classify(callee.named_children[0], mod, scope, ns, locals_)
        if t == "identifier":
            name = _text(callee)
            if name in locals_:
                return self._by_name(name, mod.rel, methods=False)
            cls_sid = self.classes.get(scope)
            if cls_sid:  # implicit this->name()
                found = self.methods_named(cls_sid, name)
                if found:
                    return self._pick(found, mod.rel)
            defs = [d for d in self.funcs_by_name.get(name, []) if self.symbols[d.sid].kind == "function"]
            if not defs:
                return "external", []
            in_ns = [d for d in defs if not d.scope or ns == d.scope or ns.startswith(d.scope + "::")]
            defs = in_ns or defs
            vis = self.visible(mod.rel)
            if self.declared_in.get(name, set()) & vis or any(d.file in vis for d in defs):
                return self._pick(defs, mod.rel)
            return fallback_tier([d.sid for d in defs if not d.static or d.file == mod.rel])
        if t == "qualified_identifier":
            text = _plain(re.sub(r"\s+", "", _text(callee))).lstrip(":")
            if text.startswith("std::"):
                return "external", []
            head, _, name = text.rpartition("::")
            s = ns
            while True:
                q = f"{s}::{text}" if s else text
                if q in self.funcs_by_qual:
                    return self._pick(self.funcs_by_qual[q], mod.rel)
                if not s:
                    break
                s = s.rpartition("::")[0]
            cls_sid = self.class_of(head, ns)
            if cls_sid:
                found = self.methods_named(cls_sid, name)
                if found:
                    return self._pick(found, mod.rel)
            return self._by_name(name, mod.rel, methods=True)
        if t == "field_expression":
            arg = callee.child_by_field_name("argument")
            fld = callee.child_by_field_name("field")
            name = _plain(_text(fld))
            if arg is not None and arg.type == "this":
                cls_sid = self.classes.get(scope)
                if cls_sid:
                    found = self.methods_named(cls_sid, name)
                    if found:
                        return self._pick(found, mod.rel)
            elif (tname := self._receiver_type(arg, scope, locals_)) is not None:
                cls_sid = self.class_of(tname, ns)
                if cls_sid:
                    found = self.methods_named(cls_sid, name)
                    if found:
                        return self._pick(found, mod.rel)
                elif tname.startswith("std::") or tname.rsplit("::", 1)[-1] not in self.classes_by_name:
                    return "external", []  # a local of a type the repository doesn't define
            return self._by_name(name, mod.rel, methods=True)
        return "external", []

    def field_type(self, scope: str, name: str) -> str | None:
        cls_sid = self.classes.get(scope)
        for c in self.class_mro(cls_sid) if cls_sid else []:
            fields = self.class_fields.get(c.split("#", 1)[1], {})
            if name in fields:
                return fields[name]
        return None

    def _receiver_type(self, arg, scope: str, locals_: dict[str, str | None]) -> str | None:
        """Declared type of ``x`` / ``this->x`` / a member ``x_`` when it is written down."""
        if arg is None:
            return None
        if arg.type == "identifier":
            n = _text(arg)
            if n in locals_:
                return locals_[n]
            return self.field_type(scope, n)
        if arg.type == "field_expression":
            inner = arg.child_by_field_name("argument")
            if inner is not None and inner.type == "this":
                return self.field_type(scope, _text(arg.child_by_field_name("field")))
        return None

    def _by_name(self, name: str, rel: str, methods: bool) -> tuple[str, list[str]]:
        defs = [d for d in self.funcs_by_name.get(name, [])
                if (not d.static or d.file == rel) and (methods or self.symbols[d.sid].kind == "function")]
        return fallback_tier([d.sid for d in defs])

    # -- pass 2: calls ---------------------------------------------------------------
    def collect_calls(self, mod: CModule) -> None:
        stack = [(mod.root_node, mod.rel, "", "", None)]
        while stack:
            node, owner, scope, ns, locals_ = stack.pop()
            info = mod.def_nodes.get((node.start_byte, node.end_byte))
            if info is not None and node.type == "function_definition":
                owner, scope, ns = info
                locals_ = _locals(node)
            callee = None
            if node.type == "call_expression":
                callee = node.child_by_field_name("function")
            elif node.type == "new_expression":
                callee = node.child_by_field_name("type")
            if callee is not None and locals_ is not None:
                if node.type == "new_expression":
                    cls_sid = self.class_of(_text(callee), ns)
                    tier, targets = ("resolved", [cls_sid]) if cls_sid else ("external", [])
                else:
                    tier, targets = self.classify(callee, mod, scope, ns, locals_)
                tok = _name_token(callee)
                self.sites.append(CallSite(mod.rel, owner, _line(tok), tok.start_point[1],
                                           _plain(_text(tok)), tier, targets))
            for c in reversed(node.named_children):
                stack.append((c, owner, scope, ns, locals_))


def _norm(p: str) -> str:
    parts: list[str] = []
    for seg in p.split("/"):
        if seg in ("", "."):
            continue
        if seg == "..":
            if parts:
                parts.pop()
            continue
        parts.append(seg)
    return "/".join(parts)


def _common_prefix(a: str, b: str) -> str:
    out = []
    for x, y in zip(a.split("/"), b.split("/")):
        if x != y:
            break
        out.append(x)
    return "/".join(out)


def _name_token(callee):
    if callee.type == "field_expression":
        return callee.child_by_field_name("field") or callee
    if callee.type == "qualified_identifier":
        name = callee.child_by_field_name("name")
        while name is not None and name.type == "qualified_identifier":
            name = name.child_by_field_name("name")
        return name or callee
    if callee.type == "template_function":
        return callee.child_by_field_name("name") or callee
    return callee


def _decl_names(declarator):
    """Identifiers declared by a (possibly wrapped) declarator."""
    node = declarator
    while node is not None and node.type in DECLARATOR_WRAPPERS:
        node = node.child_by_field_name("declarator")
    if node is not None and node.type in ("identifier", "field_identifier"):
        yield _text(node)


def _type_name(tnode) -> str | None:
    if tnode is None:
        return None
    if tnode.type in ("type_identifier", "qualified_identifier", "template_type"):
        return _plain(re.sub(r"\s+", "", _text(tnode)))
    return None


def _locals(fn) -> dict[str, str | None]:
    """Parameters and local variables of a function → their declared class type (or None)."""
    out: dict[str, str | None] = {}
    fd = _function_declarator(fn.child_by_field_name("declarator"))
    params = fd.child_by_field_name("parameters") if fd is not None else None
    for p in params.named_children if params is not None else []:
        tn = _type_name(p.child_by_field_name("type"))
        for n in _decl_names(p.child_by_field_name("declarator")):
            out[n] = tn
    body = fn.child_by_field_name("body")
    stack = [body] if body is not None else []
    while stack:
        n = stack.pop()
        if n.type == "declaration":
            tn = _type_name(n.child_by_field_name("type"))
            for d in n.children_by_field_name("declarator"):
                if tn is None and d.type == "init_declarator":
                    v = d.child_by_field_name("value")
                    if v is not None and v.type == "new_expression":  # auto p = new Foo()
                        tn = _type_name(v.child_by_field_name("type"))
                for name in _decl_names(d):
                    out[name] = tn
        elif n.type in ("lambda_expression", "function_definition") and n is not body:
            continue
        stack.extend(n.named_children)
    return out


def index_c_cpp(root: Path, paths: list[tuple[Path, str]], progress=None) -> IndexResult:
    root = root.resolve()
    rels = {p.relative_to(root).as_posix(): (p, lang) for p, lang in paths}
    ix = CIndexer(root, set(rels))
    ix.setup_includes(_compile_db_includes(root))
    result = IndexResult(root=root)
    order = sorted(rels)
    sources: dict[str, bytes] = {}
    macros = Macros()
    for rel in order:
        path, _ = rels[rel]
        try:
            st = path.stat()
            result.files[rel] = (st.st_size, st.st_mtime_ns)
            if st.st_size > MAX_FILE_BYTES:
                continue
            sources[rel] = path.read_bytes()
        except OSError:
            continue
        macros.scan(sources[rel].decode("utf-8", errors="replace"))
    blanker = macros.compile()
    for i, rel in enumerate(order):
        path, lang = rels[rel]
        if rel not in sources:
            continue
        raw = sources.pop(rel)
        src = blanker.apply(raw)
        tree = _parser(lang).parse(src)
        if src is not raw and (bad := _error_bytes(tree.root_node)) > len(src) * 0.1:
            # blanking can also make error recovery worse; keep whichever parse is cleaner
            # (only checked for badly parsed files, to avoid parsing every file twice)
            alt = _parser(lang).parse(raw)
            if _error_bytes(alt.root_node) < bad:
                src, tree = raw, alt
        mod = CModule(rel, lang, tree.root_node, raw=raw)
        ix.modules[rel] = mod
        first = tree.root_node.named_children[0] if tree.root_node.named_children else None
        doc = ""
        if first is not None and first.type == "comment":
            for raw_line in _comment_text(first, raw).splitlines():
                line = raw_line.strip().lstrip("/*!").strip().rstrip("*/").strip()
                if line and not line.startswith(("@", "\\")) and "copyright" not in line.lower():
                    doc = line[:200]
                    break
        ix.symbols[rel] = Symbol(id=rel, kind="module", name=path.name, module=rel, parent=None, file=rel,
                                 line=1, end_line=src.count(b"\n") + 1, doc=doc, lang=lang)
        ix.stats[rel] = ModuleStats(lang=lang, parse_error=_syntax_error(tree.root_node, len(src)))
        ix.collect(mod)
        if progress:
            progress("parse", i + 1, len(order))
    ix.finish_defs()

    for s in ix.symbols.values():
        if s.parent:
            ix.edges.append(Edge(s.parent, s.id, "contains", "resolved", 1, s.line))
    for qual, sid in ix.classes.items():
        for b in ix.class_bases.get(qual, []):
            bsid = ix.class_of(b, ix.class_ns.get(qual, ""))
            if bsid and bsid != sid:
                ix.edges.append(Edge(sid, bsid, "inherits", "resolved", 1, ix.symbols[sid].line))
    mods = list(ix.modules.values())
    for i, mod in enumerate(mods):
        seen: dict[str, int] = {}
        for target, line in mod.includes:
            seen.setdefault(target, line)
        for target, line in seen.items():
            ix.edges.append(Edge(mod.rel, target, "imports", "resolved", 1, line))
        ix.collect_calls(mod)
        if progress:
            progress("resolve", i + 1, len(mods))

    result.symbols, result.edges, result.stats, result.call_sites = ix.symbols, ix.edges, ix.stats, ix.sites
    return result


def _error_bytes(root) -> int:
    total, stack = 0, [root]
    while stack:
        n = stack.pop()
        if n.type == "ERROR" or n.is_missing:
            total += n.end_byte - n.start_byte
        elif n.has_error:
            stack.extend(n.children)
    return total


def _syntax_error(root, size: int) -> str:
    """Like the JS frontend: only flag files tree-sitter mostly could not parse.

    Unexpanded macros make small ERROR nodes common in valid C/C++.
    """
    first, err_bytes, stack = None, 0, [root]
    while stack:
        n = stack.pop()
        if n.type == "ERROR" or n.is_missing:
            first = _line(n) if first is None else min(first, _line(n))
            err_bytes += n.end_byte - n.start_byte
        elif n.has_error:
            stack.extend(n.children)
    if first is None or err_bytes < max(1, size) * 0.25:
        return ""
    return tr(f"第 {first} 行附近有大量语法错误（可能是宏，其余部分已容错解析）",
              f"Many syntax errors near line {first} (macros, perhaps); the rest was parsed around them")

