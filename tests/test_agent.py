import json
import sys
from pathlib import Path

import pytest

from trigpoint import agent_tools, config
from trigpoint.agent import AgentUnavailable
from trigpoint.server import Project

FAKE_PI = Path(__file__).parent / "fake_pi.py"


@pytest.fixture
def project(sample_root, monkeypatch):
    p = Project(sample_root)
    p.ensure_index()
    # Point the runtime at a fake pi so the RPC glue is tested without Node.
    rt = p.agent.runtime
    rt.state, rt.node, rt.cli = "ready", Path(sys.executable), FAKE_PI
    monkeypatch.setenv("FAKE_PI_AUTH", "1")  # as if the user had logged in to pi
    monkeypatch.setenv("FAKE_PI_MODEL", "zai/glm-5.4")
    yield p
    p.agent.shutdown()


def test_requires_consent(project):
    with pytest.raises(AgentUnavailable):
        next(project.agent.ask("hi"))


def test_streams_tools_and_text(project):
    config.grant_consent(project.root)
    events = list(project.agent.ask("charge 做了什么？", focus=["shop.api"]))
    assert events[0]["type"] == "chat"
    chat = events.pop(0)["id"]
    assert events[0] == {"type": "tool", "name": "tp_grep", "input": {"pattern": "x"}}
    text = "".join(e["delta"] for e in events if e["type"] == "text_delta")
    assert text == "答案是 `shop.api.checkout`"
    assert events[-1]["type"] == "done"
    # same pi process is reused for the follow-up (conversation keeps context)
    pid = project.agent._session.proc.proc.pid
    # asked in the repository, with the user's AGENTS.md / CLAUDE.md like pi used directly; tools still read-only
    args = project.agent._session.proc.proc.args
    assert "--no-context-files" not in args and "--no-extensions" in args
    list(project.agent.ask("再说说", chat=chat))
    assert project.agent._session.proc.proc.pid == pid


def test_reports_model_errors(project):
    config.grant_consent(project.root)
    events = list(project.agent.ask("please fail"))
    assert {"type": "error", "message": "401 invalid x-api-key"} in events


def test_argv_locks_pi_down(project):
    argv = project.agent.backend.argv(system_file=Path("s.md"), tools=agent_tools.READ_TOOL_NAMES,
                                      thinking="medium", model=None)
    assert "--no-extensions" in argv and "--no-context-files" in argv and "--no-approve" in argv
    tools = argv[argv.index("--tools") + 1].split(",")
    assert tools and all(t.startswith("tp_") for t in tools)


def test_a_box_selection_is_named_before_the_question():
    from trigpoint.agent import focus_note

    assert focus_note([]) == ""
    assert focus_note(["shop.api"]) == "(The user is looking at `shop.api` on the map.)\n\n"
    many = focus_note(["shop.api", "shop.models"])
    assert "2 blocks" in many and "`shop.api`, `shop.models`" in many
    huge = focus_note([f"m{i}" for i in range(100)])
    assert "100 blocks" in huge and "`m29`" in huge and "`m30`" not in huge and "70 more" in huge


def test_picking_another_model_mid_answer_stops_it_and_restarts_with_the_pick(project):
    import threading
    import time

    config.grant_consent(project.root)
    events: list[dict] = []
    t = threading.Thread(target=lambda: events.extend(project.agent.ask("hang until stopped")))
    t.start()
    while project.agent._session is None or project.agent._session.proc is None:
        time.sleep(0.02)
    old = project.agent._session.proc.proc
    started = time.time()
    project.choose_agent("pi", "zai/glm-6", "high")  # what the page's picker does
    assert time.time() - started < 5  # it doesn't wait for the answer
    t.join(10)
    assert not t.is_alive() and events[-1] == {"type": "done", "aborted": True}
    list(project.agent.ask("hi"))
    argv = project.agent._session.argv
    assert argv[argv.index("--model") + 1] == "zai/glm-6" and argv[argv.index("--thinking") + 1] == "high"
    old.wait(10)  # the old pi was closed


def test_stop_ends_the_answer_and_keeps_the_conversation(project):
    import threading
    import time

    config.grant_consent(project.root)
    project.agent.stop()  # nothing running: nothing to stop, and the next question isn't stopped
    events: list[dict] = []
    t = threading.Thread(target=lambda: events.extend(project.agent.ask("hang until stopped")))
    t.start()
    while project.agent._session is None or project.agent._session.proc is None or not project.agent._run_lock.locked():
        time.sleep(0.02)
    pid = project.agent._session.proc.proc.pid
    time.sleep(0.2)
    project.agent.stop()  # the page's stop button
    t.join(10)
    assert not t.is_alive() and events[-1] == {"type": "done", "aborted": True}
    after = list(project.agent.ask("再说说", chat=events[0]["id"]))
    assert after[-1] == {"type": "done", "aborted": False}
    assert project.agent._session.proc.proc.pid == pid  # same conversation


FLOW = [{"id": "shop.api.checkout", "note": "takes the cart"}, {"id": "shop.payments.gateway.charge", "note": "charges"},
        {"id": "shop.payments.fees.compute", "note": "adds the fee"}, {"id": "shop.payments.gateway.record", "note": "logs"},
        {"id": "shop.models.Base.validate", "note": "unrelated"}]


def test_show_flow_checks_ids_and_every_hop(project):
    import json

    out = json.loads(project.agent.tools.call("tp_show_flow", {"title": "结账", "steps": FLOW}))
    assert out["shown"] and out["no_static_edge"] == ["shop.payments.gateway.record -> shop.models.Base.validate"]
    card, = project.agent.tools.take_flows()
    assert card["title"] == "结账" and [s["name"] for s in card["steps"]] == ["checkout", "charge", "compute", "record", "validate"]
    assert card["steps"][1]["file"] == "shop/payments/gateway.py" and card["steps"][1]["line"] == 7
    assert card["hops"] == [
        {"kind": "call", "tier": "resolved"},  # checkout calls charge
        {"kind": "call", "tier": "resolved"},  # charge calls compute
        {"kind": "via", "via": "shop.payments.gateway.charge", "tier": "resolved"},  # charge calls both
        {"kind": "none"},
    ]
    assert json.loads(project.agent.tools.call("tp_show_flow", {"title": "x", "steps": FLOW[2:0:-1]}))["hops"] == [
        {"kind": "return", "tier": "resolved"}]  # compute returns to charge
    assert project.agent.tools.take_flows()[0]["hops"] == [{"kind": "return", "tier": "resolved"}]


def test_show_flow_turns_unknown_ids_back_and_shows_nothing(project):
    import json

    out = json.loads(project.agent.tools.call("tp_show_flow", {"title": "x", "steps": [
        {"id": "shop.api.checkout", "note": "a"}, {"id": "shop.gateway.charge", "note": "b"}]}))
    assert out["unknown"] == [{"id": "shop.gateway.charge", "did_you_mean": ["shop.payments.gateway.charge"]}]
    assert "error" in json.loads(project.agent.tools.call("tp_show_flow", {"title": "x", "steps": FLOW[:1]}))
    assert project.agent.tools.take_flows() == []


def test_a_flow_card_streams_where_the_agent_showed_it(project, monkeypatch):
    config.grant_consent(project.root)
    list(project.agent.ask("hi"))  # opens the session
    session = project.agent._session
    tools = project.agent.tools

    def prompt(message, timeout):
        yield {"type": "tool", "id": "f", "name": "tp_show_flow", "input": {"title": "t", "steps": FLOW[:2]}}
        tools.call("tp_show_flow", {"title": "t", "steps": FLOW[:2]})  # the backend's plugin calls back
        yield {"type": "tool_end", "id": "f", "name": "tp_show_flow", "ok": True, "answer": None}
        yield {"type": "text_delta", "delta": "先 checkout"}
        yield {"type": "done", "aborted": False}

    monkeypatch.setattr(session, "prompt", prompt)
    events = list(project.agent.ask("结账怎么走？"))[1:]  # after the chat it went in
    assert [e["type"] for e in events] == ["flow", "text_delta", "done"]  # the card is the call: no work-log line
    assert [s["id"] for s in events[0]["steps"]] == ["shop.api.checkout", "shop.payments.gateway.charge"]


def test_show_flow_refuses_malformed_steps(project):
    import json

    out = json.loads(project.agent.tools.call("tp_show_flow", {"title": "x", "steps": ["shop.api.checkout", FLOW[1], FLOW[2]]}))
    assert "error" in out and "[0]" in out["error"]
    assert project.agent.tools.take_flows() == []


def test_a_hop_counts_nested_code_by_exact_prefix_only(project):
    from trigpoint import graph

    store = project.store
    store.conn.execute("INSERT INTO edges (src, dst, kind, tier, count) VALUES "
                       "('src/a.ts#Foo.run.inner', 'src/b.ts#go', 'calls', 'resolved', 1)")
    assert graph.flow_hop(store, "src/a.ts#Foo.run", "src/b.ts#go") == {"kind": "call", "tier": "resolved"}
    assert graph.flow_hop(store, "src/a.ts#foo.run", "src/b.ts#go") == {"kind": "none"}  # not the same name
    assert graph.flow_hop(store, "src/a.ts", "src/b.ts") == {"kind": "call", "tier": "resolved"}  # files as steps
    store.conn.execute("INSERT INTO edges (src, dst, kind, tier, count) VALUES "
                       "('src/p.cpp#geo::Point::norm', 'src/m.cpp#sqrt2', 'calls', 'ambiguous', 1)")
    assert graph.flow_hop(store, "src/p.cpp#geo::Point", "src/m.cpp#sqrt2") == {"kind": "call", "tier": "ambiguous"}
    assert graph.flow_hop(store, "src/p.cpp#geo::Poin", "src/m.cpp#sqrt2") == {"kind": "none"}


def test_a_hop_between_classes_counts_calls_to_their_methods(project):
    from trigpoint import graph

    store = project.store
    assert graph.flow_hop(store, "shop.models.Order", "shop.models.Base") == {"kind": "call", "tier": "resolved"}
    # checkout calls Order (resolved) and Refund.record (ambiguous): the weaker edge counts
    assert graph.flow_hop(store, "shop.models.Order", "shop.payments.fees.Refund") == {
        "kind": "via", "via": "shop.api.checkout", "tier": "ambiguous"}


# --------------------------------------------------------------------------- #
# history: chats are kept, and go on in a new session with a replay
# --------------------------------------------------------------------------- #

def _prompts(log):
    return [json.loads(line) for line in log.read_text().splitlines() if json.loads(line)["type"] in ("prompt", "new_session")]


def test_every_turn_is_kept_and_a_follow_up_needs_no_replay(project, tmp_path, monkeypatch):
    log = tmp_path / "pi.log"
    monkeypatch.setenv("FAKE_PI_LOG", str(log))
    config.grant_consent(project.root)
    first = list(project.agent.ask("charge 做了什么？", focus=["shop.api"]))
    chat = first[0]["id"]
    list(project.agent.ask("再说说", chat=chat))
    saved = project.agent.history.get(chat)
    assert saved["title"] == "charge 做了什么？"
    assert [t["question"] for t in saved["turns"]] == ["charge 做了什么？", "再说说"]
    turn = saved["turns"][0]
    assert turn["focus"] == ["shop.api"] and turn["agent"] == "pi" and not turn["aborted"] and turn["ended"]
    # what the page drew, text in one piece; no usage or status
    assert turn["events"] == [{"type": "tool", "name": "tp_grep", "input": {"pattern": "x"}},
                              {"type": "text_delta", "delta": "答案是 `shop.api.checkout`"}]
    # the session already holds the chat: the follow-up goes as typed
    assert [p["message"] for p in _prompts(log)] == ["(The user is looking at `shop.api` on the map.)\n\ncharge 做了什么？", "再说说"]


def test_another_chat_starts_the_session_over_and_an_old_one_is_replayed(project, tmp_path, monkeypatch):
    log = tmp_path / "pi.log"
    monkeypatch.setenv("FAKE_PI_LOG", str(log))
    config.grant_consent(project.root)
    a = list(project.agent.ask("入口在哪？"))[0]["id"]
    b = list(project.agent.ask("另一个问题"))[0]["id"]  # a new chat
    assert a != b
    list(project.agent.ask("接着说入口", chat=a))  # back to the first chat
    sent = _prompts(log)
    assert [p["type"] for p in sent] == ["prompt", "new_session", "prompt", "new_session", "prompt"]
    assert sent[2]["message"] == "另一个问题"  # a new chat has nothing to replay
    replayed = sent[4]["message"]
    assert "earlier session" in replayed and "User: 入口在哪？\nYou: 答案是 `shop.api.checkout`" in replayed
    assert "另一个问题" not in replayed and replayed.endswith("接着说入口")
    # another agent, model or effort: a new session, so the chat is replayed again
    project.choose_agent("pi", "zai/glm-6", "high")
    list(project.agent.ask("还有呢", chat=a))
    last = _prompts(log)[-1]["message"]
    assert "User: 接着说入口" in last and last.endswith("还有呢")
    assert [t["question"] for t in project.agent.history.turns(a)] == ["入口在哪？", "接着说入口", "还有呢"]


def test_a_stopped_turn_is_kept_as_stopped(project):
    import threading
    import time

    config.grant_consent(project.root)
    events: list[dict] = []
    t = threading.Thread(target=lambda: events.extend(project.agent.ask("hang until stopped")))
    t.start()
    while not project.agent._run_lock.locked() or project.agent._session is None or project.agent._session.proc is None:
        time.sleep(0.02)
    time.sleep(0.2)
    project.agent.stop()
    t.join(10)
    turn = project.agent.history.turns(events[0]["id"])[0]
    assert turn["aborted"] and turn["ended"]


def test_a_gone_chat_starts_a_new_one(project):
    config.grant_consent(project.root)
    chat = list(project.agent.ask("hi", chat="nope"))[0]["id"]
    assert chat != "nope" and project.agent.history.get(chat) is not None


def test_the_replay_keeps_the_newest_turns_within_its_budget():
    from trigpoint import chats

    turns = [{"question": f"q{i}", "aborted": False, "ended": 1.0,
              "events": [{"type": "text_delta", "delta": "x" * 9000}]} for i in range(6)]
    turns.append({"question": "stopped", "aborted": True, "ended": 1.0, "events": []})
    turns.append({"question": "never closed", "aborted": False, "ended": None, "events": []})  # the server died
    turns.append({"question": "这是做什么的？", "focus": ["shop.api"], "aborted": False, "ended": 1.0,
                  "events": [{"type": "text_delta", "delta": "收单"}]})
    turns.append({"question": "flow", "aborted": False, "ended": 1.0, "events": [
        {"type": "flow", "title": "checkout", "steps": [{"id": "a.b"}, {"id": "c.d"}]}]})
    r = chats.replay(turns)
    assert len(r) < chats.REPLAY_CHARS + 2000
    assert "User: q0" not in r and "User: q5" in r and "oldest exchanges are left out" in r
    assert "x" * chats.REPLAY_ANSWER_CHARS + " […]" in r
    assert "User: stopped\nYou: (no answer: it was stopped)" in r
    assert "User: never closed\nYou: (no answer: it was stopped)" in r
    assert "User (looking at `shop.api`): 这是做什么的？\nYou: 收单" in r
    assert "[flow card shown: checkout: a.b -> c.d]" in r
    assert r.index("User: q5") < r.index("User: flow")  # oldest first
    assert chats.replay([]) == ""
    long = chats.replay([{"question": "q" * 9000, "aborted": False, "ended": 1.0, "events": []}])
    assert "q" * chats.REPLAY_ANSWER_CHARS + " […]" in long and len(long) < 5000


def test_a_switch_mid_answer_leaves_no_chat_on_the_new_session(project, tmp_path, monkeypatch):
    """The user picks another model while a question is starting: the new session must replay."""
    log = tmp_path / "pi.log"
    monkeypatch.setenv("FAKE_PI_LOG", str(log))
    config.grant_consent(project.root)
    chat = list(project.agent.ask("入口在哪？"))[0]["id"]
    real = project.agent._ensure_session

    def switched_meanwhile():
        got = real()
        project.choose_agent("pi", "zai/glm-6", "high")  # lands between taking the session and asking
        return got

    monkeypatch.setattr(project.agent, "_ensure_session", switched_meanwhile)
    list(project.agent.ask("接着说", chat=chat))
    monkeypatch.setattr(project.agent, "_ensure_session", real)
    assert project.agent._chat is None  # the new session holds nothing yet
    list(project.agent.ask("还有呢", chat=chat))
    assert "User: 入口在哪？" in _prompts(log)[-1]["message"]


def test_a_page_that_goes_away_mid_answer_stops_it_and_the_next_question_replays(project, tmp_path, monkeypatch):
    log = tmp_path / "pi.log"
    monkeypatch.setenv("FAKE_PI_LOG", str(log))
    config.grant_consent(project.root)
    chat = list(project.agent.ask("入口在哪？"))[0]["id"]
    answer = project.agent.ask("入口的细节", chat=chat)
    assert next(answer) == {"type": "chat", "id": chat}  # the page goes away before the answer comes
    old = project.agent._session
    answer.close()  # what the server does when the page disconnects
    assert project.agent._session is None and project.agent._chat is None
    assert not project.agent._run_lock.locked()
    turn = project.agent.history.turns(chat)[-1]
    assert turn["question"] == "入口的细节" and turn["aborted"] and turn["ended"]
    list(project.agent.ask("还在吗", chat=chat))
    assert project.agent._session is not old
    last = _prompts(log)[-1]["message"]
    assert "User: 入口在哪？" in last and "User: 入口的细节\nYou: (no answer: it was stopped)" in last


def test_a_dead_agent_process_makes_the_next_question_replay(project, tmp_path, monkeypatch):
    log = tmp_path / "pi.log"
    monkeypatch.setenv("FAKE_PI_LOG", str(log))
    config.grant_consent(project.root)
    chat = list(project.agent.ask("入口在哪？"))[0]["id"]
    assert project.agent._session.holds_context()
    proc = project.agent._session.proc.proc
    proc.kill()
    proc.wait(10)
    assert not project.agent._session.holds_context()
    list(project.agent.ask("接着说", chat=chat))
    assert "User: 入口在哪？" in _prompts(log)[-1]["message"]


def test_a_chat_deleted_while_asking_goes_on_in_a_new_one(project):
    history = project.agent.history
    chat, _ = history.start_turn(None, "q", [], "pi", "m", "")
    history.delete(chat)
    again, seq = history.start_turn(chat, "q2", [], "pi", "m", "")
    assert again != chat and seq == 0 and history.get(again)["title"] == "q2"


def test_a_damaged_history_is_set_aside_and_a_locked_one_is_not(tmp_path):
    import sqlite3

    import pytest

    from trigpoint import chats

    bad = tmp_path / "chats.db"
    bad.write_bytes(b"not a database" * 100)
    store = chats.ChatStore(bad)
    assert (tmp_path / "chats.db.broken").exists() and store.list() == []

    good = tmp_path / "locked.db"
    chats.ChatStore(good).start_turn(None, "keep me", [], "pi", "m", "")
    holder = sqlite3.connect(good)
    holder.execute("BEGIN EXCLUSIVE")
    try:
        with pytest.raises(sqlite3.OperationalError):
            chats.ChatStore(good)
    finally:
        holder.rollback()
        holder.close()
    assert not (tmp_path / "locked.db.broken").exists()
    assert [c["title"] for c in chats.ChatStore(good).list()] == ["keep me"]


def test_a_stop_that_comes_after_the_answer_does_not_stop_the_next_one(project, monkeypatch):
    config.grant_consent(project.root)
    answer = project.agent.ask("入口在哪？")
    chat = next(answer)["id"]
    for ev in answer:
        if ev["type"] == "done":
            project.agent.stop()  # the button was still there: the turn is being saved
    assert list(project.agent.ask("接着说", chat=chat))[-1] == {"type": "done", "aborted": False}
