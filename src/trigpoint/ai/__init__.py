"""The AI layer, on demand: module and symbol summaries, inferred edges and
directory names, all clearly marked as AI output.

Rules build the map; nothing here runs while it is indexed, opened, zoomed or
browsed. The model is asked about one thing at a time, and only when the user
asks for it:

* **a module** when it (or one of its symbols) is selected or opened on the map,
  or the Q&A is asked about it. One request carries its summary, summaries of
  its main symbols, a decision for each call site static analysis could not pin
  down, and any hidden links. The source is sent once.
* **a directory** when it is selected. Only its layout goes out: subdirectories,
  file names, each file's first doc line and its main symbol names, no source.

Answers are cached by content (``ai.db`` in the project's state directory): a
module's key is a hash of its file and the prompt version, a directory's is its
membership. Unchanged code is never asked about twice, results survive
re-indexing, and switching branches back and forth is free. What the requests
cost is the agent's business (its API key, subscription or coding plan).

What the map shows is *materialised* from the cache into the index
(``ai_notes`` and ``edges`` with ``source='ai'``, tier ``inferred``) after every
index, precise pass and answer, re-checking each result against the current
index (see ``prompts.py``).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import Callable

from trigpoint import agent_tools, config, graph
from trigpoint.agent import runtime_note
from trigpoint.ai import prompts
from trigpoint.ai.llm import LLM, AuthError, ContentError, LLMError, model_override
from trigpoint.backends import Backend
from trigpoint.indexer.store import SCHEMA_VERSION, IndexStore
from trigpoint.i18n import tr

WHAT_IS_SENT = (  # (Chinese, English): tr(*WHAT_IS_SENT)
    "AI 解释只在你选中或点开一个模块（或在问答里问到它）时才发送：这个文件的内容（最多约 6 万字符）、它的符号列表、"
    "静态分析没能确定的调用点及候选函数签名。选中一个目录时只发送它的结构、文件名、每个文件 docstring 的第一行和主要符号名，"
    "不发其余源码。"
    "都通过 agent 后端（{backend}，模型 {model}）发给它的模型服务商，结果按内容缓存，没改过的不会再发。",
    "AI explanations are sent only when you select or open a module (or ask about it in Q&A): that file's content "
    "(up to about 60k characters), its symbol list, and the call sites static analysis could not settle with their "
    "candidate signatures. Selecting a directory sends only its structure, file names, the first docstring line of "
    "each file and the main symbol names, no other source. "
    "Everything goes through the agent backend ({backend}, model {model}) to its model provider; results are cached "
    "by content, and nothing unchanged is sent again.",
)

SUMMARIZED_KINDS = ("class", "function", "method", "object")
IDLE_CLOSE = 5 * 60  # seconds without a request before the agent processes are stopped


def _concurrency() -> int:
    try:
        return max(1, int(os.environ.get("TRIGPOINT_AI_CONCURRENCY", "4")))
    except ValueError:
        return 4


CONCURRENCY = _concurrency()


def globally_off() -> bool:
    return os.environ.get("TRIGPOINT_AI", "").lower() in ("0", "false", "no", "off")


def _sha(*parts: str) -> str:
    h = hashlib.sha256()
    for p in parts:
        h.update(p.encode("utf-8", "surrogatepass"))
        h.update(b"\0")
    return h.hexdigest()


class Cache:
    """Content-addressed results, each filed under the module or directory it explains
    (``target``), so showing them reads only the files that were ever explained."""

    def __init__(self, path: Path):
        self._lock = threading.Lock()
        try:
            self.conn = self._open(path)
        except sqlite3.DatabaseError:  # a damaged cache must not stop the map: set it aside, start over
            path.replace(path.with_name(path.name + ".broken"))
            self.conn = self._open(path)

    @staticmethod
    def _open(path: Path) -> sqlite3.Connection:
        conn = sqlite3.connect(path, check_same_thread=False)
        conn.execute("CREATE TABLE IF NOT EXISTS cache (key TEXT PRIMARY KEY, kind TEXT, value TEXT, "
                     "model TEXT, at REAL, target TEXT)")
        cols = {r[1] for r in conn.execute("PRAGMA table_info(cache)")}
        if "target" not in cols:  # written by the old whole-repository run: see AiLayer._migrate
            conn.execute("ALTER TABLE cache ADD COLUMN target TEXT")
        conn.execute("DROP TABLE IF EXISTS meta")  # its failure counts belonged to that run too
        conn.execute("CREATE INDEX IF NOT EXISTS cache_target ON cache (kind, target)")
        conn.commit()
        return conn

    def get(self, key: str) -> tuple[dict, str | None] | None:
        """(value, the target it is filed under) for a key."""
        with self._lock:
            row = self.conn.execute("SELECT value, target FROM cache WHERE key=?", (key,)).fetchone()
        return (json.loads(row[0]), row[1]) if row else None

    def put(self, key: str, kind: str, target: str, value: dict, model: str) -> None:
        with self._lock, self.conn:
            self.conn.execute("INSERT OR REPLACE INTO cache (key, kind, value, model, at, target) VALUES (?,?,?,?,?,?)",
                              (key, kind, json.dumps(value, ensure_ascii=False), model, time.time(), target))

    def targets(self, kind: str) -> list[str]:
        """Every module or directory of this kind that was ever explained."""
        with self._lock:
            return [r[0] for r in self.conn.execute(
                "SELECT DISTINCT target FROM cache WHERE kind=? AND target IS NOT NULL AND target != ''", (kind,))]

    def get_many(self, keys: list[str]) -> dict[str, dict]:
        out: dict[str, dict] = {}
        with self._lock:
            for i in range(0, len(keys), 500):
                chunk = keys[i:i + 500]
                q = ",".join("?" * len(chunk))
                for k, v in self.conn.execute(f"SELECT key, value FROM cache WHERE key IN ({q})", chunk):
                    out[k] = json.loads(v)
        return out

    def untargeted(self) -> set[str]:
        """Keys of rows the old whole-repository run wrote, not yet looked at (target NULL)."""
        with self._lock:
            return {r[0] for r in self.conn.execute("SELECT key FROM cache WHERE target IS NULL")}

    def file_under(self, found: dict[str, str]) -> None:
        """File rows ({key: target}) under the module or directory they explain."""
        with self._lock, self.conn:
            self.conn.executemany("UPDATE cache SET target=? WHERE key=?", [(t, k) for k, t in found.items()])

    def settle_untargeted(self) -> None:
        """After a migration: old directory names go (their key is computed differently now); old module
        answers no current file matches stay, filed under '' until their content comes back (a branch
        switched back, an edit undone) and they are asked for."""
        with self._lock, self.conn:
            self.conn.execute("DELETE FROM cache WHERE target IS NULL AND kind='group'")
            self.conn.execute("UPDATE cache SET target='' WHERE target IS NULL")


# --------------------------------------------------------------------------- #
# the layer
# --------------------------------------------------------------------------- #

class AiLayer:
    """Explains one module or directory when asked, in the background; never the whole repository."""

    def __init__(self, root: Path, store: IndexStore, state_dir: Path, backend: Backend | None = None,
                 fresh: Callable[[], object] | None = None):
        self.root = root
        self.store = store
        self.backend = backend  # the agent backend the Q&A uses too (pi, Claude Code…)
        self.fresh = fresh  # re-index if files changed, so line numbers match what is sent
        self.cache = Cache(state_dir / "ai.db")
        self._jobs: dict[str, dict] = {}  # target -> {"state": "running" | "error" | "no_login", "detail"}
        self._jobs_lock = threading.Lock()
        self._show_lock = threading.Lock()  # one materialisation at a time
        self._llm: LLM | None = None
        self._idle: threading.Timer | None = None  # stops the agent processes once nothing is asked for a while
        self._closed = False

    # -- status ------------------------------------------------------------------
    def available(self) -> bool:
        return not globally_off() and self.backend is not None

    def model(self) -> str:
        return model_override() or (self.backend.model() if self.backend else "")

    def status(self) -> dict:
        return {
            "available": self.available(),
            "backend": self.backend.label if self.backend else "",
            "model": self.model(),
            "what_is_sent": tr(*WHAT_IS_SENT).format(backend=self.backend.label if self.backend else "?",
                                                model=self.model()),
            # the first request installs the agent if it isn't there (pi: ~200 MB)
            "runtime_note": runtime_note(self.backend) if self.backend and not self.backend.ready() else "",
            "running": sum(1 for j in list(self._jobs.values()) if j["state"] == "running"),
        }

    def _login_hint(self) -> str:
        return (self.backend.login_hint() if self.backend else "") or tr("agent 还没有登录模型服务商", "the agent is not signed in to a model provider yet")

    # -- what is asked about -------------------------------------------------------
    def _target(self, ident: str) -> tuple[str, str]:
        """(target, kind) for a map id: a directory, or the module that defines a symbol."""
        if ident.startswith("pkg:"):
            if ident not in self._groups():
                raise KeyError(ident)
            return ident, "group"
        sym = self.store.symbol(ident)
        if sym is None:
            raise KeyError(ident)
        return (sym["id"] if sym["kind"] == "module" else sym["module"]), "module"

    def _module_key(self, mod: dict, lang: str | None = None, text: str | None = None) -> tuple[str, str] | None:
        """(cache key, source) for the module's file as it is now (``text``: already read)."""
        if text is None:
            try:
                text = (self.root / mod["file"]).read_text(encoding="utf-8", errors="replace")
            except OSError:
                return None
        # keyed by path + content + index schema: a schema bump (new naming rules) re-asks, since
        # the cached symbol ids, picks and links would no longer match; plain re-indexing doesn't
        return _sha("module", prompts.PROMPT_VERSION, str(SCHEMA_VERSION), prompts.output_language(lang),
                    mod["file"], text), text

    def _groups(self) -> dict[str, dict]:
        """Directories as the map draws them, with their files and subdirectories (paths only: cheap)."""
        groups, placed = graph.directories(self.store)
        groups = {gid: {**g, "modules": [], "children": []} for gid, g in groups.items()}
        for m, gid in placed:
            if gid in groups:
                groups[gid]["modules"].append(m)
        for g in groups.values():
            if g["parent"] in groups:
                groups[g["parent"]]["children"].append(g["id"])
        return groups

    @staticmethod
    def _group_key(groups: dict[str, dict], gid: str, lang: str | None = None) -> str:
        # by membership only, so a name doesn't change every time code inside is edited
        g = groups[gid]
        return _sha("group", prompts.GROUP_PROMPT_VERSION, prompts.output_language(lang), g["full"],
                    *sorted(m["file"] for m in g["modules"]), "|",
                    *sorted(groups[c]["full"] for c in g["children"]))

    # -- ask -----------------------------------------------------------------------
    def explain(self, ident: str, again: bool = False) -> dict:
        """The AI explanation of what ``ident`` belongs to: the cached one at once, else start
        asking in the background and say so. Call again to follow it; after a failure it stays
        failed until asked ``again``. KeyError if unknown."""
        target, kind = self._target(ident)
        out = {"id": ident, "target": target, "kind": kind}
        if not self.available():
            return {**out, "state": "off", "detail": tr("AI 解释被环境变量 TRIGPOINT_AI=0 关闭了", "AI explanations are turned off by TRIGPOINT_AI=0") if globally_off() else ""}
        with self._jobs_lock:
            job = self._jobs.get(target)
        if job is not None and job["state"] == "running":
            return {**out, **job}  # until its answer is cached *and* on the map
        if not self._behind(target, kind) and self._cached(target, kind) is not None:
            return {**out, "state": "done", **self._shown(target, kind)}
        with self._jobs_lock:
            job = self._jobs.get(target)
            if job is not None and (job["state"] == "running" or not again):
                return {**out, **job}
            if not config.has_consent(self.root):
                return {**out, "state": "consent", "detail": self.status()["what_is_sent"]}
            if self.backend.ready() and not self.backend.has_credentials():
                self._jobs.pop(target, None)
                return {**out, "state": "no_login", "detail": self._login_hint()}
            self._jobs[target] = job = {"state": "running", "detail": ""}
            if self._idle is not None:
                self._idle.cancel()
                self._idle = None
        threading.Thread(target=self._work, args=(target, kind), daemon=True, name="trigpoint-ai").start()
        return {**out, **job}

    def _behind(self, target: str, kind: str) -> bool:
        """The module's file changed since it was indexed (e.g. a branch switch the page hasn't
        re-indexed yet): the map's notes are for the indexed content, so a cache hit for the file
        on disk can't be shown yet. One stat; the job path re-indexes first."""
        if kind != "module":
            return False
        mod = self.store.symbol(target)
        if not mod:
            return False
        rows = self.store.query("SELECT size, mtime_ns FROM files WHERE path=?", (mod["file"],))
        try:
            st = (self.root / mod["file"]).stat()
        except OSError:
            return False
        return not rows or (rows[0]["size"], rows[0]["mtime_ns"]) != (st.st_size, st.st_mtime_ns)

    def _cached(self, target: str, kind: str) -> dict | None:
        if kind == "group":
            groups = self._groups()
            key = self._group_key(groups, target) if target in groups else None
        else:
            mod = self.store.symbol(target)
            got = self._module_key(mod) if mod else None
            key = got[0] if got else None
        hit = self.cache.get(key) if key else None
        if hit is None:
            return None
        value, filed = hit
        if filed != target:  # e.g. an old answer for content that is back: file it here and show it
            self.cache.file_under({key: target})
            self.refresh()
        return value

    def _shown(self, target: str, kind: str) -> dict:
        """What the map now shows for it: notes by id, and how many inferred edges it added."""
        if kind == "group":
            rows = self.store.query("SELECT * FROM ai_notes WHERE id=?", (target,))
            return {"notes": {r["id"]: r for r in rows}, "edges": 0,
                    "indexed_at": float(self.store.get_meta("indexed_at") or 0)}
        rows = self.store.query("SELECT * FROM ai_notes WHERE id=? OR id IN (SELECT id FROM symbols WHERE module=?)",
                                (target, target))
        indexed_at = float(self.store.get_meta("indexed_at") or 0)
        edges = self.store.query("SELECT COUNT(*) n FROM edges WHERE source='ai' AND json_extract(note, '$.module')=?",
                                 (target,))[0]["n"]
        # the index it was checked against: newer than the page's when sending it re-indexed first
        return {"notes": {r["id"]: r for r in rows}, "edges": edges, "indexed_at": indexed_at}

    def _client(self) -> LLM:
        with self._jobs_lock:
            if self._closed:  # shut down while this request was waiting (e.g. on a re-index)
                raise LLMError(tr("已停止", "Stopped"))
            if self._llm is None:
                self._llm = LLM(self.backend, self.root, size=CONCURRENCY)
            return self._llm

    def _work(self, target: str, kind: str) -> None:
        def set_detail(text: str) -> None:
            with self._jobs_lock:
                if target in self._jobs:
                    self._jobs[target]["detail"] = text
        try:
            self._wait_for_backend(set_detail)
            set_detail("")
            if self.fresh is not None:
                self.fresh()  # the prompt's line numbers and spans must match the file that is sent
            if self._cached(target, kind) is not None:  # the file went back to explained content
                with self._jobs_lock:
                    self._jobs.pop(target, None)
                return
            llm = self._client()
            if kind == "module":
                key, value = self._explain_module(llm, target)
            else:
                key, value = self._name_group(llm, target)
            self.cache.put(key, kind, target, value, llm.model)
            self.refresh()
            with self._jobs_lock:
                self._jobs.pop(target, None)
        except Exception as e:  # shown where it was asked for; asking again retries
            state = "no_login" if isinstance(e, AuthError) else "error"
            with self._jobs_lock:
                self._jobs[target] = {"state": state, "detail": str(e) or type(e).__name__}
        finally:
            with self._jobs_lock:
                if self._llm is not None and not any(j["state"] == "running" for j in self._jobs.values()):
                    if self._idle is not None:
                        self._idle.cancel()
                    self._idle = threading.Timer(IDLE_CLOSE, self._close_idle)
                    self._idle.daemon = True
                    self._idle.start()

    def _close_idle(self) -> None:
        """Nothing was asked for a while: stop the agent processes; the next request starts new ones."""
        with self._jobs_lock:
            if any(j["state"] == "running" for j in self._jobs.values()):
                return
            llm, self._llm, self._idle = self._llm, None, None
        if llm is not None:
            llm.close()

    def _wait_for_backend(self, say: Callable[[str], None]) -> None:
        b = self.backend
        if not b.ready():
            b.prepare_async()  # pi: fetch Node + pi the first time (~200 MB, once)
            while not b.ready() and b.preparing() and not self._closed:
                say(tr("准备 agent 运行环境：", "Preparing the agent runtime: ") + (b.runtime_snapshot().get("detail") or ""))
                time.sleep(1)
        if self._closed:
            raise LLMError(tr("已停止", "Stopped"))
        if not b.ready():
            raise LLMError(tr("agent 运行环境不可用：", "The agent runtime is unavailable: ") + (b.runtime_snapshot().get("detail") or ""))
        if not b.has_credentials():
            raise AuthError(self._login_hint())

    def set_backend(self, backend: Backend) -> None:
        """The user picked another agent, model or effort: later requests use it. Explanations
        already being written are cut off (asking again retries them)."""
        with self._jobs_lock:
            llm, self._llm, self.backend = self._llm, None, backend
            if self._idle is not None:
                self._idle.cancel()
                self._idle = None
        if llm is not None:  # in the background: agents can take seconds to quit
            threading.Thread(target=llm.close, daemon=True, name="trigpoint-close-llm").start()

    def close(self) -> None:
        """Stop: cut off requests in flight."""
        self._closed = True
        with self._jobs_lock:
            llm, self._llm = self._llm, None
            if self._idle is not None:
                self._idle.cancel()
        if llm is not None:
            llm.close()

    # -- one module ----------------------------------------------------------------
    def _undecided_sites(self, mid: str) -> list[dict]:
        store = self.store
        rows = store.query("SELECT caller, line, col, name, tier, targets FROM call_sites WHERE module=? AND "
                           "tier IN ('ambiguous','unresolved') ORDER BY line, col", (mid,))
        sites = []
        for r in rows:
            if r["tier"] == "ambiguous":
                ids = [t for t in (r["targets"] or "").split("\n") if t]
            else:
                ids = [x["id"] for x in store.query(
                    "SELECT id FROM symbols WHERE name=? AND kind IN ('function','method','class') LIMIT ?",
                    (r["name"], prompts.MAX_CANDIDATES + 1))]
                if len(ids) > prompts.MAX_CANDIDATES:
                    continue
            if not ids:
                continue
            q = ",".join("?" * len(ids))
            cands = store.query(f"SELECT id, signature FROM symbols WHERE id IN ({q})", ids)
            sites.append({**r, "candidates": cands})
            if len(sites) >= prompts.MAX_SITES:
                break
        return sites

    def _explain_module(self, llm: LLM, mid: str) -> tuple[str, dict]:
        store = self.store
        mod = store.symbol(mid)
        got = self._module_key(mod) if mod else None
        if got is None:
            raise LLMError(tr(f"读不到 {mid} 的文件", f"Cannot read the file of {mid}"))
        key, source = got
        lines = source.split("\n")  # the index counts "\n" only (not \f, lone \r,  …)
        symbols = store.query("SELECT id, kind, name, line, end_line, loc, signature FROM symbols "
                              "WHERE module=? AND kind!='module' ORDER BY line", (mid,))
        cut = _cut_line(source)
        summarize = [s["id"] for s in sorted(
            (s for s in symbols if s["kind"] in SUMMARIZED_KINDS and s["loc"] >= 3 and s["line"] <= cut),
            key=lambda s: -s["loc"])[:prompts.MAX_SYMBOL_SUMMARIES]]
        sites = self._undecided_sites(mid)
        for n, s in enumerate(sites, 1):
            s["n"] = n
            s["code"] = lines[s["line"] - 1].strip()[:200] if 0 < s["line"] <= len(lines) else s["name"]
        prompt = prompts.module_prompt(self.root.name, mod, symbols, source, sites, summarize)
        data = llm.submit(prompts.system(), prompt, agent_tools.SUBMIT_MODULE, [agent_tools.SUBMIT_MODULE])
        return key, _check_module(data, mod, symbols, summarize, sites, lines, store, llm.model, cut)

    # -- one directory -------------------------------------------------------------
    def _name_group(self, llm: LLM, gid: str) -> tuple[str, dict]:
        groups = self._groups()
        if gid not in groups:
            raise LLMError(tr(f"目录 {gid} 已经不在了", f"Directory {gid} is gone"))
        g = groups[gid]
        names = self.store.ai_notes()
        main: dict[str, list[str]] = {}
        mids = [m["id"] for m in g["modules"]]
        if mids:
            q = ",".join("?" * len(mids))
            for r in self.store.query(f"SELECT module, name FROM symbols WHERE module IN ({q}) AND parent=module "
                                      "AND kind IN ('class','function','object') ORDER BY module, loc DESC", mids):
                main.setdefault(r["module"], []).append(r["name"])
        group = {"id": gid, "full": g["full"],
                 "children": [{"full": groups[c]["full"], "name": (names.get(c) or {}).get("title", "")}
                              for c in sorted(g["children"])],
                 "modules": [{"file": m["file"].rsplit("/", 1)[-1], "doc": m["doc"], "symbols": main.get(m["id"], [])}
                             for m in sorted(g["modules"], key=lambda m: -m["loc"])]}
        data = llm.submit(prompts.system(), prompts.group_prompt(self.root.name, group),
                          agent_tools.SUBMIT_GROUPS, [agent_tools.SUBMIT_GROUPS])
        for item in data.get("groups") or []:
            name = prompts.clean_text(item.get("name"), 40)
            if item.get("id") == gid and name:
                return self._group_key(groups, gid), {"name": name, "model": llm.model,
                                                      "summary": prompts.clean_text(item.get("summary"), 300)}
        raise ContentError(tr("模型没有给这个目录起名", "The model gave this directory no name"))

    # -- materialise -------------------------------------------------------------
    def _migrate(self) -> None:
        """File the old whole-repository run's answers under their modules, once (with _show_lock held).
        Reads every file one time; answers no current file matches are kept for later."""
        old = self.cache.untargeted()
        if not old or self.store.get_meta("indexed_at") is None:
            return  # nothing to do, or no index yet to match against: next refresh
        found: dict[str, str] = {}
        for m in self.store.query("SELECT id, file FROM symbols WHERE kind='module'"):
            text = None
            for lang in config.LANGS:  # whatever language Trigpoint speaks now
                got = self._module_key(m, lang, text)
                if not got:
                    break
                text = got[1]
                if got[0] in old:
                    found[got[0]] = m["id"]
        self.cache.file_under(found)
        self.cache.settle_untargeted()

    def refresh(self) -> None:
        """Show what the cache knows about the current code. No model calls; reads only the
        files that were ever explained."""
        with self._show_lock:
            if globally_off():  # off means off: nothing AI-made on the map (the cache is kept)
                self.store.replace_ai([], [])
                return
            self._migrate()
            # the current key of everything ever explained, then only those rows: old versions stay
            # unread. In Trigpoint's language first; what was only explained in the other one shows
            # in that one (its picks and links are the same in any language) until it is opened again
            langs = [config.language(), *(x for x in config.LANGS if x != config.language())]
            keys: dict[str, tuple[str, str, int]] = {}  # key -> (kind, target, rank of its language)
            for target in self.cache.targets("module"):
                mod = self.store.symbol(target)
                if not mod or mod["kind"] != "module":
                    continue
                text = None  # read once, keyed per language
                for rank, lang in enumerate(langs):
                    got = self._module_key(mod, lang, text)
                    if not got:
                        break
                    text = got[1]
                    keys.setdefault(got[0], ("module", target, rank))
            group_targets = self.cache.targets("group")
            if group_targets:
                groups = self._groups()
                for gid in group_targets:
                    if gid in groups:
                        for rank, lang in enumerate(langs):
                            keys.setdefault(self._group_key(groups, gid, lang), ("group", gid, rank))
            hits = self.cache.get_many(list(keys))
            best: dict[tuple[str, str], tuple[int, dict]] = {}
            for k, v in hits.items():
                kind, target, rank = keys[k]
                if (kind, target) not in best or rank < best[(kind, target)][0]:
                    best[(kind, target)] = (rank, v)
            mod_hits = {t: v for (kind, t), (_, v) in best.items() if kind == "module"}
            grp_hits = {t: v for (kind, t), (_, v) in best.items() if kind == "group"}
            self._materialise(mod_hits, grp_hits)

    def _materialise(self, mod_hits: dict[str, dict], grp_hits: dict[str, dict]) -> None:
        store = self.store
        known = {r["id"] for r in store.query("SELECT id FROM symbols")}
        sites = {(r["module"], r["caller"], r["line"], r["name"]): r for r in store.query(
            "SELECT module, caller, line, name, tier, targets FROM call_sites WHERE tier IN ('ambiguous','unresolved')")}
        static = {(r["src"], r["dst"]) for r in store.query("SELECT DISTINCT src, dst FROM edges WHERE source='static'")}
        notes: list[dict] = []
        edges: list[dict] = []
        by_name: dict[str, list[str]] = {}
        for mid, res in mod_hits.items():
            model = res.get("model", "")
            if res.get("summary"):
                notes.append({"id": mid, "kind": "module", "summary": res["summary"], "model": model})
            for sid, text in (res.get("symbols") or {}).items():
                if sid in known and text:
                    notes.append({"id": sid, "kind": "symbol", "summary": text, "model": model})
            for p in res.get("picks") or []:
                site = sites.get((mid, p["caller"], p["line"], p["name"]))
                if site is None or p["target"] not in known or p["target"] == p["caller"]:
                    continue  # the site is resolved now (e.g. by SCIP) or the code moved
                if site["tier"] == "ambiguous":
                    cands = [t for t in (site["targets"] or "").split("\n") if t]
                else:  # unresolved: candidates are the same-named symbols, which other files can change
                    if site["name"] not in by_name:
                        by_name[site["name"]] = [r["id"] for r in store.query(
                            "SELECT id FROM symbols WHERE name=? AND kind IN ('function','method','class') LIMIT ?",
                            (site["name"], prompts.MAX_CANDIDATES + 1))]
                    cands = by_name[site["name"]]
                    if len(cands) > prompts.MAX_CANDIDATES:
                        continue
                if p["target"] not in cands:
                    continue
                edges.append({"src": p["caller"], "dst": p["target"], "line": p["line"], "note": {
                    "type": "pick", "module": mid, "file": p.get("file"), "line": p["line"], "code": p.get("code", ""),
                    "name": p["name"], "candidates": cands, "confidence": p["confidence"],
                    "reason": p.get("reason", ""), "model": model}})
            for ln in res.get("links") or []:
                if ln["src"] not in known or ln["dst"] not in known or (ln["src"], ln["dst"]) in static:
                    continue
                edges.append({"src": ln["src"], "dst": ln["dst"], "line": ln["line"], "note": {
                    "type": "link", "module": mid, "kind": ln["kind"], "file": ln.get("file"), "line": ln["line"],
                    "code": ln.get("quote", ""), "reason": ln.get("reason", ""), "model": model}})
        for gid, res in grp_hits.items():
            if res.get("name"):
                notes.append({"id": gid, "kind": "group", "title": res["name"], "summary": res.get("summary", ""),
                              "model": res.get("model", "")})
        store.replace_ai(notes, edges)


def _cut_line(source: str) -> int:
    used = 0
    for i, line in enumerate(source.split("\n"), 1):
        used += len(line) + 1
        if used > prompts.SOURCE_CHARS:
            return i - 1
    return 10 ** 9


def _resolve_target(store: IndexStore, name: str) -> str | None:
    """A model-written target: an exact symbol id, or a name that only one symbol carries."""
    name = name.strip().strip("`")
    if not name:
        return None
    if store.symbol(name):
        return name
    short = name.replace("::", ".").replace("#", ".").split(".")[-1].rstrip("()")
    rows = store.query("SELECT id FROM symbols WHERE name=? AND kind!='module' LIMIT 50", (short,))
    ids = [r["id"] for r in rows]
    if len(ids) > 1:  # a qualified name narrows it: `Order.total`, `api.ts#get`
        tail = name.rstrip("()")
        ids = [i for i in ids if i.replace("::", ".").replace("#", ".").endswith(tail.replace("::", ".").replace("#", "."))]
    return ids[0] if len(ids) == 1 else None


# Table- or string-driven links may name the target a few lines away from the call that uses it.
NEARBY_KINDS = {"dispatch", "registry", "http", "event"}
NEARBY_LINES = 5


def _short_name(sid: str) -> str:
    return sid.replace("::", ".").replace("#", ".").split(".")[-1]


# import statements in the languages Trigpoint indexes (Python, JS/TS, C/C++)
IMPORT_LINE = re.compile(r"\s*(from\s+\S+\s+import\b|import\b|#\s*include\b|export\s+.*\bfrom\s+['\"]|"
                         r"(const|let|var)\s+.*=\s*require\s*\()")


_IMPORT_OPEN = re.compile(r"\s*(from\s+\S+\s+import\s*\(|import\s*(type\s*)?\{|export\s*\{)")


def _inside_import(lines: list[str], line: int, reach: int = 200) -> bool:
    """Is ``line`` a continuation of a parenthesised / braced multi-line import?"""
    for i in range(line - 1, max(0, line - 1 - reach), -1):
        text = lines[i - 1]
        if ")" in text or "}" in text:
            return False
        if _IMPORT_OPEN.match(text):
            return True
    return False


def _names_target(lines: list[str], line: int, span: tuple[int, int], dst: str, kind: str) -> int | None:
    """The line that names the target: the cited one, or for tables and events the nearest one
    within a few lines inside `from`. That line is what the UI shows as evidence."""
    name = _short_name(dst)
    pat = re.compile(rf"(?<![A-Za-z0-9_$]){re.escape(name)}(?![A-Za-z0-9_$])")
    if pat.search(lines[line - 1]):
        return line
    if kind not in NEARBY_KINDS:
        return None
    lo, hi = max(span[0], line - NEARBY_LINES), min(span[1], line + NEARBY_LINES, len(lines))  # index may lag the file
    near = [i for i in range(lo, hi + 1) if pat.search(lines[i - 1])]
    return min(near, key=lambda i: abs(i - line)) if near else None


def _check_module(data: dict, mod: dict, symbols: list[dict], summarize: list[str], sites: list[dict],
                  lines: list[str], store: IndexStore, model: str, cut: int | None = None) -> dict:
    """Keep only what the index can back up (see prompts.py)."""
    own = {s["id"] for s in symbols} | {mod["id"]}
    wanted = set(summarize)
    out: dict = {"summary": prompts.clean_text(data.get("summary")), "symbols": {}, "picks": [], "rejected": 0,
                 "links": [], "model": model}
    for s in data.get("symbols") or []:
        if s.get("id") in wanted and prompts.clean_text(s.get("summary")):
            out["symbols"][s["id"]] = prompts.clean_text(s["summary"], 400)
    by_n = {s["n"]: s for s in sites}
    seen: set[int] = set()
    for c in data.get("calls") or []:
        site = by_n.get(c.get("site"))
        if site is None or c["site"] in seen:
            continue
        seen.add(c["site"])
        target = (c.get("target") or "").strip().strip("`")
        cand_ids = [x["id"] for x in site["candidates"]]
        if not target:
            out["rejected"] += 1
            continue
        if target not in cand_ids or c.get("confidence") not in ("high", "medium"):
            continue
        out["picks"].append({"caller": site["caller"], "line": site["line"], "name": site["name"],
                             "target": target, "candidates": cand_ids, "confidence": c["confidence"],
                             "reason": prompts.clean_text(c.get("reason"), 300), "code": site["code"],
                             "file": mod["file"]})
    span = {s["id"]: (s["line"], s["end_line"]) for s in symbols}
    span[mod["id"]] = (1, len(lines))
    seen_links: set[tuple[str, str]] = set()
    for ln in data.get("links") or []:
        src = ln.get("from")
        if src not in own or ln.get("kind") not in prompts.LINK_KINDS:
            continue
        line = prompts.quote_matches(lines, int(ln.get("line") or 0), ln.get("quote") or "")
        if line is None or not span[src][0] <= line <= span[src][1] or (cut is not None and line > cut):
            continue  # not there, not inside `from`, or in code the model never saw: drop rather than trust it
        dst = _resolve_target(store, ln.get("to") or "")
        if dst is None or dst == src or (src, dst) in seen_links:
            continue
        line = _names_target(lines, line, span[src], dst, ln["kind"])
        if line is None or (cut is not None and line > cut):
            continue  # the cited code has nothing to do with the target
        if store.query("SELECT 1 FROM call_sites WHERE module=? AND line=? AND name=? LIMIT 1",
                       (mod["id"], line, _short_name(dst))):
            continue  # a direct call static analysis recorded: only a pick among its candidates may settle it
        if IMPORT_LINE.match(lines[line - 1]) or _inside_import(lines, line):
            continue  # an import: static analysis already has that edge
        seen_links.add((src, dst))
        out["links"].append({"src": src, "dst": dst, "kind": ln["kind"], "line": line,
                             "quote": lines[line - 1].strip()[:200], "reason": prompts.clean_text(ln.get("reason"), 300),
                             "file": mod["file"]})
    return out


__all__ = ["AiLayer", "WHAT_IS_SENT", "globally_off"]
