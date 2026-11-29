"""Turn the index into view payloads for the map (overview → module → symbol)."""
from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path, PurePosixPath

from trigpoint.indexer.store import IndexStore

TIER_RANK = {"resolved": 0, "inferred": 1, "ambiguous": 2}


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


def overview(store: IndexStore) -> dict:
    """Modules (files) as nodes, directories as nested groups — for every language.

    Clustering is directory-based for now; Leiden clustering will replace the
    groups without changing this payload's shape.
    """
    modules = store.query("SELECT * FROM symbols WHERE kind='module' ORDER BY id")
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

    return {"groups": list(groups.values()), "nodes": nodes, "edges": edges, "summary": store.summary()}


def _external_label(sym: dict) -> str:
    if sym["kind"] == "module":
        return sym["id"]
    if (sym.get("lang") or "python") == "python":
        return f"{sym['module']}.{sym['name']}"
    return f"{PurePosixPath(sym['module']).name}#{sym['name']}"


def module_view(store: IndexStore, module: str) -> dict | None:
    mod = store.symbol(module)
    if not mod or mod["kind"] != "module":
        return None
    syms = store.query("SELECT * FROM symbols WHERE module=? AND kind!='module' ORDER BY line", (module,))
    ids = {s["id"] for s in syms} | {module}
    notes = store.ai_notes()
    nodes = [{
        "id": s["id"], "label": s["name"], "kind": s["kind"],
        "parent": s["parent"] if s["parent"] != module else None,
        "line": s["line"], "loc": s["loc"], "signature": s["signature"], "doc": s["doc"],
        "ai_summary": notes[s["id"]]["summary"] if s["id"] in notes else "",
    } for s in syms]
    placeholders = ",".join("?" * len(ids))
    rows = store.query(
        f"SELECT src, dst, kind, tier, source, SUM(count) n FROM edges WHERE kind IN ('calls','inherits') "
        f"AND (src IN ({placeholders}) OR dst IN ({placeholders})) GROUP BY src, dst, kind, tier, source",
        (*ids, *ids),
    )
    external: dict[str, dict] = {}
    edges = []
    for r in rows:
        for end in ("src", "dst"):
            sid = r[end]
            if sid not in ids and sid not in external:
                other = store.symbol(sid)
                if other:
                    external[sid] = {"id": sid, "label": _external_label(other),
                                     "kind": "external", "module": other["module"], "file": other["file"],
                                     "direction": "in" if end == "src" else "out"}
        edges.append({"id": f"{r['src']}->{r['dst']}:{r['kind']}:{r['tier']}", "source": r["src"],
                      "target": r["dst"], "kind": r["kind"], "tier": r["tier"], "count": r["n"]})
    stats = store.query("SELECT * FROM module_stats WHERE module=?", (module,))
    st = stats[0] if stats else None
    picked = store.ai_picks().get(module, 0)
    return {
        "module": {**mod, "coverage": _coverage(st) if st else None,
                   "ai_summary": notes[module]["summary"] if module in notes else "", "ai_picked": picked,
                   "call_sites": {k: st[k] for k in ("resolved", "ambiguous", "unresolved", "external")} if st else None},
        "nodes": nodes, "external": list(external.values()), "edges": edges,
    }


def read_source(root: Path, rel: str, start: int = 1, end: int | None = None) -> str:
    path = (root / rel).resolve()
    if root.resolve() not in path.parents and path != root.resolve():
        raise ValueError("path outside repository")
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    end = len(lines) if end is None else min(end, len(lines))
    return "\n".join(lines[max(0, start - 1):end])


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
