"""The precision pass: SCIP indexers upgrade rule-tiered call sites.

The rule frontends (``ast``, tree-sitter) always run first and give the map in
seconds. When precise analysis is on, this pass runs in the background:

* ``scip-typescript`` (TypeScript compiler) for .ts/.tsx/.js/.jsx …,
* ``scip-python`` (pyright) for .py,
* ``scip-clang`` (Clang) for C and C++, see ``clang.py``.

The first two are pinned by a lockfile in ``scip_runtime/`` and installed once
into ``~/.trigpoint/runtime``, sharing the Node that the Q&A agent uses;
scip-clang is a single pinned binary. Each is only installed when the
repository has files in its languages. Outputs go to the project's state
directory; nothing is written into the repository.

Each SCIP reference is matched to a call site by (file, line, callee name) —
the rule frontends recorded every call site, so coverage keeps a correct
denominator. A matched site becomes:

* ``resolved`` if the reference points at a symbol we index (via its
  definition position),
* ``external`` if it points at a symbol no repository file defines (a
  dependency or the standard library),
* unchanged otherwise (locals, or repo symbols we don't index such as
  interface members).

The upgraded sites carry ``via = "scip"`` so the UI can say where precision
came from.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
from collections import defaultdict
from importlib import resources
from pathlib import Path

from trigpoint import config, runtime
from trigpoint.i18n import tr
from trigpoint.indexer.discover import iter_source_files, walk
from trigpoint.indexer.js_ts import _load_jsonc
from trigpoint.indexer.model import CallSite
from trigpoint.precise import clang
from trigpoint.precise.errors import PreciseError
from trigpoint.precise.scip_reader import (
    ROLE_DEFINITION,
    Document,
    is_local,
    read_index,
)

MIN_NODE = (22, 23, 4)  # scip-typescript's engines field
TS_PACKAGE = "@sourcegraph/scip-typescript"
PY_PACKAGE = "@sourcegraph/scip-python"
TIMEOUT = int(os.environ.get("TRIGPOINT_SCIP_TIMEOUT", "1800"))


# --------------------------------------------------------------------------- #
# installing the indexers
# --------------------------------------------------------------------------- #

def _pkg() -> dict:
    return json.loads(resources.files("trigpoint").joinpath("precise/scip_runtime/package.json").read_text())


def scip_dir() -> Path:
    deps = _pkg()["dependencies"]
    return runtime.runtime_dir() / f"scip-ts{deps[TS_PACKAGE]}-py{deps[PY_PACKAGE]}"


def ts_cli() -> Path:
    return scip_dir() / "node_modules" / "@sourcegraph" / "scip-typescript" / "dist" / "src" / "main.js"


def py_cli() -> Path:
    return scip_dir() / "node_modules" / "@sourcegraph" / "scip-python" / "index.js"


def installed() -> bool:
    return (scip_dir() / ".ready").exists() and ts_cli().exists() and py_cli().exists()


def find_node() -> Path | None:
    return runtime.find_node(MIN_NODE)


def install(progress=None) -> Path:
    """Node (reused or downloaded) + the pinned SCIP indexers. Returns the Node binary."""
    node = find_node() or runtime.download_node(progress)
    if installed():
        return node
    d = scip_dir()
    if d.exists():
        shutil.rmtree(d)  # an earlier attempt was interrupted
    d.mkdir(parents=True)
    src = resources.files("trigpoint").joinpath("precise/scip_runtime")
    for f in ("package.json", "package-lock.json"):
        (d / f).write_text(src.joinpath(f).read_text())
    if progress:
        progress(tr("安装 scip-typescript 和 scip-python（首次约 1 分钟，约 80 MB）", "Installing scip-typescript and scip-python (about a minute and 80 MB the first time)"))
    env = {**os.environ, "PATH": f"{Path(node).parent}{os.pathsep}{os.environ.get('PATH', '')}"}
    proc = subprocess.run(
        [*runtime.npm_command(node), "ci", "--omit=dev", "--ignore-scripts", "--no-audit", "--no-fund"],
        cwd=d, env=env, capture_output=True, text=True, check=False,
    )
    if proc.returncode != 0 or not (ts_cli().exists() and py_cli().exists()):
        tail = (proc.stderr or proc.stdout).strip().splitlines()[-5:]
        raise PreciseError(tr("安装 SCIP 索引器失败：", "Installing the SCIP indexers failed: ") + " / ".join(tail))
    (d / ".ready").write_text(json.dumps(_pkg()["dependencies"]))
    return node


# --------------------------------------------------------------------------- #
# running the indexers
# --------------------------------------------------------------------------- #

def _run(cmd: list[str], cwd: Path, node: Path) -> None:
    env = {**os.environ, "PATH": f"{Path(node).parent}{os.pathsep}{os.environ.get('PATH', '')}",
           "NODE_OPTIONS": os.environ.get("TRIGPOINT_SCIP_NODE_OPTIONS", "--max-old-space-size=4096")}
    try:
        proc = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True,
                              timeout=TIMEOUT, check=False)
    except subprocess.TimeoutExpired as e:
        raise PreciseError(tr(f"{Path(cmd[1]).parent.name} 超过 {TIMEOUT} 秒未完成", f"{Path(cmd[1]).parent.name} did not finish within {TIMEOUT} seconds")) from e
    if proc.returncode != 0:
        tail = [ln for ln in (proc.stderr or proc.stdout).strip().splitlines() if ln.strip()][-4:]
        raise PreciseError(" / ".join(tail)[:500] or tr(f"退出码 {proc.returncode}", f"exit code {proc.returncode}"))


def _tsconfigs(root: Path) -> list[Path]:
    return [p for p in walk(root) if p.name in ("tsconfig.json", "jsconfig.json")]


def run_typescript(root: Path, node: Path, work: Path, progress=None) -> list[Path]:
    """Index every TS/JS file. User tsconfigs are extended (keeping paths/baseUrl)
    from synthesized configs in ``work``; files no config covers get one more pass."""
    outputs: list[Path] = []
    projects: list[Path] = []
    for i, cfg in enumerate(_tsconfigs(root)):
        d = work / f"ts-project-{i}"
        d.mkdir(parents=True, exist_ok=True)
        synth: dict = {
            "extends": str(cfg),
            "compilerOptions": {"allowJs": True, "noEmit": True, "skipLibCheck": True,
                                "composite": False, "incremental": False, "declaration": False},
        }
        base = _load_jsonc(cfg)
        if "include" not in base and "files" not in base:
            # the default `**/*` would be relative to *our* config's directory
            synth["include"] = [str(cfg.parent / "**" / "*")]
        projects.append(d)
        (d / "tsconfig.json").write_text(json.dumps(synth))
    covered: set[str] = set()
    if projects:
        out = work / "ts.scip"
        if progress:
            progress(tr(f"scip-typescript：{len(projects)} 个 tsconfig", f"scip-typescript: {len(projects)} tsconfig files"))
        _run([str(node), str(ts_cli()), "index", *map(str, projects), "--cwd", str(root),
              "--output", str(out), "--no-progress-bar"], root, node)
        outputs.append(out)
        covered = {d.path for d in read_index(out)}
    rest = [p for p, _ in iter_source_files(root, {"typescript", "javascript"})
            if p.relative_to(root).as_posix() not in covered]
    if rest:
        d = work / "ts-rest"
        d.mkdir(parents=True, exist_ok=True)
        (d / "tsconfig.json").write_text(json.dumps({
            "compilerOptions": {"allowJs": True, "checkJs": False, "noEmit": True, "skipLibCheck": True,
                                "jsx": "preserve", "module": "esnext", "moduleResolution": "bundler",
                                "target": "esnext", "esModuleInterop": True},
            "files": [str(p) for p in rest],
        }))
        out = work / "ts-rest.scip"
        if progress:
            progress(tr(f"scip-typescript：{len(rest)} 个不属于任何 tsconfig 的文件", f"scip-typescript: {len(rest)} files outside any tsconfig"))
        _run([str(node), str(ts_cli()), "index", str(d), "--cwd", str(root),
              "--output", str(out), "--no-progress-bar"], root, node)
        outputs.append(out)
    return outputs


def run_python(root: Path, node: Path, work: Path, progress=None) -> list[Path]:
    out = work / "py.scip"
    env_file = work / "py-environment.json"
    env_file.write_text("[]")  # don't shell out to pip; dependencies are external either way
    if progress:
        progress(tr("scip-python：分析 Python 文件", "scip-python: analysing Python files"))
    _run([str(node), str(py_cli()), "index", ".", "--project-name", root.name or "repo",
          "--project-version", "0", "--environment", str(env_file), "--output", str(out), "--quiet"],
         root, node)
    return [out]


# --------------------------------------------------------------------------- #
# applying SCIP to the call sites
# --------------------------------------------------------------------------- #

def _source_lines(root: Path, rel: str, cache: dict) -> list[str]:
    if rel not in cache:
        try:
            cache[rel] = (root / rel).read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            cache[rel] = []
    return cache[rel]


def _token(lines: list[str], line: int, col: int, end: int) -> str:
    if 0 <= line < len(lines):
        return lines[line][col:end]
    return ""


def _repo_package_names(root: Path) -> set[str]:
    names = {root.name}
    for p in walk(root):
        if p.name == "package.json":
            name = _load_jsonc(p).get("name")
            if isinstance(name, str):
                names.add(name)
    return names


def _repo_package(symbol: str, repo_packages: set[str]) -> bool:
    """Is a SCIP symbol from one of this repository's own packages?"""
    parts = symbol.split(" ")
    return len(parts) >= 5 and parts[2] in repo_packages


def apply_scip(root: Path, store, scip_files: list[Path]) -> tuple[list[CallSite], dict]:
    """Re-tier the store's call sites with what the SCIP indexes say."""
    docs: dict[str, Document] = {}
    for f in scip_files:
        for d in read_index(f):
            docs.setdefault(d.path, d)
    lines_cache: dict[str, list[str]] = {}

    # our symbols, per (file, name), to map SCIP definitions onto them
    by_file_name: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for s in store.query("SELECT id, name, file, line, end_line, kind FROM symbols WHERE kind != 'module'"):
        by_file_name[(s["file"], s["name"])].append(s)

    sym_to_id: dict[str, str] = {}
    defined: set[str] = set()
    for path, doc in docs.items():
        lines = _source_lines(root, path, lines_cache)
        for o in doc.occurrences:
            if not o.roles & ROLE_DEFINITION or is_local(o.symbol):
                continue
            defined.add(o.symbol)
            name = _token(lines, o.line, o.col, o.end_col)
            cands = [s for s in by_file_name.get((path, name), []) if s["line"] <= o.line + 1 <= s["end_line"]]
            if cands:
                best = min(cands, key=lambda s: s["end_line"] - s["line"])
                sym_to_id.setdefault(o.symbol, best["id"])
        for info in doc.symbols:  # symbols documented in this file are repo symbols too
            if not is_local(info.symbol):
                defined.add(info.symbol)

    # references per (file, line): (col, token, symbol)
    refs: dict[tuple[str, int], list[tuple[int, str, str]]] = defaultdict(list)
    for path, doc in docs.items():
        lines = _source_lines(root, path, lines_cache)
        for o in doc.occurrences:
            if o.roles & ROLE_DEFINITION:
                continue
            refs[(path, o.line + 1)].append((o.col, _token(lines, o.line, o.col, o.end_col), o.symbol))

    repo_packages = _repo_package_names(root)
    module_file = {r["id"]: r["file"] for r in store.query("SELECT id, file FROM symbols WHERE kind='module'")}
    sites = store.call_sites()
    by_line: dict[tuple[str, int], list[CallSite]] = defaultdict(list)
    for cs in sites:
        by_line[(module_file.get(cs.module, cs.module), cs.line)].append(cs)

    changed = defaultdict(lambda: defaultdict(int))  # lang-agnostic: file -> {before->after}
    covered_files = set(docs)
    for key, line_sites in by_line.items():
        line_refs = refs.get(key)
        if not line_refs:
            continue
        line_refs.sort()
        line_sites.sort(key=lambda c: c.col)
        # pair same-named sites and references in column order
        pools: dict[str, list[str]] = defaultdict(list)
        for _, tok, sym in line_refs:
            pools[tok].append(sym)
        for cs in line_sites:
            pool = pools.get(cs.name)
            if not cs.name or not pool:
                continue
            sym = pool.pop(0)
            before = cs.tier
            if is_local(sym):
                continue
            if sym in sym_to_id:
                cs.tier, cs.targets, cs.via = "resolved", [sym_to_id[sym]], "scip"
            elif before != "resolved" and sym not in defined and not _repo_package(sym, repo_packages):
                # only demote guesses; a rule-proven edge is not overturned by an unmapped symbol
                cs.tier, cs.targets, cs.via = "external", [], "scip"
            else:
                continue
            if before != cs.tier:
                changed[key[0]][f"{before}->{cs.tier}"] += 1
    stats = {
        "files": len(covered_files),
        "upgraded": sum(n for per in changed.values() for k, n in per.items() if k.endswith("->resolved")),
        "to_external": sum(n for per in changed.values() for k, n in per.items() if k.endswith("->external")),
    }
    return sites, stats


# --------------------------------------------------------------------------- #
# orchestration, observable by the UI
# --------------------------------------------------------------------------- #

def enabled() -> bool:
    env = os.environ.get("TRIGPOINT_PRECISE")
    if env is not None:
        return env not in ("0", "false", "no", "off")
    return bool(config.load_config().get("precise"))


def set_enabled(on: bool) -> None:
    cfg = config.load_config()
    cfg["precise"] = bool(on)
    config.save_config(cfg)


class Precise:
    """idle → running (installing on first use) → done | error, for one project."""

    def __init__(self, root: Path, store, state_dir: Path):
        self.root = root
        self.store = store
        self.state_dir = state_dir
        self.state = "done" if store.precise_info() else "idle"
        self.detail = ""
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self.on_done = None  # called after a successful pass (the AI layer re-checks its results)

    def status(self) -> dict:
        return {"enabled": enabled(), "installed": installed(), "state": self.state,
                "detail": self.detail, "result": self.store.precise_info()}

    def _progress(self, msg: str) -> None:
        self.detail = msg

    def start(self, force: bool = False) -> None:
        if self.state in ("installing", "running"):
            return
        if not force and self.store.precise_info():
            self.state = "done"
            return
        self.state, self.detail = "running", tr("准备中", "Preparing")
        # force = the user clicked enable/retry: that click also allows a CMake configure
        self._thread = threading.Thread(target=self.run, args=(force,), daemon=True, name="trigpoint-precise")
        self._thread.start()

    def run(self, asked: bool = True) -> dict | None:
        """Blocking. Returns the stored result, or None on error."""
        with self._lock:
            try:
                self.state = "running"
                result = run_precise(self.root, self.store, self.state_dir, self._progress, allow_cmake=asked)
                self.state, self.detail = "done", ""
            except Exception as e:  # surfaced in the UI and the CLI
                self.state, self.detail = "error", str(e)
                return None
        if self.on_done is not None:
            try:
                self.on_done()
            except Exception:
                pass
        return result

    def wait(self, timeout: float | None = None) -> None:
        if self._thread is not None:
            self._thread.join(timeout)


NODE_LANGS = {"typescript", "javascript", "python"}
C_LANGS = {"c", "cpp"}


def run_precise(root: Path, store, state_dir: Path, progress=None, allow_cmake: bool = True) -> dict:
    """Run every indexer the repository's languages call for, installing each on
    first use. One indexer failing does not stop the others."""
    langs = {r["lang"] for r in store.query("SELECT DISTINCT lang FROM module_stats")}
    t0 = time.time()
    work = Path(tempfile.mkdtemp(prefix="scip-", dir=state_dir))
    outputs: list[Path] = []
    errors: dict[str, str] = {}
    ran: list[str] = []
    extra: dict = {}
    try:
        node = None
        if langs & NODE_LANGS:
            try:
                node = install(progress)
            except Exception as e:
                for name, need in (("scip-typescript", {"typescript", "javascript"}), ("scip-python", {"python"})):
                    if langs & need:
                        errors[name] = str(e)
        if node is not None and langs & {"typescript", "javascript"}:
            try:
                outputs += run_typescript(root, node, work, progress)
                ran.append("scip-typescript")
            except Exception as e:  # per indexer: an OSError here must not skip the others
                errors["scip-typescript"] = str(e)
        if node is not None and "python" in langs:
            try:
                outputs += run_python(root, node, work, progress)
                ran.append("scip-python")
            except Exception as e:
                errors["scip-python"] = str(e)
        if langs & C_LANGS:
            files = {r["file"] for r in store.query(
                "SELECT file FROM symbols WHERE kind = 'module' AND lang IN ('c', 'cpp')")}
            try:
                out, info = clang.run(root.resolve(), work, state_dir, progress, files, allow_cmake)
                outputs += out
                ran.append("scip-clang")
                extra["clang"] = info
            except Exception as e:  # incl. OSError (noexec home, missing libraries): keep the others
                errors["scip-clang"] = str(e)
        if errors and not ran:  # nothing worked: report it, store nothing, retry next time
            raise PreciseError(tr("；", "; ").join(f"{k}{tr('：', ': ')}{v}" for k, v in errors.items()))
        if progress:
            progress(tr("把 SCIP 结果对到调用点上", "Matching SCIP results to call sites"))
        sites, stats = apply_scip(root, store, [o for o in outputs if o.exists()])
        result = {"at": time.time(), "seconds": round(time.time() - t0, 1), "indexers": ran,
                  "errors": errors, **stats, **extra}
        store.replace_calls(sites, result)
        return result
    finally:
        shutil.rmtree(work, ignore_errors=True)


__all__ = ["Precise", "PreciseError", "apply_scip", "enabled", "install", "installed",
           "run_precise", "set_enabled"]
