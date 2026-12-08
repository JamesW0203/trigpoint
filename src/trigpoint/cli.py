"""`trigpoint` command: index the current repo, start the local server and agent, open the map.

    trigpoint [PATH]          index + serve + open browser (the default)
    trigpoint index [PATH]    only (re)build the index and print a summary
    trigpoint setup-agent     download/install Node.js + pi now instead of on first use
    trigpoint precise [PATH]  turn on SCIP precise analysis and run it now
    trigpoint doctor          check the environment
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path

from trigpoint import __version__, config

DEFAULT_PORT = 7420
SUBCOMMANDS = {"index", "doctor", "serve", "setup-agent", "precise"}
NO_PACKAGE_WARNING = (
    "没有找到 Python package：根目录和子目录里都没有 __init__.py。"
    "每个 .py 文件都会被当成独立的顶层模块，目录之间的 import 可能解析不出来。"
)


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
    from trigpoint.indexer.discover import LANG_LABEL

    langs = summary.get("languages") or []
    lang_txt = ""
    if len(langs) > 1:
        parts = []
        for lg in langs:
            c_ = lg["coverage"]
            parts.append(f"{LANG_LABEL.get(lg['lang'], lg['lang'])} {lg['modules']} 个文件"
                         f"（{c_ * 100:.0f}%）" if c_ is not None else
                         f"{LANG_LABEL.get(lg['lang'], lg['lang'])} {lg['modules']} 个文件")
        lang_txt = " · " + "，".join(parts)
    return f"{c.get('module', 0)} 个模块 · {n_sym} 个符号 · 调用边解析率 {cov_txt}{lang_txt}"


# --------------------------------------------------------------------------- #
# single instance per repository
# --------------------------------------------------------------------------- #

def _alive(pid) -> bool:
    """Whether the process that wrote server.json still runs (POSIX; elsewhere: don't know, so no)."""
    if os.name != "posix" or not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # exists, someone else's
    except OSError:
        return False
    return True


def _running_instance(root: Path) -> str | None:
    """URL of a Trigpoint already serving this repo, if any."""
    info_path = config.project_dir(root) / "server.json"
    try:
        info = json.loads(info_path.read_text())
    except (OSError, ValueError):
        return None
    url = f"http://127.0.0.1:{info['port']}"
    try:
        with urllib.request.urlopen(f"{url}/api/status", timeout=3) as r:
            status = json.loads(r.read())
        if status.get("root") == str(root):
            return url
    except TimeoutError:
        if _alive(info.get("pid")):
            return url  # it is there but busy: a second server on the same index would be worse
    except urllib.error.URLError as e:
        if isinstance(e.reason, TimeoutError) and _alive(info.get("pid")):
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


def _has_source(root: Path) -> bool:
    from trigpoint.indexer.discover import iter_source_files
    return next(iter_source_files(root), None) is not None


def cmd_serve(args) -> int:
    root = _resolve_root(args.path)
    url = _running_instance(root)
    if url:
        print(f"Trigpoint 已经在为 {root} 运行：{url}")
        if not args.no_open:
            webbrowser.open(url)
        return 0
    if not _has_source(root):
        print(f"trigpoint: {root} 下没有找到支持的源文件。目前支持 Python、JavaScript、TypeScript、C、C++。")
        return 1

    # Imported here so `trigpoint --help` stays instant.
    import uvicorn

    from trigpoint.server import Project, create_app

    print(f"{_c('1', 'Trigpoint')} {__version__} · {root}")
    t0 = time.time()
    project = Project(root)
    rebuilt = project.ensure_index(force=args.reindex, progress=_progress)
    took = f"（{time.time() - t0:.1f}s）" if rebuilt else "（缓存，未变化）"
    summary = project.store.summary()
    print(f"  索引   {_summary_line(summary)} {took}")
    if summary["python_without_packages"]:
        print(_c("33", f"  ! {NO_PACKAGE_WARNING}"))
    from trigpoint import precise
    if precise.enabled():
        project.start_precise()
        info = project.store.precise_info()
        if project.precise.state == "done" and info:
            print(f"  精确   已用 {'、'.join(info.get('indexers') or []) or 'SCIP'} 精确解析（缓存）")
        else:
            print("  精确   正在后台用 SCIP 精确解析，完成后地图自动更新")
    else:
        print(_c("2", "  精确   未开启：在页面右上角开启，或运行 trigpoint precise"))

    from trigpoint import ai
    if not ai.globally_off():
        print(_c("2", "  AI     按需：在地图上选中或点开模块、目录时才让 agent 解释它，结果按文件内容缓存"))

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
    name = agent["backend_label"]
    if not agent["consented"]:
        agent_txt = f"{name} · {agent['model']}（在页面“问答”里开启，首次会说明发送什么）"
    elif rt == "preparing":
        agent_txt = f"{name} · {agent['model']}（正在后台准备 Node.js 和 pi）"
    elif rt == "error":
        fix = "（trigpoint setup-agent 重试）" if agent["backend"] == "pi" else ""
        agent_txt = _c("33", f"{name} 不可用：{agent['runtime']['detail']}{fix}")
    elif not agent["logged_in"]:
        agent_txt = _c("33", f"{name} 已就绪，还没有能用的模型登录：" + (agent["login_hint"] or f"先登录 {name}"))
    else:
        agent_txt = f"{name} · {agent['model']} 已就绪（用 {name} 自己的登录）"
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
        if s["python_without_packages"]:
            print(f"  ! {NO_PACKAGE_WARNING}")
        for e in s["parse_errors"]:
            print(f"  ! {e['module']}: {e['parse_error']}")
    return 0


def cmd_precise(args) -> int:
    """Turn on the SCIP pass, install the indexers if needed, and run it now."""
    from trigpoint import precise
    from trigpoint.server import Project

    root = _resolve_root(args.path)
    project = Project(root)
    project.ensure_index(progress=_progress)
    before = project.store.summary()
    precise.set_enabled(True)
    print(f"{root}: 规则解析 {_summary_line(before)}")
    last = ""

    def watch():
        nonlocal last
        while project.precise.state in ("idle", "installing", "running"):
            if project.precise.detail and project.precise.detail != last:
                last = project.precise.detail
                print(f"  {last}")
            time.sleep(0.2)

    project.precise.state = "running"
    t = threading.Thread(target=watch, daemon=True)
    t.start()
    result = project.precise.run()
    t.join(1)
    if result is None:
        print(f"trigpoint: 精确解析失败：{project.precise.detail}")
        return 1
    for name, err in (result.get("errors") or {}).items():
        print(f"  ! {name}: {err}")
    if c := result.get("clang"):
        src = {"existing": "仓库里现有的", "cmake": "CMake 配置生成的"}.get(c["compdb"], c["compdb"])
        failed = f"，其中 {c['failed_units']} 个分析失败" if c.get("failed_units") else ""
        print(f"  scip-clang：{c['units']} 个编译单元（compile_commands.json 是{src}）{failed}")
    print(f"{root}: 精确解析 {_summary_line(project.store.summary())}（{result['seconds']}s，"
          f"{result['upgraded']} 个调用点升级为已解析，{result['to_external']} 个确认是外部调用）")
    print("以后每次启动 trigpoint 都会在后台自动精确解析。")
    return 0


def cmd_doctor(args) -> int:
    ok = _c("32", "✓")
    bad = _c("33", "!")
    print(f"Trigpoint {__version__}")
    print(f"  {ok} Python {sys.version.split()[0]}")
    from trigpoint.server import WEB_DIST
    built = (WEB_DIST / "index.html").exists()
    print(f"  {ok if built else bad} 前端{'已打包' if built else '未打包（源码安装需 npm run build）'}")
    from trigpoint import backends
    try:
        b = backends.make()
        b_ok = b.ready()
        detail = b.runtime_snapshot().get("detail") or ""
        print(f"  {ok if b_ok or b.name == 'pi' else bad} agent 后端 {b.label}（TRIGPOINT_AGENT 可改：{'、'.join(backends.NAMES)}）"
              f"，模型 {b.model()}{'' if b_ok or b.name == 'pi' else '：' + detail}")
        if b_ok and not b.has_credentials():
            print(f"  {bad} " + (b.login_hint() or f"{b.label} 还没有登录"))
    except backends.BackendUnavailable as e:
        print(f"  {bad} agent 后端：{e}")
    from trigpoint import runtime
    local, info = runtime.local_pi()
    if local:
        print(f"  {ok} pi {info}（本机 {local}，用它自己的配置和登录）")
    else:
        if info:
            print(f"  {bad} {info}")
        node = runtime.find_node()
        nv = ".".join(map(str, runtime.node_version(node) or ())) if node else ""
        pi_ok = runtime.pi_installed()
        print(f"  {ok if pi_ok else bad} 本机没有 pi，用内置的 pi {runtime.pi_version()}："
              f"{'已安装' if pi_ok else '未安装（开启问答时自动安装，或运行 trigpoint setup-agent；也可以 brew install pi-coding-agent）'}")
        print(f"  {ok if node else bad} Node.js {f'{nv} ({node})' if node else '未找到合适版本（内置 pi 需要；brew install node，或开启问答时自动下载便携版）'}")
    from trigpoint import precise
    p_ok = precise.installed()
    print(f"  {ok if p_ok else bad} SCIP 索引器 {'已安装' if p_ok else '未安装（trigpoint precise 或页面上开启精确解析时自动安装）'}"
          f"，精确解析{'已开启' if precise.enabled() else '未开启'}")
    from trigpoint.precise import clang
    if clang.installed():
        print(f"  {ok} scip-clang {clang.VERSION} 已安装")
    elif clang.asset():
        print(f"  {bad} scip-clang {clang.VERSION} 未安装（C/C++ 仓库开启精确解析时自动下载，约 {clang.asset()[2]} MB）")
    else:
        print(f"  {bad} scip-clang 没有这个平台的版本，C/C++ 只用规则解析")
    print(f"  {ok} 数据目录 {config.home()}")
    return 0


def cmd_setup_agent(args) -> int:
    from trigpoint.runtime import Runtime
    rt = Runtime()
    if rt.local:
        print(f"用本机的 pi {rt.local_version}（{rt.local}），不需要安装")
        return 0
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
        description="把当前 Python 仓库变成可交互、可缩放的代码地图。",
        epilog="子命令：index（只建索引）、precise（精确解析）、setup-agent（预装 Node.js + pi）、doctor（检查环境）",
    )
    p.add_argument("--version", action="version", version=f"trigpoint {__version__}")
    return p


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    cmd = argv.pop(0) if argv and argv[0] in SUBCOMMANDS else "serve"

    parser = build_parser()
    if cmd in ("serve", "index", "precise"):
        parser.add_argument("path", nargs="?", help="仓库目录，默认当前目录")
    if cmd == "serve":
        parser.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"端口（默认 {DEFAULT_PORT}，被占用就顺延）")
        parser.add_argument("--no-open", action="store_true", help="不自动打开浏览器")
        parser.add_argument("--reindex", action="store_true", help="忽略缓存，重建索引")
    if cmd == "index":
        parser.add_argument("--json", action="store_true", help="输出 JSON 摘要")
    args = parser.parse_args(argv)

    from trigpoint.backends import BackendUnavailable
    try:
        return {"serve": cmd_serve, "index": cmd_index, "doctor": cmd_doctor,
                "setup-agent": cmd_setup_agent, "precise": cmd_precise}[cmd](args)
    except KeyboardInterrupt:
        return 130
    except BackendUnavailable as e:  # e.g. TRIGPOINT_AGENT names a backend we don't have
        print(f"trigpoint: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
