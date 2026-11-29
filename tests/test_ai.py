import json
import shutil

import pytest
from fastapi.testclient import TestClient

from tests import mock_claude
from trigpoint import ai
from trigpoint.server import Project, create_app

H = {"X-Trigpoint": "1"}


@pytest.fixture
def claude(monkeypatch):
    from trigpoint import backends
    monkeypatch.setattr(backends, "make", lambda name=None: mock_claude.FakeBackend())
    mock_claude.LOG.clear()
    mock_claude.RESPOND = mock_claude.default_respond
    yield mock_claude


def project_for(root):
    p = Project(root)
    p.ensure_index()
    return p


def explain(p):
    ai.set_enabled(p.root, True)
    rec = p.ai.run()
    assert rec is not None, p.ai.detail
    return rec


def test_off_by_default_and_waits_for_a_login(sample_root, claude, monkeypatch):
    monkeypatch.setattr(mock_claude.FakeBackend, "logged_in", False)
    p = project_for(sample_root)
    st = p.ai.status()
    assert st["enabled"] is False and st["logged_in"] is False
    assert p.ai.start() is False
    ai.set_enabled(p.root, True)
    assert p.ai.start() is False and p.ai.state == "no_login" and not claude.LOG
    ov = TestClient(create_app(p), base_url="http://127.0.0.1").get("/api/overview").json()
    assert all(not g["ai_name"] for g in ov["groups"]) and all(not n["ai_summary"] for n in ov["nodes"])


def test_run_names_summarises_and_infers(sample_root, claude):
    p = project_for(sample_root)
    rec = explain(p)
    assert rec["modules"] == 7 and rec["groups"] >= 2
    # the tokens the agent reported; what they cost is the agent's business (a key, a plan…)
    assert rec["input_tokens"] == 1000 * rec["calls"] and rec["output_tokens"] == 200 * rec["calls"]
    assert "cost_usd" not in rec
    req = claude.LOG[0]
    assert req["model"] == "claude-opus-5-5"
    assert req["tools"] == ["tp_submit_module"]  # no read tools, no shell: just the answer
    assert [b["tools"] for b in claude.LOG if "Name each directory" in b["messages"][0]["content"]][0] == [
        "tp_submit_groups"]
    assert "tp_submit_module" in req["messages"][0]["content"]

    c = TestClient(create_app(p), base_url="http://127.0.0.1")
    ov = c.get("/api/overview").json()
    grp = next(g for g in ov["groups"] if g["id"] == "pkg:shop/payments")
    assert grp["ai_name"] == "名字:shop/payments"
    api_node = next(n for n in ov["nodes"] if n["id"] == "shop.api")
    assert api_node["ai_summary"] == "shop.api 的摘要" and api_node["ai_picked"] == 1

    # `order.save()` was ambiguous (one candidate by name); the model picked it, with evidence
    sym = c.get("/api/symbol/shop.api.checkout").json()
    assert sym["ai_summary"] == "shop.api.checkout 做的事"
    picked = next(x for x in sym["callees"] if x["id"] == "shop.models.Base.save" and x["tier"] == "inferred")
    ev = picked["evidence"][0]
    assert ev["type"] == "pick" and ev["line"] == 7 and ev["code"] == "order.save()" and ev["confidence"] == "high"
    # `session.record()` matched two repo functions by name; the model said neither
    assert not any(x["tier"] == "inferred" and x["id"].endswith(".record") for x in sym["callees"])
    # static edges are untouched: the ambiguous candidate edge is still there, separately
    assert any(x["id"] == "shop.models.Base.save" and x["tier"] == "ambiguous" for x in sym["callees"])

    s = c.get("/api/status").json()["summary"]
    assert s["ai"]["picked"] == 2 and s["ai"]["coverage"] > s["coverage"]


def test_cache_makes_reruns_free_and_incremental(sample_root, claude, tmp_path):
    root = tmp_path / "sample"
    shutil.copytree(sample_root, root)
    p = project_for(root)
    explain(p)
    n = len(claude.LOG)
    rec = explain(p)
    assert rec["calls"] == 0 and len(claude.LOG) == n
    assert p.store.ai_notes()["shop.api"]["summary"] == "shop.api 的摘要"

    # edit one file: re-index keeps everything else, and only that module is asked again
    f = root / "shop" / "payments" / "fees.py"
    f.write_text(f.read_text() + "\n\ndef waive(order):\n    return 0\n")
    assert p.ensure_index()
    assert "shop.api" in p.store.ai_notes()  # back from the cache straight after re-indexing
    assert p.ai.pending["modules"] == 1 and p.ai.pending["groups"] == 0  # names follow membership, not content
    rec = explain(p)
    asked = [b["messages"][0]["content"] for b in claude.LOG[n:]]
    assert rec["modules"] == 1 and len(asked) == 1 and "Module `shop.payments.fees`" in asked[0]


def test_answers_are_checked_against_the_index(sample_root, claude):
    def respond(body):
        prompt = body["messages"][0]["content"]
        if "Name each directory" in prompt:
            return {"groups": []}
        if "Module `shop.api`" not in prompt:
            return {"summary": "", "symbols": [], "calls": [], "links": []}
        return {
            "summary": "ok",
            "symbols": [{"id": "shop.models.Order", "summary": "not in this module"},
                        {"id": "shop.api.checkout", "summary": "fine"}],
            "calls": [{"site": 1, "target": "shop.payments.gateway.charge", "confidence": "high", "reason": "not a candidate"},
                      {"site": 2, "target": "shop.payments.fees.Refund.record", "confidence": "low", "reason": "guess"},
                      {"site": 99, "target": "x", "confidence": "high", "reason": "no such site"}],
            "links": [{"from": "shop.api.checkout", "to": "shop.payments.fees.compute", "kind": "callback",
                       "line": 9, "quote": "register(compute)", "reason": "made up"},
                      {"from": "shop.api.checkout", "to": "nonexistent_fn", "kind": "callback",
                       "line": 9, "quote": "charge(order)", "reason": "unknown target"},
                      {"from": "shop.models.Order", "to": "shop.payments.gateway.charge", "kind": "other",
                       "line": 9, "quote": "charge(order)", "reason": "wrong module"}],
        }

    claude.RESPOND = respond
    p = project_for(sample_root)
    explain(p)
    notes = p.store.ai_notes()
    assert notes["shop.api.checkout"]["summary"] == "fine" and "shop.models.Order" not in notes
    assert p.store.query("SELECT COUNT(*) n FROM edges WHERE source='ai'")[0]["n"] == 0


def test_hidden_links_need_the_quoted_code(tmp_path, claude):
    root = tmp_path / "repo"
    root.mkdir()
    (root / "worker.py").write_text(
        "import threading\n\n\ndef loop():\n    return 1\n\n\ndef start():\n"
        "    t = threading.Thread(target=loop)\n    t.start()\n")

    def respond(body):
        prompt = body["messages"][0]["content"]
        if "Name each directory" in prompt:
            return {"groups": []}
        return {"summary": "后台线程", "symbols": [], "calls": [], "links": [
            {"from": "worker.start", "to": "loop", "kind": "callback", "line": 8,
             "quote": "threading.Thread(target=loop)", "reason": "作为线程入口传入"},
            {"from": "worker.start", "to": "loop", "kind": "callback", "line": 3,
             "quote": "loop()", "reason": "wrong line"}]}

    claude.RESPOND = respond
    p = project_for(root)
    explain(p)
    rows = p.store.query("SELECT src, dst, tier, line, note FROM edges WHERE source='ai'")
    assert len(rows) == 1
    r = rows[0]
    note = json.loads(r["note"])
    assert (r["src"], r["dst"], r["tier"], r["line"]) == ("worker.start", "worker.loop", "inferred", 9)
    assert note["type"] == "link" and note["kind"] == "callback" and "Thread(target=loop)" in note["code"]
    s = p.store.summary()["ai"]
    assert s["links"] == 1 and s["picked"] == 0


def test_endpoints_enable_disable(sample_root, claude):
    p = project_for(sample_root)
    c = TestClient(create_app(p), base_url="http://127.0.0.1")
    assert c.post("/api/ai/enable").status_code == 403
    st = c.post("/api/ai/enable", headers=H).json()
    assert st["enabled"] is True
    p.ai.wait(20)
    assert p.ai.state == "done", p.ai.detail
    assert c.get("/api/status").json()["ai"]["last_run"]["modules"] == 7
    n = len(claude.LOG)
    c.post("/api/ai/disable", headers=H)
    assert p.store.ai_notes() == {} and p.store.summary()["ai"]["picked"] == 0
    c.post("/api/ai/enable", headers=H)  # cached: back without a single request
    p.ai.wait(20)
    assert len(claude.LOG) == n and "shop.api" in p.store.ai_notes()


def test_global_off(sample_root, claude, monkeypatch):
    monkeypatch.setenv("TRIGPOINT_AI", "0")
    p = project_for(sample_root)
    c = TestClient(create_app(p), base_url="http://127.0.0.1")
    assert c.post("/api/ai/enable", headers=H).status_code == 409
    assert c.get("/api/status").json()["ai"]["available"] is False


def test_links_must_name_their_target(tmp_path, claude):
    root = tmp_path / "repo"
    root.mkdir()
    (root / "worker.py").write_text(
        "import threading\n\n\ndef loop():\n    return 1\n\n\ndef other():\n    return 2\n\n\ndef start():\n"
        "    t = threading.Thread(target=loop)\n    t.start()\n    return t\n")

    def respond(body):
        if "Name each directory" in body["messages"][0]["content"]:
            return {"groups": []}
        return {"summary": "", "symbols": [], "calls": [], "links": [
            # real line, but it says nothing about `other`
            {"from": "worker.start", "to": "other", "kind": "callback", "line": 13,
             "quote": "t = threading.Thread(target=loop)", "reason": "wrong target"},
            # a fragment proves nothing
            {"from": "worker.start", "to": "loop", "kind": "callback", "line": 14, "quote": "t.", "reason": "too short"}]}

    claude.RESPOND = respond
    p = project_for(root)
    explain(p)
    assert p.store.query("SELECT COUNT(*) n FROM edges WHERE source='ai'")[0]["n"] == 0


def test_turning_off_globally_clears_the_map_on_next_start(sample_root, claude, monkeypatch):
    p = project_for(sample_root)
    explain(p)
    assert p.store.ai_notes()
    monkeypatch.setenv("TRIGPOINT_AI", "0")
    p2 = Project(sample_root)  # fresh index: no re-index happens
    assert not p2.ensure_index()
    ov = TestClient(create_app(p2), base_url="http://127.0.0.1").get("/api/overview").json()
    assert all(not g["ai_name"] for g in ov["groups"]) and all(not n["ai_summary"] for n in ov["nodes"])
    assert p2.store.query("SELECT COUNT(*) n FROM edges WHERE source='ai'")[0]["n"] == 0


def test_picks_drop_when_a_precise_pass_resolves_the_site(sample_root, claude):
    p = project_for(sample_root)
    explain(p)
    assert p.store.summary()["ai"]["picked"] == 2
    sites = p.store.call_sites()
    for cs in sites:
        if cs.name == "save":
            cs.tier, cs.targets, cs.via = "resolved", ["shop.models.Base.save"], "scip"
    p.store.replace_calls(sites, {"at": 0})
    p.precise.on_done()  # what Precise.run calls after a pass
    assert p.store.summary()["ai"]["picked"] == 1
    picks = p.store.query("SELECT src, dst FROM edges WHERE source='ai'")
    assert ("shop.api.checkout", "shop.models.Base.save") not in {(r["src"], r["dst"]) for r in picks}


def test_explain_cli_fails_when_every_request_fails(sample_root, claude, tmp_path, capsys):
    def respond(body):
        return {"__status__": 400}

    root = tmp_path / "sample"
    shutil.copytree(sample_root, root)
    claude.RESPOND = respond
    from trigpoint.cli import main
    assert main(["explain", str(root)]) == 1
    assert "失败" in capsys.readouterr().out


def test_any_model_runs_to_the_end(sample_root, claude, monkeypatch):
    # e.g. a coding plan's model: Trigpoint neither prices nor caps it, the agent manages the quota
    monkeypatch.setenv("TRIGPOINT_AI_MODEL", "some-new-model")
    p = project_for(sample_root)
    explain(p)
    st = p.ai.status()
    assert p.ai.state == "done" and st["pending"] == {"modules": 0, "groups": 0}
    assert {b["model"] for b in claude.LOG} == {"some-new-model"}


def test_stop_is_not_a_failure(sample_root, claude, monkeypatch):
    import threading
    gate = threading.Event()

    def respond(body):
        gate.wait(5)
        return mock_claude.default_respond(body)

    monkeypatch.setattr(ai, "CONCURRENCY", 1)
    claude.RESPOND = respond
    p = project_for(sample_root)
    ai.set_enabled(p.root, True)
    assert p.ai.start() is True
    for _ in range(100):
        if claude.LOG:
            break
        gate.wait(0.05)
    import time
    t0 = time.time()
    p.ai.stop()
    p.ai.wait(10)
    assert time.time() - t0 < 3  # the request in flight was cut off, not waited for
    gate.set()
    st = p.ai.status()
    assert st["state"] == "idle" and "停止" in st["detail"]
    assert not st["errors"] and (st["last_run"] or {}).get("failed", 0) == 0
    left = p.ai.pending["modules"]
    assert left > 0  # what it didn't get to is still pending
    claude.RESPOND = mock_claude.default_respond
    q = project_for(sample_root)  # e.g. after a restart: picks up where it stopped
    rec = explain(q)
    assert q.ai.state == "done" and rec["modules"] == left


def test_a_directory_waits_until_its_modules_are_explained(sample_root, claude, monkeypatch):
    monkeypatch.setattr(ai, "CONCURRENCY", 1)

    def respond(body):
        if "Module `shop.payments." in body["messages"][0]["content"]:
            return {"__status__": 400}
        return mock_claude.default_respond(body)

    claude.RESPOND = respond
    p = project_for(sample_root)
    explain(p)
    ov = TestClient(create_app(p), base_url="http://127.0.0.1").get("/api/overview").json()
    named = {g["id"]: g["ai_name"] for g in ov["groups"]}
    assert not named["pkg:shop/payments"] and not named.get("pkg:shop")  # nor its parent
    assert p.ai.pending["groups"] >= 2
    claude.RESPOND = mock_claude.default_respond
    explain(p)
    ov = TestClient(create_app(p), base_url="http://127.0.0.1").get("/api/overview").json()
    assert next(g for g in ov["groups"] if g["id"] == "pkg:shop/payments")["ai_name"] == "名字:shop/payments"
    assert p.ai.pending["groups"] == 0


def test_explain_cli_hands_off_to_an_open_map(sample_root, claude, monkeypatch, capsys):
    from trigpoint import cli
    posted = []
    monkeypatch.setattr(cli, "_running_instance", lambda root: "http://127.0.0.1:1")
    monkeypatch.setattr(cli, "_get", lambda url: {"pending": {"modules": 0, "groups": 0}, "model": "m"})
    monkeypatch.setattr(cli, "_post", lambda url: posted.append(url) or {"state": "running", "detail": "准备中"})
    assert cli.main(["explain", str(sample_root)]) == 0
    assert posted == ["http://127.0.0.1:1/api/ai/enable"] and not claude.LOG
    out = capsys.readouterr().out
    assert "通过 agent 后端（agent 后端，模型 m）" in out and "{backend}" not in out and "已经在为" in out


def test_a_directory_of_only_tests_does_not_hold_up_its_parents(sample_root, claude, tmp_path):
    root = tmp_path / "sample"
    shutil.copytree(sample_root, root)
    (root / "shop" / "checks").mkdir()
    (root / "shop" / "checks" / "test_smoke.py").write_text("def test_ok():\n    assert True\n")
    p = project_for(root)
    explain(p)
    assert p.ai.pending["groups"] == 0 and p.ai.state == "done"
    ov = TestClient(create_app(p), base_url="http://127.0.0.1").get("/api/overview").json()
    named = {g["id"]: g["ai_name"] for g in ov["groups"]}
    assert named["pkg:shop/payments"] and not named.get("pkg:shop/checks")


def test_rate_limits_are_retried_not_failed(sample_root, claude, monkeypatch):
    from trigpoint.ai.llm import LLM, RateLimited
    monkeypatch.setattr(ai, "RATE_LIMIT_WAIT", 0)
    monkeypatch.setattr(ai, "CONCURRENCY", 1)
    real = LLM.submit
    hits = {"n": 0}

    def flaky(self, *a, **k):
        hits["n"] += 1
        if hits["n"] <= 6:
            raise RateLimited("模型服务限流，稍后重试")
        return real(self, *a, **k)

    monkeypatch.setattr(LLM, "submit", flaky)
    p = project_for(sample_root)
    rec = explain(p)
    assert p.ai.state == "done" and rec["failed"] == 0 and rec["modules"] == 7


def test_explain_cli_asks_before_handing_off(sample_root, claude, monkeypatch, capsys):
    from trigpoint import cli
    posted = []
    monkeypatch.setattr(cli, "_running_instance", lambda root: "http://127.0.0.1:1")
    monkeypatch.setattr(cli, "_get", lambda url: {"pending": {"modules": 3, "groups": 1},
                                                  "backend": "pi", "model": "zai/glm-5"})
    monkeypatch.setattr(cli, "_post", lambda url: posted.append(url) or {"state": "running"})
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda _: "n")
    assert cli.main(["explain", str(sample_root)]) == 1 and posted == []
    out = capsys.readouterr().out
    assert "3 个模块、1 个目录" in out and "pi · zai/glm-5" in out and "$" not in out


def test_a_link_cannot_restate_a_direct_call(tmp_path, claude):
    # `job.run()` has 14 same-named candidates: too many to pick from, so it stays unresolved
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "__init__.py").write_text("")
    (tmp_path / "app" / "jobs.py").write_text(
        "".join(f"class J{i}:\n    def run(self):\n        return {i}\n\n\n" for i in range(14)))
    (tmp_path / "app" / "main.py").write_text("def go(job):\n    return job.run()\n")

    def respond(body):
        d = mock_claude.default_respond(body)
        if "Module `app.main`" in body["messages"][0]["content"]:
            d["links"] = [{"from": "app.main.go", "to": "app.jobs.J3.run", "kind": "other",
                           "line": 2, "quote": "return job.run()", "reason": "a direct call, posing as a hidden link"}]
        return d

    claude.RESPOND = respond
    p = project_for(tmp_path)
    explain(p)
    assert p.store.query("SELECT COUNT(*) n FROM edges WHERE source='ai'")[0]["n"] == 0


def test_a_module_that_keeps_failing_stops_holding_up_its_directory(sample_root, claude, monkeypatch):
    monkeypatch.setattr(ai, "CONCURRENCY", 1)
    fail = {"on": True}

    def respond(body):
        if fail["on"] and "Module `shop.payments.fees`" in body["messages"][0]["content"]:
            return {"__status__": 400}
        return mock_claude.default_respond(body)

    claude.RESPOND = respond
    p = project_for(sample_root)

    def name():
        ov = TestClient(create_app(p), base_url="http://127.0.0.1").get("/api/overview").json()
        return next(g for g in ov["groups"] if g["id"] == "pkg:shop/payments")["ai_name"]

    explain(p)
    assert not name()
    explain(p)  # the same content failed twice: name the directory from the rest
    assert name() == "名字:shop/payments" and p.ai.pending == {**p.ai.pending, "modules": 1, "groups": 0}
    fail["on"] = False
    n = len(claude.LOG)
    explain(p)  # once it is explained, the directory is named again with the full picture
    assert any("Name each directory" in b["messages"][0]["content"] and "pkg:shop/payments" in
               b["messages"][0]["content"] for b in claude.LOG[n:])
    assert p.ai.pending["modules"] == 0 and p.ai.pending["groups"] == 0


def test_a_dispatch_table_link_lands_on_the_line_that_names_the_target(tmp_path, claude):
    root = tmp_path / "repo"
    root.mkdir()
    (root / "ops.py").write_text(
        "from calc import add\n\n\ndef run(op, x):\n    handlers = {\n        \"add\": add,\n    }\n"
        "    return handlers[op](x)\n")
    (root / "calc.py").write_text("def add(x):\n    return x + 1\n")

    def respond(body):
        if "Name each directory" in body["messages"][0]["content"]:
            return {"groups": []}
        if "Module `ops`" not in body["messages"][0]["content"]:
            return {"summary": "", "symbols": [], "calls": [], "links": []}
        return {"summary": "", "symbols": [], "calls": [], "links": [
            {"from": "ops.run", "to": "calc.add", "kind": "dispatch", "line": 8,
             "quote": "return handlers[op](x)", "reason": "table dispatch"},
            {"from": "ops", "to": "calc.add", "kind": "other", "line": 1,
             "quote": "from calc import add", "reason": "an import, posing as a hidden link"},
            {"from": "ops.run", "to": "calc.add", "kind": "dispatch", "line": 40,
             "quote": "return handlers[op](x)", "reason": "past the end of the file"}]}

    claude.RESPOND = respond
    p = project_for(root)
    explain(p)
    rows = p.store.query("SELECT src, dst, line FROM edges WHERE source='ai'")
    assert [(r["src"], r["dst"], r["line"]) for r in rows] == [("ops.run", "calc.add", 6)]


def test_automatic_runs_do_not_resend_content_that_keeps_failing(sample_root, claude, monkeypatch):
    monkeypatch.setattr(ai, "CONCURRENCY", 1)

    def respond(body):
        if "Module `shop.payments.fees`" in body["messages"][0]["content"]:
            return {"__status__": 400}
        return mock_claude.default_respond(body)

    claude.RESPOND = respond
    p = project_for(sample_root)
    explain(p)
    explain(p)  # failed twice on the same content
    n = len(claude.LOG)
    assert p.ai.start(auto=True) is True
    p.ai.wait(30)
    assert not any("Module `shop.payments.fees`" in b["messages"][0]["content"] for b in claude.LOG[n:])
    explain(p)  # an explicit run still tries it
    assert any("Module `shop.payments.fees`" in b["messages"][0]["content"] for b in claude.LOG[n:])


def test_line_numbers_match_the_index_past_a_form_feed(tmp_path, claude):
    root = tmp_path / "repo"
    root.mkdir()
    (root / "w.py").write_text("import threading\n\x0c\n\ndef loop():\n    return 1\n\n\ndef start():\n"
                               "    t = threading.Thread(target=loop)\n    return t\n")

    def respond(body):
        if "Name each directory" in body["messages"][0]["content"]:
            return {"groups": []}
        return {"summary": "", "symbols": [], "calls": [], "links": [
            {"from": "w.start", "to": "loop", "kind": "callback", "line": 9,
             "quote": "t = threading.Thread(target=loop)", "reason": "thread target"}]}

    claude.RESPOND = respond
    p = project_for(root)
    explain(p)
    rows = p.store.query("SELECT src, dst, line FROM edges WHERE source='ai'")
    assert [(r["src"], r["dst"], r["line"]) for r in rows] == [("w.start", "w.loop", 9)]


def test_a_missing_login_does_not_count_against_the_content(sample_root, claude, monkeypatch):
    monkeypatch.setattr(ai, "CONCURRENCY", 1)
    claude.RESPOND = lambda body: {"__status__": 401}
    p = project_for(sample_root)
    ai.set_enabled(p.root, True)
    p.ai.run()
    p.ai.run()
    assert p.ai.state == "error"
    claude.RESPOND = mock_claude.default_respond
    n = len(claude.LOG)
    assert p.ai.start(auto=True) is True  # e.g. after the user logs in again
    p.ai.wait(30)
    assert p.ai.state == "done" and len(claude.LOG) - n >= 7


def test_a_link_cannot_cite_a_multiline_import(tmp_path, claude):
    root = tmp_path / "repo"
    root.mkdir()
    (root / "calc.py").write_text("def add_numbers(x):\n    return x + 1\n")
    (root / "ops.py").write_text("from calc import (\n    add_numbers,\n)\n\n\ndef run(x):\n    return x\n")

    def respond(body):
        if "Name each directory" in body["messages"][0]["content"]:
            return {"groups": []}
        return {"summary": "", "symbols": [], "calls": [], "links": [
            {"from": "ops", "to": "calc.add_numbers", "kind": "other", "line": 2,
             "quote": "add_numbers,", "reason": "an import continuation line"}]}

    claude.RESPOND = respond
    p = project_for(root)
    explain(p)
    assert p.store.query("SELECT COUNT(*) n FROM edges WHERE source='ai'")[0]["n"] == 0


def test_off_and_straight_back_on_really_runs(sample_root, claude):
    import threading
    gate = threading.Event()

    def respond(body):
        gate.wait(5)
        return mock_claude.default_respond(body)

    claude.RESPOND = respond
    p = project_for(sample_root)
    c = TestClient(create_app(p), base_url="http://127.0.0.1")
    assert c.post("/api/ai/enable", headers=H).json()["state"] == "running"
    for _ in range(100):
        if claude.LOG:
            break
        gate.wait(0.05)
    c.post("/api/ai/disable", headers=H)
    claude.RESPOND = mock_claude.default_respond
    gate.set()
    assert c.post("/api/ai/enable", headers=H).json()["state"] == "running"
    p.ai.wait(30)
    assert p.ai.state == "done" and p.ai.pending["modules"] == 0


def test_links_in_a_javascript_repo(tmp_path, claude):
    (tmp_path / "calc.js").write_text("function addNumbers(x) {\n  return x + 1;\n}\nmodule.exports = { addNumbers };\n")
    (tmp_path / "ops.js").write_text("const { addNumbers } = require('./calc');\n\nfunction run(xs) {\n"
                                     "  return xs.map(addNumbers);\n}\nmodule.exports = { run };\n")

    def respond(body):
        if "Name each directory" in body["messages"][0]["content"]:
            return {"groups": []}
        if "Module `ops.js`" not in body["messages"][0]["content"]:
            return {"summary": "", "symbols": [], "calls": [], "links": []}
        return {"summary": "", "symbols": [], "calls": [], "links": [
            {"from": "ops.js#run", "to": "addNumbers", "kind": "callback", "line": 4,
             "quote": "return xs.map(addNumbers);", "reason": "passed to map"},
            {"from": "ops.js", "to": "calc.js#addNumbers", "kind": "other", "line": 1,
             "quote": "const { addNumbers } = require('./calc');", "reason": "a require, posing as a hidden link"}]}

    claude.RESPOND = respond
    p = project_for(tmp_path)
    explain(p)
    rows = p.store.query("SELECT src, dst, line FROM edges WHERE source='ai'")
    assert [(r["src"], r["dst"], r["line"]) for r in rows] == [("ops.js#run", "calc.js#addNumbers", 4)]


def test_a_damaged_cache_does_not_stop_the_map(sample_root, claude):
    from trigpoint import config
    p = project_for(sample_root)
    path = config.project_dir(p.root) / "ai.db"
    p.ai.cache.conn.close()
    path.write_bytes(b"this is not a sqlite database" * 100)
    q = project_for(sample_root)  # restart
    assert (path.parent / "ai.db.broken").exists()
    explain(q)
    assert q.ai.state == "done"


def test_logging_in_and_rechecking_starts_a_waiting_run(sample_root, claude, monkeypatch):
    monkeypatch.setattr(mock_claude.FakeBackend, "logged_in", False)
    p = project_for(sample_root)
    c = TestClient(create_app(p), base_url="http://127.0.0.1")
    assert c.post("/api/ai/enable", headers=H).json()["state"] == "no_login"
    c.post("/api/agent/recheck", headers=H)  # still not logged in: nothing starts
    assert p.ai.state == "no_login" and not claude.LOG
    monkeypatch.setattr(mock_claude.FakeBackend, "logged_in", True)  # the user logs in to the agent
    assert c.post("/api/agent/recheck", headers=H).json()["agent"]["logged_in"]
    p.ai.wait(30)
    assert p.ai.state == "done" and claude.LOG


def test_a_missing_login_found_after_installing_the_agent_asks_to_log_in(sample_root, claude, monkeypatch):
    # e.g. the bundled pi was only just downloaded: its login can only be checked now
    ready = {"v": False}
    monkeypatch.setattr(mock_claude.FakeBackend, "ready", lambda self: ready["v"])
    monkeypatch.setattr(mock_claude.FakeBackend, "preparing", lambda self: not ready["v"])
    monkeypatch.setattr(mock_claude.FakeBackend, "prepare_async", lambda self: ready.update(v=True))
    monkeypatch.setattr(mock_claude.FakeBackend, "logged_in", False)
    p = project_for(sample_root)
    ai.set_enabled(p.root, True)
    assert p.ai.start() is True  # not installed yet: nothing to check the login with
    p.ai.wait(30)
    assert p.ai.state == "no_login" and not claude.LOG
    monkeypatch.setattr(mock_claude.FakeBackend, "logged_in", True)
    assert p.ai.status()["state"] == "idle"  # logged in now: ready to go again


def test_a_run_with_nothing_to_ask_keeps_the_last_runs_numbers(sample_root, claude):
    p = project_for(sample_root)
    first = explain(p)
    assert first["calls"] > 0
    explain(p)  # everything cached, e.g. started again by a recheck or a restart
    assert p.ai.status()["last_run"] == first
