"""Payloads for the map's three levels (packages → files → symbols) and its panels."""
from __future__ import annotations

from pathlib import Path

from trigpoint.codemap.model import ROOT_PACKAGE, coverage, file_of
from trigpoint.codemap.store import CodeMapStore

TIERS = ("resolved", "ambiguous", "unresolved", "external")


def _coverage_of(row: dict) -> float | None:
    return coverage(row["resolved"], row["ambiguous"], row["unresolved"])


def summary(store: CodeMapStore) -> dict:
    t = store.totals()
    sites = t["call_sites"]
    return {
        "root": store.meta("root"),
        "scanned_at": float(store.meta("scanned_at") or 0),
        "counts": {"packages": t["packages"], "files": t["files"],
                   **{k: t["kinds"].get(k, 0) for k in ("class", "function", "method", "object")}},
        "languages": t["languages"],
        "analyzed_files": t["analyzed_files"],
        "call_sites": sites,
        "coverage": coverage(sites["resolved"], sites["ambiguous"], sites["unresolved"]),
        "parse_errors": t["parse_errors"],
        "has_python_packages": t["python_packages"] > 0,
    }


def _merge_edge(agg: dict, source: str, target: str, kind: str, tier: str, n: int) -> None:
    item = agg.setdefault((source, target), {
        "imports": 0, "inherits": 0, "calls": {"resolved": 0, "ambiguous": 0, "inferred": 0}})
    if kind == "imports":
        item["imports"] += n
    elif kind == "inherits":
        item["inherits"] += n
    elif tier in item["calls"]:
        item["calls"][tier] += n


def _edge_list(agg: dict) -> list[dict]:
    edges = []
    for (source, target), item in agg.items():
        calls = item["calls"]
        if item["imports"] or item["inherits"] or calls["resolved"]:
            tier = "resolved"
        elif calls["ambiguous"]:
            tier = "ambiguous"
        else:
            tier = "inferred"
        edges.append({"id": f"{source}->{target}", "source": source, "target": target, "tier": tier, **item})
    return edges


# --------------------------------------------------------------------------- #
# level 1: packages
# --------------------------------------------------------------------------- #

def _package_node(p: dict) -> dict:
    return {
        "id": p["id"], "label": p["name"], "kind": p["kind"], "files": p["files"],
        "analyzed_files": p["analyzed_files"], "loc": p["loc"], "languages": p["languages"],
        "classes": p["kinds"]["class"], "functions": p["kinds"]["function"] + p["kinds"]["method"],
        "call_sites": p["call_sites"], "coverage": coverage(*(p["call_sites"][t] for t in TIERS[:3])),
        "parse_errors": p["parse_errors"],
    }


def overview(store: CodeMapStore) -> dict:
    """Packages and who imports whom between them. Nothing here needs call analysis."""
    packages = store.packages()
    package_of = {f["path"]: f["package"] for f in store.files()}
    agg: dict = {}
    for e in store.file_edges(("imports",)):
        a, b = package_of.get(e["src_file"]), package_of.get(e["dst_file"])
        if a and b and a != b:
            _merge_edge(agg, a, b, "imports", e["tier"], e["n"])
    return {"nodes": [_package_node(p) for p in packages], "edges": _edge_list(agg), "summary": summary(store)}


# --------------------------------------------------------------------------- #
# level 2: the files of one package
# --------------------------------------------------------------------------- #

def _directory_group(groups: dict, base: str, rel_dir: str) -> str | None:
    """Make sure every directory on the way to ``rel_dir`` exists as a group; return the innermost."""
    parent = None
    if not rel_dir:
        return parent
    parts = rel_dir.split("/")
    for i, part in enumerate(parts):
        full = base + "/".join(parts[: i + 1])
        gid = f"dir:{full}"
        groups.setdefault(gid, {"id": gid, "label": part, "full": full, "parent": parent})
        parent = gid
    return parent


def _file_node(f: dict, group: str | None) -> dict:
    return {
        "id": f["path"], "label": f["path"].rpartition("/")[2], "group": group, "file": f["path"],
        "language": f["language"], "package": f["package"], "loc": f["loc"] or 0, "doc": f["doc"] or "",
        "classes": f["kinds"]["class"], "functions": f["kinds"]["function"] + f["kinds"]["method"],
        "analyzed": bool(f["calls_analyzed"]), "call_sites": {t: f[t] for t in TIERS},
        "coverage": _coverage_of(f) if f["calls_analyzed"] else None,
        "parse_error": f["parse_error"], "analysis_error": f["analysis_error"],
    }


def package_view(store: CodeMapStore, package_id: str) -> dict | None:
    packages = {p["id"]: p for p in store.packages()}
    if package_id not in packages:
        return None
    files = store.files(package_id)
    inside = {f["path"] for f in files}
    package_of = {f["path"]: f["package"] for f in store.files()}
    base = "" if package_id == ROOT_PACKAGE else f"{package_id}/"
    groups: dict[str, dict] = {}
    nodes = []
    for f in files:
        rel_dir = f["path"][len(base):].rpartition("/")[0]
        nodes.append(_file_node(f, _directory_group(groups, base, rel_dir)))

    # edges between this package's files; edges to or from other packages end at that package
    external: dict[str, dict] = {}

    def outside(path: str, direction: str) -> str | None:
        pid = package_of.get(path)
        if pid is None:
            return None
        node_id = f"pkg:{pid}"
        external.setdefault(node_id, {"id": node_id, "label": packages[pid]["name"], "kind": "package",
                                      "package": pid, "direction": direction})
        return node_id

    agg: dict = {}
    for e in store.file_edges(("imports", "calls", "inherits")):
        src, dst = e["src_file"], e["dst_file"]
        if src == dst or (src not in inside and dst not in inside):
            continue
        source = src if src in inside else outside(src, "in")
        target = dst if dst in inside else outside(dst, "out")
        if source and target:
            _merge_edge(agg, source, target, e["kind"], e["tier"], e["n"])
    p = packages[package_id]
    return {"package": _package_node(p), "groups": list(groups.values()), "nodes": nodes,
            "external": list(external.values()), "edges": _edge_list(agg)}


# --------------------------------------------------------------------------- #
# level 3: the symbols of one file
# --------------------------------------------------------------------------- #

def short_label(symbol_or_file_id: str) -> str:
    file, _, qualname = symbol_or_file_id.partition("::")
    return f"{qualname} · {file.rpartition('/')[2]}" if qualname else file


def module_view(store: CodeMapStore, path: str) -> dict | None:
    f = store.file(path)
    if f is None:
        return None
    symbols = store.symbols_in_file(path)
    ids = {s["id"] for s in symbols} | {path}
    nodes = [{"id": s["id"], "label": s["name"], "kind": s["kind"],
              "parent": s["parent"] if s["parent"] != path else None, "line": s["line"], "loc": s["loc"],
              "signature": s["signature"], "doc": s["doc"]} for s in symbols]
    external: dict[str, dict] = {}
    edges = []
    for r in store.symbol_edges(path):
        for end, direction in (("src", "in"), ("dst", "out")):
            sid = r[end]
            if sid not in ids and sid not in external:
                external[sid] = {"id": sid, "label": short_label(sid), "kind": "external",
                                 "module": file_of(sid), "direction": direction}
        edges.append({"id": f"{r['src']}->{r['dst']}:{r['kind']}:{r['tier']}", "source": r["src"],
                      "target": r["dst"], "kind": r["kind"], "tier": r["tier"], "count": r["n"]})
    module = _file_node(f, None)
    return {"module": module, "nodes": nodes, "external": list(external.values()), "edges": edges}


# --------------------------------------------------------------------------- #
# panels and tools
# --------------------------------------------------------------------------- #

def read_source(root: Path, rel: str, start: int = 1, end: int | None = None) -> str:
    path = (root / rel).resolve()
    if root.resolve() not in path.parents and path != root.resolve():
        raise ValueError("path outside repository")
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    end = len(lines) if end is None else min(end, len(lines))
    return "\n".join(lines[max(0, start - 1):end])


def symbol_detail(store: CodeMapStore, root: Path, symbol_id: str) -> dict | None:
    s = store.symbol(symbol_id)
    if s is None:
        return None
    callers, callees = store.neighbors(symbol_id)
    try:
        code = read_source(root, s["file"], s["line"], s["end_line"])
    except (OSError, ValueError):
        code = ""
    f = store.file(s["file"])
    return {**s, "package": f["package"] if f else None, "calls_analyzed": bool(f and f["calls_analyzed"]),
            "code": code, "callers": callers, "callees": callees}


def file_dependencies(store: CodeMapStore, path: str) -> dict | None:
    f = store.file(path)
    if f is None:
        return None
    callers, callees = store.neighbors(path)
    return {"file": path, "package": f["package"],
            "imports": [c["id"] for c in callees if c["kind"] == "imports"],
            "imported_by": [c["id"] for c in callers if c["kind"] == "imports"]}


def search(store: CodeMapStore, query: str, limit: int = 30) -> list[dict]:
    query = query.strip()
    return store.search(query, limit) if query else []
