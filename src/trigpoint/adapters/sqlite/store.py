"""SQLite storage of the code map: one database per analysed repository."""
from __future__ import annotations

import sqlite3
import threading
import time
from collections import defaultdict
from collections.abc import Iterator
from pathlib import Path

from trigpoint.codemap.discovery import Layout
from trigpoint.codemap.model import CallAnalysis, CallStats, ScanResult, Symbol, file_of

# Bump when the schema or the analysers' output changes (e.g. how ids are
# formed), so maps cached by an older version are rebuilt.
SCHEMA_VERSION = 3

TABLES = ("meta", "signature", "packages", "files", "symbols", "edges", "module_stats")

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS signature (path TEXT PRIMARY KEY, size INTEGER, mtime_ns INTEGER);
CREATE TABLE IF NOT EXISTS packages (id TEXT PRIMARY KEY, name TEXT, kind TEXT);
CREATE TABLE IF NOT EXISTS files (
  path TEXT PRIMARY KEY, language TEXT, package TEXT, size INTEGER, mtime_ns INTEGER,
  parse_error TEXT NOT NULL DEFAULT '',
  calls_analyzed INTEGER NOT NULL DEFAULT 0, analysis_error TEXT NOT NULL DEFAULT '',
  resolved INTEGER NOT NULL DEFAULT 0, ambiguous INTEGER NOT NULL DEFAULT 0,
  unresolved INTEGER NOT NULL DEFAULT 0, external INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS files_package ON files(package);
CREATE TABLE IF NOT EXISTS symbols (
  id TEXT PRIMARY KEY, kind TEXT, name TEXT, file TEXT, parent TEXT,
  line INTEGER, end_line INTEGER, loc INTEGER, language TEXT, doc TEXT, signature TEXT
);
CREATE INDEX IF NOT EXISTS symbols_name ON symbols(name);
CREATE INDEX IF NOT EXISTS symbols_file ON symbols(file);
CREATE TABLE IF NOT EXISTS edges (
  src TEXT, dst TEXT, src_file TEXT, dst_file TEXT, kind TEXT, tier TEXT,
  source TEXT NOT NULL DEFAULT 'static', count INTEGER, line INTEGER, note TEXT
);
CREATE INDEX IF NOT EXISTS edges_src ON edges(src);
CREATE INDEX IF NOT EXISTS edges_dst ON edges(dst);
CREATE INDEX IF NOT EXISTS edges_src_file ON edges(src_file);
CREATE INDEX IF NOT EXISTS edges_dst_file ON edges(dst_file);
"""

TIERS = ("resolved", "ambiguous", "unresolved", "external")
SYMBOL_KINDS = ("class", "function", "method", "object")


def _chunks(items: list[str], size: int = 500) -> Iterator[list[str]]:
    for i in range(0, len(items), size):
        yield items[i:i + size]


def _marks(items: list) -> str:
    return ",".join("?" * len(items))


class SqliteCodeMapStore:
    def __init__(self, db_path: Path):
        self.path = db_path
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(db_path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        with self._lock, self.conn:
            self.conn.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")
            if self.meta("schema_version") != str(SCHEMA_VERSION):
                for table in TABLES:
                    self.conn.execute(f"DROP TABLE IF EXISTS {table}")
                self.conn.executescript(SCHEMA)
                self.conn.execute("INSERT INTO meta VALUES ('schema_version', ?)", (str(SCHEMA_VERSION),))

    def _rows(self, sql: str, args=()) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self.conn.execute(sql, args).fetchall()]

    def meta(self, key: str) -> str | None:
        rows = self._rows("SELECT value FROM meta WHERE key=?", (key,))
        return rows[0]["value"] if rows else None

    # -- layers 1 + 2 ----------------------------------------------------------
    def is_fresh(self, signature: dict[str, tuple[int, int]]) -> bool:
        if self.meta("scanned_at") is None:
            return False
        stored = {r["path"]: (r["size"], r["mtime_ns"]) for r in self._rows("SELECT * FROM signature")}
        return stored == signature

    def replace_scan(self, root: Path, layout: Layout, scan: ScanResult) -> None:
        with self._lock, self.conn:
            c = self.conn
            for table in ("signature", "packages", "files", "symbols"):
                c.execute(f"DELETE FROM {table}")
            c.execute("DELETE FROM edges WHERE source='static'")  # keep AI-inferred edges
            c.executemany("INSERT INTO signature VALUES (?,?,?)",
                          [(p, size, mtime) for p, (size, mtime) in layout.signature.items()])
            c.executemany("INSERT INTO packages VALUES (?,?,?)", [(p.id, p.name, p.kind) for p in layout.packages])
            c.executemany(
                "INSERT INTO files (path, language, package, size, mtime_ns, parse_error) VALUES (?,?,?,?,?,?)",
                [(f.path, f.language, f.package, f.size, f.mtime_ns, scan.parse_errors.get(f.path, ""))
                 for f in layout.files],
            )
            c.executemany(
                "INSERT OR REPLACE INTO symbols VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                [(s.id, s.kind, s.name, s.file, s.parent, s.line, s.end_line, s.loc, s.language, s.doc, s.signature)
                 for s in scan.symbols],
            )
            self._insert_edges(scan.edges)
            c.execute("INSERT OR REPLACE INTO meta VALUES ('root', ?)", (str(root),))
            c.execute("INSERT OR REPLACE INTO meta VALUES ('scanned_at', ?)", (str(time.time()),))

    def _insert_edges(self, edges) -> None:
        self.conn.executemany(
            "INSERT INTO edges (src, dst, src_file, dst_file, kind, tier, count, line) VALUES (?,?,?,?,?,?,?,?)",
            [(e.src, e.dst, file_of(e.src), file_of(e.dst), e.kind, e.tier, e.count, e.line) for e in edges],
        )

    # -- layer 3 -----------------------------------------------------------------
    def unanalyzed(self, paths: list[str]) -> list[str]:
        out: list[str] = []
        for chunk in _chunks(paths):
            out += [r["path"] for r in self._rows(
                f"SELECT path FROM files WHERE calls_analyzed=0 AND path IN ({_marks(chunk)})", chunk)]
        return out

    def save_calls(self, paths: list[str], analysis: CallAnalysis) -> None:
        with self._lock, self.conn:
            for chunk in _chunks(paths):
                self.conn.execute(
                    f"DELETE FROM edges WHERE source='static' AND kind IN ('calls','inherits') "
                    f"AND src_file IN ({_marks(chunk)})", chunk)
            self._insert_edges(analysis.edges)
            rows = []
            for path in paths:
                stats = analysis.stats.get(path, CallStats())
                rows.append((analysis.errors.get(path, ""), stats.resolved, stats.ambiguous,
                             stats.unresolved, stats.external, path))
            self.conn.executemany(
                "UPDATE files SET calls_analyzed=1, analysis_error=?, resolved=?, ambiguous=?, "
                "unresolved=?, external=? WHERE path=?", rows)

    def importers(self, paths: list[str]) -> list[str]:
        found: set[str] = set()
        for chunk in _chunks(paths):
            found.update(r["src_file"] for r in self._rows(
                f"SELECT DISTINCT src_file FROM edges WHERE kind='imports' AND dst_file IN ({_marks(chunk)})", chunk))
        return sorted(found - set(paths))

    def symbols_in_languages(self, languages: frozenset[str]) -> list[Symbol]:
        langs = sorted(languages)
        return [Symbol(id=r["id"], kind=r["kind"], name=r["name"], file=r["file"], parent=r["parent"],
                       line=r["line"], end_line=r["end_line"], language=r["language"], doc=r["doc"],
                       signature=r["signature"])
                for r in self._rows(f"SELECT * FROM symbols WHERE language IN ({_marks(langs)})", langs)]

    # -- reads for the views -------------------------------------------------------
    def _kind_counts(self, where: str = "", args=()) -> dict[str, dict[str, int]]:
        counts: dict[str, dict[str, int]] = defaultdict(lambda: dict.fromkeys(SYMBOL_KINDS, 0))
        for r in self._rows(f"SELECT file, kind, COUNT(*) n FROM symbols WHERE kind != 'module' {where} "
                            "GROUP BY file, kind", args):
            counts[r["file"]][r["kind"]] = r["n"]
        return counts

    def files(self, package: str | None = None) -> list[dict]:
        where, args = ("WHERE f.package=?", (package,)) if package is not None else ("", ())
        rows = self._rows(f"SELECT f.*, s.loc, s.doc FROM files f LEFT JOIN symbols s ON s.id = f.path "
                          f"{where} ORDER BY f.path", args)
        kinds = self._kind_counts(
            "AND file IN (SELECT path FROM files WHERE package=?)" if package is not None else "", args)
        for r in rows:
            r["kinds"] = kinds[r["path"]]
        return rows

    def file(self, path: str) -> dict | None:
        rows = self._rows("SELECT f.*, s.loc, s.doc FROM files f LEFT JOIN symbols s ON s.id = f.path "
                          "WHERE f.path=?", (path,))
        if not rows:
            return None
        rows[0]["kinds"] = self._kind_counts("AND file=?", (path,))[path]
        return rows[0]

    def packages(self) -> list[dict]:
        packages = {r["id"]: {**r, "files": 0, "analyzed_files": 0, "loc": 0, "parse_errors": 0,
                              "languages": {}, "kinds": dict.fromkeys(SYMBOL_KINDS, 0),
                              "call_sites": dict.fromkeys(TIERS, 0)}
                    for r in self._rows("SELECT * FROM packages ORDER BY id")}
        for f in self.files():
            p = packages.get(f["package"])
            if p is None:
                continue
            p["files"] += 1
            p["analyzed_files"] += f["calls_analyzed"]
            p["loc"] += f["loc"] or 0
            p["parse_errors"] += 1 if f["parse_error"] else 0
            p["languages"][f["language"]] = p["languages"].get(f["language"], 0) + 1
            for k, n in f["kinds"].items():
                p["kinds"][k] += n
            for t in TIERS:
                p["call_sites"][t] += f[t]
        return list(packages.values())

    def symbols_in_file(self, path: str) -> list[dict]:
        return self._rows("SELECT * FROM symbols WHERE file=? AND kind != 'module' ORDER BY line", (path,))

    def symbol(self, symbol_id: str) -> dict | None:
        rows = self._rows("SELECT * FROM symbols WHERE id=?", (symbol_id,))
        return rows[0] if rows else None

    def file_edges(self, kinds: tuple[str, ...]) -> list[dict]:
        return self._rows(
            f"SELECT src_file, dst_file, kind, tier, SUM(count) n FROM edges WHERE kind IN ({_marks(kinds)}) "
            "GROUP BY src_file, dst_file, kind, tier", kinds)

    def symbol_edges(self, path: str) -> list[dict]:
        return self._rows(
            "SELECT src, dst, src_file, dst_file, kind, tier, SUM(count) n FROM edges "
            "WHERE kind IN ('calls','inherits') AND (src_file=? OR dst_file=?) GROUP BY src, dst, kind, tier",
            (path, path))

    def neighbors(self, symbol_id: str) -> tuple[list[dict], list[dict]]:
        kinds = "kind IN ('calls','inherits','imports')"
        callers = self._rows(f"SELECT src AS id, tier, kind, SUM(count) n FROM edges WHERE dst=? AND {kinds} "
                             "GROUP BY src, tier, kind ORDER BY tier, src", (symbol_id,))
        callees = self._rows(f"SELECT dst AS id, tier, kind, SUM(count) n FROM edges WHERE src=? AND {kinds} "
                             "GROUP BY dst, tier, kind ORDER BY tier, dst", (symbol_id,))
        return callers, callees

    def search(self, query: str, limit: int) -> list[dict]:
        like = f"%{query}%"
        return self._rows(
            "SELECT id, kind, name, file, line, doc, language FROM symbols WHERE name LIKE ? OR id LIKE ? "
            "ORDER BY (name = ?) DESC, (name LIKE ?) DESC, length(id) LIMIT ?",
            (like, like, query, f"{query}%", limit))

    def totals(self) -> dict:
        calls = self._rows(
            "SELECT COUNT(*) files, SUM(calls_analyzed) analyzed, SUM(resolved) resolved, SUM(ambiguous) ambiguous, "
            "SUM(unresolved) unresolved, SUM(external) external FROM files")[0]
        return {
            "kinds": {r["kind"]: r["n"] for r in self._rows("SELECT kind, COUNT(*) n FROM symbols GROUP BY kind")},
            "languages": {r["language"]: r["n"]
                          for r in self._rows("SELECT language, COUNT(*) n FROM files GROUP BY language")},
            "packages": self._rows("SELECT COUNT(*) n FROM packages")[0]["n"],
            "files": calls["files"],
            "analyzed_files": calls["analyzed"] or 0,
            "call_sites": {t: calls[t] or 0 for t in TIERS},
            "parse_errors": self._rows("SELECT path AS file, parse_error AS error FROM files "
                                       "WHERE parse_error != '' ORDER BY path"),
            "python_packages": self._rows(
                "SELECT COUNT(*) n FROM files WHERE language='python' "
                "AND (path='__init__.py' OR path LIKE '%/__init__.py')")[0]["n"],
        }
