"""Neutralise decoration macros before tree-sitter sees C/C++ source.

tree-sitter does not expand macros, so the export/inline/attribute macros that
most libraries put in front of declarations derail the parse::

    class SPDLOG_API logger { ... };                 // not seen as a class
    SPDLOG_INLINE void registry::drop(...) { ... }   // not seen as a function
    JSON_HEDLEY_NON_NULL(1) void f(...);

This module finds object- and function-like macros whose every definition in
the repository is *decorative* (empty, keywords such as ``inline``/``static``,
``__declspec(...)``, ``__attribute__((...))``, ``[[...]]``, or other such
macros) and blanks their uses with spaces. Namespace-opening/closing macros
(``NLOHMANN_JSON_NAMESPACE_BEGIN`` / ``_END``) are rewritten to a plain
``namespace x{`` / ``}``, and long ``template<...>`` header macros to
``template<class T>``, when the replacement is no longer than the name. Every replacement keeps byte
length and line breaks, so positions stay those of the original file.
"""
from __future__ import annotations

import re

DECOR_WORDS = {
    "inline", "static", "constexpr", "consteval", "constinit", "extern", "noexcept", "explicit",
    "virtual", "const", "volatile", "register", "thread_local", "__thread", "_Thread_local",
    "__forceinline", "__inline", "__inline__", "__cdecl", "__stdcall", "__fastcall", "__vectorcall",
    "__restrict", "__restrict__", "restrict", "_Noreturn", "__extension__", "__unaligned",
}
# decorations that take an argument list: drop "name(...)" as a whole
DECOR_CALLS = {"__declspec", "__attribute__", "__attribute", "alignas", "_Alignas", "_Pragma",
               "__pragma", "noexcept", "__deprecated", "__asm__", "__asm"}

_DEFINE = re.compile(r"^[ \t]*#[ \t]*define[ \t]+([A-Za-z_]\w*)(\([^)]*\))?(.*)$")
_IDENT = re.compile(r"[A-Za-z_]\w*")
_NAMESPACE_OPEN = re.compile(r"\bnamespace\s+([A-Za-z_]\w*)\s*\{")


def _logical_lines(text: str):
    """Source lines with backslash continuations joined."""
    buf = ""
    for line in text.splitlines():
        if line.endswith("\\"):
            buf += line[:-1] + " "
            continue
        yield buf + line
        buf = ""
    if buf:
        yield buf


def _strip_comments(s: str) -> str:
    s = re.sub(r"/\*.*?\*/", " ", s)
    return s.split("//", 1)[0]


def _drop_balanced(s: str, start: int) -> int:
    """Index just past the balanced (...) group starting at s[start] == '('."""
    depth = 0
    for i in range(start, len(s)):
        if s[i] == "(":
            depth += 1
        elif s[i] == ")":
            depth -= 1
            if depth == 0:
                return i + 1
    return -1


def _residue(body: str) -> list[str]:
    """Tokens left after removing decorations we always understand."""
    s = re.sub(r"\[\[.*?\]\]", " ", body)
    out: list[str] = []
    i = 0
    while i < len(s):
        ch = s[i]
        if ch.isspace():
            i += 1
            continue
        m = _IDENT.match(s, i)
        if m:
            word, i = m.group(), m.end()
            j = i
            while j < len(s) and s[j].isspace():
                j += 1
            if word in DECOR_CALLS and j < len(s) and s[j] == "(":
                end = _drop_balanced(s, j)
                if end < 0:
                    out.append("(")
                    break
                i = end
                continue
            if word not in DECOR_WORDS:
                out.append(word)
            continue
        out.append(ch)
        i += 1
    return out


_SAL = re.compile(r"^_[A-Z][A-Za-z_]*_$")  # MSVC annotations such as _Check_return_


def _ok(toks: list[str], params: set[str], known: dict[str, str]) -> tuple[bool, bool]:
    """Are these tokens decorative? Also: do they use a macro parameter?"""
    uses = False
    i = 0
    while i < len(toks):
        tok = toks[i]
        if tok in params:
            uses = True
            i += 1
            continue
        kind = known.get(tok)
        if kind == "obj" or (kind is None and _SAL.match(tok)):
            i += 1
            continue
        if kind in ("fn", "pass") and i + 1 < len(toks) and toks[i + 1] == "(":
            depth, j = 0, i + 1
            while j < len(toks):
                depth += toks[j] == "("
                depth -= toks[j] == ")"
                j += 1
                if depth == 0:
                    break
            if kind == "pass":  # W(x) -> x: decorative when its arguments are
                ok, u = _ok([t for t in toks[i + 2:j - 1] if t != ","], params, known)
                if not ok:
                    return False, uses
                uses = uses or u
            i = j
            continue
        return False, uses
    return True, uses


def _rewrite_of(body: str) -> str | None:
    if body and set(body) <= set("} \t;"):
        return "}"
    if (m := _NAMESPACE_OPEN.search(body)) and "}" not in body:
        return f"namespace {m.group(1)}{{"
    if re.match(r"^template\s*<", body) and body.rstrip().endswith(">"):
        return "template<class T>"  # stands in for a long template header
    return None


def _closer_names(opener: str) -> set[str]:
    out = set()
    for a, b in (("BEGIN", "END"), ("START", "END"), ("OPEN", "CLOSE")):
        if a in opener:
            out.add(opener.replace(a, b))
    return out


class Macros:
    def __init__(self) -> None:
        # name -> [(params or None, body)]
        self.defs: dict[str, list[tuple[tuple[str, ...] | None, str]]] = {}

    def scan(self, text: str) -> None:
        if "define" not in text:
            return
        # a #define inside a block comment (docs, commented-out code) defines nothing
        text = re.sub(r"/\*.*?\*/", lambda m: "\n" * m.group().count("\n"), text, flags=re.DOTALL)
        for line in _logical_lines(text):
            m = _DEFINE.match(line)
            if m:
                name, params, body = m.group(1), m.group(2), _strip_comments(m.group(3)).strip()
                plist = None if params is None else tuple(
                    p.strip().rstrip(".") or "__VA_ARGS__" for p in params[1:-1].split(",") if p.strip())
                if plist is not None and params.rstrip(")").endswith("..."):
                    plist = (*plist, "__VA_ARGS__")
                self.defs.setdefault(name, []).append((plist, body))

    def compile(self) -> Blanker:
        known: dict[str, str] = {}  # name -> obj | fn | pass
        changed = True
        while changed:  # macros made of other decorative macros
            changed = False
            for name, defs in self.defs.items():
                if name in known or len({p is None for p, _ in defs}) != 1:
                    continue
                kind = "obj" if defs[0][0] is None else "fn"
                for params, body in defs:
                    toks = _residue(body)
                    if '"' in toks or "'" in toks:
                        kind = None
                        break
                    ok, uses = _ok(toks, set(params or ()), known)
                    if not ok:
                        kind = None
                        break
                    if uses:
                        kind = "pass"
                if kind:
                    known[name] = kind
                    changed = True
        rewrite: dict[str, str] = {}
        for name, defs in self.defs.items():
            if name in known or any(p is not None for p, _ in defs):
                continue
            reps = {_rewrite_of(b) for _, b in defs}
            rep = reps.pop() if len(reps) == 1 else None  # every definition must agree
            if rep and len(rep) <= len(name):
                rewrite[name] = rep
        # namespace openers and closers only go in rewritten pairs (FOO_BEGIN ~ FOO_END),
        # so the braces we put in always balance
        openers = {n for n, r in rewrite.items() if r.startswith("namespace")}
        closers = {n for n, r in rewrite.items() if r == "}"}
        paired = {(o, c) for o in openers for c in closers if c in _closer_names(o)}
        keep = {o for o, _ in paired} | {c for _, c in paired}
        for name in openers | closers:
            if name not in keep:
                del rewrite[name]
        # "pass" macros (W(x) -> x) wrap real code, so their uses are left alone
        return Blanker({n: k == "fn" for n, k in known.items() if k != "pass"}, rewrite)


_CANDIDATE = re.compile(rb"(?<![\w])[A-Z_][A-Za-z0-9_]*")


class Blanker:
    """Applies the rewrites. Only macro names starting with an upper-case letter or
    ``_`` are considered, which keeps the scan cheap on large C code bases."""

    def __init__(self, decorative: dict[str, bool], rewrite: dict[str, str]):
        self.decorative = {n.encode(): fl for n, fl in decorative.items() if _CANDIDATE.fullmatch(n.encode())}
        self.rewrite = {n.encode(): r.encode() for n, r in rewrite.items() if _CANDIDATE.fullmatch(n.encode())}

    def __bool__(self) -> bool:
        return bool(self.decorative or self.rewrite)

    def apply(self, src: bytes) -> bytes:
        if not self:
            return src
        out: bytearray | None = None
        directive_line = -1  # start offset of the last line found to be a directive
        for m in _CANDIDATE.finditer(src):
            name = m.group()
            rep = self.rewrite.get(name)
            fn = self.decorative.get(name)
            if rep is None and fn is None:
                continue
            a, b = m.start(), m.end()
            ls = src.rfind(b"\n", 0, a) + 1
            if ls != directive_line and _in_directive(src, ls):
                directive_line = ls
            if ls == directive_line:
                continue
            if rep is not None:
                fill = rep + b" " * (b - a - len(rep))
            elif fn:  # function-like: blank the argument list too, when it closes on this line
                le = src.find(b"\n", b)
                le = len(src) if le < 0 else le
                j = b
                while j < le and src[j] in b" \t":
                    j += 1
                if j >= le or src[j:j + 1] != b"(":
                    continue  # the bare name, not a use
                end = _drop_balanced(src[j:le].decode("latin-1"), 0)
                if end < 0:
                    continue
                b = j + end
                fill = b" " * (b - a)
            else:
                fill = b" " * (b - a)
            if out is None:
                out = bytearray(src)
            out[a:b] = fill
        return src if out is None else bytes(out)


def _in_directive(src: bytes, ls: int) -> bool:
    """Is the line starting at ``ls`` a preprocessor directive or its continuation?"""
    while True:
        le = src.find(b"\n", ls)
        line = src[ls:le if le >= 0 else len(src)]
        if line.lstrip().startswith(b"#"):
            return True
        if ls == 0:
            return False
        prev_start = src.rfind(b"\n", 0, ls - 1) + 1
        prev = src[prev_start:ls - 1].rstrip(b"\r")
        if not prev.endswith(b"\\"):
            return False
        ls = prev_start
