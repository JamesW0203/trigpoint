"""`trigpoint` command: index the current repo, start the local server and agent, open the map.

    trigpoint [PATH]          index + serve + open browser (the default)
    trigpoint index [PATH]    only (re)build the index and print a summary
    trigpoint set-key         save your Anthropic API key once (--clear forgets it)
    trigpoint setup-agent     download/install Node.js + pi now instead of on first use
    trigpoint precise [PATH]  turn on SCIP precise analysis and run it now
    trigpoint explain [PATH]  turn on AI explanations for this repo and run them now (--off turns them off)
    trigpoint doctor          check the environment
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
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path

from trigpoint import __version__, config

DEFAULT_PORT = 7420
SUBCOMMANDS = {"index", "set-key", "doctor", "serve", "setup-agent", "precise", "explain"}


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
    print(f"  索引   {_summary_line(project.store.summary())} {took}")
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

    from trigpoint import ai, precise
    if project.ai.enabled():
        project.start_ai()
        if project.ai.state == "running":
            print("  AI     正在后台补齐 AI 解释（只发送有变化的文件）")
        elif project.ai.state == "paused":
            print(_c("33", f"  AI     {project.ai.detail}：在页面里点“继续”再跑"))
        else:
            print(_c("33", f"  AI     已开启，但{project.ai.detail or '没有运行'}：模型登录好（或在页面里填 key）后会自动继续"))
    elif not ai.globally_off():
        print(_c("2", "  AI     未开启：在页面右上角开启 AI 解释，或运行 trigpoint explain"))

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
    elif not agent["has_key"]:
        agent_txt = _c("33", f"{name} 已就绪，还没有能用的模型登录：" + (
            agent["login_hint"] or "在页面“问答”里填一次 key 即可，之后自动保存"))
    elif agent["key_source"]:
        src = "环境变量" if agent["key_source"] == "env" else "已保存的 key"
        agent_txt = f"{name} · {agent['model']} 已就绪（{src} {agent['key_hint']}）"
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
        for e in s["parse_errors"]:
            print(f"  ! {e['module']}: {e['parse_error']}")
    return 0


def cmd_set_key(args) -> int:
    if args.clear:
        config.save_api_key(None)
        print("已删除保存的 key。")
        return 0
    raw = getpass.getpass("Anthropic API key（输入不回显）: ")
    if not raw.strip():
        print("未输入，已取消。")
        return 1
    try:
        key = config.check_api_key(raw)
    except ValueError as e:
        print(f"没有保存：{e}")
        return 1
    config.save_api_key(key)
    print(f"已保存到 {config.home() / 'config.json'}（仅本用户可读），以后启动都会自动使用，不用再输入。")
    if os.environ.get("ANTHROPIC_API_KEY"):
        print("注意：当前终端设置了 ANTHROPIC_API_KEY，它会优先于保存的 key。")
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


def _post(url: str) -> dict:
    # enable/continue re-index first, which can take a while on a big repo that changed
    req = urllib.request.Request(url, data=b"{}", method="POST",
                                 headers={"X-Trigpoint": "1", "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=300) as r:
        return json.loads(r.read())


def _get(url: str) -> dict:
    with urllib.request.urlopen(url, timeout=300) as r:
        return json.loads(r.read())


def _confirm_send(ai_mod, root: Path, st: dict, yes: bool) -> bool:
    """Say what a run covers, costs and sends; in a terminal, ask (``--yes`` skips).
    Off a terminal, running ``trigpoint explain`` is itself the consent."""
    p = st["pending"]
    est = f"，预计约 ${p['est_usd']:.2f}" if p.get("est_usd") is not None else ""
    print(f"{root}: 需要解释 {p['modules']} 个模块、{p['groups']} 个目录{est}"
          f"（模型 {st['model']}" + (f"，本次预算 ${ai_mod.budget():g}" if ai_mod.budget() is not None else "") + "）")
    if ai_mod.budget() is not None and not st.get("priced", True):
        print("  不知道这个模型的价格：预算按 agent 报告的花费算，报告不了的按已知最贵的模型折算，"
              "包月套餐（coding plan）会比实际偏高。")
    print(st.get("what_is_sent") or ai_mod.WHAT_IS_SENT.format(backend="agent 后端", model=st.get("model") or "?"))
    if p["modules"] == 0 and p["groups"] == 0 or yes or not sys.stdin.isatty():
        return True
    try:
        ans = input("开始吗？[Y/n] ").strip().lower()
    except EOFError:
        ans = "n"
    if ans in ("", "y", "yes", "是"):
        return True
    print("已取消，没有发送任何内容。")
    return False


def cmd_explain(args) -> int:
    """Turn AI explanations on for this repo and fill the cache now (or turn them off)."""
    from trigpoint import ai, precise
    from trigpoint.server import Project

    root = _resolve_root(args.path)
    if args.off:
        ai.set_enabled(root, False)
        url = _running_instance(root)
        try:
            if not url:
                raise OSError
            _post(f"{url}/api/ai/disable")  # the open map clears itself
        except Exception:
            Project(root).ai.refresh()
        print(f"{root}: 已关闭 AI 解释（缓存保留，重新开启不会再花钱）。")
        return 0
    if ai.globally_off():
        print("trigpoint: 环境变量 TRIGPOINT_AI=0 关闭了 AI 解释。")
        return 1
    url = _running_instance(root)
    if url:
        # one process per repo: let the open map do the run, so the two don't race on the cache
        try:
            if not _confirm_send(ai, root, _get(f"{url}/api/ai/plan"), args.yes):
                return 1
            st = _post(f"{url}/api/ai/enable")
        except Exception as e:
            print(f"trigpoint: 连接正在运行的 Trigpoint（{url}）失败：{e}")
            return 1
        print(f"Trigpoint 已经在为 {root} 运行：AI 解释已开启，进度在页面右上角（{url}）。"
              f"当前状态：{st.get('detail') or st.get('state')}")
        return 0
    project = Project(root)
    backend = project.agent.backend
    if not backend.ready():
        rt = getattr(backend, "runtime", None)
        if rt is None:
            print(f"trigpoint: {backend.runtime_snapshot().get('detail')}")
            return 1
        print("准备 agent 运行环境（Node.js + pi，只需一次）…")
        rt.prepare()
        if not backend.ready():
            print(f"trigpoint: agent 运行环境不可用：{rt.detail}")
            return 1
    if not backend.has_credentials():
        print(f"trigpoint: {backend.label} 没有能用的模型登录。"
              + (backend.login_hint().replace("在这里填", "运行 trigpoint set-key 填")
                 or "先登录 Claude Code，或运行 trigpoint set-key"))
        return 1
    project.ensure_index(progress=_progress)
    if precise.enabled() and not project.store.precise_info():
        # SCIP settles most ambiguous call sites for free; only ask the model about what is left
        print("先跑精确解析（SCIP），省掉能确定的调用点…")
        if project.precise.run(asked=False) is None:  # never runs a CMake configure unasked
            print(f"  精确解析失败，继续：{project.precise.detail}")
    project.ai.refresh(estimate=True)
    if not _confirm_send(ai, root, project.ai.status(), args.yes):
        return 1
    p = project.ai.pending
    if p["modules"] == 0 and p["groups"] == 0:
        ai.set_enabled(root, True)
        project.ai.refresh()
        print("全部命中缓存，不需要调用模型。")
        return 0
    ai.set_enabled(root, True)
    last = ""

    def watch():
        nonlocal last
        while project.ai.state == "running":
            if project.ai.detail and project.ai.detail != last:
                last = project.ai.detail
                if sys.stdout.isatty():
                    sys.stdout.write(f"\r  {last}    ")
                    sys.stdout.flush()
            time.sleep(0.2)

    project.ai.state = "running"
    t = threading.Thread(target=watch, daemon=True)
    t.start()
    rec = project.ai.run()
    t.join(1)
    if sys.stdout.isatty():
        print()
    for err in project.ai.errors[-5:]:
        print(f"  ! {err}")
    if rec is None or project.ai.state == "error":
        print(f"trigpoint: AI 解释失败：{project.ai.detail}")
        return 1
    cost = f"${rec['cost_usd']:.3f}" if rec["cost_usd"] is not None else "（未知模型，无法估价）"
    s = project.store.summary()["ai"]
    print(f"完成：{rec['modules']} 个模块、{rec['groups']} 个目录，{rec['calls']} 次调用，"
          f"输入 {rec['input_tokens']} / 输出 {rec['output_tokens']} tokens，花费约 {cost}，{rec['seconds']}s")
    cov = f"{s['coverage'] * 100:.0f}%" if s["coverage"] is not None else "—"
    print(f"  AI 推断：{s['picked']} 个调用点选定了候选，{s['links']} 条隐藏依赖；算上 AI 推断后解析率 {cov}")
    if project.ai.state == "paused":
        print(f"  {project.ai.detail}；再运行一次 trigpoint explain 继续。")
    return 0


def cmd_doctor(args) -> int:
    ok = _c("32", "✓")
    bad = _c("33", "!")
    print(f"Trigpoint {__version__}")
    print(f"  {ok} Python {sys.version.split()[0]}")
    from trigpoint.server import WEB_DIST
    built = (WEB_DIST / "index.html").exists()
    print(f"  {ok if built else bad} 前端{'已打包' if built else '未打包（源码安装需 npm run build）'}")
    src = {"env": "来自环境变量 ANTHROPIC_API_KEY", "saved": f"已保存在 {config.home() / 'config.json'}"}
    ks = config.key_source()
    print(f"  {ok} Anthropic key {f'{config.key_hint()}，{src[ks]}' if ks else '未配置（可选：pi / Claude Code 用自己的登录时不需要）'}")
    from trigpoint import backends
    try:
        b = backends.make()
        b_ok = b.ready()
        detail = b.runtime_snapshot().get("detail") or ""
        print(f"  {ok if b_ok or b.name == 'pi' else bad} agent 后端 {b.label}（TRIGPOINT_AGENT 可改：{'、'.join(backends.NAMES)}）"
              f"，模型 {b.model()}{'' if b_ok or b.name == 'pi' else '：' + detail}")
        if b_ok and not b.has_credentials():
            print(f"  {bad} " + (b.login_hint().replace("在这里填", "运行 trigpoint set-key 填")
                                 or f"{b.label} 还没有登录"))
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
        epilog="子命令：index（只建索引）、set-key（保存 API key）、setup-agent（预装 Node.js + pi）、doctor（检查环境）",
    )
    p.add_argument("--version", action="version", version=f"trigpoint {__version__}")
    return p


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    cmd = argv.pop(0) if argv and argv[0] in SUBCOMMANDS else "serve"

    parser = build_parser()
    if cmd in ("serve", "index", "precise", "explain"):
        parser.add_argument("path", nargs="?", help="仓库目录，默认当前目录")
    if cmd == "serve":
        parser.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"端口（默认 {DEFAULT_PORT}，被占用就顺延）")
        parser.add_argument("--no-open", action="store_true", help="不自动打开浏览器")
        parser.add_argument("--reindex", action="store_true", help="忽略缓存，重建索引")
    if cmd == "set-key":
        parser.add_argument("--clear", action="store_true", help="删除已保存的 key")
    if cmd == "index":
        parser.add_argument("--json", action="store_true", help="输出 JSON 摘要")
    if cmd == "explain":
        parser.add_argument("--off", action="store_true", help="在这个仓库关闭 AI 解释")
        parser.add_argument("--yes", "-y", action="store_true", help="不确认，直接开始")
    args = parser.parse_args(argv)

    from trigpoint.backends import BackendUnavailable
    try:
        return {"serve": cmd_serve, "index": cmd_index, "set-key": cmd_set_key, "doctor": cmd_doctor,
                "setup-agent": cmd_setup_agent, "precise": cmd_precise, "explain": cmd_explain}[cmd](args)
    except KeyboardInterrupt:
        return 130
    except BackendUnavailable as e:  # e.g. TRIGPOINT_AGENT names a backend we don't have
        print(f"trigpoint: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
