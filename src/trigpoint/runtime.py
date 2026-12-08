"""Find or provision the pi coding agent.

1. A pi the user installed themselves (``pi`` on PATH, e.g. from Homebrew,
   pi.dev's installer or npm; or ``TRIGPOINT_PI``) is used as it is, together
   with the user's own pi config, model and logins.
2. Only without one does Trigpoint bring its own: pi is a Node program (needs
   Node >= 22.19), so use the system Node if it is new enough (or
   ``TRIGPOINT_NODE``), otherwise download an official portable Node build
   from nodejs.org into ``~/.trigpoint/runtime``, verified against the
   release's SHA256SUMS, and install pi there with ``npm ci`` from a lockfile
   shipped inside this package.

Nothing is downloaded until the user turns the agent on.
"""
from __future__ import annotations

import hashlib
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
from trigpoint.i18n import tr

NODE_VERSION = "24.22.3"  # LTS "Krypton"
MIN_NODE = (22, 19, 0)  # required by pi
MIN_PI = (1, 1, 0)  # --no-mcp, agent_settled.aborted
PI_PACKAGE = "@earendil-works/pi-coding-agent"
NODE_DIST = os.environ.get("TRIGPOINT_NODE_MIRROR", "https://nodejs.org/dist").rstrip("/")


class RuntimeSetupError(RuntimeError):
    pass


def runtime_dir() -> Path:
    p = config.home() / "runtime"
    p.mkdir(parents=True, exist_ok=True)
    return p


def pi_version() -> str:
    import json
    pkg = json.loads(resources.files("trigpoint").joinpath("pi_runtime/package.json").read_text())
    return pkg["dependencies"][PI_PACKAGE]


# --------------------------------------------------------------------------- #
# Node
# --------------------------------------------------------------------------- #

def _parse_version(text: str) -> tuple[int, ...] | None:
    text = text.strip().lstrip("v").split("-")[0].split("+")[0]  # 1.8.0-beta.1, 1.7.0+build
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
        raise RuntimeSetupError(tr(f"没有适用于 {machine} 的 Node 便携版，请自行安装 Node >= 22.19 后重试",
                                    f"No portable Node build for {machine}: install Node >= 22.19 yourself and retry"))
    if system == "Linux":
        return f"linux-{arch}", "tar.xz"
    if system == "Darwin":
        return f"darwin-{arch}", "tar.xz"
    if system == "Windows":
        return f"win-{arch}", "zip"
    raise RuntimeSetupError(tr(f"不支持的系统 {system}，请自行安装 Node >= 22.19 后重试",
                                f"Unsupported system {system}: install Node >= 22.19 yourself and retry"))


def portable_node_dir() -> Path:
    tag, _ = _platform_tag()
    return runtime_dir() / f"node-v{NODE_VERSION}-{tag}"


def _node_in(d: Path) -> Path:
    return d / "node.exe" if platform.system() == "Windows" else d / "bin" / "node"


def find_node(min_version: tuple[int, ...] = MIN_NODE) -> Path | None:
    """A usable Node binary, without downloading anything."""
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
        if v and v >= min_version:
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
    raise RuntimeSetupError(tr("找到了 Node 但没有 npm，请安装完整的 Node.js", "Found Node but no npm: install the full Node.js"))


def _download(url: str, dest: Path, progress=None, label: str | None = None) -> None:
    label = label or f"Node.js {NODE_VERSION}"
    last = -1
    with urllib.request.urlopen(url, timeout=60) as r, open(dest, "wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        done = 0
        while chunk := r.read(1 << 16):
            f.write(chunk)
            done += len(chunk)
            pct = done * 100 // total if total else -1
            if progress and total and pct != last:
                last = pct
                progress(tr(f"下载 {label}（{pct}%）", f"Downloading {label} ({pct}%)"))


def download_node(progress=None) -> Path:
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
            progress(tr(f"下载 Node.js {NODE_VERSION}", f"Downloading Node.js {NODE_VERSION}"))
        _download(f"{base}/{name}.{ext}", archive, progress)
        sums = urllib.request.urlopen(f"{base}/SHASUMS256.txt", timeout=60).read().decode()
        expected = next((ln.split()[0] for ln in sums.splitlines() if ln.endswith(f"  {name}.{ext}")), None)
        actual = hashlib.sha256(archive.read_bytes()).hexdigest()
        if expected is None or actual != expected:
            raise RuntimeSetupError(tr("Node.js 下载校验失败（SHA256 不匹配），已放弃", "The Node.js download failed its check (SHA256 mismatch); gave up"))
        if progress:
            progress(tr("解压 Node.js", "Unpacking Node.js"))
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
# pi
# --------------------------------------------------------------------------- #

def _version_text(v: tuple[int, ...]) -> str:
    return ".".join(map(str, v))


def _on_windows() -> bool:
    return os.name == "nt"


def _which(name: str) -> str | None:
    """shutil.which, except that on Windows a bare name is never found in the current directory
    (which Windows searches first): `trigpoint` runs in the repo, which must not get to supply pi."""
    if not _on_windows() or os.sep in name or (os.altsep and os.altsep in name):
        return shutil.which(name)
    cwd = Path.cwd().resolve()
    exts = [""] if Path(name).suffix else [e for e in os.environ.get("PATHEXT", ".COM;.EXE;.BAT;.CMD").split(";") if e]
    for d in os.environ.get("PATH", "").split(os.pathsep):
        if not d.strip():
            continue
        try:
            if Path(d).resolve() == cwd:
                continue
        except OSError:
            continue
        for ext in exts:
            p = Path(d) / (name + ext)
            if p.is_file():
                return str(p)
    return None


def _explicit_pi() -> bool:
    want = os.environ.get("TRIGPOINT_PI", "").strip()
    return bool(want) and want.lower() != "bundled"


def local_pi() -> tuple[Path | None, str]:
    """The user's own pi, if usable: (path, "") or (None, why not).

    ``TRIGPOINT_PI`` names one explicitly; ``TRIGPOINT_PI=bundled`` skips it
    and always uses the copy Trigpoint installs."""
    want = os.environ.get("TRIGPOINT_PI", "").strip()
    if want.lower() == "bundled":
        return None, ""
    found = _which(str(Path(want).expanduser()) if want else "pi")
    if not found:
        return None, tr(f"找不到 TRIGPOINT_PI 指定的 pi：{want}", f"Cannot find the pi TRIGPOINT_PI names: {want}") if want else ""
    try:
        out = subprocess.run([found, "--version"], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=20,
                             env={**os.environ, "PI_SKIP_VERSION_CHECK": "1", "PI_OFFLINE": "1"})
    except (OSError, subprocess.TimeoutExpired):
        return None, tr(f"本机的 {found} 运行不了", f"{found} on this computer does not run")
    lines = (out.stdout or "").strip().splitlines()
    v = _parse_version(lines[-1]) if out.returncode == 0 and lines else None
    if v is None:
        return None, tr(f"本机的 {found} 看起来不是 pi", f"{found} on this computer does not look like pi")
    if v < MIN_PI:
        return None, tr(f"本机 pi {_version_text(v)} 太旧（需要 {_version_text(MIN_PI)} 以上），"
                        "运行 pi update 或 brew upgrade pi-coding-agent 更新",
                        f"pi {_version_text(v)} on this computer is too old (needs {_version_text(MIN_PI)} or later): "
                        "run pi update or brew upgrade pi-coding-agent")
    return Path(found), _version_text(v)

def pi_dir() -> Path:
    return runtime_dir() / f"pi-{pi_version()}"


def pi_cli() -> Path:
    return pi_dir() / "node_modules" / "@earendil-works" / "pi-coding-agent" / "dist" / "bundle" / "cli.js"


def pi_installed() -> bool:
    return (pi_dir() / ".ready").exists() and pi_cli().exists()


def install_pi(node: Path, progress=None) -> Path:
    if pi_installed():
        return pi_cli()
    d = pi_dir()
    if d.exists():
        shutil.rmtree(d)  # a previous attempt was interrupted
    d.mkdir(parents=True)
    src = resources.files("trigpoint").joinpath("pi_runtime")
    for f in ("package.json", "package-lock.json"):
        (d / f).write_text(src.joinpath(f).read_text())
    if progress:
        progress(tr(f"安装 pi {pi_version()}（首次约 1–2 分钟）", f"Installing pi {pi_version()} (about 1–2 minutes the first time)"))
    env = {**os.environ, "PATH": f"{Path(node).parent}{os.pathsep}{os.environ.get('PATH', '')}"}
    proc = subprocess.run(
        [*npm_command(node), "ci", "--omit=dev", "--ignore-scripts", "--no-audit", "--no-fund"],
        cwd=d, env=env, capture_output=True, text=True,
    )
    if proc.returncode != 0 or not pi_cli().exists():
        tail = (proc.stderr or proc.stdout).strip().splitlines()[-5:]
        raise RuntimeSetupError(tr("安装 pi 失败：", "Installing pi failed: ") + " / ".join(tail))
    (d / ".ready").write_text(pi_version())
    return pi_cli()


# --------------------------------------------------------------------------- #
# background preparation, observable by the UI
# --------------------------------------------------------------------------- #

def local_command(pi: Path) -> list[str]:
    """How to start a local pi. npm's Windows shim (pi.cmd) runs pi under cmd.exe, which a kill
    would leave node behind; start the script it points at with Node directly when we can."""
    if os.name == "nt" and pi.suffix.lower() in (".cmd", ".bat"):
        cli = pi.parent / "node_modules" / "@earendil-works" / "pi-coding-agent" / "dist" / "bundle" / "cli.js"
        node = find_node()
        if cli.exists() and node:
            return [str(node), str(cli)]
    return [str(pi)]


class Runtime:
    """Thread-safe state machine: idle → preparing → ready | error.

    Ready means either the user's own pi (``local``) or Trigpoint's copy
    (``node`` + ``cli``); :meth:`command` is how to start whichever it is."""

    def __init__(self):
        self._lock = threading.Lock()
        self.state = "idle"
        self.detail = ""
        self.node: Path | None = None
        self.cli: Path | None = None
        self.local: Path | None = None
        self.local_version = ""
        self.local_cmd: list[str] = []
        self.note = ""  # why a pi on PATH was not used
        if self._use_local() or self.state == "error":
            return
        if pi_installed():
            node = find_node()
            if node:
                self.state, self.node, self.cli = "ready", node, pi_cli()

    def _use_local(self) -> bool:
        path, info = local_pi()
        if path is None:
            self.note = info
            if _explicit_pi():  # the user named a pi: don't quietly download another one instead
                self.state, self.detail = "error", info or tr("TRIGPOINT_PI 指定的 pi 用不了", "The pi TRIGPOINT_PI names does not work")
            return False
        self.local, self.local_version, self.note = path, info, ""
        self.local_cmd = local_command(path)  # once: on Windows it looks for Node
        self.state, self.detail = "ready", ""
        return True

    def command(self) -> list[str]:
        """argv prefix that starts pi."""
        if self.local:
            return self.local_cmd
        if self.node and self.cli:
            return [str(self.node), str(self.cli)]
        raise RuntimeSetupError(tr("pi 还没准备好", "pi is not ready yet"))

    def snapshot(self) -> dict:
        return {"state": self.state, "detail": self.detail,
                "source": "local" if self.local else "bundled",
                "pi_path": str(self.local) if self.local else None, "note": self.note,
                "node": str(self.node) if self.node else None,
                "pi_version": self.local_version if self.local else pi_version()}

    def _progress(self, msg: str) -> None:
        self.detail = msg

    def prepare(self) -> None:
        """Blocking. Safe to call repeatedly and from several threads."""
        with self._lock:
            if self.state == "ready":
                return
            self.state, self.detail = "preparing", tr("检查 pi", "Checking pi")
            if self._use_local() or self.state == "error":  # installed since we last looked, or named
                return
            try:
                self.detail = tr("检查 Node.js", "Checking Node.js")
                node = find_node() or download_node(self._progress)
                cli = install_pi(node, self._progress)
                self.node, self.cli = node, cli
                self.state, self.detail = "ready", ""
            except Exception as e:  # surfaced in the UI and `trigpoint doctor`
                self.state, self.detail = "error", str(e)

    def prepare_async(self) -> None:
        if self.state in ("ready", "preparing"):
            return
        self.state, self.detail = "preparing", tr("准备中", "Preparing")
        threading.Thread(target=self.prepare, daemon=True, name="trigpoint-runtime").start()
