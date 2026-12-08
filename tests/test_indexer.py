from trigpoint.indexer import index_repository
from trigpoint.indexer.python_ast import Resolver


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


def test_root_that_is_itself_a_package(sample_root):
    # Started inside the package: names keep the package prefix, so absolute
    # imports (`from shop.payments.gateway import charge`) still resolve.
    r = index_repository(sample_root / "shop")
    assert {"shop", "shop.api", "shop.payments.gateway"} <= set(r.symbols)
    assert ("shop.api.checkout", "shop.payments.gateway.charge", "resolved") in edges_of(r, "calls")
    # ...including when the root is a subpackage
    nested = index_repository(sample_root / "shop" / "payments")
    assert "shop.payments.gateway" in nested.symbols
    assert ("shop.payments.gateway.charge", "shop.payments.fees.compute", "resolved") in edges_of(nested, "calls")


def test_namespace_dir_under_a_package_root(tmp_path):
    # a directory without __init__.py inside a package root is a namespace subpackage
    pkg = tmp_path / "pkg"
    (pkg / "ns").mkdir(parents=True)
    (pkg / "__init__.py").write_text("")
    (pkg / "ns" / "mod.py").write_text("def f():\n    pass\n")
    assert "pkg.ns.mod.f" in index_repository(pkg).symbols


def test_star_imports_of_missing_modules_stay_cheap(tmp_path, monkeypatch):
    # Each star import of a module missing from the repo used to send the
    # resolver back into the package with a longer name, exploring
    # stars ** depth paths before reaching the real re-export.
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    missing = "".join(f"from .missing{i} import *\n" for i in range(8))
    (pkg / "__init__.py").write_text(missing + "from .real import *\n")
    (pkg / "real.py").write_text("def helper():\n    pass\n")
    (pkg / "use.py").write_text("from pkg import helper\n\n\ndef run():\n    helper()\n")
    calls = 0
    resolve = Resolver._resolve_dotted

    def counting_resolve(self, *args, **kwargs):
        nonlocal calls
        calls += 1
        return resolve(self, *args, **kwargs)

    monkeypatch.setattr(Resolver, "_resolve_dotted", counting_resolve)
    r = index_repository(tmp_path)
    assert ("pkg.use.run", "pkg.real.helper", "resolved") in edges_of(r, "calls")
    assert calls < 500


def test_star_import_cycles_end(tmp_path):
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("")
    (pkg / "a.py").write_text("from pkg.b import *\n")
    (pkg / "b.py").write_text("from pkg.a import *\n")
    (pkg / "use.py").write_text("from pkg.a import nothing\n\n\ndef run():\n    nothing()\n")
    r = index_repository(tmp_path)  # must not recurse forever
    assert not any(e.src == "pkg.use.run" for e in r.edges if e.kind == "calls" and e.tier == "resolved")
