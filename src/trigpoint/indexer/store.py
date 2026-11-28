"""SQLite persistence for the index (one database per analysed repository)."""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path

from trigpoint.indexer.model import TIERS, CallSite, IndexResult, call_edges

SCHEMA_VERSION = 4  # 4: Python namespace subpackages keep their package prefix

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
CREATE INDEX IF NOT EXISTS edges_source ON edges(source);
CREATE TABLE IF NOT EXISTS call_sites (
  module TEXT, caller TEXT, line INTEGER, col INTEGER, name TEXT, tier TEXT,
  targets TEXT, via TEXT DEFAULT 'rule'
);
CREATE INDEX IF NOT EXISTS call_sites_module ON call_sites(module);
CREATE TABLE IF NOT EXISTS module_stats (
  module TEXT PRIMARY KEY, resolved INTEGER, ambiguous INTEGER,
  unresolved INTEGER, external INTEGER, parse_error TEXT, lang TEXT DEFAULT 'python'
);
-- AI explanations currently shown on the map (materialised from the AI cache, see trigpoint.ai)
CREATE TABLE IF NOT EXISTS ai_notes (
  id TEXT PRIMARY KEY, kind TEXT, title TEXT, summary TEXT, model TEXT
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
                "DROP TABLE IF EXISTS edges; DROP TABLE IF EXISTS module_stats; "
                "DROP TABLE IF EXISTS call_sites; DROP TABLE IF EXISTS ai_notes; DELETE FROM meta;"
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
            for t in ("files", "symbols", "module_stats", "call_sites"):
                c.execute(f"DELETE FROM {t}")
            # AI results are keyed by symbol ids that may be gone now; trigpoint.ai
            # re-materialises them from its content-addressed cache after a re-index.
            c.execute("DELETE FROM edges")
            c.execute("DELETE FROM ai_notes")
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
            self._insert_sites(result.call_sites)
            c.execute("DELETE FROM meta WHERE key='precise'")  # a new index needs a new precise pass
            c.execute("INSERT OR REPLACE INTO meta VALUES ('schema_version', ?)", (str(SCHEMA_VERSION),))
            c.execute("INSERT OR REPLACE INTO meta VALUES ('root', ?)", (str(result.root),))
            c.execute("INSERT OR REPLACE INTO meta VALUES ('indexed_at', ?)", (str(time.time()),))

    def _insert_sites(self, sites) -> None:
        self.conn.executemany(
            "INSERT INTO call_sites VALUES (?,?,?,?,?,?,?,?)",
            [(cs.module, cs.caller, cs.line, cs.col, cs.name, cs.tier, "\n".join(cs.targets), cs.via)
             for cs in sites],
        )

    def call_sites(self) -> list[CallSite]:
        with self._lock:
            rows = self.conn.execute("SELECT * FROM call_sites ORDER BY module, line, col").fetchall()
        return [CallSite(r["module"], r["caller"], r["line"], r["col"], r["name"], r["tier"],
                         [t for t in (r["targets"] or "").split("\n") if t], r["via"]) for r in rows]

    def replace_calls(self, sites: list[CallSite], precise: dict | None = None) -> None:
        """Swap in re-tiered call sites (from the SCIP pass) and everything derived from them."""
        edges, counts = call_edges(sites)
        with self._lock, self.conn:
            c = self.conn
            c.execute("DELETE FROM call_sites")
            self._insert_sites(sites)
            c.execute("DELETE FROM edges WHERE source='static' AND kind='calls'")
            c.executemany(
                "INSERT INTO edges (src,dst,kind,tier,source,count,line) VALUES (?,?,?,?, 'static', ?,?)",
                [(e.src, e.dst, e.kind, e.tier, e.count, e.line) for e in edges],
            )
            for module in [r[0] for r in c.execute("SELECT module FROM module_stats")]:
                n = counts.get(module, dict.fromkeys(TIERS, 0))
                c.execute("UPDATE module_stats SET resolved=?, ambiguous=?, unresolved=?, external=? "
                          "WHERE module=?", (*(n[t] for t in TIERS), module))
            if precise is not None:
                c.execute("INSERT OR REPLACE INTO meta VALUES ('precise', ?)", (json.dumps(precise),))

    def replace_ai(self, notes: list[dict], edges: list[dict]) -> None:
        """Swap in the AI layer's notes (names/summaries) and inferred edges."""
        with self._lock, self.conn:
            c = self.conn
            c.execute("DELETE FROM ai_notes")
            c.execute("DELETE FROM edges WHERE source='ai'")
            c.executemany("INSERT OR REPLACE INTO ai_notes VALUES (?,?,?,?,?)",
                          [(n["id"], n["kind"], n.get("title", ""), n.get("summary", ""), n.get("model", ""))
                           for n in notes])
            c.executemany(
                "INSERT INTO edges (src,dst,kind,tier,source,count,line,note) VALUES (?,?,'calls','inferred','ai',1,?,?)",
                [(e["src"], e["dst"], e["line"], json.dumps(e["note"], ensure_ascii=False)) for e in edges],
            )

    def ai_notes(self) -> dict[str, dict]:
        return {r["id"]: r for r in self.query("SELECT * FROM ai_notes")}

    def ai_picks(self) -> dict[str, int]:
        """Call sites the AI layer pinned to one candidate, per module."""
        out: dict[str, int] = {}
        for r in self.query("SELECT note FROM edges WHERE source='ai'"):
            note = json.loads(r["note"] or "{}")
            if note.get("type") == "pick":
                out[note["module"]] = out.get(note["module"], 0) + 1
        return out

    def precise_info(self) -> dict | None:
        raw = self.get_meta("precise")
        return json.loads(raw) if raw else None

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
        picks = self.ai_picks()
        picked = sum(picks.values())
        ai = {
            "notes": self.query("SELECT COUNT(*) n FROM ai_notes")[0]["n"],
            "picked": picked,
            "links": self.query("SELECT COUNT(*) n FROM edges WHERE source='ai'")[0]["n"] - picked,
            "coverage": round((tiers["resolved"] + picked) / internal, 3) if internal else None,
        }
        return {
            "root": self.get_meta("root"),
            "indexed_at": float(self.get_meta("indexed_at") or 0),
            "counts": counts,
            "call_sites": tiers,
            "coverage": round(tiers["resolved"] / internal, 3) if internal else None,
            "parse_errors": errors,
            "languages": languages,
            "precise": self.precise_info(),
            "ai": ai,
        }

    def to_json(self) -> str:  # handy for debugging: `trigpoint index --json`
        return json.dumps(self.summary(), indent=2, ensure_ascii=False)
