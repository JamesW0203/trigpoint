"""Turn the index into view payloads for the map: the whole map at once, and a symbol's detail."""
from __future__ import annotations

import json
import os
import re
import tempfile
from collections import defaultdict
from pathlib import Path, PurePosixPath

from trigpoint.indexer.discover import language_of
from trigpoint.indexer.store import IndexStore

DELETED = "deleted:"  # id prefix of a file a comparison deleted (web/src/changes.ts DELETED)


def _dir_of(file: str) -> str | None:
    head = PurePosixPath(file).parent.as_posix()
    return None if head in (".", "") else head


def _compact_groups(groups: dict[str, dict], nodes: list[dict]) -> None:
    """Fold directories that hold nothing but one subdirectory (``src`` → ``src/app``)."""
    while True:
        has_modules = {n["group"] for n in nodes if n["group"]}
        children: dict[str | None, list[str]] = defaultdict(list)
        for gid, g in groups.items():
            children[g["parent"]].append(gid)
        victim = next((gid for gid in groups
                       if gid not in has_modules and len(children.get(gid, [])) == 1), None)
        if victim is None:
            return
        child = groups[children[victim][0]]
        child["label"] = f"{groups[victim]['label']}/{child['label']}"
        child["parent"] = groups[victim]["parent"]
        del groups[victim]


def _coverage(stats: dict) -> float | None:
    internal = stats["resolved"] + stats["ambiguous"] + stats["unresolved"]
    return round(stats["resolved"] / internal, 3) if internal else None


def directories(store: IndexStore, modules: list[dict] | None = None) -> tuple[dict[str, dict], list[tuple[dict, str | None]]]:
    """The directory groups as the map draws them, and each module with its group: from file paths
    alone, without the edges and statistics the full overview needs."""
    if modules is None:
        modules = store.query("SELECT id, name, file, doc, loc FROM symbols WHERE kind='module' ORDER BY id")
    groups: dict[str, dict] = {}
    placed = []
    for m in modules:
        pkg = _dir_of(m["file"])
        p = pkg
        while p and f"pkg:{p}" not in groups:  # every ancestor directory exists as a group
            parent = _dir_of(p)
            groups[f"pkg:{p}"] = {"id": f"pkg:{p}", "label": PurePosixPath(p).name, "full": p,
                                  "parent": f"pkg:{parent}" if parent else None}
            p = parent
        placed.append((m, f"pkg:{pkg}" if pkg else None))
    _compact_groups(groups, [{"group": g} for _, g in placed])
    return groups, placed


def overview(store: IndexStore, deleted_files: list[tuple[str, int]] | None = None) -> dict:
    """Modules (files) as nodes, directories as nested groups — for every language.

    ``deleted_files`` ((path, lines)) are source files a comparison deleted: they come back as
    empty modules marked ``deleted``, in the directories they were in, so the map can show them.

    Clustering is directory-based for now; Leiden clustering will replace the
    groups without changing this payload's shape.
    """
    modules = store.query("SELECT * FROM symbols WHERE kind='module' ORDER BY id")
    ghosts = [{"id": DELETED + path, "name": PurePosixPath(path).name, "file": path, "doc": "", "loc": lines,
               "lang": "c" if lang == "c-header" else lang, "deleted": True}
              for path, lines in deleted_files or [] if (lang := language_of(PurePosixPath(path)))]
    modules += ghosts
    stats = {r["module"]: r for r in store.query("SELECT * FROM module_stats")}
    kind_counts: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for r in store.query("SELECT module, kind, COUNT(*) n FROM symbols WHERE kind!='module' GROUP BY module, kind"):
        kind_counts[r["module"]][r["kind"]] = r["n"]
    # the rule-made gist of a module without a docstring: its largest top-level definitions
    main: dict[str, list[str]] = defaultdict(list)
    for r in store.query("SELECT module, name FROM symbols WHERE parent=module AND kind IN ('class','function','object') "
                         "ORDER BY module, loc DESC"):
        if len(main[r["module"]]) < 5:
            main[r["module"]].append(r["name"])

    groups, placed = directories(store, modules)
    nodes = []
    for m, group in placed:
        st = stats.get(m["id"], {"resolved": 0, "ambiguous": 0, "unresolved": 0, "external": 0, "parse_error": ""})
        nodes.append({
            "id": m["id"],
            "label": "__init__" if m["file"].endswith("__init__.py") else m["name"],
            "group": group,
            "file": m["file"],
            "loc": m["loc"],
            "doc": m["doc"],
            "main": main.get(m["id"], []),
            "classes": kind_counts[m["id"]].get("class", 0),
            "functions": kind_counts[m["id"]].get("function", 0) + kind_counts[m["id"]].get("method", 0),
            "call_sites": {k: st[k] for k in ("resolved", "ambiguous", "unresolved", "external")},
            "coverage": _coverage(st),
            "parse_error": st["parse_error"],
            "lang": m.get("lang") or "python",
            "deleted": bool(m.get("deleted")),
        })
    notes = store.ai_notes()
    picks = store.ai_picks()
    for g in groups.values():
        n = notes.get(g["id"])
        g["ai_name"] = n["title"] if n else ""
        g["ai_summary"] = n["summary"] if n else ""
    for node in nodes:
        n = notes.get(node["id"])
        node["ai_summary"] = n["summary"] if n else ""
        node["ai_picked"] = picks.get(node["id"], 0)

    mod_of = {r["id"]: r["module"] for r in store.query("SELECT id, module FROM symbols")}
    agg: dict[tuple[str, str], dict] = {}
    for e in store.query("SELECT src, dst, kind, tier, source, SUM(count) n FROM edges "
                         "WHERE kind IN ('imports','calls','inherits') GROUP BY src, dst, kind, tier, source"):
        a, b = mod_of.get(e["src"]), mod_of.get(e["dst"])
        if not a or not b or a == b:
            continue
        item = agg.setdefault((a, b), {"imports": 0, "calls": {"resolved": 0, "ambiguous": 0, "inferred": 0},
                                       "inherits": 0})
        if e["kind"] == "imports":
            item["imports"] += 1
        elif e["kind"] == "inherits":
            item["inherits"] += e["n"]
        else:
            item["calls"][e["tier"]] = item["calls"].get(e["tier"], 0) + e["n"]
    edges = []
    for (a, b), item in agg.items():
        c = item["calls"]
        # an AI pick among ambiguous candidates outranks the unpicked candidates; it stays dotted
        if item["imports"] or item["inherits"] or c["resolved"]:
            tier = "resolved"
        elif c["inferred"]:
            tier = "inferred"
        else:
            tier = "ambiguous"
        edges.append({"id": f"{a}->{b}", "source": a, "target": b, "tier": tier, **item})

    symbols, symbol_edges = _blocks(store, notes)
    return {"groups": list(groups.values()), "nodes": nodes, "edges": edges,
            "symbols": symbols, "symbol_edges": symbol_edges, "summary": store.summary()}


TOP_BLOCK = "#<top>"  # the map's id suffix for that block (web/src/geo.ts TOP)


def _blocks(store: IndexStore, notes: dict) -> tuple[list[dict], list[dict]]:
    """Every class and function, and the calls between top-level blocks.

    The map lays out every level from these at once: a file is the blocks inside it, sized by lines
    of code. A method belongs to its class's block, so a call to or from a method is drawn on the
    class; calls from a module's top-level code have no block and are left to the file level.
    """
    syms = store.query("SELECT id, name, kind, module, parent, line, end_line, loc, signature FROM symbols "
                       "WHERE kind != 'module' ORDER BY module, line")
    parent = {s["id"]: s["parent"] for s in syms}
    module = {s["id"]: s["module"] for s in syms}
    # a file without classes or functions is one block of top-level code on the map
    with_defs = {s["module"] for s in syms if s["parent"] == s["module"]}
    files = {r["id"] for r in store.query("SELECT id FROM symbols WHERE kind='module'")}

    def block(sid: str) -> str | None:
        if sid in files:
            return None if sid in with_defs else sid + TOP_BLOCK
        seen = 0
        while sid in parent and parent[sid] != module[sid] and seen < 50:
            sid, seen = parent[sid], seen + 1
        return sid if sid in parent else None

    symbols = [{
        "id": s["id"], "label": s["name"], "kind": s["kind"], "module": s["module"],
        "parent": s["parent"] if s["parent"] != s["module"] else None,
        "line": s["line"], "end_line": s["end_line"], "loc": s["loc"], "signature": s["signature"],
        "ai_summary": notes[s["id"]]["summary"] if s["id"] in notes else "",
    } for s in syms]
    agg: dict[tuple[str, str], dict[str, int]] = {}
    for e in store.query("SELECT src, dst, tier, SUM(count) n FROM edges WHERE kind IN ('calls','inherits') "
                         "GROUP BY src, dst, tier"):
        a, b = block(e["src"]), block(e["dst"])
        if a and b and a != b:
            item = agg.setdefault((a, b), {})
            item[e["tier"]] = item.get(e["tier"], 0) + e["n"]
    # every tier's count, like the file level's `calls`: the map picks what to draw from the toggles
    edges = [{"id": f"{a}->{b}", "source": a, "target": b, "tiers": item} for (a, b), item in agg.items()]
    return symbols, edges


def read_source(root: Path, rel: str, start: int = 1, end: int | None = None) -> str:
    path = (root / rel).resolve()
    if root.resolve() not in path.parents and path != root.resolve():
        raise ValueError("path outside repository")
    # line breaks as the index counts them: not splitlines(), a form feed in code is not one
    lines = re.split(r"\r?\n", path.read_text(encoding="utf-8", errors="replace"))
    end = len(lines) if end is None else min(end, len(lines))
    return "\n".join(lines[max(0, start - 1):end])


class EditConflict(Exception):
    """The lines to replace are no longer what the page showed: the file changed since."""


def replace_lines(root: Path, rel: str, start: int, end: int, old: str, new: str) -> None:
    """Write ``new`` over lines ``start``..``end`` (1-based, inclusive) of a file in the working
    tree, but only if those lines still read ``old`` (as `read_source` gave them). The file keeps
    its line endings; nothing is committed."""
    path = (root / rel).resolve()
    if root.resolve() not in path.parents:
        raise ValueError("path outside repository")
    raw = path.read_bytes().decode("utf-8")  # a file that is not UTF-8 is not edited (it would be mangled)
    lines = raw.split("\n")  # a CRLF file keeps its "\r" on each line
    if not (1 <= start <= end <= len(lines)) or "\n".join(x.removesuffix("\r") for x in lines[start - 1:end]) != old:
        raise EditConflict(f"{rel}:{start}-{end} changed since it was loaded")
    put = new.replace("\r\n", "\n").split("\n")
    crlf = [x.endswith("\r") for x in lines[start - 1:end]]
    ends = ["\r" if crlf[0] else ""] * (len(put) - 1) + ["\r" if crlf[-1] else ""]
    lines[start - 1:end] = [x + e for x, e in zip(put, ends)]
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".trigpoint-edit")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write("\n".join(lines).encode("utf-8"))
        os.chmod(tmp, path.stat().st_mode & 0o7777)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)  # never leave a stray file in the user's repository
        raise


LINK_LIMIT = 30  # candidates listed for a call too common to resolve (an unresolved site)
CALLERS_BY_NAME = 100  # calls of a name too common to resolve, listed under "who calls this"


def _targets(store: IndexStore, ids: set[str]) -> dict[str, dict]:
    out: dict[str, dict] = {}
    ids_l = sorted(ids)
    for i in range(0, len(ids_l), 500):  # SQLite caps the number of parameters
        chunk = ids_l[i:i + 500]
        for r in store.query(f"SELECT id, name, kind, file, line FROM symbols WHERE id IN ({','.join('?' * len(chunk))})",
                             tuple(chunk)):
            out[r["id"]] = r
    return out


def file_links(store: IndexStore, file: str) -> list[dict]:
    """Every call in a file that leads somewhere in the repo, for click-to-definition on the code level.

    One entry per call site: where it is (line, the callee's name token and its column), how sure
    the index is (tier), and where it may lead. A resolved site leads to one definition, an
    ambiguous one to its few candidates; when the AI layer pinned an ambiguous site to one of them,
    that one is marked ``ai`` and comes first. An unresolved site (too common a name) lists the repo's
    definitions of that name. References the AI layer found that are not calls (a function passed by
    name, a string dispatch) come as tier ``inferred``. External calls lead nowhere and are left out.
    """
    mods = [r["id"] for r in store.query("SELECT id FROM symbols WHERE kind='module' AND file=?", (file,))]
    if not mods:
        return []
    marks = ",".join("?" * len(mods))
    sites = store.query(f"SELECT caller, line, col, name, tier, targets FROM call_sites WHERE module IN ({marks}) "
                        "AND tier != 'external' ORDER BY line, col", tuple(mods))
    ai = [{**r, "note": json.loads(r["note"] or "{}")} for r in store.query(
        f"SELECT src, dst, line, note FROM edges WHERE source='ai' AND json_extract(note, '$.module') IN ({marks})",
        tuple(mods))]
    picks = {(r["src"], r["line"], r["note"].get("name")): r["dst"] for r in ai if r["note"].get("type") == "pick"}
    by_name: dict[str, list[str]] = {}
    for name in {s["name"] for s in sites if s["tier"] == "unresolved" and s["name"]}:
        by_name[name] = [r["id"] for r in store.query(
            "SELECT id FROM symbols WHERE name=? AND kind != 'module' ORDER BY length(id), id LIMIT ?", (name, LINK_LIMIT))]
    raw = []
    for s in sites:
        ids = [t for t in (s["targets"] or "").split("\n") if t] if s["tier"] != "unresolved" else by_name.get(s["name"], [])
        pick = picks.get((s["caller"], s["line"], s["name"]))
        # an unresolved site's pick need not be among the names listed; a re-tiered one may be stale
        if pick in ids or (pick and s["tier"] == "unresolved"):
            ids = [pick] + [t for t in ids if t != pick]
        if ids:
            raw.append((s["line"], s["col"], s["name"], s["tier"], ids, pick))
    for r in ai:
        if r["note"].get("type") == "link":
            raw.append((r["line"], -1, short_name(r["dst"]), "inferred", [r["dst"]], r["dst"]))
    info = _targets(store, {t for x in raw for t in x[4]})
    out = []
    for line, col, name, tier, ids, pick in raw:
        targets = [{**info[t], "ai": t == pick} for t in ids if t in info]
        if targets:
            out.append({"line": line, "col": col, "name": name, "tier": tier, "targets": targets})
    return out


def short_name(sid: str) -> str:
    """A symbol's own name from its id (``pkg.mod.Class.run``, ``a/b.ts#Class.run`` and
    ``a/b.cpp#ns::Class::run`` → ``run``)."""
    return sid.replace("::", ".").replace("#", ".").split(".")[-1]


def callers_of(store: IndexStore, sid: str) -> list[dict]:
    """Every call site that may lead to this symbol: where it is and in which definition, for
    "who calls this" on the code level. Calls of its name too common to resolve (``unresolved``)
    are listed as such; the AI layer's inferred references are included."""
    rows = store.query(
        "SELECT c.caller, c.line, c.tier, m.file FROM call_sites c JOIN symbols m ON m.id = c.module "
        "WHERE (c.tier IN ('resolved', 'ambiguous') AND instr(char(10) || c.targets || char(10), char(10) || ? || char(10))) "
        "OR (c.tier = 'unresolved' AND c.name = ?) ORDER BY m.file, c.line", (sid, short_name(sid)))
    out: list[dict] = []
    at: dict[tuple, dict] = {}
    by_name = 0
    for r in rows:  # one entry per call, however many calls of it share a line
        key = (r["caller"], r["file"], r["line"])
        if r["tier"] == "unresolved":
            by_name += 1
            if by_name > CALLERS_BY_NAME:  # a name like `get`: the first ones are enough to see the pattern
                continue
        if key not in at:
            at[key] = {"caller": r["caller"], "file": r["file"], "line": r["line"], "tier": r["tier"]}
            out.append(at[key])
    for r in store.query("SELECT src, line, note FROM edges WHERE source='ai' AND dst=? ORDER BY line", (sid,)):
        note = json.loads(r["note"] or "{}")
        file = note.get("file") or (store.symbol(note.get("module", "")) or {}).get("file")
        if not file:
            continue
        key = (r["src"], file, r["line"])
        if key in at:  # the AI picked this among a static call's candidates: one call, AI's pick
            at[key]["tier"] = "inferred"
        else:
            at[key] = {"caller": r["src"], "file": file, "line": r["line"], "tier": "inferred"}
            out.append(at[key])
    names = _targets(store, {x["caller"] for x in out})
    for x in out:
        c = names.get(x["caller"])
        x["caller_name"] = c["name"] if c else short_name(x["caller"])
    return out


def symbol_detail(store: IndexStore, root: Path, sid: str) -> dict | None:
    s = store.symbol(sid)
    if not s:
        return None
    callers = store.query("SELECT src AS id, tier, kind, SUM(count) n FROM edges WHERE dst=? AND kind IN ('calls','inherits','imports') "
                          "GROUP BY src, tier, kind ORDER BY tier, src", (sid,))
    callees = store.query("SELECT dst AS id, tier, kind, SUM(count) n FROM edges WHERE src=? AND kind IN ('calls','inherits','imports') "
                          "GROUP BY dst, tier, kind ORDER BY tier, dst", (sid,))
    for rows, end in ((callers, "src"), (callees, "dst")):
        other = "dst" if end == "src" else "src"
        for r in rows:
            if r["tier"] == "inferred":
                r["evidence"] = [json.loads(x["note"] or "{}") for x in store.query(
                    f"SELECT note FROM edges WHERE source='ai' AND {end}=? AND {other}=? ORDER BY line",
                    (r["id"], sid))]
    try:
        code = read_source(root, s["file"], s["line"], s["end_line"])
    except (OSError, ValueError):
        code = ""
    note = store.ai_notes().get(sid)
    return {**s, "code": code, "callers": callers, "callees": callees,
            "ai_summary": note["summary"] if note else "", "ai_title": note["title"] if note else "",
            "ai_model": note["model"] if note else ""}


def search(store: IndexStore, q: str, limit: int = 30) -> list[dict]:
    q = q.strip()
    if not q:
        return []
    like = f"%{q}%"
    return store.query(
        "SELECT id, kind, name, module, file, line, doc FROM symbols WHERE name LIKE ? OR id LIKE ? "
        "ORDER BY (name = ?) DESC, (name LIKE ?) DESC, length(id) LIMIT ?",
        (like, like, q, f"{q}%", limit),
    )


_TIER_RANK = {"resolved": 0, "ambiguous": 1, "inferred": 2}


def _weaker(a: str, b: str) -> str:
    return a if _TIER_RANK.get(a, 9) >= _TIER_RANK.get(b, 9) else b


# how an id continues into what is nested in it: Python and JS/TS members (`a.b`), a JS/TS or
# C/C++ file's symbols (`src/x.ts#f`), C++ members (`x.cpp#ns::A::f`); each with the next byte up
_NESTED = ((".", "/"), ("#", "$"), ("::", ":;"))


def _under(col: str, sid: str) -> tuple[str, tuple]:
    """SQL for ``col`` being ``sid`` or nested in it, on the column's index: ranges compared byte
    for byte, so ``foo.x`` is not nested in ``Foo``."""
    ranges = " OR ".join(f"({col}>=? AND {col}<?)" for _ in _NESTED)
    return f"({col}=? OR {ranges})", (sid, *(sid + s for pair in _NESTED for s in pair))


def flow_hop(store: IndexStore, a: str, b: str) -> dict:
    """What the call graph says about one step of a flow, from ``a`` to ``b``. A step that is a
    class or function stands for the code nested in it too (its methods, inner functions).

    ``call``: ``a`` calls ``b``. ``return``: ``b`` calls ``a`` (often the data going back to
    the caller, but which way the data goes, the edge doesn't say).
    ``via``: one function calls both (in which order, the edges don't say), which is how most
    pipelines chain their steps. ``none``: static analysis sees no link; only the agent says so.
    ``tier``: for a call or a return, the strongest edge between the two (one proven call is
    enough); for ``via``, the weaker of the caller's two edges.
    """
    def best(src: str, dst: str) -> str | None:
        (ws, ps), (wd, pd) = _under("src", src), _under("dst", dst)
        rows = store.query(f"SELECT tier FROM edges WHERE kind='calls' AND {ws} AND {wd}", ps + pd)
        return min((r["tier"] for r in rows), key=lambda t: _TIER_RANK.get(t, 9), default=None)

    def callers(sid: str) -> dict[str, str]:
        where, params = _under("dst", sid)
        out: dict[str, str] = {}
        for r in store.query(f"SELECT src, tier FROM edges WHERE kind='calls' AND {where}", params):
            out[r["src"]] = min(out.get(r["src"], r["tier"]), r["tier"], key=lambda t: _TIER_RANK.get(t, 9))
        return out

    if (tier := best(a, b)):
        return {"kind": "call", "tier": tier}
    if (tier := best(b, a)):
        return {"kind": "return", "tier": tier}
    ca, cb = callers(a), callers(b)
    both = [(_weaker(ca[v], cb[v]), v) for v in ca.keys() & cb.keys()]
    if both:
        tier, via = min(both, key=lambda x: (_TIER_RANK.get(x[0], 9), x[1]))
        return {"kind": "via", "via": via, "tier": tier}
    return {"kind": "none"}
