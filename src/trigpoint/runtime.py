"""Provision Node.js programs: the TypeScript analyser and the pi coding agent.

Both run on Node. To keep `trigpoint` zero-setup:

1. Use the system Node if it is new enough (or ``TRIGPOINT_NODE``).
2. Otherwise download an official portable Node build from nodejs.org into
   ``~/.trigpoint/runtime``, verified against the release's SHA256SUMS.
3. Install the program there with ``npm ci`` from a lockfile shipped inside
   this package, so every user gets the exact same versions.

TypeScript is installed the first time a repository with TS/JS files is
mapped; pi only when the user turns the agent on.
"""
from __future__ import annotations

import hashlib
import json
import os
import platform
import shutil
import subprocess
import tarfile
import tempfile
import threading
import urllib.request
import zipfile
from importlib import resources
from pathlib import Path

from trigpoint import config

NODE_VERSION = "24.22.3"  # LTS "Krypton"
MIN_NODE = (22, 19, 0)  # required by pi
MIN_NODE_FOR_TYPESCRIPT = (14, 17, 0)  # required by typescript 5.9
PI_PACKAGE = "@earendil-works/pi-coding-agent"
NODE_DIST = os.environ.get("TRIGPOINT_NODE_MIRROR", "https://nodejs.org/dist").rstrip("/")
PI_LOCKFILE_DIR = "pi_runtime"
TYPESCRIPT_LOCKFILE_DIR = "adapters/typescript/runtime"

# Downloading Node or running npm ci from two threads at once would race on the same directories.
_install_lock = threading.Lock()


class RuntimeSetupError(RuntimeError):
    pass


def runtime_dir() -> Path:
    p = config.home() / "runtime"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _locked_version(lockfile_dir: str, package: str) -> str:
    manifest = json.loads(resources.files("trigpoint").joinpath(f"{lockfile_dir}/package.json").read_text())
    return manifest["dependencies"][package]


def pi_version() -> str:
    return _locked_version(PI_LOCKFILE_DIR, PI_PACKAGE)


def typescript_version() -> str:
    return _locked_version(TYPESCRIPT_LOCKFILE_DIR, "typescript")


# --------------------------------------------------------------------------- #
# Node
# --------------------------------------------------------------------------- #

def _parse_version(text: str) -> tuple[int, ...] | None:
    text = text.strip().lstrip("v")
    try:
        return tuple(int(x) for x in text.split(".")[:3])
    except ValueError:
        return None


def node_version(node: Path | str) -> tuple[int, ...] | None:
    try:
        out = subprocess.run([str(node), "--version"], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return _parse_version(out.stdout) if out.returncode == 0 else None


def _platform_tag() -> tuple[str, str]:
    """(nodejs dist platform tag, archive extension)."""
    system = platform.system()
    machine = platform.machine().lower()
    arch = {"x86_64": "x64", "amd64": "x64", "aarch64": "arm64", "arm64": "arm64"}.get(machine)
    if arch is None:
        raise RuntimeSetupError(f"没有适用于 {machine} 的 Node 便携版，请自行安装 Node >= 22.19 后重试")
    if system == "Linux":
        return f"linux-{arch}", "tar.xz"
    if system == "Darwin":
        return f"darwin-{arch}", "tar.xz"
    if system == "Windows":
        return f"win-{arch}", "zip"
    raise RuntimeSetupError(f"不支持的系统 {system}，请自行安装 Node >= 22.19 后重试")


def portable_node_dir() -> Path:
    tag, _ = _platform_tag()
    return runtime_dir() / f"node-v{NODE_VERSION}-{tag}"


def _node_in(d: Path) -> Path:
    return d / "node.exe" if platform.system() == "Windows" else d / "bin" / "node"


def find_node(minimum: tuple[int, int, int] = MIN_NODE) -> Path | None:
    """A Node binary at least ``minimum``, without downloading anything."""
    candidates = []
    if os.environ.get("TRIGPOINT_NODE"):
        candidates.append(Path(os.environ["TRIGPOINT_NODE"]))
    try:
        candidates.append(_node_in(portable_node_dir()))
    except RuntimeSetupError:
        pass
    found = shutil.which("node")
    if found:
        candidates.append(Path(found))
    for c in candidates:
        v = node_version(c)
        if v and v >= minimum:
            return c
    return None


def npm_command(node: Path) -> list[str]:
    """Run npm through the given Node so it never picks up a different one."""
    real = Path(os.path.realpath(node))
    for cli in (
        real.parent.parent / "lib" / "node_modules" / "npm" / "bin" / "npm-cli.js",  # unix layout
        real.parent / "node_modules" / "npm" / "bin" / "npm-cli.js",  # windows layout
    ):
        if cli.exists():
            return [str(node), str(cli)]
    npm = shutil.which("npm")
    if npm:
        return [npm]
    raise RuntimeSetupError("找到了 Node 但没有 npm，请安装完整的 Node.js")


def _download(url: str, dest: Path, progress=None) -> None:
    with urllib.request.urlopen(url, timeout=60) as r, open(dest, "wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        done = 0
        while chunk := r.read(1 << 16):
            f.write(chunk)
            done += len(chunk)
            if progress and total:
                progress(f"下载 Node.js {NODE_VERSION}（{done * 100 // total}%）")


def download_node(progress=None) -> Path:
    with _install_lock:
        return _download_node(progress)


def _download_node(progress=None) -> Path:
    tag, ext = _platform_tag()
    name = f"node-v{NODE_VERSION}-{tag}"
    target = runtime_dir() / name
    if _node_in(target).exists():
        return _node_in(target)
    base = f"{NODE_DIST}/v{NODE_VERSION}"
    with tempfile.TemporaryDirectory(dir=runtime_dir()) as tmp:
        tmpdir = Path(tmp)
        archive = tmpdir / f"{name}.{ext}"
        if progress:
            progress(f"下载 Node.js {NODE_VERSION}")
        _download(f"{base}/{name}.{ext}", archive, progress)
        sums = urllib.request.urlopen(f"{base}/SHASUMS256.txt", timeout=60).read().decode()
        expected = next((ln.split()[0] for ln in sums.splitlines() if ln.endswith(f"  {name}.{ext}")), None)
        actual = hashlib.sha256(archive.read_bytes()).hexdigest()
        if expected is None or actual != expected:
            raise RuntimeSetupError("Node.js 下载校验失败（SHA256 不匹配），已放弃")
        if progress:
            progress("解压 Node.js")
        out = tmpdir / "x"
        if ext == "zip":
            with zipfile.ZipFile(archive) as z:
                z.extractall(out)
        else:
            with tarfile.open(archive) as t:
                t.extractall(out, filter="tar") if hasattr(tarfile, "data_filter") else t.extractall(out)
        (out / name).rename(target)
    return _node_in(target)


# --------------------------------------------------------------------------- #
# programs installed from a shipped lockfile
# --------------------------------------------------------------------------- #

def _is_installed(target: Path, entry: Path) -> bool:
    return (target / ".ready").exists() and entry.exists()


def _install_locked(node: Path, lockfile_dir: str, target: Path, entry: Path, label: str, progress=None) -> Path:
    """``npm ci`` the lockfile shipped in ``lockfile_dir`` into ``target``; ``entry`` must exist afterwards."""
    with _install_lock:
        if _is_installed(target, entry):
            return entry
        if target.exists():
            shutil.rmtree(target)  # a previous attempt was interrupted
        target.mkdir(parents=True)
        src = resources.files("trigpoint").joinpath(lockfile_dir)
        for f in ("package.json", "package-lock.json"):
            (target / f).write_text(src.joinpath(f).read_text())
        if progress:
            progress(f"安装 {label}")
        env = {**os.environ, "PATH": f"{Path(node).parent}{os.pathsep}{os.environ.get('PATH', '')}"}
        proc = subprocess.run(
            [*npm_command(node), "ci", "--omit=dev", "--ignore-scripts", "--no-audit", "--no-fund"],
            cwd=target, env=env, capture_output=True, text=True,
        )
        if proc.returncode != 0 or not entry.exists():
            tail = (proc.stderr or proc.stdout).strip().splitlines()[-5:]
            raise RuntimeSetupError(f"安装 {label} 失败：" + " / ".join(tail))
        (target / ".ready").write_text(label)
        return entry


# --------------------------------------------------------------------------- #
# TypeScript (the analyser for TS/JS repositories)
# --------------------------------------------------------------------------- #

def typescript_dir() -> Path:
    return runtime_dir() / f"typescript-{typescript_version()}"


def typescript_package() -> Path:
    return typescript_dir() / "node_modules" / "typescript"


def typescript_installed() -> bool:
    return _is_installed(typescript_dir(), typescript_package() / "package.json")


def ensure_typescript(progress=None) -> tuple[Path, Path]:
    """(Node binary, typescript package directory), installing them on first use."""
    node = find_node(MIN_NODE_FOR_TYPESCRIPT) or download_node(progress)
    _install_locked(node, TYPESCRIPT_LOCKFILE_DIR, typescript_dir(), typescript_package() / "package.json",
                    f"TypeScript {typescript_version()}（首次约 10 秒）", progress)
    return node, typescript_package()


# --------------------------------------------------------------------------- #
# pi
# --------------------------------------------------------------------------- #

def pi_dir() -> Path:
    return runtime_dir() / f"pi-{pi_version()}"


def pi_cli() -> Path:
    return pi_dir() / "node_modules" / "@earendil-works" / "pi-coding-agent" / "dist" / "bundle" / "cli.js"


def pi_installed() -> bool:
    return _is_installed(pi_dir(), pi_cli())


def install_pi(node: Path, progress=None) -> Path:
    return _install_locked(node, PI_LOCKFILE_DIR, pi_dir(), pi_cli(), f"pi {pi_version()}（首次约 1–2 分钟）", progress)


# --------------------------------------------------------------------------- #
# background preparation, observable by the UI
# --------------------------------------------------------------------------- #

class Runtime:
    """Thread-safe state machine: idle → preparing → ready | error."""

    def __init__(self):
        self._lock = threading.Lock()
        self.state = "idle"
        self.detail = ""
        self.node: Path | None = None
        self.cli: Path | None = None
        if pi_installed():
            node = find_node()
            if node:
                self.state, self.node, self.cli = "ready", node, pi_cli()

    def snapshot(self) -> dict:
        return {"state": self.state, "detail": self.detail,
                "node": str(self.node) if self.node else None, "pi_version": pi_version()}

    def _progress(self, msg: str) -> None:
        self.detail = msg

    def prepare(self) -> None:
        """Blocking. Safe to call repeatedly and from several threads."""
        with self._lock:
            if self.state == "ready":
                return
            self.state, self.detail = "preparing", "检查 Node.js"
            try:
                node = find_node() or download_node(self._progress)
                cli = install_pi(node, self._progress)
                self.node, self.cli = node, cli
                self.state, self.detail = "ready", ""
            except Exception as e:  # surfaced in the UI and `trigpoint doctor`
                self.state, self.detail = "error", str(e)

    def prepare_async(self) -> None:
        if self.state in ("ready", "preparing"):
            return
        self.state, self.detail = "preparing", "准备中"
        threading.Thread(target=self.prepare, daemon=True, name="trigpoint-runtime").start()
