"""Static analysis of JavaScript and TypeScript with tree-sitter.

tree-sitter gives us, for every file, the definitions, the import/export
statements and every call site (including JSX ``<Component/>`` uses). A
rule resolver then follows imports the way Node/TypeScript would:

* relative specifiers with extension and ``index`` probing (``./x`` →
  ``x.ts`` / ``x/index.tsx``; ``./x.js`` → ``x.ts`` for TS ESM),
* ``tsconfig.json`` / ``jsconfig.json`` ``baseUrl`` and ``paths`` aliases
  (``@/components/Button``), following relative ``extends``,
* workspace packages (any ``package.json`` in the repo, by its ``name``),
* ES ``import``/``export`` (named, default, namespace, ``export * from``
  barrels) and CommonJS ``require``/``module.exports``/``exports.x``.

Calls are then tiered exactly like the Python frontend (see
:mod:`trigpoint.indexer.model`). Calls on values whose type we would need a
type checker for (``obj.method()``) fall back to name matching; the SCIP pass
(scip-typescript) upgrades those later.
"""
from __future__ import annotations

import json
import os
import re
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from trigpoint.i18n import tr
from trigpoint.indexer.discover import walk
from trigpoint.indexer.model import (
    CallSite,
    Edge,
    IndexResult,
    ModuleStats,
    Symbol,
    fallback_tier,
)

MAX_FILE_BYTES = 1_000_000

RESOLVE_EXTS = (".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs")
JS_TO_TS = {".js": (".ts", ".tsx"), ".jsx": (".tsx",), ".mjs": (".mts",), ".cjs": (".cts",)}

FUNCTION_VALUES = {"arrow_function", "function_expression", "function", "generator_function"}
CLASS_DECLS = {"class_declaration", "abstract_class_declaration"}
CLASS_VALUES = {"class", "class_expression"}
FUNCTION_DECLS = {"function_declaration", "generator_function_declaration"}
FUNCTION_SCOPES = FUNCTION_VALUES | FUNCTION_DECLS | {"method_definition"}

GLOBALS = {
    "console", "Math", "JSON", "Object", "Array", "String", "Number", "Boolean", "Promise", "Date",
    "RegExp", "Error", "TypeError", "RangeError", "SyntaxError", "Map", "Set", "WeakMap", "WeakSet",
    "WeakRef", "Symbol", "BigInt", "Reflect", "Proxy", "Intl", "parseInt", "parseFloat", "isNaN",
    "isFinite", "setTimeout", "setInterval", "clearTimeout", "clearInterval", "setImmediate",
    "queueMicrotask", "structuredClone", "fetch", "require", "encodeURIComponent",
    "decodeURIComponent", "encodeURI", "decodeURI", "alert", "confirm", "prompt", "window",
    "document", "globalThis", "self", "process", "Buffer", "URL", "URLSearchParams", "TextEncoder",
    "TextDecoder", "AbortController", "Response", "Request", "Headers", "FormData", "Blob", "File",
    "Event", "CustomEvent", "EventTarget", "localStorage", "sessionStorage", "navigator", "location",
    "history", "performance", "crypto", "atob", "btoa", "requestAnimationFrame",
    "cancelAnimationFrame", "ResizeObserver", "IntersectionObserver", "MutationObserver",
    "WebSocket", "Worker", "Uint8Array", "ArrayBuffer", "DataView", "Float32Array", "Float64Array",
    "Int32Array", "Uint32Array", "Int8Array", "Uint16Array", "Int16Array", "Uint8ClampedArray",
    "describe", "it", "test", "expect", "beforeEach", "afterEach", "beforeAll", "afterAll", "jest",
    "vi", "module", "exports", "__dirname", "__filename", "import",
}

_PARSERS: dict[str, object] = {}


def _parser(ext: str):
    """tree-sitter parser for a file extension (grammars are small wheels)."""
    key = "tsx" if ext == ".tsx" else "ts" if ext in (".ts", ".mts", ".cts") else "js"
    if key not in _PARSERS:
        from tree_sitter import Language, Parser

        if key == "js":
            import tree_sitter_javascript as g
            lang = Language(g.language())
        else:
            import tree_sitter_typescript as g
            lang = Language(g.language_tsx() if key == "tsx" else g.language_typescript())
        _PARSERS[key] = Parser(lang)
    return _PARSERS[key]


# --------------------------------------------------------------------------- #
# small tree helpers
# --------------------------------------------------------------------------- #

def _text(node) -> str:
    return node.text.decode("utf-8", errors="replace") if node is not None else ""


def _line(node) -> int:
    return node.start_point[0] + 1


def _end_line(node) -> int:
    return node.end_point[0] + 1


def _string_value(node) -> str | None:
    if node is None or node.type not in ("string", "template_string"):
        return None
    if node.type == "template_string" and any(c.type == "template_substitution" for c in node.named_children):
        return None
    return _text(node)[1:-1]


def _unwrap(node):
    while node is not None and node.type in ("parenthesized_expression", "non_null_expression",
                                             "as_expression", "satisfies_expression", "await_expression"):
        node = node.named_children[0] if node.named_children else None
    return node


def _dotted(node) -> list[str] | None:
    """``a.b.c`` → ["a", "b", "c"]; None if not a plain identifier chain."""
    parts = []
    node = _unwrap(node)
    while node is not None and node.type == "member_expression":
        prop = node.child_by_field_name("property")
        if prop is None:
            return None
        parts.append(_text(prop))
        node = _unwrap(node.child_by_field_name("object"))
    if node is not None and node.type in ("identifier", "this"):
        parts.append(_text(node))
        return list(reversed(parts))
    return None


def _doc_before(node, src: bytes) -> str:
    prev = node.prev_sibling
    if prev is None or prev.type != "comment" or prev.end_point[0] < node.start_point[0] - 1:
        return ""
    text = _text(prev)
    for raw in text.splitlines():
        line = raw.strip().lstrip("/*").strip().rstrip("*/").strip()
        if line and not line.startswith("@"):
            return line[:200]
    return ""


def _header(node, body_field: str = "body", prefix: str = "") -> str:
    """Source of a definition up to its body, whitespace collapsed."""
    body = node.child_by_field_name(body_field)
    end = body.start_byte if body is not None else node.end_byte
    raw = node.text[: end - node.start_byte].decode("utf-8", errors="replace")
    sig = re.sub(r"\s+", " ", prefix + raw).strip().rstrip("{").strip()
    return sig[:200]


# --------------------------------------------------------------------------- #
# config files: tsconfig paths and workspace packages
# --------------------------------------------------------------------------- #

def _load_jsonc(path: Path) -> dict:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {}
    out, i, n, in_str = [], 0, len(text), False
    while i < n:
        c = text[i]
        if in_str:
            out.append(c)
            if c == "\\" and i + 1 < n:
                out.append(text[i + 1])
                i += 2
                continue
            if c == '"':
                in_str = False
        elif c == '"':
            in_str = True
            out.append(c)
        elif text.startswith("//", i):
            j = text.find("\n", i)
            i = n if j < 0 else j
            continue
        elif text.startswith("/*", i):
            j = text.find("*/", i + 2)
            i = n if j < 0 else j + 2
            continue
        else:
            out.append(c)
        i += 1
    cleaned = re.sub(r",(\s*[}\]])", r"\1", "".join(out))
    try:
        data = json.loads(cleaned)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


@dataclass
class TsConfig:
    dir: str  # repo-relative posix dir of the config file
    base_url: str | None  # repo-relative
    paths: list[tuple[str, list[str]]]  # pattern -> targets (repo-relative, may contain *)


def _read_tsconfig(root: Path, path: Path, depth: int = 0) -> tuple[str | None, dict | None, Path]:
    """(baseUrl abs, paths, dir paths are relative to) following relative ``extends``."""
    data = _load_jsonc(path)
    opts = data.get("compilerOptions") or {}
    base_url = opts.get("baseUrl")
    paths = opts.get("paths")
    base_abs = str((path.parent / base_url).resolve()) if isinstance(base_url, str) else None
    paths_dir = Path(base_abs) if base_abs else path.parent
    ext = data.get("extends")
    if depth < 5 and isinstance(ext, str) and ext.startswith("."):
        parent = (path.parent / ext).resolve()
        if parent.is_dir():
            parent = parent / "tsconfig.json"
        elif not parent.suffix:
            parent = parent.with_suffix(".json")
        if parent.is_file():
            p_base, p_paths, p_dir = _read_tsconfig(root, parent, depth + 1)
            if base_abs is None and p_base is not None:
                base_abs = p_base
                if paths is None:
                    paths_dir = p_dir
            if paths is None:
                paths, paths_dir = p_paths, p_dir
    return base_abs, paths if isinstance(paths, dict) else None, paths_dir


def _rel(root: Path, p: str | Path) -> str | None:
    try:
        r = Path(os.path.normpath(p)).relative_to(root).as_posix()
    except ValueError:
        return None
    return "" if r == "." else r


class Configs:
    def __init__(self, root: Path, config_files: list[Path], package_files: list[Path]):
        self.root = root
        self.tsconfigs: dict[str, TsConfig] = {}
        for path in config_files:
            base_abs, paths, paths_dir = _read_tsconfig(root, path)
            entries = []
            for pattern, targets in (paths or {}).items():
                if isinstance(targets, list):
                    rels = [_rel(root, paths_dir / t) for t in targets if isinstance(t, str)]
                    entries.append((pattern, [r for r in rels if r is not None]))
            entries.sort(key=lambda e: -len(e[0].split("*")[0]))  # longest prefix wins
            d = _rel(root, path.parent) or ""
            # tsconfig.json beats jsconfig.json in the same directory
            if d in self.tsconfigs and path.name.startswith("jsconfig"):
                continue
            self.tsconfigs[d] = TsConfig(d, _rel(root, base_abs) if base_abs else None, entries)
        self.packages: dict[str, tuple[str, dict]] = {}  # name -> (dir, package.json)
        for path in package_files:
            data = _load_jsonc(path)
            name = data.get("name")
            if isinstance(name, str) and name and name not in self.packages:
                self.packages[name] = (_rel(root, path.parent) or "", data)

    def tsconfig_for(self, rel_file: str) -> TsConfig | None:
        d = PurePosixPath(rel_file).parent.as_posix()
        d = "" if d == "." else d
        while True:
            if d in self.tsconfigs:
                return self.tsconfigs[d]
            if not d:
                return None
            d = PurePosixPath(d).parent.as_posix()
            d = "" if d == "." else d


# --------------------------------------------------------------------------- #
# per-file facts
# --------------------------------------------------------------------------- #

@dataclass
class Binding:
    module: str | None  # repo module id, or None for an external package
    name: str  # imported name, "default", or "*" for a namespace


@dataclass
class JsModule:
    rel: str
    lang: str
    root_node: object
    top: dict[str, str] = field(default_factory=dict)  # top-level name -> symbol id
    bindings: dict[str, Binding] = field(default_factory=dict)
    exports: dict[str, tuple] = field(default_factory=dict)
    star_exports: list[str] = field(default_factory=list)
    import_lines: list[tuple[str, int]] = field(default_factory=list)
    def_nodes: dict[tuple[int, int], str] = field(default_factory=dict)  # (start,end) -> sid
    pending_imports: list[tuple] = field(default_factory=list)


class JsIndexer:
    def __init__(self, root: Path):
        self.root = root
        self.modules: dict[str, JsModule] = {}
        self.symbols: dict[str, Symbol] = {}
        self.stats: dict[str, ModuleStats] = {}
        self.by_name: dict[str, list[str]] = defaultdict(list)
        self.configs: Configs | None = None
        self.edges: list[Edge] = []
        self.sites: list[CallSite] = []

    # -- module resolution ----------------------------------------------------
    def _probe(self, rel: str) -> str | None:
        rel = os.path.normpath(rel).replace(os.sep, "/") if rel else rel
        if rel.startswith("../") or rel == "..":
            return None
        if rel in self.modules:
            return rel
        p = PurePosixPath(rel)
        if p.suffix in JS_TO_TS:
            for ext in JS_TO_TS[p.suffix]:
                cand = str(p.with_suffix(ext))
                if cand in self.modules:
                    return cand
        for ext in RESOLVE_EXTS:
            if rel + ext in self.modules:
                return rel + ext
        for ext in RESOLVE_EXTS:
            cand = f"{rel}/index{ext}" if rel else f"index{ext}"
            if cand in self.modules:
                return cand
        return None

    def resolve_specifier(self, spec: str, from_rel: str) -> tuple[bool, str | None]:
        """(is_repo, module id). is_repo=False means an external package."""
        spec = spec.split("?")[0]
        if spec.startswith("."):
            base = PurePosixPath(from_rel).parent / spec
            return True, self._probe(base.as_posix())
        if spec.startswith("/"):
            return True, None
        cfg = self.configs.tsconfig_for(from_rel) if self.configs else None
        if cfg:
            for pattern, targets in cfg.paths:
                if "*" in pattern:
                    pre, _, post = pattern.partition("*")
                    if spec.startswith(pre) and spec.endswith(post) and len(spec) >= len(pre) + len(post):
                        star = spec[len(pre): len(spec) - len(post)]
                        for t in targets:
                            hit = self._probe(t.replace("*", star))
                            if hit:
                                return True, hit
                        return True, None
                elif spec == pattern:
                    for t in targets:
                        hit = self._probe(t)
                        if hit:
                            return True, hit
                    return True, None
            if cfg.base_url is not None:
                hit = self._probe(f"{cfg.base_url}/{spec}" if cfg.base_url else spec)
                if hit:
                    return True, hit
        if self.configs:
            parts = spec.split("/")
            name = "/".join(parts[:2]) if spec.startswith("@") else parts[0]
            sub = "/".join(parts[2:] if spec.startswith("@") else parts[1:])
            if name in self.configs.packages:
                pdir, data = self.configs.packages[name]
                return True, self._package_entry(pdir, data, sub)
        return False, None

    def _package_entry(self, pdir: str, data: dict, sub: str) -> str | None:
        join = (lambda *xs: "/".join(x.strip("./") if i else x for i, x in enumerate(xs) if x))
        if sub:
            return self._probe(join(pdir, sub)) or self._probe(join(pdir, "src", sub))
        fields = []
        for key in ("source", "module", "main", "types", "typings"):
            if isinstance(data.get(key), str):
                fields.append(data[key])
        exp = data.get("exports")
        if isinstance(exp, str):
            fields.append(exp)
        elif isinstance(exp, dict):
            dot = exp.get(".", exp)
            if isinstance(dot, str):
                fields.append(dot)
            elif isinstance(dot, dict):
                for key in ("source", "import", "default", "require", "types"):
                    if isinstance(dot.get(key), str):
                        fields.append(dot[key])
        for f in fields:
            f = f.removeprefix("./")
            hit = self._probe(join(pdir, f))
            if hit:
                return hit
            head, _, rest = f.partition("/")
            if head in ("dist", "lib", "build", "out", "esm", "cjs") and rest:
                stem = str(PurePosixPath(rest).with_suffix(""))
                hit = self._probe(join(pdir, "src", stem))
                if hit:
                    return hit
        return self._probe(join(pdir, "src/index")) or self._probe(join(pdir, "index"))

    # -- pass 1: definitions ---------------------------------------------------
    def add_symbol(self, mod: JsModule, node, name: str, kind: str, parent: str, signature: str,
                   doc: str, bases: list[str] | None = None) -> str | None:
        container = parent if parent != mod.rel else None
        qual = f"{self.symbols[container].id.split('#', 1)[1]}.{name}" if container else name
        sid = f"{mod.rel}#{qual}"
        if sid in self.symbols:
            return None
        self.symbols[sid] = Symbol(
            id=sid, kind=kind, name=name, module=mod.rel, parent=parent, file=mod.rel,
            line=_line(node), end_line=_end_line(node), doc=doc, signature=signature,
            lang=mod.lang, bases=bases or [],
        )
        mod.def_nodes[(node.start_byte, node.end_byte)] = sid
        if kind != "module":
            self.by_name[name].append(sid)
        if container is None:
            mod.top.setdefault(name, sid)
        return sid

    def collect_defs(self, mod: JsModule, src: bytes) -> None:
        for stmt in mod.root_node.named_children:
            self._top_statement(mod, stmt, src)

    def _top_statement(self, mod: JsModule, stmt, src: bytes) -> None:
        t = stmt.type
        if t == "export_statement":
            self._export_statement(mod, stmt, src)
            return
        if t == "import_statement":
            self._import_statement(mod, stmt)
            return
        if t == "expression_statement":
            self._commonjs(mod, stmt, src)
            return
        self._declaration(mod, stmt, stmt, src)

    def _declaration(self, mod: JsModule, node, doc_node, src: bytes) -> list[str]:
        """Index one declaration; returns the local names it declares."""
        t = node.type
        doc = _doc_before(doc_node, src)
        if t in FUNCTION_DECLS:
            name = _text(node.child_by_field_name("name"))
            if name:
                self.add_symbol(mod, node, name, "function", mod.rel, _header(node), doc)
                return [name]
        elif t in CLASS_DECLS:
            name = _text(node.child_by_field_name("name"))
            if name:
                self._class(mod, node, name, mod.rel, doc)
                return [name]
        elif t in ("lexical_declaration", "variable_declaration"):
            names = []
            for decl in node.named_children:
                if decl.type == "variable_declarator":
                    n = self._declarator(mod, decl, doc, src)
                    if n:
                        names.append(n)
            return names
        return []

    def _declarator(self, mod: JsModule, decl, doc: str, src: bytes) -> str | None:
        name_node = decl.child_by_field_name("name")
        value = _unwrap(decl.child_by_field_name("value"))
        if name_node is None or name_node.type != "identifier" or value is None:
            if name_node is not None and value is not None and name_node.type == "object_pattern":
                self._require_destructure(mod, name_node, value)
            return None
        name = _text(name_node)
        vt = value.type
        if vt in FUNCTION_VALUES:
            self.add_symbol(mod, decl, name, "function", mod.rel, _header(value, prefix=f"{name} = "), doc)
            return name
        if vt in CLASS_VALUES:
            self._class(mod, value, name, mod.rel, doc, def_node=decl)
            return name
        if vt == "call_expression":
            if self._require_binding(mod, name, value):
                return None
            args = value.child_by_field_name("arguments")
            fn_arg = next((a for a in (args.named_children if args else []) if a.type in FUNCTION_VALUES), None)
            if fn_arg is not None:  # memo(() => …), forwardRef(…), observer(function …)
                sig = f"{name} = {_text(value.child_by_field_name('function'))}({_header(fn_arg)} …)"
                self.add_symbol(mod, decl, name, "function", mod.rel, sig[:200], doc)
                return name
            return None
        if vt == "object" and self._object_has_functions(value):
            sid = self.add_symbol(mod, decl, name, "object", mod.rel, f"const {name} = {{…}}", doc)
            if sid:
                self._object_members(mod, value, sid)
            return name
        return None

    @staticmethod
    def _object_has_functions(obj) -> bool:
        for m in obj.named_children:
            if m.type == "method_definition":
                return True
            if m.type == "pair" and _unwrap(m.child_by_field_name("value")) is not None \
                    and _unwrap(m.child_by_field_name("value")).type in FUNCTION_VALUES:
                return True
        return False

    def _object_members(self, mod: JsModule, obj, parent_sid: str) -> None:
        for m in obj.named_children:
            if m.type == "method_definition":
                key = m.child_by_field_name("name")
                if key is not None and key.type in ("property_identifier", "identifier"):
                    self.add_symbol(mod, m, _text(key), "method", parent_sid, _header(m), "")
            elif m.type == "pair":
                key, value = m.child_by_field_name("key"), _unwrap(m.child_by_field_name("value"))
                if key is not None and value is not None and value.type in FUNCTION_VALUES \
                        and key.type in ("property_identifier", "identifier", "string"):
                    name = _text(key).strip("'\"")
                    self.add_symbol(mod, m, name, "method", parent_sid, _header(value, prefix=f"{name}: "), "")

    def _class(self, mod: JsModule, node, name: str, parent: str, doc: str, def_node=None) -> None:
        bases = []
        for c in node.named_children:
            if c.type == "class_heritage":
                for h in c.named_children:
                    if h.type == "extends_clause":
                        v = h.child_by_field_name("value") or (h.named_children[0] if h.named_children else None)
                        if v is not None:
                            bases.append(_text(v))
                    elif h.type not in ("implements_clause",):
                        bases.append(_text(h))
        sid = self.add_symbol(mod, def_node or node, name, "class", parent, _header(node), doc, bases)
        if not sid:
            return
        body = node.child_by_field_name("body")
        for m in body.named_children if body is not None else []:
            if m.type == "method_definition":
                key = m.child_by_field_name("name")
                if key is not None and key.type in ("property_identifier", "private_property_identifier"):
                    self.add_symbol(mod, m, _text(key), "method", sid, _header(m), _doc_before(m, b""))
            elif m.type in ("public_field_definition", "field_definition"):
                key = m.child_by_field_name("name") or m.child_by_field_name("property")
                value = _unwrap(m.child_by_field_name("value"))
                if key is not None and value is not None and value.type in FUNCTION_VALUES:
                    self.add_symbol(mod, m, _text(key), "method", sid,
                                    _header(value, prefix=f"{_text(key)} = "), _doc_before(m, b""))

    # -- imports / exports -------------------------------------------------------
    def _import_statement(self, mod: JsModule, stmt) -> None:
        spec = _string_value(stmt.child_by_field_name("source"))
        if spec is None:
            return
        clause = next((c for c in stmt.named_children if c.type == "import_clause"), None)
        names: list[tuple[str, str]] = []  # (local, imported)
        if clause is not None:
            for c in clause.named_children:
                if c.type == "identifier":
                    names.append((_text(c), "default"))
                elif c.type == "namespace_import":
                    ident = next((x for x in c.named_children if x.type == "identifier"), None)
                    if ident is not None:
                        names.append((_text(ident), "*"))
                elif c.type == "named_imports":
                    for s in c.named_children:
                        if s.type == "import_specifier":
                            imported = s.child_by_field_name("name")
                            alias = s.child_by_field_name("alias")
                            if imported is not None:
                                names.append((_text(alias or imported), _text(imported).strip("'\"")))
        mod.pending_imports.append(("import", spec, names, _line(stmt)))

    def _export_statement(self, mod: JsModule, stmt, src: bytes) -> None:
        source = _string_value(stmt.child_by_field_name("source"))
        is_default = any(c.type == "default" for c in stmt.children)
        decl = stmt.child_by_field_name("declaration")
        if source is not None:  # export … from "x"
            clause = next((c for c in stmt.named_children if c.type == "export_clause"), None)
            ns = next((c for c in stmt.named_children if c.type == "namespace_export"), None)
            if clause is not None:
                pairs = []
                for s in clause.named_children:
                    if s.type == "export_specifier":
                        n, a = s.child_by_field_name("name"), s.child_by_field_name("alias")
                        if n is not None:
                            pairs.append((_text(a or n).strip("'\""), _text(n).strip("'\"")))
                mod.pending_imports.append(("reexport", source, pairs, _line(stmt)))
            elif ns is not None:
                ident = next((x for x in ns.named_children if x.type in ("identifier", "string")), None)
                mod.pending_imports.append(("reexport_ns", source, _text(ident).strip("'\"") if ident else "",
                                            _line(stmt)))
            else:
                mod.pending_imports.append(("star", source, None, _line(stmt)))
            return
        if decl is not None:
            names = self._declaration(mod, decl, stmt, src)
            for n in names:
                mod.exports[n] = ("local", n)
            if is_default and names:
                mod.exports["default"] = ("local", names[0])
            return
        value = stmt.child_by_field_name("value")
        if is_default and value is not None:
            value = _unwrap(value)
            if value.type == "identifier":
                mod.exports["default"] = ("local", _text(value))
            elif value.type in FUNCTION_VALUES | CLASS_VALUES:
                nm = value.child_by_field_name("name")
                name = _text(nm) if nm is not None else PurePosixPath(mod.rel).stem.split(".")[0]
                if name == "index":
                    name = PurePosixPath(mod.rel).parent.name or "default"
                if value.type in CLASS_VALUES:
                    self._class(mod, value, name, mod.rel, _doc_before(stmt, src), def_node=stmt)
                else:
                    self.add_symbol(mod, stmt, name, "function", mod.rel, _header(value, prefix="export default "),
                                    _doc_before(stmt, src))
                mod.exports["default"] = ("local", name)
            elif value.type == "call_expression":  # export default memo(App)
                args = value.child_by_field_name("arguments")
                first = args.named_children[0] if args is not None and args.named_children else None
                if first is not None and first.type == "identifier":
                    mod.exports["default"] = ("local", _text(first))
            return
        clause = next((c for c in stmt.named_children if c.type == "export_clause"), None)
        if clause is not None:  # export { a, b as c }
            for s in clause.named_children:
                if s.type == "export_specifier":
                    n, a = s.child_by_field_name("name"), s.child_by_field_name("alias")
                    if n is not None:
                        mod.exports[_text(a or n).strip("'\"")] = ("local", _text(n))

    def _require_spec(self, call) -> str | None:
        fn = call.child_by_field_name("function")
        if fn is None or _text(fn) != "require":
            return None
        args = call.child_by_field_name("arguments")
        first = args.named_children[0] if args is not None and args.named_children else None
        return _string_value(first)

    def _require_binding(self, mod: JsModule, name: str, call) -> bool:
        spec = self._require_spec(call)
        if spec is None:
            return False
        mod.pending_imports.append(("require", spec, [(name, "*")], _line(call)))
        return True

    def _require_destructure(self, mod: JsModule, pattern, value) -> None:
        if value.type != "call_expression":
            return
        spec = self._require_spec(value)
        if spec is None:
            return
        names = []
        for p in pattern.named_children:
            if p.type == "shorthand_property_identifier_pattern":
                names.append((_text(p), _text(p)))
            elif p.type == "pair_pattern":
                k, v = p.child_by_field_name("key"), p.child_by_field_name("value")
                if k is not None and v is not None and v.type == "identifier":
                    names.append((_text(v), _text(k)))
        mod.pending_imports.append(("require_named", spec, names, _line(value)))

    def _commonjs(self, mod: JsModule, stmt, src: bytes) -> None:
        expr = stmt.named_children[0] if stmt.named_children else None
        if expr is None or expr.type != "assignment_expression":
            return
        left = _dotted(expr.child_by_field_name("left"))
        right = _unwrap(expr.child_by_field_name("right"))
        if not left or right is None:
            return
        doc = _doc_before(stmt, src)
        if left == ["module", "exports"]:
            if right.type == "identifier":
                mod.exports["default"] = ("local", _text(right))
            elif right.type == "object":
                for m in right.named_children:
                    if m.type == "shorthand_property_identifier":
                        mod.exports[_text(m)] = ("local", _text(m))
                    elif m.type == "pair":
                        k, v = m.child_by_field_name("key"), _unwrap(m.child_by_field_name("value"))
                        if k is not None and v is not None and v.type == "identifier":
                            mod.exports[_text(k).strip("'\"")] = ("local", _text(v))
                        elif k is not None and v is not None and v.type in FUNCTION_VALUES:
                            name = _text(k).strip("'\"")
                            self.add_symbol(mod, m, name, "function", mod.rel, _header(v, prefix=f"{name}: "), "")
                            mod.exports[name] = ("local", name)
                    elif m.type == "method_definition":
                        k = m.child_by_field_name("name")
                        if k is not None:
                            self.add_symbol(mod, m, _text(k), "function", mod.rel, _header(m), "")
                            mod.exports[_text(k)] = ("local", _text(k))
            elif right.type in FUNCTION_VALUES | CLASS_VALUES:
                nm = right.child_by_field_name("name")
                name = _text(nm) if nm is not None else PurePosixPath(mod.rel).stem
                if right.type in CLASS_VALUES:
                    self._class(mod, right, name, mod.rel, doc, def_node=stmt)
                else:
                    self.add_symbol(mod, stmt, name, "function", mod.rel, _header(right, prefix="module.exports = "), doc)
                mod.exports["default"] = ("local", name)
            elif right.type == "call_expression" and self._require_spec(right):
                mod.pending_imports.append(("star", self._require_spec(right), None, _line(stmt)))
        elif len(left) == 2 and left[0] == "exports" or len(left) == 3 and left[:2] == ["module", "exports"]:
            name = left[-1]
            if right.type in FUNCTION_VALUES:
                self.add_symbol(mod, stmt, name, "function", mod.rel, _header(right, prefix=f"exports.{name} = "), doc)
                mod.exports[name] = ("local", name)
            elif right.type in CLASS_VALUES:
                self._class(mod, right, name, mod.rel, doc, def_node=stmt)
                mod.exports[name] = ("local", name)
            elif right.type == "identifier":
                mod.exports[name] = ("local", _text(right))

    def link_imports(self, mod: JsModule) -> None:
        """Resolve the specifiers collected in pass 1 now that all modules are known."""
        for kind, spec, payload, line in mod.pending_imports:
            is_repo, target = self.resolve_specifier(spec, mod.rel)
            ext_mod = target if is_repo else None
            if target and target != mod.rel:
                mod.import_lines.append((target, line))
            if kind in ("import", "require", "require_named"):
                for local, imported in payload:
                    if is_repo and target is None:
                        continue  # unresolvable repo path: leave the name unbound (name fallback)
                    mod.bindings[local] = Binding(ext_mod, imported)
            elif kind == "reexport":
                for exported, original in payload:
                    mod.exports[exported] = ("from", ext_mod, original)
            elif kind == "reexport_ns" and payload:
                mod.exports[payload] = ("ns", ext_mod)
            elif kind == "star" and target:
                mod.star_exports.append(target)

    # -- symbol resolution -----------------------------------------------------
    def resolve_export(self, rel: str | None, name: str, depth: int = 0):
        """A module's export → symbol id, ("mod", rel), or None."""
        if rel is None or depth > 8 or rel not in self.modules:
            return None
        m = self.modules[rel]
        e = m.exports.get(name)
        if e is not None:
            if e[0] == "local":
                return self.resolve_local(m, e[1], depth + 1)
            if e[0] == "from":
                return ("mod", e[1]) if e[2] == "*" and e[1] else self.resolve_export(e[1], e[2], depth + 1)
            if e[0] == "ns":
                return ("mod", e[1]) if e[1] else None
        if name != "default":
            for star in m.star_exports:
                r = self.resolve_export(star, name, depth + 1)
                if r is not None:
                    return r
        if name == "default" and not m.exports and len(m.top) == 1:
            return next(iter(m.top.values()))
        return m.top.get(name)

    def resolve_local(self, m: JsModule, name: str, depth: int = 0):
        if name in m.top:
            return m.top[name]
        b = m.bindings.get(name)
        if b is not None and b.module is not None:
            if b.name == "*":
                # CommonJS `const X = require('./x')` where module.exports = X
                if b.module in self.modules and "default" in self.modules[b.module].exports \
                        and not any(k != "default" for k in self.modules[b.module].exports):
                    return self.resolve_export(b.module, "default", depth + 1)
                return ("mod", b.module)
            return self.resolve_export(b.module, b.name, depth + 1)
        return None

    def member(self, target, attr: str):
        if isinstance(target, tuple):
            return self.resolve_export(target[1], attr)
        sym = self.symbols.get(target)
        if sym is None:
            return None
        if sym.kind == "class":
            return self.find_method(target, attr)
        cand = f"{target}.{attr}"
        return cand if cand in self.symbols else None

    def class_mro(self, class_id: str, seen=None) -> list[str]:
        seen = seen or set()
        if class_id in seen or class_id not in self.symbols:
            return []
        seen.add(class_id)
        out = [class_id]
        cls = self.symbols[class_id]
        mod = self.modules.get(cls.module)
        for b in cls.bases:
            parts = b.split(".")
            if mod is None or not all(re.fullmatch(r"[\w$]+", p) for p in parts):
                continue
            t = self.resolve_local(mod, parts[0])
            for p in parts[1:]:
                t = self.member(t, p) if t is not None else None
            if isinstance(t, str) and self.symbols.get(t) and self.symbols[t].kind == "class":
                out.extend(self.class_mro(t, seen))
        return out

    def find_method(self, class_id: str, name: str) -> str | None:
        for c in self.class_mro(class_id):
            mid = f"{c}.{name}"
            if mid in self.symbols:
                return mid
        return None

    def fallback(self, name: str, kinds: tuple[str, ...]) -> tuple[str, list[str]]:
        return fallback_tier([s for s in self.by_name.get(name, []) if self.symbols[s].kind in kinds])

    def classify(self, callee, mod: JsModule, cls: str | None, local_names: set[str],
                 local_types: dict[str, str] | None = None) -> tuple[str, list[str]]:
        callee = _unwrap(callee)
        if callee is None:
            return "external", []
        t = callee.type
        if t == "identifier":
            n = _text(callee)
            if n in local_names:
                return self.fallback(n, ("function", "class"))
            target = self.resolve_local(mod, n)
            if isinstance(target, str):
                return "resolved", [target]
            b = mod.bindings.get(n)
            if b is not None and b.module is None:
                return "external", []
            if n in GLOBALS:
                return "external", []
            return self.fallback(n, ("function", "class"))
        if t == "member_expression":
            prop = callee.child_by_field_name("property")
            obj = _unwrap(callee.child_by_field_name("object"))
            if prop is None or obj is None:
                return "external", []
            attr = _text(prop)
            if obj.type == "this":
                if cls:
                    mid = self.find_method(cls, attr)
                    if mid:
                        return "resolved", [mid]
                return self.fallback(attr, ("method",))
            if obj.type == "super":
                if cls:
                    for c in self.class_mro(cls)[1:]:
                        if f"{c}.{attr}" in self.symbols:
                            return "resolved", [f"{c}.{attr}"]
                return "external", []
            if obj.type == "new_expression":  # new Client().get()
                ctor = _dotted(obj.child_by_field_name("constructor"))
                if ctor:
                    local_types = {**(local_types or {}), "\0new": ".".join(ctor)}
                    obj_chain = ["\0new"]
                else:
                    obj_chain = None
            else:
                obj_chain = None
            chain = obj_chain or _dotted(obj)
            if chain and len(chain) == 1 and local_types and chain[0] in local_types:
                # `const c = new Client()` / `(c: Client) =>`: a locally known class
                parts = local_types[chain[0]].split(".")
                target = self.resolve_local(mod, parts[0])
                for p in parts[1:]:
                    target = self.member(target, p) if target is not None else None
                if isinstance(target, str) and self.symbols[target].kind == "class":
                    mid = self.find_method(target, attr)
                    if mid:
                        return "resolved", [mid]
            if chain and chain[0] not in local_names and chain[0] != "this":
                first = chain[0]
                target = self.resolve_local(mod, first)
                for p in chain[1:]:
                    target = self.member(target, p) if target is not None else None
                if target is not None:
                    hit = self.member(target, attr)
                    if hit:
                        return "resolved", [hit]
                else:
                    b = mod.bindings.get(first)
                    if (b is not None and b.module is None) or (first in GLOBALS and first not in mod.top):
                        return "external", []
            elif chain is None and self._external_receiver(obj, mod, local_names):
                return "external", []  # request(app).get(), fetch(u).then(): chained off a library
            return self.fallback(attr, ("method", "function"))
        return "external", []  # calls on call results / subscripts: not tracked yet

    def _external_receiver(self, obj, mod: JsModule, local_names) -> bool:
        """Does a call chain bottom out in an external package or a global?"""
        node = obj
        for _ in range(50):
            node = _unwrap(node)
            if node is None:
                return False
            if node.type == "call_expression":
                node = node.child_by_field_name("function")
            elif node.type in ("member_expression", "subscript_expression"):
                node = node.child_by_field_name("object")
            elif node.type == "identifier":
                n = _text(node)
                if n in local_names or n in mod.top:
                    return False
                b = mod.bindings.get(n)
                if b is not None:
                    return b.module is None
                return n in GLOBALS
            else:
                return node.type in ("string", "template_string", "array", "number", "regex")
        return False

    # -- pass 2: calls -----------------------------------------------------------
    def collect_calls(self, mod: JsModule) -> None:
        # explicit stack: (node, enclosing symbol, enclosing class, local names)
        stack = [(mod.root_node, mod.rel, None, frozenset(), {})]
        while stack:
            node, owner, cls, local_names, local_types = stack.pop()
            t = node.type
            sid = mod.def_nodes.get((node.start_byte, node.end_byte))
            if sid is not None and self.symbols[sid].kind != "module":
                owner = sid
                kind = self.symbols[sid].kind
                if kind in ("class", "object"):
                    cls = sid
            if t in FUNCTION_SCOPES:
                names, types = _local_names(node)
                local_names = local_names | names
                if types or local_types:
                    local_types = {**{k: v for k, v in local_types.items() if k not in names}, **types}
            callee = None
            if t == "call_expression":
                callee = node.child_by_field_name("function")
                if callee is not None and callee.type == "import":
                    callee = None
            elif t == "new_expression":
                callee = node.child_by_field_name("constructor")
            elif t in ("jsx_opening_element", "jsx_self_closing_element"):
                name = node.child_by_field_name("name")
                if name is not None and name.type in ("identifier", "member_expression") \
                        and _text(name)[:1].isupper():
                    callee = name
            if callee is not None and not (callee.type == "identifier" and _text(callee) == "require"):
                tier, targets = self.classify(callee, mod, cls, local_names, local_types)
                tok = _name_token(callee)
                self.sites.append(CallSite(mod.rel, owner, _line(tok), tok.start_point[1], _text(tok),
                                           tier, targets))
            for c in reversed(node.named_children):
                stack.append((c, owner, cls, local_names, local_types))


def _name_token(callee):
    """The token naming the callee: `get` in a.b.get(), `X` in new X()."""
    node = _unwrap(callee) or callee
    if node.type == "member_expression":
        prop = node.child_by_field_name("property")
        if prop is not None:
            return prop
    return node


def _type_name(annotation) -> str | None:
    """``: Client`` / ``: api.Client`` → the class name, else None."""
    if annotation is None:
        return None
    t = annotation.named_children[0] if annotation.type == "type_annotation" and annotation.named_children \
        else annotation
    if t.type in ("type_identifier", "nested_type_identifier"):
        return _text(t)
    return None


def _local_names(fn) -> tuple[frozenset[str], dict[str, str]]:
    """Parameters and variables declared inside a function (approximate, like Python's),
    plus the class of those whose type is evident (``new X()`` or a ``: X`` annotation)."""
    names: set[str] = set()
    types: dict[str, str] = {}
    params = fn.child_by_field_name("parameters") or fn.child_by_field_name("parameter")
    if params is not None:
        stack = [params]
        while stack:
            n = stack.pop()
            if n.type in ("identifier", "shorthand_property_identifier_pattern"):
                names.add(_text(n))
                continue
            if n.type in ("required_parameter", "optional_parameter"):
                pat = n.child_by_field_name("pattern")
                tn = _type_name(n.child_by_field_name("type"))
                if pat is not None and pat.type == "identifier" and tn:
                    types[_text(pat)] = tn
            if n.type in ("type_annotation", "default_value"):
                continue
            stack.extend(n.named_children)
    body = fn.child_by_field_name("body")
    if body is not None:
        stack = [body]
        while stack:
            n = stack.pop()
            if n.type == "variable_declarator":
                nm = n.child_by_field_name("name")
                if nm is not None and nm.type == "identifier":
                    names.add(_text(nm))
                    value = _unwrap(n.child_by_field_name("value"))
                    tn = _type_name(n.child_by_field_name("type"))
                    if tn is None and value is not None and value.type == "new_expression":
                        ctor = value.child_by_field_name("constructor")
                        chain = _dotted(ctor) if ctor is not None else None
                        tn = ".".join(chain) if chain else None
                    if tn:
                        types[_text(nm)] = tn
                elif nm is not None:
                    names.update(_text(x) for x in _pattern_idents(nm))
            elif n.type in ("function_declaration", "class_declaration"):
                nm = n.child_by_field_name("name")
                if nm is not None:
                    names.add(_text(nm))
                continue  # nested function bodies are walked when we reach them
            stack.extend(n.named_children)
    return frozenset(names), types


def _pattern_idents(node):
    stack = [node]
    while stack:
        n = stack.pop()
        if n.type in ("identifier", "shorthand_property_identifier_pattern"):
            yield n
        else:
            stack.extend(n.named_children)


def _is_minified(src: bytes) -> bool:
    return len(src) > 5000 and src.count(b"\n") < len(src) / 500


def _syntax_error(root, size: int) -> str:
    """Only report files that tree-sitter could not mostly recover.

    The grammars lag the newest syntax a little (``export type * as``), and a
    small ERROR node in valid code should not paint the module red.
    """
    first, err_bytes, stack = None, 0, [root]
    while stack:
        n = stack.pop()
        if n.type == "ERROR" or n.is_missing:
            first = _line(n) if first is None else min(first, _line(n))
            err_bytes += n.end_byte - n.start_byte
        elif n.has_error:
            stack.extend(n.children)
    if first is None or err_bytes < max(1, size) * 0.1:
        return ""
    return tr(f"第 {first} 行附近有语法错误（其余部分已容错解析）", f"Syntax errors near line {first}; the rest was parsed around them")


def index_js_ts(root: Path, paths: list[tuple[Path, str]], progress=None) -> IndexResult:
    root = root.resolve()
    ix = JsIndexer(root)
    result = IndexResult(root=root)
    config_files, package_files = [], []
    for p in walk(root):
        if p.name in ("tsconfig.json", "jsconfig.json"):
            config_files.append(p)
        elif p.name == "package.json":
            package_files.append(p)
    ix.configs = Configs(root, config_files, package_files)

    parsed: list[tuple[JsModule, bytes]] = []
    for i, (path, lang) in enumerate(paths):
        rel = path.relative_to(root).as_posix()
        try:
            st = path.stat()
            result.files[rel] = (st.st_size, st.st_mtime_ns)
            if st.st_size > MAX_FILE_BYTES:
                continue
            src = path.read_bytes()
        except OSError:
            continue
        if _is_minified(src):
            continue
        tree = _parser(path.suffix).parse(src)
        mod = JsModule(rel=rel, lang=lang, root_node=tree.root_node)
        ix.modules[rel] = mod
        n_lines = src.count(b"\n") + 1
        err = _syntax_error(tree.root_node, len(src)) if tree.root_node.has_error else ""
        ix.stats[rel] = ModuleStats(lang=lang, parse_error=err)
        first = tree.root_node.named_children[0] if tree.root_node.named_children else None
        doc = ""
        if first is not None and first.type == "comment" and _text(first).startswith("/**"):
            doc = _doc_before(first.next_sibling, src) if first.next_sibling is not None else ""
        ix.symbols[rel] = Symbol(id=rel, kind="module", name=path.name, module=rel, parent=None, file=rel,
                                 line=1, end_line=n_lines, doc=doc, lang=lang)
        ix.collect_defs(mod, src)
        parsed.append((mod, src))
        if progress:
            progress("parse", i + 1, len(paths))

    for mod, _ in parsed:
        ix.link_imports(mod)

    for s in ix.symbols.values():
        if s.parent:
            ix.edges.append(Edge(s.parent, s.id, "contains", "resolved", 1, s.line))
        if s.kind == "class":
            for base in ix.class_mro(s.id)[1:2]:
                ix.edges.append(Edge(s.id, base, "inherits", "resolved", 1, s.line))

    for i, (mod, _) in enumerate(parsed):
        seen: dict[str, int] = {}
        for target, line in mod.import_lines:
            seen.setdefault(target, line)
        for target, line in seen.items():
            ix.edges.append(Edge(mod.rel, target, "imports", "resolved", 1, line))
        ix.collect_calls(mod)
        if progress:
            progress("resolve", i + 1, len(parsed))

    result.symbols = ix.symbols
    result.edges = ix.edges
    result.call_sites = ix.sites
    result.stats = ix.stats
    return result
