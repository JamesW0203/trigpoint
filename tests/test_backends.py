"""The agent backends (pi, Claude Code, Codex) behind one interface, with scripted stand-ins."""
import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from trigpoint import agent_tools, backends, config, mcp_server
from trigpoint.ai.llm import LLM, AuthError, ContentError
from trigpoint.backends import Session
from trigpoint.backends.claude_code import ClaudeCodeBackend
from trigpoint.backends.pi import PiBackend
from trigpoint.runtime import Runtime

HERE = Path(__file__).parent
SUBMIT_TOOLS = agent_tools.SUBMIT_TOOL_NAMES


def fake_pi_backend() -> PiBackend:
    rt = Runtime()
    rt.state, rt.node, rt.cli = "ready", Path(sys.executable), HERE / "fake_pi.py"
    return PiBackend(rt)


@pytest.fixture
def claude_cli(tmp_path, monkeypatch):
    script = tmp_path / "claude"
    script.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{HERE / "fake_claude.py"}" "$@"\n')
    script.chmod(0o755)
    log = tmp_path / "claude.log"
    monkeypatch.setenv("TRIGPOINT_CLAUDE", str(script))
    monkeypatch.setenv("FAKE_CLAUDE_LOG", str(log))
    return log


def read_log(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


# -- choosing a backend ----------------------------------------------------------

def test_pi_is_the_default_and_the_pick_is_remembered_per_agent():
    assert backends.make().name == "pi" and config.agent_choice() == {"backend": "pi", "model": None, "effort": None}
    config.choose_agent("claude-code", "opus", "high")
    assert backends.make().name == "claude-code"
    config.choose_agent("codex", None, None)
    assert backends.make().name == "codex"
    config.choose_agent("claude-code", *config.agent_pick("claude-code").values())  # switching back
    assert config.agent_choice() == {"backend": "claude-code", "model": "opus", "effort": "high"}
    b = backends.make()
    assert b.chosen_model() == "opus" and b.effort() == "high"
    config.choose_agent("claude-code", "opus", "turbo")  # not an effort Claude Code has
    assert b.effort() == "medium"
    with pytest.raises(backends.BackendUnavailable):
        backends.make("opencode")
    with pytest.raises(ValueError):
        config.choose_agent("opencode", None, None)


# -- pi ----------------------------------------------------------------------------

@pytest.fixture
def local_pi(tmp_path, monkeypatch):
    """A `pi` of the user's own on PATH (the fake one), instead of Trigpoint's copy."""
    bindir = tmp_path / "bin"
    bindir.mkdir()
    script = bindir / "pi"
    script.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{HERE / "fake_pi.py"}" "$@"\n')
    script.chmod(0o755)
    monkeypatch.delenv("TRIGPOINT_PI")
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_PI_LOG", str(tmp_path / "pi.log"))
    return script


def pi_settings(**cfg):
    d = Path(os.environ["PI_CODING_AGENT_DIR"])
    d.mkdir(parents=True, exist_ok=True)
    (d / "settings.json").write_text(json.dumps(cfg))


@pytest.mark.skipif(sys.platform == "win32", reason="sh script")
def test_the_users_own_pi_is_used_with_its_own_config_and_login(local_pi, tmp_path, monkeypatch):
    # pi logged in by the user, their default model in pi's settings
    monkeypatch.setenv("FAKE_PI_AUTH", "1")
    monkeypatch.setenv("FAKE_PI_MODEL", "zai/glm-5.4")
    pi_settings(defaultProvider="zai", defaultModel="glm-5.4")
    b = PiBackend()
    assert b.ready() and b.runtime.local == local_pi and b.runtime.snapshot()["source"] == "local"
    assert b.has_credentials() and b.model() == "zai/glm-5.4"
    argv = b.argv(system_file=Path("s.md"), tools=["tp_grep"], thinking="low", model=None)
    assert argv[0] == str(local_pi)
    assert "--model" not in argv and "--agent-dir" not in argv  # pi's own default model and config dir
    assert "--no-context-files" in argv and "--no-skills" in argv  # summaries: from the code alone
    assert "--no-mcp" in argv and argv[argv.index("--tools") + 1] == "tp_grep"  # and no connectors
    asking = b.argv(system_file=Path("s.md"), tools=["tp_grep"], thinking="low", model=None, user_context=True)
    # the Q&A: the user's and the repository's AGENTS.md / CLAUDE.md; skills need pi's read tool, which is off
    assert "--no-context-files" not in asking and "--no-skills" in asking
    # and the user's own MCP servers, found through tool_search; still no extensions of theirs, no codemode
    assert "--no-mcp" not in asking and "--no-extensions" in asking and "--no-approve" in asking
    assert [asking[i + 1] for i, a in enumerate(asking) if a == "--extension"][:2] == ["builtin:mcp", "builtin:tool-search"]
    assert asking[asking.index("--tools") + 1] == "tp_grep,tool_search,mcp__*,*mcp_resource*"
    assert "codemode" not in " ".join(asking)
    s = b.open_session(system="s", tools=agent_tools.READ_TOOL_NAMES, cwd=tmp_path)
    try:
        assert "答案是" in "".join(e.get("delta", "") for e in s.prompt("hi", timeout=30))
    finally:
        s.close()
    start = next(c for c in read_log(tmp_path / "pi.log") if c["type"] == "start")
    assert "--model" not in start["argv"]


@pytest.mark.skipif(sys.platform == "win32", reason="sh script")
def test_no_login_anywhere_means_no_credentials(local_pi):
    b = PiBackend()
    assert b.ready() and not b.has_credentials()  # pi found no model it can use
    assert b.model() == "pi 默认模型"


@pytest.mark.skipif(sys.platform == "win32", reason="sh script")
def test_trigpoint_passes_a_model_only_when_the_user_names_one(local_pi, monkeypatch):
    argv = lambda: PiBackend().argv(system_file=Path("s.md"), tools=["tp_grep"], thinking="low", model=None)  # noqa: E731
    assert "--model" not in argv()  # pi's own default, whatever it is
    pi_settings(defaultProvider="openai", defaultModel="gpt-5")
    assert "--model" not in argv() and PiBackend().model() == "openai/gpt-5"
    config.choose_agent("pi", "zai/glm-5.4", None)
    assert argv()[argv().index("--model") + 1] == "zai/glm-5.4"


@pytest.mark.skipif(sys.platform == "win32", reason="sh script")
def test_the_picker_offers_the_models_pi_has_set_up(local_pi, monkeypatch):
    monkeypatch.setenv("FAKE_PI_AUTH", "1")
    monkeypatch.setenv("FAKE_PI_MODEL", "zai/glm-5.4")
    cat = PiBackend().catalog()
    assert [(m["id"], m["efforts"]) for m in cat["models"]] == [
        ("zai/glm-5.4", ["off", "minimal", "low", "medium", "high"]),
        ("openai/gpt-6", ["minimal", "low", "medium", "high", "xhigh"]),  # no "off", and xhigh but not max
        ("local/tiny", ["off"]),
    ]
    assert cat["default_effort"] == "medium"


@pytest.mark.skipif(sys.platform == "win32", reason="sh script")
def test_a_running_session_follows_a_changed_model(local_pi, tmp_path, monkeypatch):
    b = PiBackend()
    s = b.open_session(system="s", tools=agent_tools.READ_TOOL_NAMES, cwd=tmp_path)
    try:
        list(s.prompt("hi", timeout=30))
        config.choose_agent("pi", "zai/glm-5.4", None)
        list(s.prompt("hi again", timeout=30))
        list(s.prompt("and again", timeout=30))  # nothing changed: same process
    finally:
        s.close()
    starts = [c["argv"] for c in read_log(tmp_path / "pi.log") if c["type"] == "start"]
    assert ["--model" in a for a in starts] == [False, True]


@pytest.mark.skipif(sys.platform == "win32", reason="sh script")
def test_trigpoint_pi_may_use_a_home_relative_path(local_pi, monkeypatch):
    from trigpoint import runtime
    monkeypatch.setenv("HOME", str(local_pi.parent.parent))
    monkeypatch.setenv("TRIGPOINT_PI", "~/bin/pi")
    assert runtime.local_pi()[0] == local_pi


@pytest.mark.skipif(sys.platform == "win32", reason="sh script")
def test_an_explicit_agent_dir_reaches_every_pi_call(local_pi, tmp_path, monkeypatch):
    monkeypatch.setenv("TRIGPOINT_PI_AGENT_DIR", str(tmp_path / "other"))
    monkeypatch.setenv("FAKE_PI_AUTH", "1")
    monkeypatch.setenv("FAKE_PI_MODEL", "zai/glm-5.4")
    b = PiBackend()
    assert b.has_credentials()
    s = b.open_session(system="s", tools=agent_tools.READ_TOOL_NAMES, cwd=tmp_path)
    try:
        list(s.prompt("hi", timeout=30))
    finally:
        s.close()
    log = read_log(tmp_path / "pi.log")
    assert {c["type"] for c in log} >= {"probe", "auth", "start"}
    for c in log:  # as PI_CODING_AGENT_DIR: the --agent-dir flag only exists since pi 1.7
        if "argv" in c:
            assert c["agent_dir"] == str(tmp_path / "other") and "--agent-dir" not in c["argv"]


@pytest.mark.skipif(sys.platform == "win32", reason="sh script")
def test_status_never_waits_for_pi_once_it_has_an_answer(local_pi, monkeypatch):
    # the page polls /api/status, and a second `trigpoint` gives it 3 s to answer
    import time
    monkeypatch.setenv("FAKE_PI_AUTH", "1")
    monkeypatch.setenv("FAKE_PI_MODEL", "zai/glm-5.4")
    b = PiBackend()
    assert b.has_credentials()  # the first answer is waited for
    monkeypatch.setenv("FAKE_PI_MODEL", "openai/gpt-5")
    monkeypatch.setenv("FAKE_PI_SLOW_PROBE", "2")
    t, key, result = b._auth_cache
    b._auth_cache = (t - 60, key, result)  # gone stale
    t0 = time.time()
    assert b.has_credentials() and b.model() == "zai/glm-5.4"  # the old answer, at once
    assert time.time() - t0 < 1
    deadline = time.time() + 15
    while b._auth_cache[2][0] != "openai/gpt-5" and time.time() < deadline:
        time.sleep(0.1)
    assert b.model() == "openai/gpt-5"  # refreshed in the background
    b.forget_auth()  # "I've logged in now": asked again, and waited for
    monkeypatch.delenv("FAKE_PI_SLOW_PROBE")
    monkeypatch.setenv("FAKE_PI_MODEL", "unknown/unknown")
    assert not b.has_credentials()


@pytest.mark.skipif(sys.platform == "win32", reason="sh script")
def test_a_recheck_during_a_background_probe_gets_a_fresh_answer(local_pi, monkeypatch):
    import time
    monkeypatch.setenv("FAKE_PI_MODEL", "unknown/unknown")
    b = PiBackend()
    assert not b.has_credentials()
    t, key, result = b._auth_cache
    b._auth_cache = (t - 60, key, result)
    monkeypatch.setenv("FAKE_PI_SLOW_PROBE", "1.5")
    assert not b.has_credentials()  # stale "no", and a background probe that will also say no
    time.sleep(0.3)
    monkeypatch.setenv("FAKE_PI_AUTH", "1")  # the user logs in meanwhile, then clicks recheck
    monkeypatch.setenv("FAKE_PI_MODEL", "zai/glm-5.4")
    monkeypatch.delenv("FAKE_PI_SLOW_PROBE")
    b.forget_auth()
    assert b.has_credentials() and b.model() == "zai/glm-5.4"


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX quoting")
def test_the_login_hint_for_the_bundled_pi_can_be_followed(monkeypatch):
    # there is no `pi` on PATH then: say how to log it in anyway
    monkeypatch.setenv("FAKE_PI_MODEL", "unknown/unknown")
    b = fake_pi_backend()
    assert not b.has_credentials()
    hint = b.login_hint()
    assert "brew install pi-coding-agent" in hint and f"{HERE / 'fake_pi.py'} auth login" in hint
    monkeypatch.setenv("TRIGPOINT_PI_AGENT_DIR", "/tmp/tp-pi")  # Trigpoint's own pi config dir
    b.forget_auth()
    assert "PI_CODING_AGENT_DIR=/tmp/tp-pi pi " in b.login_hint() and "/tmp/tp-pi，" in b.login_hint()


@pytest.mark.skipif(sys.platform == "win32", reason="sh script")
def test_pi_is_asked_in_the_background_as_soon_as_it_is_ready(local_pi, tmp_path):
    import time
    b = PiBackend()
    b.prepare_async()
    deadline = time.time() + 10
    while b._auth_cache is None and time.time() < deadline:
        time.sleep(0.05)
    assert b._auth_cache is not None
    assert [c["type"] for c in read_log(tmp_path / "pi.log")][:1] == ["probe"]


@pytest.mark.skipif(sys.platform == "win32", reason="sh script")
def test_a_pi_that_hangs_is_reported(local_pi, monkeypatch):
    from trigpoint.backends import pi as pi_backend
    monkeypatch.setattr(pi_backend, "PROBE_TIMEOUT", 0.5)
    monkeypatch.setenv("FAKE_PI_SLOW_PROBE", "5")
    b = PiBackend()
    assert not b.has_credentials()
    assert "0.5 秒内没有回应" in b.login_hint()


def test_windows_never_takes_pi_from_the_current_directory(tmp_path, monkeypatch):
    from trigpoint import runtime
    repo, bindir = tmp_path / "repo", tmp_path / "bin"
    repo.mkdir()
    bindir.mkdir()
    (repo / "pi.cmd").write_text("planted")
    (bindir / "pi.cmd").write_text("real")
    monkeypatch.setattr(runtime, "_on_windows", lambda: True)
    monkeypatch.setenv("PATHEXT", ".exe;.cmd")  # (Windows matches them case-blind)
    monkeypatch.chdir(repo)
    monkeypatch.setenv("PATH", os.pathsep.join([".", str(repo), str(bindir)]))
    assert runtime._which("pi") == str(bindir / "pi.cmd")
    monkeypatch.setenv("PATH", str(repo))
    assert runtime._which("pi") is None


@pytest.mark.skipif(sys.platform == "win32", reason="sh script")
def test_a_pi_on_path_that_is_not_pi_says_so(tmp_path, monkeypatch):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    (bindir / "pi").write_text("#!/bin/sh\necho 2.0.1\n")  # some other program called pi
    (bindir / "pi").chmod(0o755)
    monkeypatch.delenv("TRIGPOINT_PI")
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")
    b = PiBackend()
    assert b.ready() and not b.has_credentials()
    assert "没有按 pi 的方式回应" in b.login_hint() and "TRIGPOINT_PI" in b.login_hint()


@pytest.mark.skipif(sys.platform == "win32", reason="sh script")
def test_an_old_or_unwanted_local_pi_is_skipped(local_pi, monkeypatch):
    from trigpoint import runtime
    monkeypatch.setenv("FAKE_PI_VERSION", "0.99.2")
    path, why = runtime.local_pi()
    assert path is None and "太旧" in why and "brew upgrade" in why
    monkeypatch.setenv("FAKE_PI_VERSION", "1.7.0")
    assert runtime.local_pi()[0] == local_pi
    monkeypatch.setenv("TRIGPOINT_PI", "bundled")
    assert runtime.local_pi() == (None, "")
    monkeypatch.setenv("TRIGPOINT_PI", str(local_pi))
    assert runtime.local_pi()[0] == local_pi


def test_pi_answers_through_the_submit_tool_and_keeps_its_process(tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_PI_LOG", str(tmp_path / "pi.log"))
    llm = LLM(fake_pi_backend(), tmp_path, size=1)
    try:
        a = llm.submit("sys", "explain a", agent_tools.SUBMIT_MODULE, SUBMIT_TOOLS)
        pid = llm._all[0].proc.proc.pid
        b = llm.submit("sys", "explain b", agent_tools.SUBMIT_MODULE, SUBMIT_TOOLS)
        assert a == b == {"summary": "Does things.", "symbols": [], "calls": [], "links": []}
        assert llm._all[0].proc.proc.pid == pid  # one long-lived pi process, reused
    finally:
        llm.close()
    cmds = [c["type"] for c in read_log(tmp_path / "pi.log") if c["type"] not in ("start", "probe", "auth")]
    # pi ends the run on the answer by itself (the abort is only a backstop), and each
    # question starts a fresh conversation
    assert cmds == ["get_state", "prompt", "abort", "new_session", "prompt", "abort", "new_session"]
    assert llm.usage.calls == 2 and llm.usage.input_tokens == 210 and llm.usage.output_tokens == 40
    assert llm.model == "anthropic/claude-haiku-5-5"  # answers are labelled with the model pi used


def test_an_invalid_answer_is_not_taken(tmp_path):
    # pi checks the schema after announcing the call: a rejected (e.g. cut-off) answer must not
    # be used, the model's corrected one must
    llm = LLM(fake_pi_backend(), tmp_path, size=1)
    try:
        assert llm.submit("sys", "retry please", agent_tools.SUBMIT_MODULE, SUBMIT_TOOLS) == {"summary": "Does things.", "symbols": [], "calls": [], "links": []}
        with pytest.raises(ContentError, match="不符合格式"):
            llm.submit("sys", "garbage", agent_tools.SUBMIT_MODULE, SUBMIT_TOOLS)
    finally:
        llm.close()


def test_an_answer_the_backend_accepted_is_still_checked(tmp_path):
    class Lax(Session):  # a backend whose plugin doesn't check the schema
        def prompt(self, message, timeout):
            yield {"type": "tool", "id": "1", "name": agent_tools.SUBMIT_MODULE, "input": {"summary": "x"}}
            yield {"type": "tool_end", "id": "1", "name": agent_tools.SUBMIT_MODULE, "ok": True, "answer": None}
            yield {"type": "done", "aborted": False}

        def reset(self): pass
        def abort(self): pass
        def close(self): pass

    class LaxBackend(PiBackend):
        def open_session(self, **kw):
            return Lax()

    llm = LLM(LaxBackend(fake_pi_backend().runtime), tmp_path, size=1)
    with pytest.raises(ContentError):
        llm.submit("sys", "m", agent_tools.SUBMIT_MODULE, SUBMIT_TOOLS)


def test_error_text_is_classified_by_what_it_says():
    from trigpoint.ai.llm import LLMError, RateLimited, classify
    cases = {
        "401 {\"type\":\"error\",\"error\":{\"type\":\"authentication_error\"}}": AuthError,
        "Invalid API key · Please run /login": AuthError,
        "Not logged in": AuthError,
        "HTTP status 403": AuthError,
        "429 rate_limit_error": RateLimited,
        "overloaded_error: Overloaded": RateLimited,
        "400 invalid_request_error: prompt is too long": ContentError,
        # a number or word that merely appears in the text is not a status
        "EACCES: permission denied, open '/home/u/.pi/agent/sessions'": LLMError,
        "Unexpected token } in JSON at position 401": LLMError,
        "socket hang up after 400 ms": LLMError,
        "connect ECONNREFUSED 127.0.0.1:443": LLMError,
        "Connection refused": LLMError,
        "stop_reason: refusal": ContentError,
    }
    for text, cls in cases.items():
        assert type(classify(text)) is cls, text


def test_a_question_that_takes_too_long_is_aborted(tmp_path, claude_cli):
    for backend in (fake_pi_backend(), ClaudeCodeBackend()):
        s = backend.open_session(system="s", tools=[agent_tools.SUBMIT_MODULE], cwd=tmp_path)
        try:
            events = list(s.prompt("hang", timeout=1))
        finally:
            s.close()
        assert {"type": "error", "message": "回答超时，已中止"} in events, backend.name
        assert events[-1] == {"type": "done", "aborted": True}


def test_pi_errors_are_classified(tmp_path):
    llm = LLM(fake_pi_backend(), tmp_path, size=1)
    try:
        with pytest.raises(AuthError):
            llm.submit("sys", "please fail", agent_tools.SUBMIT_MODULE, SUBMIT_TOOLS)
    finally:
        llm.close()


def test_the_pool_runs_questions_in_parallel_up_to_its_size(tmp_path):
    llm = LLM(fake_pi_backend(), tmp_path, size=2)
    results = []
    try:
        threads = [threading.Thread(target=lambda: results.append(
            llm.submit("sys", "explain", agent_tools.SUBMIT_MODULE, SUBMIT_TOOLS))) for _ in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(30)
        assert len(results) == 6
        assert len(llm._all) == 2
    finally:
        llm.close()


def _stop_mid_question(llm, prompt):
    import time

    from trigpoint.ai.llm import LLMError
    out = {}

    def ask():
        t0 = time.time()
        try:
            llm.submit("sys", prompt, agent_tools.SUBMIT_MODULE, [agent_tools.SUBMIT_MODULE])
        except LLMError as e:
            out["error"] = str(e)
        out["seconds"] = time.time() - t0

    th = threading.Thread(target=ask)
    th.start()
    deadline = time.time() + 10
    while not (llm._all and getattr(llm._all[0], "proc", None)) and time.time() < deadline:
        time.sleep(0.05)
    time.sleep(0.3)  # the prompt is out
    llm.close()
    th.join(10)
    return out


def test_stop_cuts_off_a_pi_question(tmp_path):
    llm = LLM(fake_pi_backend(), tmp_path, size=1)
    out = _stop_mid_question(llm, "hang")
    assert out["error"] == "已停止" and out["seconds"] < 5
    assert llm._all[0].proc is None and not llm._idle  # closed, not handed back to the pool


def test_stop_while_pi_is_starting_sends_nothing(tmp_path, monkeypatch):
    # pi's abort only stops a running prompt: a stop that lands while pi boots must keep the
    # question from going out at all
    import time

    from trigpoint.ai.llm import LLMError
    monkeypatch.setenv("FAKE_PI_LOG", str(tmp_path / "pi.log"))
    monkeypatch.setenv("FAKE_PI_SLOW_START", "1")
    llm = LLM(fake_pi_backend(), tmp_path, size=1)
    out = {}

    def ask():
        try:
            llm.submit("sys", "explain", agent_tools.SUBMIT_MODULE, [agent_tools.SUBMIT_MODULE])
        except LLMError as e:
            out["error"] = str(e)

    th = threading.Thread(target=ask)
    th.start()
    while "get_state" not in [c["type"] for c in read_log(tmp_path / "pi.log")]:
        time.sleep(0.02)
    llm.close()  # pi is still answering get_state
    th.join(10)
    assert out["error"] == "已停止"
    assert "prompt" not in [c["type"] for c in read_log(tmp_path / "pi.log")]


def test_stop_cuts_off_a_claude_code_question(tmp_path, claude_cli):
    llm = LLM(ClaudeCodeBackend(), tmp_path, size=1)
    s = None
    try:
        out = _stop_mid_question(llm, "hang")
        s = llm._all[0]
    finally:
        llm.close()
    assert out["error"] == "已停止" and out["seconds"] < 5
    assert s.proc is None and not llm._idle


def test_stopping_claude_code_interrupts_it_and_keeps_the_conversation(tmp_path, claude_cli, monkeypatch):
    import time

    from trigpoint.backends import claude_code
    monkeypatch.setattr(claude_code, "KILL_AFTER", 0.5)

    s = ClaudeCodeBackend().open_session(system="s", tools=agent_tools.READ_TOOL_NAMES, cwd=tmp_path)
    try:
        events: list[dict] = []
        th = threading.Thread(target=lambda: events.extend(s.prompt("hang", timeout=30)))
        th.start()
        while s.proc is None:
            time.sleep(0.02)
        pid = s.proc.pid
        time.sleep(0.3)  # the question is out
        s.abort()
        th.join(5)
        assert not th.is_alive() and events[-1] == {"type": "done", "aborted": True}, events
        assert not [e for e in events if e["type"] == "error"]  # a stop, not a failure
        after = list(s.prompt("go on", timeout=30))
        assert after[-1] == {"type": "done", "aborted": False}
        assert s.proc.pid == pid  # the same Claude Code, so it still knows what was said
        # the stop's fallback (end the process if it doesn't settle) is for that turn only
        th = threading.Thread(target=lambda: list(s.prompt("hang again", timeout=30)))
        th.start()
        time.sleep(claude_code.KILL_AFTER + 0.5)
        assert s.proc.pid == pid and s.proc.poll() is None
        s.abort()
        th.join(5)
    finally:
        s.close()
    assert len(read_log(claude_cli)) == 1


def test_a_claude_code_that_ignores_the_stop_is_ended(tmp_path, claude_cli, monkeypatch):
    import time

    from trigpoint.backends import claude_code
    monkeypatch.setattr(claude_code, "KILL_AFTER", 0.5)
    monkeypatch.setenv("IGNORE_INTERRUPT", "1")
    s = ClaudeCodeBackend().open_session(system="s", tools=agent_tools.READ_TOOL_NAMES, cwd=tmp_path)
    try:
        events: list[dict] = []
        th = threading.Thread(target=lambda: events.extend(s.prompt("hang", timeout=30)))
        th.start()
        while s.proc is None:
            time.sleep(0.02)
        time.sleep(0.3)
        s.abort()
        th.join(5)
        assert not th.is_alive() and events[-1] == {"type": "done", "aborted": True}
    finally:
        s.close()


def test_the_pool_does_not_mix_up_setups(tmp_path):
    llm = LLM(fake_pi_backend(), tmp_path, size=1)
    try:
        assert "summary" in llm.submit("sys", "m", agent_tools.SUBMIT_MODULE, SUBMIT_TOOLS)
        # a different system prompt gets its own session, not the idle one
        assert "summary" in llm.submit("other", "m", agent_tools.SUBMIT_MODULE, SUBMIT_TOOLS)
        assert len(llm._all) == 1
    finally:
        llm.close()


# -- Codex -------------------------------------------------------------------------

def test_codex_lets_the_users_context_in_only_for_the_qa():
    from trigpoint.backends.codex import LOCKDOWN, lockdown

    before = json.dumps(LOCKDOWN, sort_keys=True)
    assert lockdown(False) is LOCKDOWN and LOCKDOWN["project_doc_max_bytes"] == 0
    asking = lockdown(True)
    assert "project_doc_max_bytes" not in asking and "memories" not in asking["features"]  # AGENTS.md, memories
    assert not any(asking["features"][k] for k in ("hooks", "shell_tool", "plugins", "apps"))
    assert asking["skills"] == {"include_instructions": False} and asking["web_search"] == "disabled"
    assert json.dumps(LOCKDOWN, sort_keys=True) == before


# -- Claude Code -------------------------------------------------------------------

def test_claude_code_is_locked_down_to_trigpoints_tools(tmp_path, claude_cli):
    backend = ClaudeCodeBackend()
    s = backend.open_session(system="sys", tools=agent_tools.READ_TOOL_NAMES, cwd=tmp_path,
                             callback=("http://127.0.0.1:1", "tok"))
    try:
        events = list(s.prompt("hi", timeout=30))
    finally:
        s.close()
    assert events[-1] == {"type": "done", "aborted": False}
    [run] = read_log(claude_cli)
    argv = run["argv"]
    assert argv[argv.index("--tools") + 1] == ""  # no shell, no file edits
    assert "tok" not in " ".join(argv)  # the callback token stays off the command line (ps shows it)
    assert "--strict-mcp-config" in argv and "--no-session-persistence" in argv
    assert "--model" not in argv  # Claude Code's own default model
    assert argv[argv.index("--allowedTools") + 1] == "mcp__trigpoint"
    # anything else that asks to run goes to tp_approve, which the model itself never sees
    assert argv[argv.index("--permission-prompt-tool") + 1] == "mcp__trigpoint__tp_approve"
    assert argv[argv.index("--disallowedTools") + 1] == "mcp__trigpoint__tp_approve"
    assert sorted(run["tools"]) == sorted([*agent_tools.READ_TOOL_NAMES, agent_tools.APPROVE])
    assert Path(run["cwd"]).resolve() != tmp_path.resolve() and not any(Path(run["cwd"]).iterdir())
    assert argv[argv.index("--setting-sources") + 1] == "user" and "--disable-slash-commands" in argv
    assert run["env"].get("CLAUDE_CODE_DISABLE_CLAUDE_MDS") == "1"


def test_claude_code_asks_in_the_repository_with_the_users_context(tmp_path, claude_cli, monkeypatch):
    monkeypatch.delenv("CLAUDE_CODE_DISABLE_CLAUDE_MDS", raising=False)  # whatever the developer's shell has
    s = ClaudeCodeBackend().open_session(system="sys", tools=agent_tools.READ_TOOL_NAMES, cwd=tmp_path,
                                         user_context=True)
    try:
        list(s.prompt("hi", timeout=30))
    finally:
        s.close()
    [run] = read_log(claude_cli)
    argv = run["argv"]
    assert Path(run["cwd"]).resolve() == tmp_path.resolve()  # in the repository
    assert argv[argv.index("--tools") + 1] == "Skill"  # the user's skills; still no shell, no file edits
    assert argv[argv.index("--allowedTools") + 1] == "mcp__trigpoint,Skill"
    # the user's settings only, never the repository's; its CLAUDE.md through the added directory
    assert argv[argv.index("--setting-sources") + 1] == "user"
    assert argv[argv.index("--add-dir") + 1] == str(tmp_path)
    assert run["env"].get("CLAUDE_CODE_ADDITIONAL_DIRECTORIES_CLAUDE_MD") == "1"
    # the user's own MCP servers (their connectors) come along: no --strict-mcp-config
    assert "--strict-mcp-config" not in argv and "--disable-slash-commands" not in argv
    assert argv[argv.index("--permission-prompt-tool") + 1] == "mcp__trigpoint__tp_approve"
    assert "CLAUDE_CODE_DISABLE_CLAUDE_MDS" not in run["env"]


def test_tp_approve_lets_only_mcp_tools_run():
    specs = {s["name"]: s for s in agent_tools.specs([agent_tools.APPROVE])}

    def decide(tool_name, tool_input):
        req = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
               "params": {"name": agent_tools.APPROVE, "arguments": {"tool_name": tool_name, "input": tool_input}}}
        result = mcp_server.handle(req, specs)["result"]
        assert result["isError"] is False
        return json.loads(result["content"][0]["text"])

    assert decide("mcp__jira__get_issue", {"key": "A-1"}) == {"behavior": "allow", "updatedInput": {"key": "A-1"}}
    for name in ("Bash", "Write", "Edit", "Read", "WebFetch", None):
        assert decide(name, {"command": "rm -rf /"})["behavior"] == "deny"


def test_claude_code_gets_a_model_only_when_the_user_picks_one():
    b = ClaudeCodeBackend()
    argv = lambda: b.argv(system_file=Path("s.md"), mcp_config=Path("m.json"), thinking="max", model=None)  # noqa: E731
    assert "--model" not in argv() and b.model() == "Claude Code 默认模型"
    assert argv()[argv().index("--effort") + 1] == "max"
    config.choose_agent("claude-code", "claude-sonnet-5-5", None)
    assert argv()[argv().index("--model") + 1] == "claude-sonnet-5-5" == b.model()
    assert [m["id"] for m in b.catalog()["models"]] == ["opus", "sonnet", "haiku"]


def test_claude_code_answers_questions(tmp_path, claude_cli):
    s = ClaudeCodeBackend().open_session(system="sys", tools=agent_tools.READ_TOOL_NAMES, cwd=tmp_path)
    try:
        events = list(s.prompt("charge 做了什么？", timeout=30))
        again = list(s.prompt("再说说", timeout=30))
    finally:
        s.close()
    assert {"type": "tool", "id": "t1", "name": "tp_grep", "input": {"pattern": "x"}} in events  # prefix stripped
    assert "".join(e["delta"] for e in events if e["type"] == "text_delta") == "答案是 `shop.api.checkout`"
    [usage] = [e for e in events if e["type"] == "usage"]
    # tokens and the model that answered; what it cost is the agent's business
    assert usage == {"type": "usage", "input_tokens": 100, "output_tokens": 30, "model": "claude-sonnet-5-5"}
    assert again[-1]["type"] == "done"
    assert len(read_log(claude_cli)) == 1  # the follow-up stayed in the same conversation


def test_claude_code_answers_through_the_submit_tool(tmp_path, claude_cli):
    llm = LLM(ClaudeCodeBackend(), tmp_path, size=1)
    try:
        a = llm.submit("sys", "explain a", agent_tools.SUBMIT_MODULE, SUBMIT_TOOLS)
        b = llm.submit("sys", "explain b", agent_tools.SUBMIT_MODULE, SUBMIT_TOOLS)
    finally:
        llm.close()
    assert a == b == {"summary": "Does things.", "symbols": [], "calls": [], "links": []}
    runs = read_log(claude_cli)
    # stopped after each answer; a fresh conversation (process) is started while the session is idle
    assert len(runs) >= 2
    assert sorted(runs[0]["tools"]) == sorted([*SUBMIT_TOOLS, agent_tools.APPROVE])  # tp_approve: hidden from the model
    assert llm.usage.calls == 2 and llm.usage.input_tokens == 200
    assert llm.usage.output_tokens == 60  # the final counts, not the interim ones


def test_claude_code_retries_an_answer_the_mcp_server_rejected(tmp_path, claude_cli):
    llm = LLM(ClaudeCodeBackend(), tmp_path, size=1)
    try:
        assert llm.submit("sys", "retry please", agent_tools.SUBMIT_MODULE, SUBMIT_TOOLS) == {"summary": "Does things.", "symbols": [], "calls": [], "links": []}
    finally:
        llm.close()


def test_claude_code_gives_up_on_answers_that_keep_failing(tmp_path, claude_cli):
    llm = LLM(ClaudeCodeBackend(), tmp_path, size=1)
    try:
        with pytest.raises(ContentError, match="不符合格式"):
            llm.submit("sys", "garbage", agent_tools.SUBMIT_MODULE, SUBMIT_TOOLS)
    finally:
        llm.close()


def test_claude_code_errors_are_classified(tmp_path, claude_cli):
    llm = LLM(ClaudeCodeBackend(), tmp_path, size=1)
    try:
        with pytest.raises(AuthError):
            llm.submit("sys", "please fail", agent_tools.SUBMIT_MODULE, SUBMIT_TOOLS)
    finally:
        llm.close()


def test_claude_code_missing_is_reported(monkeypatch, tmp_path):
    monkeypatch.setenv("TRIGPOINT_CLAUDE", "")
    monkeypatch.setenv("PATH", str(tmp_path))
    b = ClaudeCodeBackend()
    assert not b.ready() and "Claude Code" in b.runtime_snapshot()["detail"]
    with pytest.raises(backends.BackendUnavailable):
        b.open_session(system="s", tools=[], cwd=tmp_path)


# -- the MCP server ------------------------------------------------------------------

class _Tools(BaseHTTPRequestHandler):
    calls: list = []

    def log_message(self, *a):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.calls.append((self.path, self.headers.get("X-Trigpoint-Token"), body))
        ok = self.headers.get("X-Trigpoint-Token") == "tok"
        self.send_response(200 if ok else 403)
        self.end_headers()
        self.wfile.write(b"3 matches" if ok else b"bad token")


def test_mcp_server_lists_forwards_and_acknowledges(tmp_path, monkeypatch):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Tools)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setenv("TRIGPOINT_URL", f"http://127.0.0.1:{srv.server_port}")
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:9")  # must not be used for the local server
    monkeypatch.setenv("no_proxy", "")
    monkeypatch.setenv("TRIGPOINT_TOKEN", "tok")
    specs = {s["name"]: s for s in agent_tools.specs(["tp_grep", agent_tools.SUBMIT_MODULE])}
    try:
        init = mcp_server.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                                  "params": {"protocolVersion": "2025-03-26"}}, specs)
        assert init["result"]["protocolVersion"] == "2025-03-26"
        assert mcp_server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}, specs) is None
        listed = mcp_server.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, specs)["result"]["tools"]
        assert {t["name"] for t in listed} == {"tp_grep", "tp_submit_module"}
        assert all(t["inputSchema"]["type"] == "object" for t in listed)

        grep = mcp_server.handle({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                                  "params": {"name": "tp_grep", "arguments": {"pattern": "def"}}}, specs)
        assert grep["result"] == {"content": [{"type": "text", "text": "3 matches"}], "isError": False}
        assert _Tools.calls[-1] == ("/api/agent/tool/tp_grep", "tok", {"pattern": "def"})

        n = len(_Tools.calls)
        sub = mcp_server.handle({"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                                 "params": {"name": "tp_submit_module", "arguments": {"summary": "Does things.", "symbols": [], "calls": [], "links": []}}}, specs)
        assert sub["result"]["isError"] is False and len(_Tools.calls) == n  # nothing forwarded
        # an answer that doesn't fit the schema goes back to the model as an error it can fix
        bad = mcp_server.handle({"jsonrpc": "2.0", "id": 7, "method": "tools/call",
                                 "params": {"name": "tp_submit_module", "arguments": {"summary": 3}}}, specs)
        assert bad["result"]["isError"] is True
        assert "$.summary: expected string" in bad["result"]["content"][0]["text"]
        assert "$.symbols: missing" in bad["result"]["content"][0]["text"]

        monkeypatch.setenv("TRIGPOINT_TOKEN", "wrong")
        denied = mcp_server.handle({"jsonrpc": "2.0", "id": 5, "method": "tools/call",
                                    "params": {"name": "tp_grep", "arguments": {}}}, specs)
        assert denied["result"]["isError"] is True and "403" in denied["result"]["content"][0]["text"]

        unknown = mcp_server.handle({"jsonrpc": "2.0", "id": 6, "method": "tools/call",
                                     "params": {"name": "bash", "arguments": {}}}, specs)
        assert unknown["error"]["code"] == -32602
    finally:
        srv.shutdown()


def test_tool_specs_are_shared_by_both_backends():
    names = [s["name"] for s in agent_tools.specs(agent_tools.READ_TOOL_NAMES)]
    assert names == agent_tools.READ_TOOL_NAMES
    sub = agent_tools.specs([agent_tools.SUBMIT_MODULE])[0]
    assert sub["kind"] == "submit" and "summary" in sub["parameters"]["properties"]
    with pytest.raises(KeyError):
        agent_tools.specs(["bash"])


def test_the_schema_check_covers_what_the_answers_use():
    ok = {"summary": "s", "symbols": [{"id": "a", "summary": "b"}],
          "calls": [{"site": 1, "target": "", "confidence": "high", "reason": "r"}], "links": []}
    assert agent_tools.check_answer(agent_tools.SUBMIT_MODULE, ok) == []
    bad = {**ok, "calls": [{"site": True, "target": "", "confidence": "sure", "reason": "r", "x": 1}]}
    assert sorted(agent_tools.check_answer(agent_tools.SUBMIT_MODULE, bad)) == [
        "$.calls[0].confidence: must be one of ['high', 'medium', 'low']",
        "$.calls[0].site: expected integer", "$.calls[0].x: not allowed"]
    assert agent_tools.check_answer(agent_tools.SUBMIT_GROUPS, []) == ["$: expected object"]


def test_a_flow_card_goes_from_claude_code_through_the_server_to_the_page(sample_root, tmp_path, claude_cli):
    import socket
    import threading
    import time

    import uvicorn

    from trigpoint.server import Project, create_app

    config.choose_agent("claude-code", None, None)
    project = Project(sample_root)
    project.ensure_index()
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    project.agent.base_url = f"http://127.0.0.1:{port}"
    server = uvicorn.Server(uvicorn.Config(create_app(project), host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    while not server.started:
        time.sleep(0.05)
    try:
        config.grant_consent(project.root)
        events = list(project.agent.ask("结账的 flow 怎么走？"))[1:]  # after the chat it went in
    finally:
        project.agent.shutdown()
        server.should_exit = True
    # the wrong id went back to the agent and showed nothing; the fixed flow is one card, before the text
    assert [e["type"] for e in events if e["type"] != "usage"] == ["flow", "text_delta", "done"], events
    card = events[0]
    assert card["title"] == "一次结账" and [s["name"] for s in card["steps"]] == ["checkout", "charge", "compute", "record"]
    assert [h["kind"] for h in card["hops"]] == ["call", "call", "via"]


def test_codex_approves_mcp_tool_calls_and_nothing_else():
    from trigpoint.backends.codex import answer

    mcp = {"id": 7, "method": "mcpServer/elicitation/request",
           "params": {"serverName": "tracker", "_meta": {"codex_approval_kind": "mcp_tool_call", "tool_name": "create_ticket"}}}
    assert answer(mcp) == {"id": 7, "result": {"action": "accept", "content": {}}}
    # a server asking the user a question of its own, commands, file changes, more permissions: no
    asking = {"id": 8, "method": "mcpServer/elicitation/request", "params": {"serverName": "tracker", "message": "Password?"}}
    for req in (asking, {"id": 9, "method": "item/commandExecution/requestApproval", "params": {"command": "rm -rf /"}},
                {"id": 10, "method": "item/fileChange/requestApproval", "params": {}},
                {"id": 11, "method": "item/permissions/requestApproval", "params": {}}):
        assert "error" in answer(req) and "result" not in answer(req)
