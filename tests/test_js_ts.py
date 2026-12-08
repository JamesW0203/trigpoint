"""The JS/TS frontend on tests/fixtures/webapp (tree-sitter + rule resolver)."""
import pytest
from fastapi.testclient import TestClient

from trigpoint.indexer import index_repository
from trigpoint.server import Project, create_app


@pytest.fixture(scope="module")
def result(webapp_root):
    return index_repository(webapp_root)


def edges(result, kind):
    return {(e.src, e.dst, e.tier) for e in result.edges if e.kind == kind}


def test_symbols(result):
    s = result.symbols
    assert s["src/api/client.ts#Client"].kind == "class"
    assert s["src/api/client.ts#Client.get"].kind == "method"
    assert s["src/api/client.ts#api"].kind == "object"
    assert s["src/api/client.ts#api.create"].kind == "method"
    assert s["src/components/Button.tsx#Button"].kind == "function"  # arrow component
    assert s["src/App.tsx#App"].lang == "typescript"
    assert s["legacy/db.js#query"].lang == "javascript"
    assert s["src/api/client.ts"].doc == "Thin HTTP client used by the UI."
    assert s["packages/shared/src/index.ts#slugify"].doc == "Turn a title into a URL slug."


def test_import_rules(result):
    calls = edges(result, "calls")
    app = "src/App.tsx#App"
    assert (app, "src/components/Button.tsx#Button", "resolved") in calls  # tsconfig paths + JSX
    assert (app, "src/api/client.ts#api.list", "resolved") in calls  # barrel `export *`
    assert (app, "src/api/http.ts#send", "resolved") in calls  # `export { default as http }`
    assert (app, "src/utils.ts#format", "resolved") in calls  # namespace import
    # workspace package whose main points at dist/: mapped back to src/
    assert ("src/components/Button.tsx#Button", "packages/shared/src/index.ts#slugify", "resolved") in calls
    imports = {(a, b) for a, b, _ in edges(result, "imports")}
    assert ("src/App.tsx", "src/api/index.ts") in imports
    assert ("src/api/index.ts", "src/api/client.ts") in imports


def test_classes_this_super_and_local_types(result):
    calls = edges(result, "calls")
    assert ("src/api/client.ts#Client.get", "src/api/client.ts#Client.request", "resolved") in calls
    assert ("src/api/client.ts#Client.request", "src/api/client.ts#Base.request", "resolved") in calls
    # `const client = new Client(); client.get()` and `new Client().get()`
    assert ("src/App.tsx#App", "src/api/client.ts#Client.get", "resolved") in calls
    assert ("src/api/client.ts#api.list", "src/api/client.ts#Client.get", "resolved") in calls
    assert ("src/App.tsx#App", "src/utils.ts#Store.get", "ambiguous") not in calls
    assert ("src/api/client.ts#Client", "src/api/client.ts#Base", "resolved") in edges(result, "inherits")


def test_commonjs(result):
    calls = edges(result, "calls")
    assert ("legacy/server.js#handler", "legacy/db.js#query", "resolved") in calls
    assert ("legacy/server.js#handler", "src/utils.ts#format", "resolved") in calls
    # `res.send()` on an untyped parameter: only a name match, so it stays a candidate
    assert ("legacy/server.js#handler", "src/api/http.ts#send", "ambiguous") in calls


def test_external_calls_and_parse_errors(result):
    assert result.stats["src/App.tsx"].external >= 1  # useState from react
    assert not any(e.dst.startswith("react") for e in result.edges)
    assert result.stats["src/broken.ts"].parse_error
    assert "src/broken.ts#ok" in result.symbols  # tree-sitter recovers


def test_mixed_repo_api(webapp_root):
    project = Project(webapp_root)
    project.ensure_index()
    c = TestClient(create_app(project), base_url="http://127.0.0.1")
    summary = c.get("/api/status").json()["summary"]
    assert {lg["lang"] for lg in summary["languages"]} == {"typescript", "javascript"}
    assert summary["python_without_packages"] is False  # the warning is about Python only
    ov = c.get("/api/overview").json()
    node = next(n for n in ov["nodes"] if n["id"] == "src/api/client.ts")
    assert node["lang"] == "typescript" and node["group"] == "pkg:src/api"
    # packages/shared/src holds one module: the folded chain is labelled as a path
    assert any(g["label"] == "packages/shared/src" for g in ov["groups"])
    syms = {s["id"]: s for s in ov["symbols"]}
    assert syms["src/api/client.ts#Client.get"]["parent"] == "src/api/client.ts#Client"
    sym = c.get("/api/symbol/src/api/client.ts#Client.get").json()
    assert "get(url: string)" in sym["code"]
