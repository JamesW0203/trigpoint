from trigpoint.indexer import index_repository


def edges_of(result, kind):
    return {(e.src, e.dst, e.tier) for e in result.edges if e.kind == kind}


def test_symbols_and_modules(sample_root):
    r = index_repository(sample_root)
    assert {"shop", "shop.models", "shop.api", "shop.payments.gateway", "broken"} <= set(r.symbols)
    assert r.symbols["shop.models.Order.total"].kind == "method"
    assert r.symbols["shop.payments.gateway.charge"].kind == "function"
    assert r.stats["broken"].parse_error.startswith("SyntaxError")


def test_resolved_calls(sample_root):
    calls = edges_of(index_repository(sample_root), "calls")
    # through a package re-export (shop/__init__ re-exports Order)
    assert ("shop.api.checkout", "shop.models.Order", "resolved") in calls
    assert ("shop.api.checkout", "shop.payments.gateway.charge", "resolved") in calls
    # module attribute and relative imports
    assert ("shop.payments.gateway.charge", "shop.payments.fees.compute", "resolved") in calls
    assert ("shop.payments.gateway.charge", "shop.payments.gateway.record", "resolved") in calls
    # self / super
    assert ("shop.models.Order.validate", "shop.models.Order.total", "resolved") in calls
    assert ("shop.models.Order.validate", "shop.models.Base.validate", "resolved") in calls


def test_ambiguous_calls_keep_all_candidates(sample_root):
    calls = edges_of(index_repository(sample_root), "calls")
    # `session` is an untyped parameter: both repo `record`s are candidates
    assert ("shop.api.checkout", "shop.payments.fees.Refund.record", "ambiguous") in calls
    assert ("shop.api.checkout", "shop.payments.gateway.record", "ambiguous") in calls


def test_external_calls_are_not_edges(sample_root):
    r = index_repository(sample_root)
    assert not any(e.dst.startswith("json") for e in r.edges)
    assert r.stats["shop.payments.gateway"].external >= 2  # json.dumps, print


def test_imports_and_inheritance(sample_root):
    r = index_repository(sample_root)
    imports = {(s, d) for s, d, _ in edges_of(r, "imports")}
    assert ("shop.payments.gateway", "shop.models") in imports
    assert ("shop.payments.gateway", "shop.payments.fees") in imports
    assert ("shop.api", "shop.payments.gateway") in imports
    assert ("shop.models.Order", "shop.models.Base", "resolved") in edges_of(r, "inherits")


def test_namespace_subpackages_keep_their_package(tmp_path):
    """flask's src/flask/sansio/ has no __init__.py but is still flask.sansio (PEP 420)."""
    pkg = tmp_path / "src" / "pkg"
    (pkg / "sansio").mkdir(parents=True)
    (pkg / "__init__.py").write_text("")
    (pkg / "sansio" / "app.py").write_text("class App:\n    def route(self):\n        pass\n")
    (pkg / "app.py").write_text(
        "from .sansio.app import App\n\nclass Flask(App):\n    def run(self):\n        self.route()\n"
    )
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "tool.py").write_text("")
    res = index_repository(tmp_path)
    assert "pkg.sansio.app" in res.symbols and "app" not in res.symbols
    assert "tool" in res.symbols  # loose scripts outside any package keep a bare name
    assert ("pkg.app.Flask", "pkg.sansio.app.App") in {(e.src, e.dst) for e in res.edges if e.kind == "inherits"}
    calls = {(e.src, e.dst, e.tier) for e in res.edges if e.kind == "calls"}
    assert ("pkg.app.Flask.run", "pkg.sansio.app.App.route", "resolved") in calls
