import json

import pytest
from fastapi.testclient import TestClient

from trigpoint.project import Project
from trigpoint.server import create_app


@pytest.fixture
def project(sample_root):
    p = Project(sample_root)
    p.codemap.refresh()
    yield p
    p.close()


@pytest.fixture
def client(project):
    return TestClient(create_app(project), base_url="http://127.0.0.1")


def test_status_and_overview(client):
    s = client.get("/api/status").json()
    assert s["name"] == "sample"
    assert s["summary"]["counts"]["files"] == 7
    assert s["agent"]["has_key"] is False
    assert s["agent"]["backend"] == "pi" and s["agent"]["runtime"]["state"] in ("idle", "ready")
    ov = client.get("/api/overview").json()
    assert {n["id"] for n in ov["nodes"]} == {".", "shop"}


def test_package_module_symbol_search(client):
    pkg = client.get("/api/package", params={"id": "shop"}).json()
    assert "shop/payments/gateway.py" in {n["id"] for n in pkg["nodes"]}
    mv = client.get("/api/module", params={"id": "shop/models.py"}).json()
    assert {n["id"] for n in mv["nodes"]} >= {"shop/models.py::Order", "shop/models.py::Order.total"}
    sym = client.get("/api/symbol", params={"id": "shop/payments/gateway.py::charge"}).json()
    assert "def charge" in sym["code"]
    assert any(x["id"] == "shop/api.py::checkout" for x in sym["callers"])
    hits = client.get("/api/search", params={"q": "total"}).json()
    assert hits[0]["id"] == "shop/models.py::Order.total"
    assert client.get("/api/module", params={"id": "nope.py"}).status_code == 404
    assert client.get("/api/package", params={"id": "nope"}).status_code == 404


def test_reindex_only_when_files_changed(client):
    r = client.post("/api/reindex", headers={"X-Trigpoint": "1"}).json()
    assert r["reindexed"] is False


def test_posts_need_header_and_agent_needs_key(client):
    assert client.post("/api/agent/consent").status_code == 403
    r = client.post("/api/agent/ask", json={"question": "hi"}, headers={"X-Trigpoint": "1"})
    assert r.status_code == 409


def test_rejects_foreign_host(client):
    assert client.get("/api/status", headers={"host": "evil.example"}).status_code == 400


def test_agent_tools_read_the_map(project):
    call = project.agent.tools.call
    found = json.loads(call("tp_search_symbols", {"query": "charge"}))
    assert found[0]["id"] == "shop/payments/gateway.py::charge"
    sym = json.loads(call("tp_get_symbol", {"qualname": "shop/models.py::Order"}))
    assert "class Order" in sym["code"]
    part = json.loads(call("tp_read_file", {"path": "shop/api.py", "start_line": 1, "end_line": 2}))
    assert part["text"].startswith("from shop import Order")
    assert "error" in json.loads(call("tp_read_file", {"path": "../../conftest.py"}))
    grep = json.loads(call("tp_grep", {"pattern": r"def (charge|record)\("}))
    assert {(m["path"], m["line"]) for m in grep["matches"]} >= {("shop/payments/gateway.py", 7)}
    deps = json.loads(call("tp_module_dependencies", {"module": "shop/api.py"}))
    assert "shop/payments/gateway.py" in deps["imports"]
    assert "error" in json.loads(call("bash", {"command": "ls"}))


def test_tool_endpoint_requires_token(project, client):
    assert client.post("/api/agent/tool/tp_grep", json={"pattern": "x"}).status_code == 403
    r = client.post("/api/agent/tool/tp_grep", json={"pattern": "def charge"},
                    headers={"X-Trigpoint-Token": project.agent.token})
    assert r.status_code == 200 and "gateway.py" in r.text
