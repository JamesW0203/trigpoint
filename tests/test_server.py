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
    assert s["agent"]["has_key"] is False
    ov = c.get("/api/overview").json()
    ids = {n["id"] for n in ov["nodes"]}
    assert "shop.payments.gateway" in ids
    assert any(g["id"] == "pkg:shop.payments" and g["parent"] == "pkg:shop" for g in ov["groups"])
    edge = next(e for e in ov["edges"] if e["source"] == "shop.api" and e["target"] == "shop.payments.gateway")
    assert edge["tier"] == "resolved"


def test_module_symbol_search(sample_root):
    c = client_for(sample_root)
    mv = c.get("/api/module/shop.models").json()
    assert {n["id"] for n in mv["nodes"]} >= {"shop.models.Order", "shop.models.Order.total"}
    sym = c.get("/api/symbol/shop.payments.gateway.charge").json()
    assert "def charge" in sym["code"]
    assert any(x["id"] == "shop.api.checkout" for x in sym["callers"])
    hits = c.get("/api/search", params={"q": "total"}).json()
    assert hits[0]["id"] == "shop.models.Order.total"
    assert c.get("/api/module/nope").status_code == 404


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
    tools = {t.name: t for t in project.agent._tools()}
    found = json.loads(tools["search_symbols"].call({"query": "charge"}))
    assert found[0]["id"] == "shop.payments.gateway.charge"
    sym = json.loads(tools["get_symbol"].call({"qualname": "shop.models.Order"}))
    assert "class Order" in sym["code"]
    part = json.loads(tools["read_file"].call({"path": "shop/api.py", "start_line": 1, "end_line": 2}))
    assert part["text"].startswith("from shop import Order")
    escape = json.loads(tools["read_file"].call({"path": "../../conftest.py"}))
    assert "error" in escape
