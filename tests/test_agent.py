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
    assert events[0] == {"type": "tool", "name": "tp_grep", "input": {"pattern": "x"}}
    text = "".join(e["delta"] for e in events if e["type"] == "text_delta")
    assert text == "答案是 `shop.api.checkout`"
    assert events[-1]["type"] == "done"
    # same pi process is reused for the follow-up (conversation keeps context)
    pid = project.agent._session.proc.proc.pid
    # asked in the repository, with the user's AGENTS.md / CLAUDE.md like pi used directly; tools still read-only
    args = project.agent._session.proc.proc.args
    assert "--no-context-files" not in args and "--no-extensions" in args
    list(project.agent.ask("再说说"))
    assert project.agent._session.proc.proc.pid == pid
    project.agent.new_conversation()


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
    after = list(project.agent.ask("再说说"))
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
    events = list(project.agent.ask("结账怎么走？"))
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
