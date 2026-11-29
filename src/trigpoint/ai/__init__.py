"""The AI layer: names for directory clusters, module and symbol summaries,
and inferred edges, all clearly marked as AI output.

How it stays cheap and fast:

* **One request per module** carries everything about that module: its
  summary, summaries of its main symbols, a decision for each call site static
  analysis could not pin down, and any hidden links. The source is sent once.
* **Content-addressed cache** (``ai.db`` in the project's state directory). A
  module's key is a hash of its file content and the prompt version, a
  directory's key is its membership. Unchanged code never costs a second call,
  results survive re-indexing, and switching branches back and forth is free.
* **Optional budget per run** (none by default: spending is the agent's business, e.g. a
  coding plan's quota; ``TRIGPOINT_AI_BUDGET``), most-connected
  modules first, a few requests in parallel. Off by default and per repository;
  ``TRIGPOINT_AI=0`` turns it off everywhere. Without a key the map works as
  before.

What the map shows is *materialised* from the cache into the index
(``ai_notes`` and ``edges`` with ``source='ai'``, tier ``inferred``) after every
index, precise pass and AI run, re-checking each result against the current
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
from concurrent.futures import FIRST_COMPLETED, Future, wait
from pathlib import Path

from trigpoint import agent_tools, config, graph
from trigpoint.ai import prompts
from trigpoint.ai.llm import LLM, AuthError, ContentError, LLMError, RateLimited, Usage, model_override, price
from trigpoint.backends import Backend
from trigpoint.indexer.store import SCHEMA_VERSION, IndexStore

WHAT_IS_SENT = (
    "AI 解释会把每个源文件的内容（单个文件最多约 6 万字符）、它的符号列表、静态分析没能确定的调用点及候选函数签名，"
    "以及目录结构和模块摘要，通过 agent 后端（{backend}，模型 {model}）发给它的模型服务商。每个文件只在内容变化后才会重新发送。"
)

MAX_CONSECUTIVE_FAILURES = 5  # network down, model missing…: stop instead of failing every module
GIVE_UP_AFTER = 2  # failed runs on the same content before its directory is named without it
RATE_LIMIT_WAIT = 15  # seconds, times the attempt, before a rate-limited module is asked again


class Stopped(Exception):
    """The user stopped the run; not a failure."""
def _concurrency() -> int:
    try:
        return max(1, int(os.environ.get("TRIGPOINT_AI_CONCURRENCY", "4")))
    except ValueError:
        return 4


CONCURRENCY = _concurrency()


def globally_off() -> bool:
    return os.environ.get("TRIGPOINT_AI", "").lower() in ("0", "false", "no", "off")


def enabled(root: Path) -> bool:
    return not globally_off() and str(root.resolve()) in config.load_config().get("ai_repos", [])


def set_enabled(root: Path, on: bool) -> None:
    cfg = config.load_config()
    repos = set(cfg.get("ai_repos", []))
    (repos.add if on else repos.discard)(str(root.resolve()))
    cfg["ai_repos"] = sorted(repos)
    config.save_config(cfg)


def budget() -> float | None:
    """The user's spending cap per run in US$, or None (the default): no cap from Trigpoint.

    What a run may cost is up to the user's own agent setup (their pi / Claude Code login,
    a subscription's quota, a provider's spend limit). Set ``TRIGPOINT_AI_BUDGET`` (or
    ``ai_budget_usd``) to also have Trigpoint pause a run at that amount."""
    raw = os.environ.get("TRIGPOINT_AI_BUDGET") or config.load_config().get("ai_budget_usd")
    try:
        cap = float(raw) if raw not in (None, "") else None
    except ValueError:
        return None
    return cap if cap is not None and cap > 0 else None


def _sha(*parts: str) -> str:
    h = hashlib.sha256()
    for p in parts:
        h.update(p.encode("utf-8", "surrogatepass"))
        h.update(b"\0")
    return h.hexdigest()


class Cache:
    """Content-addressed results. Never invalidated, only superseded by new keys."""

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
                     "model TEXT, at REAL)")
        conn.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")
        conn.commit()
        return conn

    def get_meta(self, key: str) -> str | None:
        with self._lock:
            row = self.conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row[0] if row else None

    def set_meta(self, key: str, value: str) -> None:
        with self._lock, self.conn:
            self.conn.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (key, value))

    def get_many(self, keys: list[str]) -> dict[str, dict]:
        out: dict[str, dict] = {}
        with self._lock:
            for i in range(0, len(keys), 500):
                chunk = keys[i:i + 500]
                q = ",".join("?" * len(chunk))
                for k, v in self.conn.execute(f"SELECT key, value FROM cache WHERE key IN ({q})", chunk):
                    out[k] = json.loads(v)
        return out

    def put(self, key: str, kind: str, value: dict, model: str) -> None:
        with self._lock, self.conn:
            self.conn.execute("INSERT OR REPLACE INTO cache VALUES (?,?,?,?,?)",
                              (key, kind, json.dumps(value, ensure_ascii=False), model, time.time()))


# --------------------------------------------------------------------------- #
# units of work
# --------------------------------------------------------------------------- #

SUMMARIZED_KINDS = ("class", "function", "method", "object")
# Tests are hidden on the map by default, so they are not worth paying for (same rule as the UI's isTestModule).
TEST_PARTS = {"tests", "test", "__tests__", "spec", "__mocks__", "conftest", "e2e"}


def is_test(ident: str) -> bool:
    parts = re.split(r"[./#:]", ident)
    return any(p in TEST_PARTS or p.startswith("test_") or p.endswith("_test") for p in parts)


class Plan:
    """Every module and directory with its cache key, built from the current index."""

    def __init__(self, store: IndexStore, root: Path):
        self.store, self.root = store, root
        self.indexed_at = store.get_meta("indexed_at")
        lang = prompts.output_language()
        # judged by file path like the UI: a Python id drops non-package directories (tests/x/app.py is `x.app`)
        self.modules = [m for m in store.query("SELECT * FROM symbols WHERE kind='module' ORDER BY id")
                        if not is_test(m["file"])]
        self.sources: dict[str, str] = {}
        self.module_keys: dict[str, str] = {}
        for m in self.modules:
            try:
                text = (root / m["file"]).read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            self.sources[m["id"]] = text
            # keyed by path + content + index schema: a schema bump (new naming rules) re-asks, since
            # the cached symbol ids, picks and links would no longer match; plain re-indexing doesn't
            self.module_keys[m["id"]] = _sha("module", prompts.PROMPT_VERSION, str(SCHEMA_VERSION), lang,
                                             m["file"], text)
        ov = graph.overview(store)
        self.groups = {g["id"]: {**g, "modules": [], "children": []} for g in ov["groups"] if not is_test(g["full"])}
        for n in ov["nodes"]:
            if n["group"] in self.groups and n["id"] in self.module_keys:
                self.groups[n["group"]]["modules"].append(n["id"])
        # a directory with nothing explained anywhere below it (e.g. only test files) gets no name and
        # does not hold up its parents
        live: set[str] = set()
        for gid, g in self.groups.items():
            if g["modules"]:
                x = gid
                while x in self.groups and x not in live:
                    live.add(x)
                    x = self.groups[x]["parent"]
        self.groups = {gid: g for gid, g in self.groups.items() if gid in live}
        for g in self.groups.values():
            if g["parent"] in self.groups:
                self.groups[g["parent"]]["children"].append(g["id"])
        self.group_keys = {
            gid: _sha("group", prompts.PROMPT_VERSION, lang, g["full"], *sorted(g["modules"]),
                      "|", *sorted(self.groups[c]["full"] for c in g["children"]))
            for gid, g in self.groups.items() if g["modules"] or g["children"]
        }
        # importance: how connected a module is (most useful first if the budget runs out)
        deg: dict[str, int] = {}
        for e in ov["edges"]:
            for end in (e["source"], e["target"]):
                deg[end] = deg.get(end, 0) + 1
        self.degree = deg

    def depth(self, gid: str) -> int:
        d, g = 0, self.groups[gid]
        while g["parent"] in self.groups:
            d, g = d + 1, self.groups[g["parent"]]
        return d


# --------------------------------------------------------------------------- #
# the layer
# --------------------------------------------------------------------------- #

class AiLayer:
    """idle → running → done | paused (budget) | error, for one project."""

    def __init__(self, root: Path, store: IndexStore, state_dir: Path, precise=None, backend: Backend | None = None):
        self.root = root
        self.store = store
        self.backend = backend  # the agent backend the Q&A uses too (pi, Claude Code…)
        self.cache = Cache(state_dir / "ai.db")
        self.precise = precise
        self.state = "idle"
        self.detail = ""
        self.progress = {"done": 0, "total": 0}
        self.pending = {"modules": 0, "groups": 0, "est_usd": None}
        self.last_run: dict | None = None
        self.errors: list[str] = []
        self._lock = threading.Lock()      # one materialisation at a time (short)
        self._run_lock = threading.Lock()  # one run at a time (long)
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._llm: LLM | None = None  # the running run's client, so stop() can cut it off

    def enabled(self) -> bool:
        return enabled(self.root)

    # -- status ------------------------------------------------------------------
    def model(self) -> str:
        return model_override() or (self.backend.model() if self.backend else "")

    def _has_credentials(self) -> bool:
        b = self.backend
        if b is None:
            return False
        # pi checks a login only once it is installed; until then a saved key is what counts
        return b.has_credentials() if b.ready() else bool(config.api_key()) or b.name != "pi"

    def status(self) -> dict:
        m = self.model()
        has_key = self._has_credentials()
        if self.state == "no_key" and has_key:
            self.state, self.detail = "idle", ""
        return {
            "enabled": enabled(self.root),
            "available": not globally_off() and self.backend is not None,
            "backend": self.backend.label if self.backend else "",
            "has_key": has_key,
            "login_hint": self.backend.login_hint() if self.backend else "",
            "state": self.state,
            "detail": self.detail,
            "progress": self.progress,
            "pending": self.pending,
            "last_run": self.last_run,
            "errors": self.errors[-5:],
            "model": m,
            "priced": price(m) is not None,
            "budget_usd": budget(),
            "what_is_sent": self.what_is_sent(),
        }

    def what_is_sent(self) -> str:
        return WHAT_IS_SENT.format(backend=self.backend.label if self.backend else "?", model=self.model())

    # -- materialise -------------------------------------------------------------
    def refresh(self, estimate: bool = False) -> Plan | None:
        """Show whatever the cache already knows about the current code. No model calls.

        When AI explanations are off this only clears the map, unless ``estimate``
        asks for what turning them on would cost."""
        with self._lock:
            if not enabled(self.root) and not estimate:
                self.store.replace_ai([], [])
                return None
            return self._refresh()

    def _refresh(self) -> Plan:
        plan = Plan(self.store, self.root)
        mod_hits = self.cache.get_many(list(plan.module_keys.values()))
        grp_hits = self.cache.get_many(list(plan.group_keys.values()))
        if enabled(self.root):
            self._materialise(plan, mod_hits, grp_hits)
        else:  # off means off: nothing AI-made on the map (the cache is kept)
            self.store.replace_ai([], [])
        todo_m = [mid for mid, k in plan.module_keys.items() if k not in mod_hits]
        todo_g = _groups_todo(plan, grp_hits, mod_hits)
        self.pending = {"modules": len(todo_m), "groups": len(todo_g),
                        "est_usd": self._estimate(plan, todo_m, todo_g)}
        return plan

    def _show(self, plan: Plan) -> None:
        """Materialise what is cached for an existing plan (no re-reading the repository)."""
        with self._lock:
            if enabled(self.root) and self.store.get_meta("indexed_at") == plan.indexed_at:  # else re-indexed: wait for the final refresh
                self._materialise(plan, self.cache.get_many(list(plan.module_keys.values())),
                                  self.cache.get_many(list(plan.group_keys.values())))

    def _materialise(self, plan: Plan, mod_hits: dict, grp_hits: dict) -> None:
        store = self.store
        known = {r["id"] for r in store.query("SELECT id FROM symbols")}
        sites = {(r["module"], r["caller"], r["line"], r["name"]): r for r in store.query(
            "SELECT module, caller, line, name, tier, targets FROM call_sites WHERE tier IN ('ambiguous','unresolved')")}
        static = {(r["src"], r["dst"]) for r in store.query("SELECT DISTINCT src, dst FROM edges WHERE source='static'")}
        notes: list[dict] = []
        edges: list[dict] = []
        by_name: dict[str, list[str]] = {}
        for mid, key in plan.module_keys.items():
            res = mod_hits.get(key)
            if not res:
                continue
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
                p = {**p, "candidates": cands}
                edges.append({"src": p["caller"], "dst": p["target"], "line": p["line"], "note": {
                    "type": "pick", "module": mid, "file": p.get("file"), "line": p["line"], "code": p.get("code", ""),
                    "name": p["name"], "candidates": p.get("candidates", []), "confidence": p["confidence"],
                    "reason": p.get("reason", ""), "model": model}})
            for ln in res.get("links") or []:
                if ln["src"] not in known or ln["dst"] not in known or (ln["src"], ln["dst"]) in static:
                    continue
                edges.append({"src": ln["src"], "dst": ln["dst"], "line": ln["line"], "note": {
                    "type": "link", "module": mid, "kind": ln["kind"], "file": ln.get("file"), "line": ln["line"],
                    "code": ln.get("quote", ""), "reason": ln.get("reason", ""), "model": model}})
        for gid, key in plan.group_keys.items():
            res = grp_hits.get(key)
            if res and res.get("name"):
                notes.append({"id": gid, "kind": "group", "title": res["name"], "summary": res.get("summary", ""),
                              "model": res.get("model", "")})
        store.replace_ai(notes, edges)

    def _estimate(self, plan: Plan, todo_m: list[str], todo_g: list[str]) -> float | None:
        p = price(self.model())
        if p is None:
            return None
        n_sym = {r["module"]: r["n"] for r in self.store.query(
            "SELECT module, COUNT(*) n FROM symbols WHERE kind!='module' GROUP BY module")}
        # each undecided site is sent with its candidates' ids and signatures (~50 tokens each)
        by_name = {r["name"]: r["n"] for r in self.store.query(
            "SELECT name, COUNT(*) n FROM symbols WHERE kind IN ('function','method','class') GROUP BY name")}
        n_sites: dict[str, int] = {}
        site_tok: dict[str, int] = {}
        for r in self.store.query("SELECT module, name, tier, targets FROM call_sites "
                                  "WHERE tier IN ('ambiguous','unresolved')"):
            k = (len([t for t in (r["targets"] or "").split("\n") if t]) if r["tier"] == "ambiguous"
                 else by_name.get(r["name"], 0))
            if k == 0 or (r["tier"] == "unresolved" and k > prompts.MAX_CANDIDATES):
                continue  # not sent
            if n_sites.get(r["module"], 0) >= prompts.MAX_SITES:
                continue
            n_sites[r["module"]] = n_sites.get(r["module"], 0) + 1
            site_tok[r["module"]] = site_tok.get(r["module"], 0) + 40 + 50 * k
        tin = tout = 0
        for mid in todo_m:
            chars = min(len(plan.sources.get(mid, "")), prompts.SOURCE_CHARS)
            s = min(n_sym.get(mid, 0), prompts.MAX_SYMBOL_SUMMARIES)
            c = min(n_sites.get(mid, 0), prompts.MAX_SITES)
            tin += 900 + chars // 3 + 40 * n_sym.get(mid, 0) + site_tok.get(mid, 0)
            tout += 150 + 60 * s + 45 * c
        tin += 600 * len(todo_g)
        tout += 60 * len(todo_g)
        return round(tin / 1e6 * p[0] + tout / 1e6 * p[1], 2)

    # -- run ---------------------------------------------------------------------
    def _given_up(self, module_key: str) -> bool:
        """This exact content failed often enough (too long, refused…) that its directory is named without it."""
        return int(self.cache.get_meta("fail:" + module_key) or 0) >= GIVE_UP_AFTER

    def _paused(self) -> bool:
        """A run stopped at its budget: automatic starts wait for the user to say continue."""
        return self.cache.get_meta("paused") == "1"

    def start(self, auto: bool = False) -> bool:
        """Fill in what the cache lacks, in the background. False if it can't run now.

        ``auto`` (startup, re-index, key saved) does not resume a run the budget paused;
        only the user's explicit enable/continue does."""
        if self._stop.is_set() and self._thread is not None and self._thread.is_alive():
            self.wait(10)  # off then straight back on: let the stopped run finish (stop cut its requests)
        if self.state == "running" or not enabled(self.root):
            return False
        if auto and self._paused():
            self.state = "paused"
            self.detail = self.detail or "上次运行达到预算后暂停了，点“继续”再跑"
            return False
        if not self._has_credentials():
            self.state, self.detail = "no_key", "没有模型 API key 或登录"
            return False
        self.state, self.detail = "running", "准备中"
        stop = threading.Event()  # each run has its own: a stopped run that is still finishing stays stopped
        self._stop = stop
        self._thread = threading.Thread(target=self.run, args=(stop, auto), daemon=True, name="trigpoint-ai")
        self._thread.start()
        return True

    def stop(self) -> None:
        self._stop.set()
        llm = self._llm
        if llm is not None:
            llm.close()  # usually fails requests in flight at once; the run doesn't wait for the rest

    def wait(self, timeout: float | None = None) -> None:
        if self._thread is not None:
            self._thread.join(timeout)

    def run(self, stop: threading.Event | None = None, auto: bool = False) -> dict | None:
        """Blocking. Returns the run's record, or None on error. ``auto`` skips content that
        has already failed GIVE_UP_AFTER times (it would most likely fail, and cost, again)."""
        if stop is None:
            stop = self._stop = threading.Event()
        with self._run_lock:
            if stop.is_set():
                self.state, self.detail = "idle", "已停止"
                return None  # stopped before it got the lock
            try:
                self.state = "running"
                self.errors = []
                self.cache.set_meta("paused", "0")
                return self._run(stop, auto)
            except Exception as e:  # surfaced in the UI and the CLI
                self.state, self.detail = "error", str(e)
                return None

    def _wait_for_precise(self, stop: threading.Event) -> None:
        # SCIP settles most ambiguous call sites for free; ask the model only about what's left.
        deadline = time.time() + 15 * 60
        while (self.precise is not None and self.precise.state in ("installing", "running")
               and time.time() < deadline and not stop.is_set()):
            self.detail = "等精确解析完成"
            time.sleep(1)

    def _wait_for_backend(self, stop: threading.Event) -> None:
        b = self.backend
        if b is None:
            raise LLMError("没有可用的 agent 后端")
        if not b.ready():
            b.prepare_async()  # pi: fetch Node + pi the first time (~200 MB, once)
            while not b.ready() and b.preparing() and not stop.is_set():
                self.detail = "准备 agent 运行环境：" + (b.runtime_snapshot().get("detail") or "")
                time.sleep(1)
        if not b.ready() and not stop.is_set():
            raise LLMError("agent 运行环境不可用：" + (b.runtime_snapshot().get("detail") or ""))
        if not b.has_credentials():
            raise AuthError("没有模型 API key 或登录")

    def _run(self, stop: threading.Event, auto: bool = False) -> dict:
        self._wait_for_backend(stop)
        self._wait_for_precise(stop)
        plan = self.refresh(estimate=True)
        mod_hits = self.cache.get_many(list(plan.module_keys.values()))
        todo_m = sorted((mid for mid, k in plan.module_keys.items()
                         if k not in mod_hits and not (auto and self._given_up(k))),
                        key=lambda mid: (-plan.degree.get(mid, 0), mid))
        usage = Usage()
        llm = self._llm = LLM(self.backend, self.root, usage=usage, size=CONCURRENCY)
        if stop.is_set():
            llm.close()
        cap = budget()
        t0 = time.time()
        self.progress = {"done": 0, "total": len(todo_m) + (1 if plan.group_keys else 0)}
        done_m = failed = streak = 0
        paused = False
        if todo_m:
            self.detail = f"解释模块 0/{len(todo_m)}"
            try:
                queue = list(todo_m)
                limited: dict[str, int] = {}
                running: dict = {}
                while queue or running:
                    if stop.is_set():
                        # stop() closed the client, which usually fails requests in flight at once;
                        # give answers about to land a moment to be kept, then leave without them
                        wait(running, timeout=1)
                        break
                    while queue and len(running) < CONCURRENCY and not paused:
                        if cap is not None and usage.budget_usd >= cap:
                            paused = True
                            break
                        mid = queue.pop(0)
                        running[_spawn(self._explain_module, llm, plan, mid, stop)] = mid
                    if not running:
                        break
                    finished, _ = wait(running, timeout=0.5, return_when=FIRST_COMPLETED)
                    for f in finished:
                        mid = running.pop(f)
                        try:
                            self.cache.put(plan.module_keys[mid], "module", f.result(), llm.model)
                            done_m += 1
                            streak = 0
                        except Stopped:
                            continue
                        except RateLimited as e:
                            # the SDK already backed off; wait longer and try again later, not a failure
                            limited[mid] = limited.get(mid, 0) + 1
                            if limited[mid] <= 3:
                                queue.append(mid)
                                stop.wait(RATE_LIMIT_WAIT * limited[mid])
                                continue
                            failed += 1
                            self.errors.append(f"{mid}: {e}")
                        except Exception as e:
                            if stop.is_set():
                                continue  # cut off by stop(), not a failure
                            failed += 1
                            streak += 1
                            self.errors.append(f"{mid}: {e}")
                            if isinstance(e, ContentError):
                                # only failures this content causes count towards giving up on it (not a
                                # bad key, an outage, or a bug on our side such as a rejected parameter)
                                fk = "fail:" + plan.module_keys[mid]
                                self.cache.set_meta(fk, str(int(self.cache.get_meta(fk) or 0) + 1))
                            if isinstance(e, AuthError) or streak >= MAX_CONSECUTIVE_FAILURES:
                                queue.clear()  # a bad key, no network, no such model: every request would fail
                        self.progress = {**self.progress, "done": done_m + failed}
                        self.detail = f"解释模块 {done_m + failed}/{len(todo_m)}"
                        if done_m and done_m % 20 == 0 and not stop.is_set():
                            self._show(plan)  # let the map fill in while the run continues
                for f, mid in running.items():  # stopped: keep answers already paid for
                    if f.done() and not f.cancelled() and f.exception() is None:
                        self.cache.put(plan.module_keys[mid], "module", f.result(), llm.model)
                        done_m += 1
            except BaseException:  # Ctrl+C in `trigpoint explain`: cut the requests off and leave
                stop.set()
                llm.close()
                raise
        done_g = failed_g = 0
        if not paused and not stop.is_set() and plan.group_keys and streak < MAX_CONSECUTIVE_FAILURES:
            self.detail = "给目录起名"
            try:
                done_g, failed_g, paused = self._name_groups(llm, plan, cap, stop)
            except BaseException:  # Ctrl+C here too: cut the request off and leave
                stop.set()
                llm.close()
                raise
            self.progress = {**self.progress, "done": self.progress["total"]}
        self.refresh()
        record = {"at": time.time(), "seconds": round(time.time() - t0, 1), "model": llm.model,
                  "modules": done_m, "groups": done_g, "failed": failed + failed_g, "calls": usage.calls,
                  "input_tokens": usage.input_tokens, "output_tokens": usage.output_tokens,
                  "cost_usd": usage.cost_usd}
        self.last_run = record
        self._llm = None
        llm.close()
        if stop.is_set():
            self.state, self.detail = "idle", "已停止"
        elif paused:
            self.cache.set_meta("paused", "1")
            self.state = "paused"
            self.detail = (f"已达到本次预算 ${cap:g}，还有 {self.pending['modules']} 个模块、"
                           f"{self.pending['groups']} 个目录没解释")
        elif (failed or failed_g) and not (done_m or done_g):
            self.state, self.detail = "error", self.errors[-1] if self.errors else "全部失败"
        else:
            self.state, self.detail = "done", ""
            if self.store.get_meta("indexed_at") != plan.indexed_at:
                self.start(auto=True)  # files changed during the run: fill those in too (waits for the lock)
        return record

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

    def _explain_module(self, llm: LLM, plan: Plan, mid: str, stop: threading.Event) -> dict:
        if stop.is_set():
            raise Stopped()
        store = self.store
        mod = next(m for m in plan.modules if m["id"] == mid)
        source = plan.sources.get(mid, "")
        lines = source.split("\n")  # the index counts "\n" only (not \f, lone \r, \u2028…)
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
        return _check_module(data, mod, symbols, summarize, sites, lines, store, llm.model, cut)

    # -- directories ---------------------------------------------------------------
    def _name_groups(self, llm: LLM, plan: Plan, cap: float, stop: threading.Event) -> tuple[int, int, bool]:
        """Returns (named, failed, paused by the budget)."""
        grp_hits = self.cache.get_many(list(plan.group_keys.values()))
        mod_res = self.cache.get_many(list(plan.module_keys.values()))
        todo = _groups_todo(plan, grp_hits, mod_res)
        if not todo:
            return 0, 0, False
        summary_of = {mid: (mod_res.get(k) or {}).get("summary", "") for mid, k in plan.module_keys.items()}
        names = {gid: (grp_hits.get(k) or {}).get("name", "") for gid, k in plan.group_keys.items()}
        done = failed = 0
        # A name is cached by membership alone, so it must not be made from half the picture: a directory
        # waits while any of its modules (failed this run) or subdirectories still lack an explanation.
        waiting: set[str] = set()
        partial: dict[str, list[str]] = {}  # named without these modules (they keep failing)
        by_depth: dict[int, list[str]] = {}
        for gid in todo:
            by_depth.setdefault(plan.depth(gid), []).append(gid)
        for depth in sorted(by_depth, reverse=True):  # leaves first, so parents see their children's names
            ids = []
            for gid in sorted(by_depth[depth]):
                g = plan.groups[gid]
                gaps = [m for m in g["modules"] if plan.module_keys[m] not in mod_res]
                if (any(not self._given_up(plan.module_keys[m]) for m in gaps)
                        or any(c in waiting or not names.get(c) for c in g["children"])):
                    waiting.add(gid)
                else:
                    ids.append(gid)
                    partial[gid] = gaps
            for i in range(0, len(ids), prompts.GROUP_BATCH):
                if stop.is_set():
                    return done, failed, False
                if cap is not None and llm.usage.budget_usd >= cap:
                    return done, failed, True
                batch = []
                for gid in ids[i:i + prompts.GROUP_BATCH]:
                    g = plan.groups[gid]
                    batch.append({"id": gid, "full": g["full"],
                                  "children": [{"full": plan.groups[c]["full"], "name": names.get(c, "")}
                                               for c in g["children"]],
                                  "modules": [{"id": m, "summary": summary_of.get(m, "")} for m in g["modules"]][:60]})
                try:
                    data = llm.submit(prompts.system(), prompts.group_prompt(self.root.name, batch),
                                      agent_tools.SUBMIT_GROUPS, [agent_tools.SUBMIT_GROUPS])
                except Exception as e:
                    if stop.is_set():
                        return done, failed, False  # cut off by stop(), not a failure
                    self.errors.append(f"目录命名：{e}")
                    failed += len(batch)
                    if isinstance(e, LLMError) and not isinstance(e, ContentError):
                        return done, failed, False  # bad key, outage…: the other batches would fail too
                    continue
                wanted = {b["id"] for b in batch}
                for g in data.get("groups") or []:
                    gid = g.get("id")
                    if gid in wanted and prompts.clean_text(g.get("name"), 40):
                        name = prompts.clean_text(g["name"], 40)
                        names[gid] = name
                        self.cache.put(plan.group_keys[gid], "group",
                                       {"name": name, "summary": prompts.clean_text(g.get("summary"), 300),
                                        "model": llm.model, "partial": partial.get(gid, [])}, llm.model)
                        done += 1
        return done, failed, False


def _spawn(fn, *args) -> Future:
    """Run one request on a daemon thread. A ThreadPoolExecutor's workers are joined when the
    interpreter exits, so a request stuck in a socket read would hold up Ctrl+C."""
    fut: Future = Future()

    def go():
        if not fut.set_running_or_notify_cancel():
            return
        try:
            fut.set_result(fn(*args))
        except BaseException as e:
            fut.set_exception(e)

    threading.Thread(target=go, daemon=True, name="trigpoint-ai-request").start()
    return fut


def _groups_todo(plan: Plan, grp_hits: dict, mod_hits: dict) -> list[str]:
    """Directories with no name yet, or named without a module that has since been explained."""
    out = []
    for gid, k in plan.group_keys.items():
        res = grp_hits.get(k)
        if res is None or any(plan.module_keys.get(m) in mod_hits for m in res.get("partial") or []):
            out.append(gid)
    return out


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


__all__ = ["AiLayer", "WHAT_IS_SENT", "enabled", "set_enabled"]
