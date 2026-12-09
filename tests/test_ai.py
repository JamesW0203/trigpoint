import json
import shutil
import sqlite3
import time

import pytest
from fastapi.testclient import TestClient

from tests import mock_claude
from trigpoint import ai, config
from trigpoint.server import Project, create_app

H = {"X-Trigpoint": "1"}


@pytest.fixture
def claude(monkeypatch):
    from trigpoint import backends
    monkeypatch.setattr(backends, "make", lambda name=None: mock_claude.FakeBackend())
    mock_claude.LOG.clear()
    mock_claude.RESPOND = mock_claude.default_respond
    yield mock_claude


def project_for(root, consent=True):
    p = Project(root)
    p.ensure_index()
    if consent:
        config.grant_consent(p.root)
    return p


def follow(p, ident, again=False, timeout=20):
    """Ask about ``ident`` and wait for the background request, like the detail panel polls."""
    r = p.ai.explain(ident, again=again)
    deadline = time.time() + timeout
    while r["state"] == "running" and time.time() < deadline:
        time.sleep(0.02)
        r = p.ai.explain(ident)
    return r


def explain(p, ident):
    r = follow(p, ident)
    assert r["state"] == "done", r
    return r


def asked(log=None):
    return [b["messages"][0]["content"] for b in (mock_claude.LOG if log is None else log)]


def test_nothing_is_asked_until_something_is_opened(sample_root, claude):
    p = project_for(sample_root)
    c = TestClient(create_app(p), base_url="http://127.0.0.1")
    c.get("/api/overview")
    c.get("/api/source/shop/api.py")
    c.get("/api/symbol/shop.api.checkout")
    c.post("/api/reindex", headers=H)
    assert not claude.LOG  # indexing, opening and browsing the map never wait for or call the model
    assert c.get("/api/status").json()["ai"]["available"] is True


def test_a_module_is_explained_when_asked_and_only_that_module(sample_root, claude):
    p = project_for(sample_root)
    c = TestClient(create_app(p), base_url="http://127.0.0.1")
    assert c.post("/api/ai/explain", json={"id": "shop.api"}).status_code == 403
    assert c.post("/api/ai/explain", json={"id": "nope"}, headers=H).status_code == 404
    first = c.post("/api/ai/explain", json={"id": "shop.api.checkout"}, headers=H).json()
    assert first["target"] == "shop.api" and first["kind"] == "module" and first["state"] == "running"
    r = explain(p, "shop.api.checkout")  # a symbol stands for its module
    assert r["notes"]["shop.api"]["summary"] == "shop.api 的摘要"
    assert r["notes"]["shop.api.checkout"]["summary"] == "shop.api.checkout 做的事"
    assert r["edges"] >= 1
    assert len(claude.LOG) == 1 and "Module `shop.api`" in asked()[0]
    done = c.post("/api/ai/explain", json={"id": "shop.api"}, headers=H).json()  # what the detail panel reads
    assert done["state"] == "done" and done["notes"]["shop.api"]["summary"] == "shop.api 的摘要" and done["edges"] >= 1
    assert c.post("/api/ai/explain", json={"id": "pkg:nope"}, headers=H).status_code == 404
    req = claude.LOG[0]
    assert req["model"] == "claude-opus-5-5" and req["tools"] == ["tp_submit_module"]
    # summaries come from the code alone: never with the user's CLAUDE.md / AGENTS.md, memory or skills
    assert p.ai.backend.sessions and not any(s.user_context for s in p.ai.backend.sessions)

    ov = c.get("/api/overview").json()
    api_node = next(n for n in ov["nodes"] if n["id"] == "shop.api")
    assert api_node["ai_summary"] == "shop.api 的摘要" and api_node["ai_picked"] == 1
    assert all(not n["ai_summary"] for n in ov["nodes"] if n["id"] != "shop.api")

    # `order.save()` was ambiguous (one candidate by name); the model picked it, with evidence
    sym = c.get("/api/symbol/shop.api.checkout").json()
    picked = next(x for x in sym["callees"] if x["id"] == "shop.models.Base.save" and x["tier"] == "inferred")
    ev = picked["evidence"][0]
    assert ev["type"] == "pick" and ev["line"] == 7 and ev["code"] == "order.save()" and ev["confidence"] == "high"
    # `session.record()` matched two repo functions by name; the model said neither
    assert not any(x["tier"] == "inferred" and x["id"].endswith(".record") for x in sym["callees"])
    # static edges are untouched: the ambiguous candidate edge is still there, separately
    assert any(x["id"] == "shop.models.Base.save" and x["tier"] == "ambiguous" for x in sym["callees"])


def test_the_cache_answers_unchanged_code_and_reasks_edited_code(sample_root, claude, tmp_path):
    root = tmp_path / "sample"
    shutil.copytree(sample_root, root)
    p = project_for(root)
    explain(p, "shop.payments.fees")
    explain(p, "shop.payments.fees")
    assert len(claude.LOG) == 1
    q = project_for(root)  # a restart shows it straight away, without asking
    assert q.store.ai_notes()["shop.payments.fees"]["summary"] == "shop.payments.fees 的摘要"
    assert q.ai.explain("shop.payments.fees")["state"] == "done" and len(claude.LOG) == 1

    f = root / "shop" / "payments" / "fees.py"
    f.write_text(f.read_text() + "\n\ndef waive(order):\n    return 0\n")
    assert q.ensure_index()
    assert "shop.payments.fees" not in q.store.ai_notes()  # it describes code that is gone
    r = explain(q, "shop.payments.fees")
    assert len(claude.LOG) == 2 and "def waive" in asked()[1]
    assert r["notes"]["shop.payments.fees"]["summary"]


def test_a_file_edited_since_indexing_is_reindexed_before_it_is_sent(sample_root, claude, tmp_path):
    root = tmp_path / "sample"
    shutil.copytree(sample_root, root)
    p = project_for(root)
    f = root / "shop" / "api.py"
    f.write_text("\n\n" + f.read_text())  # every line moves down by two
    explain(p, "shop.api")
    ev = json.loads(p.store.query("SELECT note FROM edges WHERE source='ai' AND dst='shop.models.Base.save'")[0]["note"])
    assert ev["line"] == 9 and ev["code"] == "order.save()"


def test_a_directory_is_named_from_its_layout_without_source(sample_root, claude):
    p = project_for(sample_root)
    c = TestClient(create_app(p), base_url="http://127.0.0.1")
    r = explain(p, "pkg:shop/payments")
    assert r["kind"] == "group" and r["notes"]["pkg:shop/payments"]["title"] == "名字:shop/payments"
    prompt = asked()[0]
    assert claude.LOG[0]["tools"] == ["tp_submit_groups"]
    assert "file gateway.py" in prompt and "defines" in prompt
    assert "def " not in prompt and "import " not in prompt  # names only: no source goes out
    assert len(claude.LOG) == 1  # no module had to be explained first
    grp = next(g for g in c.get("/api/overview").json()["groups"] if g["id"] == "pkg:shop/payments")
    assert grp["ai_name"] == "名字:shop/payments" and grp["full"] == "shop/payments"  # the path stays too
    explain(p, "pkg:shop/payments")
    assert len(claude.LOG) == 1


def test_a_parent_directory_sees_its_named_children(sample_root, claude):
    p = project_for(sample_root)
    explain(p, "pkg:shop/payments")
    explain(p, "pkg:shop")
    assert "subdirectory shop/payments: 名字:shop/payments" in asked()[1]


def test_asking_about_a_module_explains_it(sample_root, claude):
    claude.RESPOND = lambda body: (mock_claude.default_respond(body) if "Module `" in body["messages"][0]["content"]
                                   else {"summary": "", "symbols": [], "calls": [], "links": []})  # the Q&A itself
    p = project_for(sample_root)
    c = TestClient(create_app(p), base_url="http://127.0.0.1")
    c.post("/api/agent/ask", json={"question": "这是做什么的？", "focus": ["shop.models.Order"]}, headers=H)
    deadline = time.time() + 20
    while "shop.models" not in p.store.ai_notes() and time.time() < deadline:
        time.sleep(0.02)
    assert any("Module `shop.models`" in m for m in asked())


def test_asking_about_a_box_selection_explains_none_of_it(sample_root, claude):
    claude.RESPOND = lambda body: {"summary": "", "symbols": [], "calls": [], "links": []}
    p = project_for(sample_root)
    c = TestClient(create_app(p), base_url="http://127.0.0.1")
    c.post("/api/agent/ask", json={"question": "这几个是什么关系？", "focus": ["shop.api", "shop.models"]}, headers=H)
    assert not p.ai._jobs  # explain() registers a job before it returns: none was started
    assert not any("Module `" in m for m in asked())


def test_consent_comes_first(sample_root, claude):
    p = project_for(sample_root, consent=False)
    r = p.ai.explain("shop.api")
    assert r["state"] == "consent" and "选中或点开" in r["detail"] and not claude.LOG
    config.grant_consent(p.root)  # the same consent as the Q&A
    explain(p, "shop.api")


def test_a_missing_login_is_said_and_nothing_is_sent(sample_root, claude, monkeypatch):
    monkeypatch.setattr(mock_claude.FakeBackend, "logged_in", False)
    p = project_for(sample_root)
    assert p.ai.explain("shop.api")["state"] == "no_login" and not claude.LOG
    monkeypatch.setattr(mock_claude.FakeBackend, "logged_in", True)
    explain(p, "shop.api")


def test_a_login_found_missing_after_installing_the_agent(sample_root, claude, monkeypatch):
    # e.g. the bundled pi was only just downloaded: its login can only be checked now
    ready = {"v": False}
    monkeypatch.setattr(mock_claude.FakeBackend, "ready", lambda self: ready["v"])
    monkeypatch.setattr(mock_claude.FakeBackend, "preparing", lambda self: not ready["v"])
    monkeypatch.setattr(mock_claude.FakeBackend, "prepare_async", lambda self: ready.update(v=True))
    monkeypatch.setattr(mock_claude.FakeBackend, "logged_in", False)
    p = project_for(sample_root)
    assert follow(p, "shop.api")["state"] == "no_login" and not claude.LOG


def test_a_failure_stays_until_retried(sample_root, claude):
    claude.RESPOND = lambda body: {"__status__": 400}
    p = project_for(sample_root)
    r = follow(p, "shop.api")
    assert r["state"] == "error" and "400" in r["detail"]
    assert p.ai.explain("shop.api")["state"] == "error" and len(claude.LOG) == 1  # following it doesn't resend
    claude.RESPOND = mock_claude.default_respond
    assert follow(p, "shop.api", again=True)["state"] == "done" and len(claude.LOG) == 2


def test_several_at_once_share_the_pool(sample_root, claude, monkeypatch):
    monkeypatch.setattr(ai, "CONCURRENCY", 1)
    p = project_for(sample_root)
    for m in ("shop.api", "shop.models", "shop.payments.fees"):
        p.ai.explain(m)
    for m in ("shop.api", "shop.models", "shop.payments.fees"):
        explain(p, m)
    assert len(claude.LOG) == 3 and {"shop.api", "shop.models", "shop.payments.fees"} <= set(p.store.ai_notes())


def test_idle_agent_processes_are_stopped(sample_root, claude, monkeypatch):
    monkeypatch.setattr(ai, "IDLE_CLOSE", 0.05)
    p = project_for(sample_root)
    explain(p, "shop.api")
    deadline = time.time() + 5
    while p.ai._llm is not None and time.time() < deadline:
        time.sleep(0.02)
    assert p.ai._llm is None
    explain(p, "shop.models")  # the next request starts new ones
    assert len(claude.LOG) == 2


def test_closing_cuts_off_a_request_in_flight(sample_root, claude):
    import threading
    gate = threading.Event()

    def respond(body):
        gate.wait(5)
        return mock_claude.default_respond(body)

    claude.RESPOND = respond
    p = project_for(sample_root)
    assert p.ai.explain("shop.api")["state"] == "running"
    deadline = time.time() + 5
    while not claude.LOG and time.time() < deadline:
        time.sleep(0.02)
    p.ai.close()  # what shutting the server down (Ctrl+C) does
    gate.set()
    r = follow(p, "shop.api")
    assert r["state"] == "error" and "shop.api" not in p.store.ai_notes()


def test_any_model(sample_root, claude, monkeypatch):
    # e.g. a coding plan's model: Trigpoint neither prices nor caps it, the agent manages the quota
    monkeypatch.setenv("TRIGPOINT_AI_MODEL", "some-new-model")
    p = project_for(sample_root)
    explain(p, "shop.api")
    assert {b["model"] for b in claude.LOG} == {"some-new-model"}


def test_global_off(sample_root, claude, monkeypatch):
    p = project_for(sample_root)
    explain(p, "shop.api")
    monkeypatch.setenv("TRIGPOINT_AI", "0")
    p2 = Project(sample_root)  # fresh index: no re-index happens
    assert not p2.ensure_index()
    c = TestClient(create_app(p2), base_url="http://127.0.0.1")
    ov = c.get("/api/overview").json()
    assert all(not g["ai_name"] for g in ov["groups"]) and all(not n["ai_summary"] for n in ov["nodes"])
    assert p2.store.query("SELECT COUNT(*) n FROM edges WHERE source='ai'")[0]["n"] == 0
    assert c.get("/api/status").json()["ai"]["available"] is False
    assert c.post("/api/ai/explain", json={"id": "shop.api"}, headers=H).json()["state"] == "off"


def test_a_damaged_cache_does_not_stop_the_map(sample_root, claude):
    p = project_for(sample_root)
    path = config.project_dir(p.root) / "ai.db"
    p.ai.cache.conn.close()
    path.write_bytes(b"this is not a sqlite database" * 100)
    q = project_for(sample_root)  # restart
    assert (path.parent / "ai.db.broken").exists()
    explain(q, "shop.api")


def test_results_of_the_old_whole_repository_run_are_kept(sample_root, claude, tmp_path):
    root = tmp_path / "sample"
    shutil.copytree(sample_root, root)
    p = project_for(root)
    explain(p, "shop.api")
    explain(p, "shop.models")
    path = config.project_dir(p.root) / "ai.db"
    p.ai.cache.conn.close()
    # what the old cache looked like: no target column, a meta table of failure counts
    conn = sqlite3.connect(path)
    rows = conn.execute("SELECT key, kind, value, model, at FROM cache").fetchall()
    conn.executescript("DROP TABLE cache; CREATE TABLE cache (key TEXT PRIMARY KEY, kind TEXT, value TEXT, "
                       "model TEXT, at REAL); CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);")
    conn.executemany("INSERT INTO cache VALUES (?,?,?,?,?)", rows + [("old-group", "group", "{}", "m", 0)])
    conn.commit()
    conn.close()
    p.store.replace_ai([], [])
    f = root / "shop" / "models.py"
    original = f.read_text()
    f.write_text(original + "\n# edited on another branch\n")

    q = project_for(root)  # the first start after upgrading: shown straight away
    assert q.store.ai_notes()["shop.api"]["summary"] == "shop.api 的摘要"
    assert "shop.models" not in q.store.ai_notes()  # its file changed since
    assert q.ai.cache.untargeted() == set()
    assert q.ai.cache.get("old-group") is None  # directory names were keyed differently
    f.write_text(original)  # back on the branch it was explained on
    q.ensure_index()
    r = q.ai.explain("shop.models")  # still cached: no new request
    assert r["state"] == "done" and r["notes"]["shop.models"]["summary"] == "shop.models 的摘要"
    assert len(claude.LOG) == 2


def test_no_migration_before_there_is_an_index(sample_root, claude):
    p = project_for(sample_root)
    explain(p, "shop.api")
    path = config.project_dir(p.root) / "ai.db"
    p.ai.cache.conn.close()
    conn = sqlite3.connect(path)
    conn.execute("UPDATE cache SET target=NULL")
    conn.commit()
    conn.close()
    p.store.conn.execute("DELETE FROM meta WHERE key='indexed_at'")
    p.store.conn.commit()
    q = Project(sample_root)
    q.ai.refresh()
    assert len(q.ai.cache.untargeted()) == 1  # kept until there is an index to match against
    q.ensure_index()
    assert q.ai.cache.untargeted() == set() and "shop.api" in q.store.ai_notes()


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
    explain(p, "shop.api")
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
    explain(p, "worker")
    rows = p.store.query("SELECT src, dst, tier, line, note FROM edges WHERE source='ai'")
    assert len(rows) == 1
    r = rows[0]
    note = json.loads(r["note"])
    assert (r["src"], r["dst"], r["tier"], r["line"]) == ("worker.start", "worker.loop", "inferred", 9)
    assert note["type"] == "link" and note["kind"] == "callback" and "Thread(target=loop)" in note["code"]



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
    explain(p, "worker")
    assert p.store.query("SELECT COUNT(*) n FROM edges WHERE source='ai'")[0]["n"] == 0



def test_picks_drop_when_a_precise_pass_resolves_the_site(sample_root, claude):
    p = project_for(sample_root)
    explain(p, "shop.api")
    picks = lambda: {(r["src"], r["dst"]) for r in p.store.query("SELECT src, dst FROM edges WHERE source='ai'")}
    assert ("shop.api.checkout", "shop.models.Base.save") in picks()
    sites = p.store.call_sites()
    for cs in sites:
        if cs.name == "save":
            cs.tier, cs.targets, cs.via = "resolved", ["shop.models.Base.save"], "scip"
    p.store.replace_calls(sites, {"at": 0})
    p.precise.on_done()  # what Precise.run calls after a pass
    assert ("shop.api.checkout", "shop.models.Base.save") not in picks()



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
    explain(p, "app.main")
    assert p.store.query("SELECT COUNT(*) n FROM edges WHERE source='ai'")[0]["n"] == 0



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
    explain(p, "ops")
    rows = p.store.query("SELECT src, dst, line FROM edges WHERE source='ai'")
    assert [(r["src"], r["dst"], r["line"]) for r in rows] == [("ops.run", "calc.add", 6)]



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
    explain(p, "w")
    rows = p.store.query("SELECT src, dst, line FROM edges WHERE source='ai'")
    assert [(r["src"], r["dst"], r["line"]) for r in rows] == [("w.start", "w.loop", 9)]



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
    explain(p, "ops")
    assert p.store.query("SELECT COUNT(*) n FROM edges WHERE source='ai'")[0]["n"] == 0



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
    explain(p, "ops.js")
    rows = p.store.query("SELECT src, dst, line FROM edges WHERE source='ai'")
    assert [(r["src"], r["dst"], r["line"]) for r in rows] == [("ops.js#run", "calc.js#addNumbers", 4)]



def test_old_answers_are_matched_against_the_current_index_not_a_stale_one(sample_root, claude, tmp_path):
    root = tmp_path / "sample"
    shutil.copytree(sample_root, root)
    extra = root / "shop" / "extra.py"
    extra.write_text("def helper(x):\n    return x * 2\n")
    p = project_for(root)
    explain(p, "shop.extra")
    text = extra.read_text()
    extra.unlink()
    p.ensure_index()  # the last index before upgrading: no extra.py (another branch)
    path = config.project_dir(p.root) / "ai.db"
    p.ai.cache.conn.close()
    conn = sqlite3.connect(path)
    conn.execute("UPDATE cache SET target=NULL")  # as the old whole-repository run left it
    conn.commit()
    conn.close()
    extra.write_text(text)  # back on the branch where it was explained: that index is stale now
    q = Project(root)
    q.ensure_index()
    assert q.store.ai_notes()["shop.extra"]["summary"] == "shop.extra 的摘要" and len(claude.LOG) == 1


def test_an_answer_says_which_index_it_was_checked_against(sample_root, claude, tmp_path):
    root = tmp_path / "sample"
    shutil.copytree(sample_root, root)
    p = project_for(root)
    before = p.store.summary()["indexed_at"]
    f = root / "shop" / "api.py"
    f.write_text(f.read_text() + "\n")
    r = explain(p, "shop.api")  # sending re-indexes first: the page must reload its map
    assert r["indexed_at"] > before


def test_a_file_switched_back_before_reindexing_is_shown_after_reindexing(sample_root, claude, tmp_path):
    # e.g. `git checkout` back to a branch whose code was explained, then a click before the page re-indexed
    root = tmp_path / "sample"
    shutil.copytree(sample_root, root)
    p = project_for(root)
    f = root / "shop" / "payments" / "fees.py"
    old = f.read_text()
    explain(p, "shop.payments.fees")
    f.write_text(old + "\n\ndef waive(order):\n    return 0\n")
    assert p.ensure_index()
    f.write_text(old)  # back: the cache has it, the index still has the other version
    r = explain(p, "shop.payments.fees")
    assert len(claude.LOG) == 1  # nothing asked again
    assert r["notes"]["shop.payments.fees"]["summary"] == "shop.payments.fees 的摘要"
    assert "waive" not in {s["name"] for s in p.store.query("SELECT name FROM symbols WHERE module='shop.payments.fees'")}


def test_switching_language_keeps_what_was_explained(sample_root, claude):
    p = project_for(sample_root)
    c = TestClient(create_app(p), base_url="http://127.0.0.1")
    explain(p, "shop.api")
    explain(p, "shop.models")
    picked = p.store.ai_notes()["shop.api"]
    assert c.post("/api/lang", json={"lang": "en"}, headers=H).json() == {"lang": "en"}
    # nothing is asked again, and nothing disappears: the Chinese results stay until reopened
    notes = p.store.ai_notes()
    assert notes["shop.api"] == picked and "shop.models" in notes and len(claude.LOG) == 2
    sym = c.get("/api/symbol/shop.api.checkout").json()
    assert any(x["id"] == "shop.models.Base.save" and x["tier"] == "inferred" for x in sym["callees"])
    # opening a module asks again, in English; a refresh then shows it and keeps the other one
    r = follow(p, "shop.api")
    assert r["state"] == "done" and len(claude.LOG) == 3 and "English" in claude.LOG[-1]["system"]
    p.ai.refresh()
    assert "shop.models" in p.store.ai_notes() and "shop.api" in p.store.ai_notes()
