"""SQLite persistence for the index (one database per analysed repository)."""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path

from trigpoint.indexer.model import IndexResult

SCHEMA_VERSION = 2

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS files (path TEXT PRIMARY KEY, size INTEGER, mtime_ns INTEGER);
CREATE TABLE IF NOT EXISTS symbols (
  id TEXT PRIMARY KEY, kind TEXT, name TEXT, module TEXT, parent TEXT,
  file TEXT, line INTEGER, end_line INTEGER, loc INTEGER, doc TEXT, signature TEXT,
  lang TEXT DEFAULT 'python'
);
CREATE INDEX IF NOT EXISTS symbols_name ON symbols(name);
CREATE INDEX IF NOT EXISTS symbols_module ON symbols(module);
CREATE TABLE IF NOT EXISTS edges (
  src TEXT, dst TEXT, kind TEXT, tier TEXT, source TEXT DEFAULT 'static',
  count INTEGER, line INTEGER, note TEXT
);
CREATE INDEX IF NOT EXISTS edges_src ON edges(src);
CREATE INDEX IF NOT EXISTS edges_dst ON edges(dst);
CREATE TABLE IF NOT EXISTS module_stats (
  module TEXT PRIMARY KEY, resolved INTEGER, ambiguous INTEGER,
  unresolved INTEGER, external INTEGER, parse_error TEXT, lang TEXT DEFAULT 'python'
);
"""


class IndexStore:
    def __init__(self, db_path: Path):
        self.path = db_path
        self._lock = threading.Lock()
        self.conn = sqlite3.connect(db_path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        if self.get_meta("schema_version") not in (None, str(SCHEMA_VERSION)):
            self.conn.executescript(
                "DROP TABLE IF EXISTS files; DROP TABLE IF EXISTS symbols; "
                "DROP TABLE IF EXISTS edges; DROP TABLE IF EXISTS module_stats; DELETE FROM meta;"
            )
            self.conn.executescript(SCHEMA)

    # -- meta ------------------------------------------------------------------
    def get_meta(self, key: str) -> str | None:
        row = self.conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row[0] if row else None

    def file_signature(self) -> dict[str, tuple[int, int]]:
        return {r["path"]: (r["size"], r["mtime_ns"]) for r in self.conn.execute("SELECT * FROM files")}

    def is_fresh(self, current: dict[str, tuple[int, int]]) -> bool:
        return self.get_meta("indexed_at") is not None and self.file_signature() == current

    # -- write -----------------------------------------------------------------
    def replace(self, result: IndexResult) -> None:
        with self._lock, self.conn:
            c = self.conn
            for t in ("files", "symbols", "module_stats"):
                c.execute(f"DELETE FROM {t}")
            c.execute("DELETE FROM edges WHERE source='static'")  # keep AI-inferred edges
            c.executemany("INSERT INTO files VALUES (?,?,?)",
                          [(p, s, m) for p, (s, m) in result.files.items()])
            c.executemany(
                "INSERT INTO symbols VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                [(s.id, s.kind, s.name, s.module, s.parent, s.file, s.line, s.end_line,
                  s.loc, s.doc, s.signature, s.lang) for s in result.symbols.values()],
            )
            c.executemany(
                "INSERT INTO edges (src,dst,kind,tier,source,count,line) VALUES (?,?,?,?, 'static', ?,?)",
                [(e.src, e.dst, e.kind, e.tier, e.count, e.line) for e in result.edges],
            )
            c.executemany(
                "INSERT INTO module_stats VALUES (?,?,?,?,?,?,?)",
                [(m, s.resolved, s.ambiguous, s.unresolved, s.external, s.parse_error, s.lang)
                 for m, s in result.stats.items()],
            )
            c.execute("INSERT OR REPLACE INTO meta VALUES ('schema_version', ?)", (str(SCHEMA_VERSION),))
            c.execute("INSERT OR REPLACE INTO meta VALUES ('root', ?)", (str(result.root),))
            c.execute("INSERT OR REPLACE INTO meta VALUES ('indexed_at', ?)", (str(time.time()),))

    # -- read ------------------------------------------------------------------
    def query(self, sql: str, args=()) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self.conn.execute(sql, args).fetchall()]

    def symbol(self, sid: str) -> dict | None:
        rows = self.query("SELECT * FROM symbols WHERE id=?", (sid,))
        return rows[0] if rows else None

    def summary(self) -> dict:
        counts = {r["kind"]: r["n"] for r in self.query("SELECT kind, COUNT(*) n FROM symbols GROUP BY kind")}
        tiers = self.query(
            "SELECT SUM(resolved) resolved, SUM(ambiguous) ambiguous, SUM(unresolved) unresolved, "
            "SUM(external) external FROM module_stats"
        )[0]
        tiers = {k: v or 0 for k, v in tiers.items()}
        internal = tiers["resolved"] + tiers["ambiguous"] + tiers["unresolved"]
        errors = self.query("SELECT module, parse_error FROM module_stats WHERE parse_error != ''")
        languages = []
        for r in self.query(
            "SELECT lang, COUNT(*) modules, SUM(resolved) resolved, SUM(ambiguous) ambiguous, "
            "SUM(unresolved) unresolved, SUM(external) external FROM module_stats GROUP BY lang "
            "ORDER BY COUNT(*) DESC"
        ):
            inside = (r["resolved"] or 0) + (r["ambiguous"] or 0) + (r["unresolved"] or 0)
            languages.append({
                "lang": r["lang"], "modules": r["modules"],
                "call_sites": {k: r[k] or 0 for k in ("resolved", "ambiguous", "unresolved", "external")},
                "coverage": round((r["resolved"] or 0) / inside, 3) if inside else None,
            })
        return {
            "root": self.get_meta("root"),
            "indexed_at": float(self.get_meta("indexed_at") or 0),
            "counts": counts,
            "call_sites": tiers,
            "coverage": round(tiers["resolved"] / internal, 3) if internal else None,
            "parse_errors": errors,
            "languages": languages,
        }

    def to_json(self) -> str:  # handy for debugging: `trigpoint index --json`
        return json.dumps(self.summary(), indent=2, ensure_ascii=False)
