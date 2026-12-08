"""`trigpoint` command: map the current repo, start the local server and agent, open the map.

    trigpoint [PATH]               map + serve + open browser (the default)
    trigpoint index [PATH]         only (re)build the map and print a summary
    trigpoint index --calls [PATH] also compute every call graph now (normally done per package, on demand)
    trigpoint set-key              store your Anthropic API key for the agent
    trigpoint setup-agent          download/install Node.js + pi now instead of on first use
    trigpoint doctor               check the environment
"""
from __future__ import annotations

import argparse
import getpass
import json
import os
import socket
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

from trigpoint import __version__, config

DEFAULT_PORT = 7420
SUBCOMMANDS = {"index", "set-key", "doctor", "serve", "setup-agent"}
NO_PYTHON_PACKAGE_WARNING = (
    "没有找到 Python package：根目录和子目录里都没有 __init__.py。"
    "每个 .py 文件都会被当成独立的顶层模块，目录之间的 import 可能解析不出来。"
)
LANGUAGE_LABEL = {"python": "Python", "typescript": "TypeScript", "javascript": "JavaScript"}


# --------------------------------------------------------------------------- #
# terminal helpers
# --------------------------------------------------------------------------- #

def _c(code: str, text: str) -> str:
    if not sys.stdout.isatty() or os.environ.get("NO_COLOR"):
        return text
    return f"\033[{code}m{text}\033[0m"


def _progress(message: str) -> None:
    """One self-overwriting status line on a terminal; silent otherwise."""
    if sys.stdout.isatty():
        sys.stdout.write(f"\r\033[K  {message}")
        sys.stdout.flush()


def _clear_progress() -> None:
    if sys.stdout.isatty():
        sys.stdout.write("\r\033[K")
        sys.stdout.flush()


def _percent(value: float | None) -> str:
    return f"{value * 100:.0f}%" if value is not None else "—"


def _summary_line(summary: dict) -> str:
    c = summary["counts"]
    symbols = c["class"] + c["function"] + c["method"] + c["object"]
    languages = " · ".join(f"{LANGUAGE_LABEL.get(k, k)} {n}" for k, n in sorted(summary["languages"].items()))
    return f"{c['packages']} 个包 · {c['files']} 个文件（{languages}）· {symbols} 个符号"


def _warnings(summary: dict) -> list[str]:
    out = []
    if summary["languages"].get("python") and not summary["has_python_packages"]:
        out.append(NO_PYTHON_PACKAGE_WARNING)
    errors = summary["parse_errors"]
    if errors:
        out.append(f"{len(errors)} 个文件解析失败，例如 {errors[0]['file']}：{errors[0]['error']}")
    return out


# --------------------------------------------------------------------------- #
# single instance per repository
# --------------------------------------------------------------------------- #

def _running_instance(root: Path) -> str | None:
    """URL of a Trigpoint already serving this repo, if any."""
    info_path = config.project_dir(root) / "server.json"
    try:
        info = json.loads(info_path.read_text())
    except (OSError, ValueError):
        return None
    url = f"http://127.0.0.1:{info['port']}"
    try:
        with urllib.request.urlopen(f"{url}/api/status", timeout=1) as r:
            status = json.loads(r.read())
        if status.get("root") == str(root):
            return url
    except Exception:
        pass
    info_path.unlink(missing_ok=True)
    return None


def _free_port(preferred: int) -> int:
    for port in [preferred, *range(preferred + 1, preferred + 50)]:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# --------------------------------------------------------------------------- #
# commands
# --------------------------------------------------------------------------- #

def _resolve_root(path: str | None) -> Path:
    root = Path(path or ".").expanduser().resolve()
    if not root.is_dir():
        sys.exit(f"trigpoint: {root} 不是目录")
    return root


def _has_source_files(root: Path) -> bool:
    from trigpoint.codemap.discovery import iter_source_paths
    return next(iter_source_paths(root), None) is not None


def cmd_serve(args) -> int:
    root = _resolve_root(args.path)
    url = _running_instance(root)
    if url:
        print(f"Trigpoint 已经在为 {root} 运行：{url}")
        if not args.no_open:
            webbrowser.open(url)
        return 0
    if not _has_source_files(root):
        print(f"trigpoint: {root} 下没有找到 Python、TypeScript 或 JavaScript 文件。")
        return 1

    # Imported here so `trigpoint --help` stays instant.
    import uvicorn

    from trigpoint.project import Project
    from trigpoint.server import create_app

    print(f"{_c('1', 'Trigpoint')} {__version__} · {root}")
    t0 = time.time()
    project = Project(root, progress=_progress)
    rebuilt = project.codemap.refresh(force=args.reindex, progress=_progress)
    _clear_progress()
    took = f"（{time.time() - t0:.1f}s）" if rebuilt else "（缓存，未变化）"
    summary = project.codemap.summary()
    print(f"  地图   {_summary_line(summary)} {took}")
    print(_c("2", "         调用关系在打开某个包时才计算"))
    for warning in _warnings(summary):
        print(_c("33", f"  ! {warning}"))

    port = _free_port(args.port)
    url = f"http://127.0.0.1:{port}"
    info_path = config.project_dir(root) / "server.json"
    project.agent.base_url = url  # where the pi extension calls back for tools
    app = create_app(project)
    # Runs on Ctrl+C and SIGTERM (uvicorn re-raises the signal after shutdown,
    # so a `finally` below would not run on SIGTERM).
    app.router.on_shutdown.append(lambda: info_path.unlink(missing_ok=True))
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port,
                                           log_level="warning", access_log=False))
    agent = project.agent.status()
    rt = agent["runtime"]["state"]
    if not agent["consented"]:
        agent_txt = f"pi · {agent['model']}（在页面“问答”里开启，首次会说明发送什么）"
    elif rt == "preparing":
        agent_txt = f"pi · {agent['model']}（正在后台准备 Node.js 和 pi）"
    elif rt == "error":
        agent_txt = _c("33", f"pi 运行环境准备失败：{agent['runtime']['detail']}（trigpoint setup-agent 重试）")
    elif not agent["has_key"]:
        agent_txt = _c("33", "pi 已就绪，但没有模型 API key：运行 trigpoint set-key 或设置 ANTHROPIC_API_KEY")
    else:
        agent_txt = f"pi · {agent['model']} 已就绪"
    print(f"  网址   {_c('36', url)}")
    print(f"  Agent  {agent_txt}")
    print(_c("2", "  按 Ctrl+C 停止"))

    def after_start():
        while not server.started:
            time.sleep(0.05)
        info_path.write_text(json.dumps({"port": port, "pid": os.getpid()}))
        if not args.no_open:
            webbrowser.open(url)

    threading.Thread(target=after_start, daemon=True).start()
    server.run()
    return 0


def cmd_index(args) -> int:
    from trigpoint.project import Project

    root = _resolve_root(args.path)
    project = Project(root, progress=_progress)
    try:
        t0 = time.time()
        project.codemap.refresh(force=True, progress=_progress)
        scan_seconds = time.time() - t0
        if args.calls:
            _progress("计算全部调用关系")
            t1 = time.time()
            project.codemap.analyze_files(f["path"] for f in project.codemap.files())
            calls_seconds = time.time() - t1
        _clear_progress()
        s = project.codemap.summary()
        if args.json:
            print(json.dumps(s, indent=2, ensure_ascii=False))
            return 0
        print(f"{root}: {_summary_line(s)}（{scan_seconds:.1f}s）")
        if args.calls:
            print(f"  调用边解析率 {_percent(s['coverage'])}（{calls_seconds:.1f}s）  "
                  + " · ".join(f"{LANGUAGE_LABEL.get(lang, lang)} {_percent(value)}"
                               for lang, value in _coverage_by_language(project.codemap.files()).items()))
        print(f"  地图文件 {project.codemap.store.path}")
        for warning in _warnings(s):
            print(f"  ! {warning}")
        for e in s["parse_errors"][1:]:
            print(f"  ! {e['file']}: {e['error']}")
        return 0
    finally:
        project.close()


def _coverage_by_language(files: list[dict]) -> dict[str, float | None]:
    from trigpoint.codemap.model import coverage
    sums: dict[str, list[int]] = {}
    for f in files:
        acc = sums.setdefault(f["language"], [0, 0, 0])
        acc[0] += f["resolved"]
        acc[1] += f["ambiguous"]
        acc[2] += f["unresolved"]
    return {lang: coverage(*acc) for lang, acc in sorted(sums.items())}


def cmd_set_key(args) -> int:
    key = getpass.getpass("Anthropic API key（输入不回显）: ").strip()
    if not key:
        print("未输入，已取消。")
        return 1
    cfg = config.load_config()
    cfg["anthropic_api_key"] = key
    config.save_config(cfg)
    print(f"已保存到 {config.home() / 'config.json'}（仅本用户可读）。环境变量 ANTHROPIC_API_KEY 优先。")
    return 0


def cmd_doctor(args) -> int:
    ok = _c("32", "✓")
    bad = _c("33", "!")
    print(f"Trigpoint {__version__}")
    print(f"  {ok} Python {sys.version.split()[0]}")
    from trigpoint.server import WEB_DIST
    built = (WEB_DIST / "index.html").exists()
    print(f"  {ok if built else bad} 前端{'已打包' if built else '未打包（源码安装需 npm run build）'}")
    print(f"  {ok if config.api_key() else bad} API key {'已配置' if config.api_key() else '未配置（trigpoint set-key）'}")
    print(f"    模型 {config.model()}")
    from trigpoint import runtime
    node = runtime.find_node()
    nv = ".".join(map(str, runtime.node_version(node) or ())) if node else ""
    print(f"  {ok if node else bad} Node.js {f'{nv} ({node})' if node else '未找到合适版本（开启问答时会自动下载便携版）'}")
    ts_ok = runtime.typescript_installed()
    print(f"  {ok if ts_ok else bad} TypeScript {runtime.typescript_version()} "
          f"{'已安装' if ts_ok else '未安装（第一次分析 TS/JS 仓库时自动安装）'}")
    pi_ok = runtime.pi_installed()
    print(f"  {ok if pi_ok else bad} pi {runtime.pi_version()} {'已安装' if pi_ok else '未安装（开启问答时自动安装，或运行 trigpoint setup-agent）'}")
    print(f"  {ok} 数据目录 {config.home()}")
    return 0


def cmd_setup_agent(args) -> int:
    from trigpoint.runtime import Runtime
    rt = Runtime()
    if rt.state == "ready":
        print(f"pi 已就绪（Node: {rt.node}）")
        return 0
    last = ""

    def watch():
        nonlocal last
        while rt.state in ("idle", "preparing"):
            if rt.detail != last:
                last = rt.detail
                print(f"  {last}")
            time.sleep(0.2)

    t = threading.Thread(target=watch, daemon=True)
    t.start()
    rt.prepare()
    t.join(1)
    if rt.state == "ready":
        print(f"pi 已就绪（Node: {rt.node}）")
        return 0
    print(f"失败：{rt.detail}")
    return 1


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="trigpoint",
        description="把当前仓库（Python / TypeScript / JavaScript）变成可交互、可缩放的代码地图。",
        epilog="子命令：index（只建地图）、set-key（保存 API key）、setup-agent（预装 Node.js + pi）、doctor（检查环境）",
    )
    p.add_argument("--version", action="version", version=f"trigpoint {__version__}")
    return p


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    cmd = argv.pop(0) if argv and argv[0] in SUBCOMMANDS else "serve"

    parser = build_parser()
    if cmd in ("serve", "index"):
        parser.add_argument("path", nargs="?", help="仓库目录，默认当前目录")
    if cmd == "serve":
        parser.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"端口（默认 {DEFAULT_PORT}，被占用就顺延）")
        parser.add_argument("--no-open", action="store_true", help="不自动打开浏览器")
        parser.add_argument("--reindex", action="store_true", help="忽略缓存，重建索引")
    if cmd == "index":
        parser.add_argument("--json", action="store_true", help="输出 JSON 摘要")
        parser.add_argument("--calls", action="store_true", help="同时计算全部调用关系（平时是打开某个包时才算）")
    args = parser.parse_args(argv)

    try:
        return {"serve": cmd_serve, "index": cmd_index, "set-key": cmd_set_key, "doctor": cmd_doctor,
                "setup-agent": cmd_setup_agent}[cmd](args)
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
