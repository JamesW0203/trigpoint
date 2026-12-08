"""The layered, on-demand behaviour of the code map."""
import pytest

from trigpoint.adapters.python.analyzer import PythonAnalyzer
from trigpoint.adapters.sqlite.store import SqliteCodeMapStore
from trigpoint.adapters.typescript.analyzer import TypeScriptAnalyzer
from trigpoint.codemap.use_cases import CodeMap


def make_codemap(root, tmp_path, *analyzers):
    return CodeMap(root, SqliteCodeMapStore(tmp_path / "map.db"), list(analyzers) or [PythonAnalyzer()])


def analysed(codemap):
    return {f["path"] for f in codemap.files() if f["calls_analyzed"]}


def write(root, rel, text):
    (root / rel).parent.mkdir(parents=True, exist_ok=True)
    (root / rel).write_text(text)


@pytest.fixture
def two_packages(tmp_path):
    root = tmp_path / "repo"
    write(root, "lib/__init__.py", "")
    write(root, "lib/core.py", "def helper():\n    return 1\n")
    write(root, "lib/extra.py", "def unused():\n    return 2\n")
    write(root, "app/__init__.py", "")
    write(root, "app/main.py", "from lib.core import helper\n\n\ndef run():\n    return helper()\n")
    write(root, "app/other.py", "def idle():\n    return 3\n")
    return root


def test_refresh_maps_everything_but_computes_no_calls(two_packages, tmp_path):
    codemap = make_codemap(two_packages, tmp_path)
    assert codemap.refresh() is True
    summary = codemap.summary()
    assert summary["counts"]["packages"] == 2 and summary["counts"]["files"] == 6
    assert summary["analyzed_files"] == 0
    assert {(e["source"], e["target"]) for e in codemap.overview()["edges"]} == {("app", "lib")}
    assert codemap.refresh() is False  # nothing changed: the stored map is reused


def test_opening_a_package_analyses_it_and_its_importers_only(two_packages, tmp_path):
    codemap = make_codemap(two_packages, tmp_path)
    codemap.refresh()
    view = codemap.package("lib")
    assert analysed(codemap) == {"lib/__init__.py", "lib/core.py", "lib/extra.py", "app/main.py"}
    assert any(x["id"] == "pkg:app" and x["direction"] == "in" for x in view["external"])
    assert [c["id"] for c in codemap.symbol("lib/core.py::helper")["callers"]] == ["app/main.py::run"]
    assert codemap.open_package("lib") == []  # already done: nothing is computed twice


def test_any_change_drops_the_computed_calls(two_packages, tmp_path):
    codemap = make_codemap(two_packages, tmp_path)
    codemap.refresh()
    codemap.package("lib")
    write(two_packages, "app/other.py", "def idle():\n    return 'changed'\n")
    assert codemap.refresh() is True
    assert analysed(codemap) == set()


def test_package_view_groups_files_by_directory(sample_root, tmp_path):
    codemap = make_codemap(sample_root, tmp_path)
    codemap.refresh()
    view = codemap.package("shop")
    assert {g["id"] for g in view["groups"]} == {"dir:shop/payments"}
    gateway = next(n for n in view["nodes"] if n["id"] == "shop/payments/gateway.py")
    assert gateway["group"] == "dir:shop/payments" and gateway["analyzed"]
    edge = next(e for e in view["edges"] if (e["source"], e["target"]) == ("shop/api.py", "shop/payments/gateway.py"))
    assert edge["tier"] == "resolved" and edge["imports"] == 1 and edge["calls"]["resolved"] >= 1
    assert codemap.package("nope") is None


def test_module_view_nests_methods_in_classes(sample_root, tmp_path):
    codemap = make_codemap(sample_root, tmp_path)
    codemap.refresh()
    view = codemap.module("shop/models.py")
    parents = {n["id"]: n["parent"] for n in view["nodes"]}
    assert parents["shop/models.py::Order.total"] == "shop/models.py::Order"
    assert parents["shop/models.py::Order"] is None
    assert view["module"]["analyzed"] and view["module"]["coverage"] is not None


@pytest.mark.usefixtures("typescript_runtime")
def test_typescript_packages_open_lazily_too(ts_root, tmp_path):
    codemap = make_codemap(ts_root, tmp_path, PythonAnalyzer(), TypeScriptAnalyzer())
    try:
        codemap.refresh()
        assert codemap.summary()["languages"] == {"typescript": 8, "javascript": 2}
        codemap.package("packages/shared")
        assert analysed(codemap) == {
            "packages/shared/src/index.ts", "packages/shared/src/logger.ts", "packages/shared/src/money.ts",
            "apps/api/src/server.ts", "apps/web/src/App.tsx",  # they import it
        }
        callers = {c["id"] for c in codemap.symbol("packages/shared/src/money.ts::formatMoney")["callers"]}
        assert callers == {"apps/api/src/server.ts::start", "apps/web/src/App.tsx::Price"}
    finally:
        codemap.close()
