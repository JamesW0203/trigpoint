import pytest
import json

from fastapi.testclient import TestClient

from trigpoint.server import Project, create_app


def client_for(root):
    project = Project(root)
    project.ensure_index()
    return TestClient(create_app(project), base_url="http://127.0.0.1")


def test_status_and_overview(sample_root):
    c = client_for(sample_root)
    s = c.get("/api/status").json()
    assert s["name"] == "sample"
    assert s["agent"]["logged_in"] is False
    assert s["agent"]["backend"] == "pi" and s["agent"]["runtime"]["state"] in ("idle", "ready")
    ov = c.get("/api/overview").json()
    ids = {n["id"] for n in ov["nodes"]}
    assert "shop.payments.gateway" in ids
    assert any(g["id"] == "pkg:shop/payments" and g["parent"] == "pkg:shop" for g in ov["groups"])
    edge = next(e for e in ov["edges"] if e["source"] == "shop.api" and e["target"] == "shop.payments.gateway")
    assert edge["tier"] == "resolved"


def test_module_symbol_search(sample_root):
    c = client_for(sample_root)
    ov = c.get("/api/overview").json()
    syms = {s["id"]: s for s in ov["symbols"]}
    assert syms["shop.models.Order"]["parent"] is None and syms["shop.models.Order.total"]["parent"] == "shop.models.Order"
    assert syms["shop.payments.gateway.charge"]["end_line"] >= syms["shop.payments.gateway.charge"]["line"]
    # calls between blocks: a method's calls are drawn on its class
    blocks = {(e["source"], e["target"]): e["tiers"] for e in ov["symbol_edges"]}
    assert blocks[("shop.api.checkout", "shop.payments.gateway.charge")].get("resolved")
    assert ("shop.api.checkout", "shop.models.Order") in blocks  # Order(...) and order.save() land on the class
    assert ("shop.models.Order", "shop.models.Base") in blocks  # from inside Order.validate: super().validate()
    assert ("shop.payments.gateway.charge", "shop.payments.gateway.record") in blocks  # two blocks of one file
    assert all(a != b for a, b in blocks)
    # tiers pass through as counts: the map's level edges and its "ambiguous" toggle depend on them
    assert blocks[("shop.api.checkout", "shop.payments.fees.Refund")].get("ambiguous")
    src = c.get("/api/source/shop/payments/gateway.py").json()
    assert "def charge" in src["text"]
    # the handler sees "../etc/passwd" (encoded so the client keeps the dots): not an indexed file
    assert c.get("/api/source/%2e%2e/etc/passwd").status_code == 404
    sym = c.get("/api/symbol/shop.payments.gateway.charge").json()
    assert "def charge" in sym["code"]
    assert any(x["id"] == "shop.api.checkout" for x in sym["callers"])
    hits = c.get("/api/search", params={"q": "total"}).json()
    assert hits[0]["id"] == "shop.models.Order.total"
    assert c.get("/api/source/nope.py").status_code == 404


def test_code_links_and_callers(sample_root):
    c = client_for(sample_root)
    links = {(x["line"], x["name"]): x for x in c.get("/api/source/shop/api.py").json()["links"]}
    # a resolved call leads to its one definition, with where it is
    charge = links[(9, "charge")]
    assert charge["tier"] == "resolved"
    assert [(t["id"], t["file"], t["line"]) for t in charge["targets"]] == [("shop.payments.gateway.charge", "shop/payments/gateway.py", 7)]
    # an ambiguous one to each candidate
    assert {t["id"] for t in links[(8, "record")]["targets"]} == {"shop.payments.fees.Refund.record", "shop.payments.gateway.record"}
    assert all(x["targets"] for x in links.values())
    callers = c.get("/api/callers/shop.payments.gateway.charge").json()
    assert {(x["caller"], x["caller_name"], x["file"], x["line"]) for x in callers} == {("shop.api.checkout", "checkout", "shop/api.py", 9)}
    assert c.get("/api/callers/nope").status_code == 404


def test_short_name_and_line_breaks(tmp_path):
    from trigpoint import graph
    assert graph.short_name("a/b.cpp#ns::Class::run") == graph.short_name("pkg.mod.Class.run") == graph.short_name("a/b.ts#Class.run") == "run"
    # lines as the index counts them: a form feed is not a line break, CRLF is
    (tmp_path / "f.py").write_bytes(b"a = 1\r\n\x0c\nb = 2\nc = 3\n")
    assert graph.read_source(tmp_path, "f.py", 3, 3) == "b = 2"


def test_unresolved_calls_link_by_name(sample_root):
    from trigpoint.indexer.model import CallSite
    project = Project(sample_root)
    project.ensure_index()
    # a call too common to resolve, twice on one line: listed under every definition of its name
    sites = project.store.call_sites() + [CallSite("shop.api", "shop.api.checkout", 8, 4, "record", "unresolved", []),
                                          CallSite("shop.api", "shop.api.checkout", 8, 20, "record", "unresolved", [])]
    project.store.replace_calls(sites)
    c = TestClient(create_app(project), base_url="http://127.0.0.1")
    unresolved = [x for x in c.get("/api/source/shop/api.py").json()["links"] if x["tier"] == "unresolved"]
    assert len(unresolved) == 2
    assert {t["id"] for t in unresolved[0]["targets"]} == {"shop.payments.fees.Refund.record", "shop.payments.gateway.record"}
    callers = c.get("/api/callers/shop.payments.gateway.record").json()
    assert [(x["file"], x["line"]) for x in callers if x["file"] == "shop/api.py"] == [("shop/api.py", 8)]  # one entry per line


def test_code_links_follow_ai_picks(sample_root):
    project = Project(sample_root)
    project.ensure_index()
    project.store.replace_ai([], [
        {"src": "shop.api.checkout", "dst": "shop.payments.gateway.record", "line": 8,
         "note": {"type": "pick", "module": "shop.api", "file": "shop/api.py", "line": 8, "name": "record"}},
        {"src": "shop.api.checkout", "dst": "shop.models.Base", "line": 7,
         "note": {"type": "link", "module": "shop.api", "file": "shop/api.py", "line": 7}},
    ])
    c = TestClient(create_app(project), base_url="http://127.0.0.1")
    links = c.get("/api/source/shop/api.py").json()["links"]
    record = next(x for x in links if x["name"] == "record")
    assert [(t["id"], t["ai"]) for t in record["targets"]][0] == ("shop.payments.gateway.record", True)
    assert any(x["tier"] == "inferred" and x["name"] == "Base" and x["col"] == -1 for x in links)
    inferred = c.get("/api/callers/shop.models.Base").json()
    assert {"caller": "shop.api.checkout", "caller_name": "checkout", "file": "shop/api.py", "line": 7, "tier": "inferred"} in inferred
    # a pick is the static call it settles, not a second caller
    record = c.get("/api/callers/shop.payments.gateway.record").json()
    assert [(x["file"], x["line"], x["tier"]) for x in record if x["file"] == "shop/api.py"] == [("shop/api.py", 8, "inferred")]


def test_language_switch(sample_root):
    c = client_for(sample_root)
    assert c.get("/api/status").json()["lang"] == "zh"
    assert c.post("/api/lang", json={"lang": "en"}).status_code == 403  # the page's header is required
    h = {"X-Trigpoint": "1"}
    assert c.post("/api/lang", json={"lang": "fr"}, headers=h).status_code == 400
    assert c.post("/api/lang", json={"lang": "en"}, headers=h).json() == {"lang": "en"}
    assert c.get("/api/status").json()["lang"] == "en"
    from trigpoint.ai import prompts
    assert prompts.output_language() == "English"  # AI summaries follow (and are cached per language)


def test_posts_need_header_and_agent_needs_key(sample_root):
    c = client_for(sample_root)
    assert c.post("/api/agent/consent").status_code == 403
    r = c.post("/api/agent/ask", json={"question": "hi"}, headers={"X-Trigpoint": "1"})
    assert r.status_code == 409


def test_rejects_foreign_host(sample_root):
    c = client_for(sample_root)
    assert c.get("/api/status", headers={"host": "evil.example"}).status_code == 400


def test_agent_tools_read_index(sample_root):
    project = Project(sample_root)
    project.ensure_index()
    call = project.agent.tools.call
    found = json.loads(call("tp_search_symbols", {"query": "charge"}))
    assert found[0]["id"] == "shop.payments.gateway.charge"
    sym = json.loads(call("tp_get_symbol", {"qualname": "shop.models.Order"}))
    assert "class Order" in sym["code"]
    part = json.loads(call("tp_read_file", {"path": "shop/api.py", "start_line": 1, "end_line": 2}))
    assert part["text"].startswith("from shop import Order")
    assert "error" in json.loads(call("tp_read_file", {"path": "../../conftest.py"}))
    grep = json.loads(call("tp_grep", {"pattern": r"def (charge|record)\("}))
    assert {(m["path"], m["line"]) for m in grep["matches"]} >= {("shop/payments/gateway.py", 7)}
    deps = json.loads(call("tp_module_dependencies", {"module": "shop.api"}))
    assert any(e["target"] == "shop.payments.gateway" for e in deps["depends_on"])
    assert "error" in json.loads(call("bash", {"command": "ls"}))


def test_tool_endpoint_requires_token(sample_root):
    project = Project(sample_root)
    project.ensure_index()
    c = TestClient(create_app(project), base_url="http://127.0.0.1")
    assert c.post("/api/agent/tool/tp_grep", json={"pattern": "x"}).status_code == 403
    r = c.post("/api/agent/tool/tp_grep", json={"pattern": "def charge"},
               headers={"X-Trigpoint-Token": project.agent.token})
    assert r.status_code == 200 and "gateway.py" in r.text


def test_status_recheck_asks_the_backend_again(sample_root):
    project = Project(sample_root)
    project.ensure_index()
    calls = []
    project.agent.backend.forget_auth = lambda: calls.append(1)
    c = TestClient(create_app(project), base_url="http://127.0.0.1")
    c.get("/api/status")
    assert calls == []
    assert c.post("/api/agent/recheck").status_code == 403 and calls == []  # it starts pi: not for other pages
    r = c.post("/api/agent/recheck", headers={"X-Trigpoint": "1"})
    assert r.status_code == 200 and calls == [1] and r.json()["agent"]["backend"] == "pi"


def test_consent_is_asked_again_when_what_is_sent_changes(tmp_path):
    from trigpoint import config

    config.save_config({"agent_consent": [str(tmp_path.resolve())]})  # given before the agent's own instructions went along
    assert not config.has_consent(tmp_path)
    config.grant_consent(tmp_path)
    assert config.has_consent(tmp_path) and not config.has_consent(tmp_path / "other")
    config.save_config({"agent_consent": {str(tmp_path.resolve()): config.CONSENT_VERSION - 1}})
    assert not config.has_consent(tmp_path)


def test_the_config_file_is_private():
    import os
    import stat

    from trigpoint import config
    config.save_config({"lang": "en"})
    mode = stat.S_IMODE(os.stat(config.home() / "config.json").st_mode)
    assert os.name == "nt" or mode == 0o600


def test_top_level_code_is_a_block(tmp_path):
    (tmp_path / "lib.py").write_text("def helper():\n    pass\n")
    (tmp_path / "script.py").write_text("from lib import helper\n\nhelper()\n")
    ov = client_for(tmp_path).get("/api/overview").json()
    # script.py has no classes or functions: the map draws it as one block, and its calls start there
    assert any(e["source"] == "script#<top>" and e["target"] == "lib.helper" for e in ov["symbol_edges"])


def test_a_language_set_on_the_command_line_reaches_a_running_server(sample_root, monkeypatch):
    from trigpoint import config
    project = Project(sample_root)
    project.ensure_index()
    refreshed = []
    monkeypatch.setattr(project.ai, "refresh", lambda: refreshed.append(config.language()))
    c = TestClient(create_app(project), base_url="http://127.0.0.1")
    assert c.get("/api/status").json()["lang"] == "zh" and refreshed == []
    config.set_language("en")  # what `trigpoint --lang en` does while the server runs
    assert c.get("/api/status").json()["lang"] == "en" and refreshed == ["en"]  # the AI notes follow
    c.get("/api/status")
    assert refreshed == ["en"]  # once


LOCAL = {"X-Trigpoint": "1"}  # the header only the page sends


def test_picking_an_agent_switches_the_qa_and_the_ai_layer_at_once(sample_root, tmp_path, monkeypatch):
    claude = tmp_path / "claude"
    claude.write_text("#!/bin/sh\nexit 0\n")
    claude.chmod(0o755)
    monkeypatch.setenv("TRIGPOINT_CLAUDE", str(claude))
    project = Project(sample_root)
    project.ensure_index()
    c = TestClient(create_app(project), base_url="http://127.0.0.1")
    s = c.get("/api/status").json()["agent"]
    assert [b["name"] for b in s["backends"]] == ["pi", "claude-code", "codex"]
    assert s["chosen_model"] is None and s["chosen_effort"] is None

    assert c.get("/api/agent/catalog", params={"backend": "claude-code"}).status_code == 403  # page header
    cat = c.get("/api/agent/catalog", params={"backend": "claude-code"}, headers=LOCAL).json()
    assert cat["ready"] and [m["id"] for m in cat["catalog"]["models"]] == ["opus", "sonnet", "haiku"]
    assert "max" in cat["catalog"]["efforts"] and cat["chosen"] == {"model": None, "effort": None}
    assert c.get("/api/agent/catalog", params={"backend": "nope"}, headers=LOCAL).status_code == 404

    assert c.post("/api/agent/choose", json={"backend": "claude-code", "model": "opus"}).status_code == 403  # page header
    r = c.post("/api/agent/choose", json={"backend": "claude-code", "model": "opus", "effort": "high"},
               headers={"X-Trigpoint": "1"}).json()
    assert r["agent"]["backend"] == "claude-code" and r["agent"]["model"] == "opus"
    assert r["agent"]["chosen_effort"] == "high" and r["ai"]["backend"] == "Claude Code"
    assert project.agent.backend is project.ai.backend and project.agent.backend.name == "claude-code"
    assert c.get("/api/agent/catalog", params={"backend": "claude-code"}, headers=LOCAL).json()["chosen"] == {"model": "opus", "effort": "high"}

    # codex isn't installed here: it can still be picked, and says what is missing
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    cat = c.get("/api/agent/catalog", params={"backend": "codex"}, headers=LOCAL).json()
    assert cat["ready"] is False and cat["detail"]
    r = c.post("/api/agent/choose", json={"backend": "pi", "model": None, "effort": None}, headers={"X-Trigpoint": "1"}).json()
    assert r["agent"]["backend"] == "pi"
    assert Project(sample_root).agent.backend.name == "pi"  # remembered for the next start


def test_the_page_is_never_taken_from_the_browser_cache(sample_root):
    # a page cached from an older trigpoint on the same port would load that version's assets
    from trigpoint import server

    if not (server.WEB_DIST / "index.html").exists():
        pytest.skip("web UI not built")
    c = client_for(sample_root)
    for path in ("/", "/some/client/route"):
        r = c.get(path)
        assert r.status_code == 200 and r.headers["cache-control"] == "no-cache"


def test_code_level_edit_writes_the_block_back_and_reindexes(sample_root, tmp_path):
    import shutil
    root = tmp_path / "repo"
    shutil.copytree(sample_root, root)
    gw = root / "shop/payments/gateway.py"
    gw.write_bytes(gw.read_bytes().replace(b"\n", b"\r\n"))  # a CRLF file stays CRLF
    c = client_for(root)
    h = {"X-Trigpoint": "1"}
    sym = c.get("/api/symbol/shop.payments.gateway.charge").json()
    start, end = sym["line"], sym["end_line"]
    old = "\n".join(c.get("/api/source/shop/payments/gateway.py").json()["text"].split("\n")[start - 1:end])
    new = old.replace("    return payload", "    log(payload)\n    return payload")
    body = {"file": "shop/payments/gateway.py", "start": start, "end": end, "old": old, "text": new}
    assert c.post("/api/source/edit", json=body).status_code == 403  # the page's header is required
    before = c.get("/api/status").json()["summary"]["indexed_at"]
    r = c.post("/api/source/edit", json=body, headers=h)
    assert r.status_code == 200
    assert "    log(payload)\r\n    return payload\r\n" in gw.read_bytes().decode()
    assert r.json()["indexed_at"] > before
    after = c.get("/api/symbol/shop.payments.gateway.charge").json()
    assert after["end_line"] == end + 1  # re-indexed: the map's line numbers follow
    # the same save again: those lines no longer read `old`, so nothing is overwritten
    assert c.post("/api/source/edit", json=body, headers=h).status_code == 409
    assert gw.read_bytes().decode().count("log(payload)") == 1
    assert c.post("/api/source/edit", json={**body, "file": "../etc/passwd"}, headers=h).status_code == 404


def test_code_level_edit_line_numbers_match_the_index_and_bad_files_are_refused(sample_root, tmp_path):
    import shutil
    from trigpoint import graph
    root = tmp_path / "repo"
    shutil.copytree(sample_root, root)
    gw = root / "shop/payments/gateway.py"
    gw.write_text("# page one\f page two\n" + gw.read_text())  # a form feed is no line break for the indexer
    c = client_for(root)
    h = {"X-Trigpoint": "1"}
    sym = c.get("/api/symbol/shop.payments.gateway.charge").json()
    start, end = sym["line"], sym["end_line"]
    lines = c.get("/api/source/shop/payments/gateway.py").json()["text"].split("\n")
    assert lines[start - 1].startswith("def charge")  # the code level and the index count lines alike
    old = "\n".join(lines[start - 1:end])
    body = {"file": "shop/payments/gateway.py", "start": start, "end": end, "old": old, "text": old + "  # ok"}
    assert c.post("/api/source/edit", json=body, headers=h).status_code == 200
    # a file that is not UTF-8 would be mangled: refused, untouched
    latin = root / "shop/models.py"
    latin.write_bytes(latin.read_bytes() + "# caf\xe9\n".encode("latin-1"))
    c.post("/api/reindex", headers=h)
    raw = latin.read_bytes()
    r = c.post("/api/source/edit", json={"file": "shop/models.py", "start": 1, "end": 1, "old": "", "text": "x"}, headers=h)
    assert r.status_code == 422 and latin.read_bytes() == raw
    with pytest.raises(ValueError):
        graph.replace_lines(root, "../outside.py", 1, 1, "", "x")


def test_chats_can_be_listed_read_renamed_and_deleted(sample_root):
    project = Project(sample_root)
    project.ensure_index()
    c = TestClient(create_app(project), base_url="http://127.0.0.1")
    h = {"X-Trigpoint": "1"}
    assert c.get("/api/chats").status_code == 403  # questions and answers stay on this page
    assert c.get("/api/chats", headers=h).json() == {"chats": []}
    history = project.agent.history
    old, seq = history.start_turn(None, "入口在哪？", ["shop.api"], "pi", "zai/glm-5.4", "abc1234")
    history.end_turn(old, seq, [{"type": "text_delta", "delta": "在 "}, {"type": "text_delta", "delta": "main"},
                                {"type": "usage", "input_tokens": 1}, {"type": "done", "aborted": False}], False)
    new, _ = history.start_turn(None, "x" * 200, [], "pi", "m", "")
    listed = c.get("/api/chats", headers=h).json()["chats"]
    assert [ch["id"] for ch in listed] == [new, old] and listed[1]["turns"] == 1
    assert listed[0]["title"] == "x" * 79 + "…"
    got = c.get(f"/api/chats/{old}", headers=h).json()
    assert got["title"] == "入口在哪？" and "commit" in got
    assert got["turns"][0]["events"] == [{"type": "text_delta", "delta": "在 main"}]
    assert got["turns"][0]["commit"] == "abc1234" and got["turns"][0]["focus"] == ["shop.api"]
    assert c.post(f"/api/chats/{old}/rename", json={"title": " 入口 "}, headers=h).json() == {"ok": True}
    assert c.get(f"/api/chats/{old}", headers=h).json()["title"] == "入口"
    assert c.delete(f"/api/chats/{old}", headers=h).json() == {"ok": True}
    assert c.get(f"/api/chats/{old}", headers=h).status_code == 404
    assert history.turns(old) == []  # its turns went with it
    assert c.delete(f"/api/chats/{old}", headers=h).status_code == 404
