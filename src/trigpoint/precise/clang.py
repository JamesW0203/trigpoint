"""scip-clang: the precise pass for C and C++.

scip-clang is Clang's semantic analysis packaged as a SCIP indexer. It needs a
compilation database (``compile_commands.json``) to know each file's flags.
We look for one the user already has; failing that, a CMake project is
configured (not built) into the project's state directory to produce one.

The binary is a single file from the scip-clang GitHub release, pinned by
version and SHA256 and downloaded into ``~/.trigpoint/runtime`` the first time
a C/C++ repository is analysed precisely. Releases exist for Linux x86_64 and
macOS arm64 only; elsewhere C/C++ stays on the rule tier.
"""
from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import shutil
import stat
import subprocess
import tempfile
from pathlib import Path

from trigpoint import runtime
from trigpoint.indexer.c_cpp import find_compdb
from trigpoint.indexer.discover import EXTENSIONS, SKIP_DIRS, walk
from trigpoint.precise.errors import PreciseError
from trigpoint.i18n import tr

VERSION = "0.4.3"
RELEASE = f"https://github.com/sourcegraph/scip-clang/releases/download/v{VERSION}"
ASSETS = {  # (system, machine) -> (asset name, sha256, size in MB)
    ("Linux", "x86_64"): ("scip-clang-x86_64-linux",
                          "53921e32f4ac7f9aa2f333769fb8b3f694a1a4f7228a4ff0f92c4ce9019b55a2", 149),
    ("Darwin", "arm64"): ("scip-clang-arm64-darwin",
                          "5e893be2aaa6af28f23990b843cbb4052e1a16a26204f0d6a4f8b58c45c2b626", 71),
}
TIMEOUT = int(os.environ.get("TRIGPOINT_SCIP_TIMEOUT", "1800"))
CMAKE_TIMEOUT = 600
C_EXTS = {ext for ext, lang in EXTENSIONS.items() if lang in ("c", "cpp", "c-header")}


def asset() -> tuple[str, str, int] | None:
    machine = platform.machine().lower()
    machine = {"amd64": "x86_64", "aarch64": "arm64"}.get(machine, machine)
    return ASSETS.get((platform.system(), machine))


def _unsupported() -> str:
    return tr(f"scip-clang 没有 {platform.system()} {platform.machine()} 版本"
              "（只有 Linux x86_64 和 macOS Apple 芯片），C/C++ 保持规则解析",
              f"scip-clang has no build for {platform.system()} {platform.machine()} "
              "(only Linux x86_64 and Apple-silicon macOS); C/C++ keeps rule-based parsing")


def binary() -> Path:
    return runtime.runtime_dir() / f"scip-clang-{VERSION}" / ("scip-clang.exe" if os.name == "nt" else "scip-clang")


def installed() -> bool:
    return binary().exists()


def install(progress=None) -> Path:
    if installed():
        return binary()
    a = asset()
    if a is None:
        raise PreciseError(_unsupported())
    name, sha, mb = a
    target = binary()
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        dl = Path(tmp) / name
        try:
            runtime._download(f"{RELEASE}/{name}", dl, progress, label=tr(f"scip-clang {VERSION}（约 {mb} MB）", f"scip-clang {VERSION} (about {mb} MB)"))
        except OSError as e:
            raise PreciseError(tr(f"下载 scip-clang 失败：{e}", f"Downloading scip-clang failed: {e}")) from e
        h = hashlib.sha256()
        with open(dl, "rb") as f:
            while chunk := f.read(1 << 20):
                h.update(chunk)
        if h.hexdigest() != sha:
            raise PreciseError(tr("scip-clang 下载校验失败（SHA256 不匹配），已放弃", "The scip-clang download failed its check (SHA256 mismatch); gave up"))
        dl.chmod(dl.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        dl.replace(target)
    return target


# --------------------------------------------------------------------------- #
# compile_commands.json
# --------------------------------------------------------------------------- #

def cmake_compdb(root: Path, build_dir: Path, progress=None) -> Path:
    """Configure (not build) a CMake project to get a compilation database."""
    cmake = shutil.which("cmake")
    if cmake is None:
        raise PreciseError(tr("没有找到 compile_commands.json，电脑上也没有 cmake 可以生成它", "No compile_commands.json, and no cmake on this computer to make one"))
    if progress:
        progress(tr("运行 CMake 配置来生成 compile_commands.json（会执行项目的 CMake 脚本，不构建目标）",
                    "Running CMake configure to make compile_commands.json (runs the project's CMake scripts, builds nothing)"))
    build_dir.mkdir(parents=True, exist_ok=True)
    try:
        proc = subprocess.run(
            [cmake, "-S", str(root), "-B", str(build_dir), "-DCMAKE_EXPORT_COMPILE_COMMANDS=ON",
             "-DCMAKE_BUILD_TYPE=Debug"],
            cwd=root, capture_output=True, text=True, timeout=CMAKE_TIMEOUT, check=False,
        )
    except subprocess.TimeoutExpired as e:
        raise PreciseError(tr(f"CMake 配置超过 {CMAKE_TIMEOUT} 秒未完成", f"CMake configure did not finish within {CMAKE_TIMEOUT} seconds")) from e
    db = build_dir / "compile_commands.json"
    if proc.returncode != 0 or not db.is_file():
        tail = [ln for ln in (proc.stderr or proc.stdout).strip().splitlines() if ln.strip()][-3:]
        raise PreciseError(tr("CMake 配置失败，没能生成 compile_commands.json：", "CMake configure failed to make compile_commands.json: ") + " / ".join(tail)[:400])
    return db


NO_COMPDB = (  # (Chinese, English)
    "没有 compile_commands.json，C/C++ 保持规则解析。生成方法：CMake 加 "
    "-DCMAKE_EXPORT_COMPILE_COMMANDS=ON；Make 用 bear -- make；Meson 会在构建目录里自动生成。"
    "放在仓库根目录或 build/ 下即可，也可以用环境变量 TRIGPOINT_COMPDB 指定",
    "No compile_commands.json, so C/C++ keeps rule-based parsing. To make one: CMake with "
    "-DCMAKE_EXPORT_COMPILE_COMMANDS=ON; Make with bear -- make; Meson writes it in its build directory. "
    "Put it at the repository root or under build/, or name it in TRIGPOINT_COMPDB",
)


def _cmake_inputs_mtime(root: Path) -> float:
    return max((p.stat().st_mtime for p in walk(root)
                if p.name == "CMakeLists.txt" or p.suffix == ".cmake"), default=0.0)


FAILED_MARK = "cmake-configure-failed.txt"


NEEDS_ASK = (  # (Chinese, English)
    "仓库里没有 compile_commands.json。点“重试”或运行 trigpoint precise，会用 CMake 配置项目来生成它"
    "（会执行这个项目的 CMake 脚本，所以每个仓库第一次都要你点一下）",
    "The repository has no compile_commands.json. Click \u201cRetry\u201d or run trigpoint precise to make one by "
    "configuring the project with CMake (that runs this project's CMake scripts, so each repository asks you once)",
)


def compdb_for(root: Path, state_dir: Path, progress=None, allow_cmake: bool = True) -> tuple[Path, str]:
    """(database, where it came from). ``allow_cmake`` is True only when the user
    asked for this run (the enable/retry button, ``trigpoint precise``): running a
    repository's CMake scripts needs that click, per repository."""
    env = os.environ.get("TRIGPOINT_COMPDB")
    db = find_compdb(root)
    if env and db is None:  # asked for explicitly: don't fall back to anything else
        raise PreciseError(tr(f"TRIGPOINT_COMPDB 指向的 {env} 里没有 compile_commands.json", f"No compile_commands.json in {env}, which TRIGPOINT_COMPDB names"))
    if db is not None:
        return db, "existing"
    if (root / "CMakeLists.txt").is_file() and os.environ.get("TRIGPOINT_CMAKE", "1") not in ("0", "false", "no"):
        build = state_dir / "cmake-build"
        cached, failed = build / "compile_commands.json", state_dir / FAILED_MARK
        if not allow_cmake:  # a background start: reuse what an earlier, asked-for configure made
            if cached.is_file():
                return cached, "cmake"
            raise PreciseError(failed.read_text() if failed.is_file() else tr(*NEEDS_ASK))
        failed.unlink(missing_ok=True)  # asked for: retry a failed configure too
        inputs = _cmake_inputs_mtime(root)
        if cached.is_file() and cached.stat().st_mtime >= inputs:
            return cached, "cmake"  # no CMake file changed since the last configure
        try:
            db = cmake_compdb(root, build, progress)
        except PreciseError as e:
            shutil.rmtree(build, ignore_errors=True)  # no half-written CMakeCache.txt for the next try
            state_dir.mkdir(parents=True, exist_ok=True)
            failed.write_text(str(e) + tr("（点“重试”或运行 trigpoint precise 时会重新配置）", " (configured again on Retry or trigpoint precise)"))
            raise
        failed.unlink(missing_ok=True)
        return db, "cmake"
    raise PreciseError(tr(*NO_COMPDB))


def _repo_rel(f: Path, root: Path) -> str | None:
    """``f`` relative to ``root``; symlinked spellings (macOS /tmp, ~/work -> /mnt/…) count."""
    for cand, base in ((Path(os.path.normpath(f)), root), (f.resolve(), root.resolve())):
        try:
            return cand.relative_to(base).as_posix()
        except ValueError:
            continue
    return None


def filter_compdb(root: Path, db: Path, out: Path, files: set[str] | None = None) -> int:
    """Keep the entries for repository sources we index (``files``; otherwise judged
    by extension and directory), so scip-clang does no work we would discard."""
    try:
        entries = json.loads(db.read_text())
    except (OSError, ValueError) as e:
        raise PreciseError(tr(f"读不了 {db}：{e}", f"Cannot read {db}: {e}")) from e
    keep, seen = [], set()
    for e in entries if isinstance(entries, list) else []:
        if not isinstance(e, dict) or "file" not in e:
            continue
        f = Path(e["file"])
        if not f.is_absolute():
            f = Path(e.get("directory") or root) / f
        rel = _repo_rel(f, root)
        if rel is None:
            continue
        if files is not None:
            if rel not in files:
                continue
        elif Path(rel).suffix.lower() not in C_EXTS or any(
                p in SKIP_DIRS or p.startswith(".") for p in Path(rel).parts[:-1]):
            continue
        if (rel, e.get("output")) in seen:
            continue
        seen.add((rel, e.get("output")))
        keep.append(e)
    out.write_text(json.dumps(keep))
    return len(keep)


# --------------------------------------------------------------------------- #
# running
# --------------------------------------------------------------------------- #

_FINISHED = re.compile(r"Finished indexing (\d+) translation units.*num errored TUs: (\d+)")


def failed_units(log: str) -> int:
    m = _FINISHED.search(log)
    return int(m.group(2)) if m else 0


def run(root: Path, work: Path, state_dir: Path, progress=None,
        files: set[str] | None = None, allow_cmake: bool = True) -> tuple[list[Path], dict]:
    if not installed() and asset() is None:  # before CMake runs for nothing
        raise PreciseError(_unsupported())
    # before the download, which a repository without a compdb doesn't need
    db, source = compdb_for(root, state_dir, progress, allow_cmake)
    exe = install(progress)
    filtered = work / "compile_commands.json"
    n = filter_compdb(root, db, filtered, files)
    if n == 0:
        raise PreciseError(tr(f"{db} 里没有仓库内的 C/C++ 源文件", f"{db} lists no C/C++ source inside the repository"))
    out = work / "clang.scip"
    if progress:
        progress(tr(f"scip-clang：{n} 个编译单元", f"scip-clang: {n} compilation units"))
    try:
        proc = subprocess.run(
            [str(exe), f"--compdb-path={filtered}", f"--index-output-path={out}", "--no-progress-report",
             f"--jobs={max(1, os.cpu_count() or 1)}"],
            cwd=root, capture_output=True, text=True, timeout=TIMEOUT, check=False,
        )
    except subprocess.TimeoutExpired as e:
        raise PreciseError(tr(f"scip-clang 超过 {TIMEOUT} 秒未完成", f"scip-clang did not finish within {TIMEOUT} seconds")) from e
    text = (proc.stderr or "") + (proc.stdout or "")
    if proc.returncode != 0 or not out.exists():
        tail = [ln for ln in text.strip().splitlines() if ln.strip()][-4:]
        raise PreciseError(" / ".join(tail)[:500] or tr(f"scip-clang 退出码 {proc.returncode}", f"scip-clang exit code {proc.returncode}"))
    info = {"compdb": source, "units": n, "failed_units": failed_units(text)}
    return [out], info
