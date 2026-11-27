"""`trigpoint` command: index the current repo, start the local server and agent, open the map.

    trigpoint [PATH]          index + serve + open browser (the default)
    trigpoint index [PATH]    only (re)build the index and print a summary
    trigpoint set-key         store your Anthropic API key for the agent
    trigpoint doctor          check the environment
"""
from __future__ import annotations

import argparse
import getpass
import json
import os
import shutil
import socket
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

from trigpoint import __version__, config

DEFAULT_PORT = 7420
SUBCOMMANDS = {"index", "set-key", "doctor", "serve"}


# --------------------------------------------------------------------------- #
# terminal helpers
# --------------------------------------------------------------------------- #

def _c(code: str, text: str) -> str:
    if not sys.stdout.isatty() or os.environ.get("NO_COLOR"):
        return text
    return f"\033[{code}m{text}\033[0m"


def _progress(stage: str, i: int, n: int) -> None:
    if not sys.stdout.isatty():
        return
    label = "解析" if stage == "parse" else "解析调用"
    sys.stdout.write(f"\r  {label} {i}/{n}   ")
    sys.stdout.flush()
    if i == n:
        sys.stdout.write("\r" + " " * 40 + "\r")


def _summary_line(summary: dict) -> str:
    c = summary["counts"]
    n_sym = sum(v for k, v in c.items() if k != "module")
    cov = summary["coverage"]
    cov_txt = f"{cov * 100:.0f}%" if cov is not None else "—"
    return f"{c.get('module', 0)} 个模块 · {n_sym} 个符号 · 调用边解析率 {cov_txt}"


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


def _has_python(root: Path) -> bool:
    from trigpoint.indexer.python_ast import iter_python_files
    return next(iter_python_files(root), None) is not None


def cmd_serve(args) -> int:
    root = _resolve_root(args.path)
    url = _running_instance(root)
    if url:
        print(f"Trigpoint 已经在为 {root} 运行：{url}")
        if not args.no_open:
            webbrowser.open(url)
        return 0
    if not _has_python(root):
        print(f"trigpoint: {root} 下没有找到 .py 文件。MVP 目前只支持 Python 仓库。")
        return 1

    # Imported here so `trigpoint --help` stays instant.
    import uvicorn

    from trigpoint.server import Project, create_app

    print(f"{_c('1', 'Trigpoint')} {__version__} · {root}")
    t0 = time.time()
    project = Project(root)
    rebuilt = project.ensure_index(force=args.reindex, progress=_progress)
    took = f"（{time.time() - t0:.1f}s）" if rebuilt else "（缓存，未变化）"
    print(f"  索引   {_summary_line(project.store.summary())} {took}")

    port = _free_port(args.port)
    url = f"http://127.0.0.1:{port}"
    info_path = config.project_dir(root) / "server.json"
    app = create_app(project)
    # Runs on Ctrl+C and SIGTERM (uvicorn re-raises the signal after shutdown,
    # so a `finally` below would not run on SIGTERM).
    app.router.on_shutdown.append(lambda: info_path.unlink(missing_ok=True))
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port,
                                           log_level="warning", access_log=False))
    agent = project.agent.status()
    if not agent["has_key"]:
        agent_txt = _c("33", "未配置 API key，地图可用；问答需要先运行 trigpoint set-key 或设置 ANTHROPIC_API_KEY")
    elif not agent["consented"]:
        agent_txt = f"{agent['model']}（首次提问前会在页面里告知会发送哪些代码）"
    else:
        agent_txt = f"{agent['model']} 已就绪"
    print(f"  地图   {_c('36', url)}")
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
    from trigpoint.server import Project

    root = _resolve_root(args.path)
    project = Project(root)
    t0 = time.time()
    project.ensure_index(force=True, progress=_progress)
    s = project.store.summary()
    if args.json:
        print(json.dumps(s, indent=2, ensure_ascii=False))
    else:
        print(f"{root}: {_summary_line(s)}（{time.time() - t0:.1f}s）")
        print(f"  索引文件 {project.store.path}")
        for e in s["parse_errors"]:
            print(f"  ! {e['module']}: {e['parse_error']}")
    return 0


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
    node = shutil.which("node")
    print(f"  {ok if node else bad} Node.js {'可用' if node else '未找到'}（后续 scip-python 精确解析需要，当前可选）")
    print(f"  {ok} 数据目录 {config.home()}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="trigpoint",
        description="把当前 Python 仓库变成可交互、可缩放的代码地图。",
        epilog="子命令：index（只建索引）、set-key（保存 API key）、doctor（检查环境）",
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
    args = parser.parse_args(argv)

    try:
        return {"serve": cmd_serve, "index": cmd_index, "set-key": cmd_set_key, "doctor": cmd_doctor}[cmd](args)
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
