from trigpoint.adapters.python.analyzer import PythonAnalyzer, Resolver
from trigpoint.codemap.discovery import discover


def analyze(root):
    """Scan the whole repository, then analyse the calls of every file."""
    layout = discover(root)
    analyzer = PythonAnalyzer()
    scan = analyzer.scan(root, layout)
    calls = analyzer.analyze_calls(root, layout, [f.path for f in layout.files], scan.symbols)
    return scan, calls


def edges_of(result, kind):
    return {(e.src, e.dst, e.tier) for e in result.edges if e.kind == kind}


def test_symbols_and_files(sample_root):
    scan, _ = analyze(sample_root)
    symbols = {s.id: s for s in scan.symbols}
    assert {"shop/__init__.py", "shop/models.py", "shop/api.py", "shop/payments/gateway.py", "broken.py"} <= set(symbols)
    assert symbols["shop/models.py::Order.total"].kind == "method"
    assert symbols["shop/models.py::Order.total"].parent == "shop/models.py::Order"
    assert symbols["shop/payments/gateway.py::charge"].kind == "function"
    assert symbols["shop/payments/gateway.py::charge"].parent == "shop/payments/gateway.py"
    assert scan.parse_errors["broken.py"].startswith("SyntaxError")


def test_resolved_calls(sample_root):
    _, calls = analyze(sample_root)
    resolved = edges_of(calls, "calls")
    # through a package re-export (shop/__init__ re-exports Order)
    assert ("shop/api.py::checkout", "shop/models.py::Order", "resolved") in resolved
    assert ("shop/api.py::checkout", "shop/payments/gateway.py::charge", "resolved") in resolved
    # module attribute and relative imports
    assert ("shop/payments/gateway.py::charge", "shop/payments/fees.py::compute", "resolved") in resolved
    assert ("shop/payments/gateway.py::charge", "shop/payments/gateway.py::record", "resolved") in resolved
    # self / super
    assert ("shop/models.py::Order.validate", "shop/models.py::Order.total", "resolved") in resolved
    assert ("shop/models.py::Order.validate", "shop/models.py::Base.validate", "resolved") in resolved


def test_ambiguous_calls_keep_all_candidates(sample_root):
    _, calls = analyze(sample_root)
    found = edges_of(calls, "calls")
    # `session` is an untyped parameter: both repo `record`s are candidates
    assert ("shop/api.py::checkout", "shop/payments/fees.py::Refund.record", "ambiguous") in found
    assert ("shop/api.py::checkout", "shop/payments/gateway.py::record", "ambiguous") in found


def test_external_calls_are_not_edges(sample_root):
    _, calls = analyze(sample_root)
    assert not any("json" in e.dst for e in calls.edges)
    assert calls.stats["shop/payments/gateway.py"].external >= 2  # json.dumps, print


def test_imports_and_inheritance(sample_root):
    scan, calls = analyze(sample_root)
    imports = {(s, d) for s, d, _ in edges_of(scan, "imports")}
    assert ("shop/payments/gateway.py", "shop/models.py") in imports
    assert ("shop/payments/gateway.py", "shop/payments/fees.py") in imports
    assert ("shop/api.py", "shop/payments/gateway.py") in imports
    assert ("shop/models.py::Order", "shop/models.py::Base", "resolved") in edges_of(calls, "inherits")


def test_only_the_requested_files_are_analysed(sample_root):
    layout = discover(sample_root)
    analyzer = PythonAnalyzer()
    scan = analyzer.scan(sample_root, layout)
    calls = analyzer.analyze_calls(sample_root, layout, ["shop/api.py"], scan.symbols)
    assert set(calls.stats) == {"shop/api.py"}
    assert {e.src.partition("::")[0] for e in calls.edges} == {"shop/api.py"}


def test_root_that_is_itself_a_package(sample_root):
    # Started inside the package: modules keep the package's dotted name, so
    # absolute imports (`from shop.payments.gateway import charge`) still resolve.
    _, calls = analyze(sample_root / "shop")
    assert ("api.py::checkout", "payments/gateway.py::charge", "resolved") in edges_of(calls, "calls")
    # ...including when the root is a subpackage
    _, nested = analyze(sample_root / "shop" / "payments")
    assert ("gateway.py::charge", "fees.py::compute", "resolved") in edges_of(nested, "calls")


def test_same_module_name_in_two_folders(tmp_path):
    # Without __init__.py both files are "conftest"; both must stay on the map.
    for folder in ("unit", "integration"):
        (tmp_path / "tests" / folder).mkdir(parents=True)
        (tmp_path / "tests" / folder / "conftest.py").write_text(f"def {folder}_fixture():\n    pass\n")
    scan, _ = analyze(tmp_path)
    ids = {s.id for s in scan.symbols}
    assert {"tests/unit/conftest.py::unit_fixture", "tests/integration/conftest.py::integration_fixture"} <= ids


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
    _, result = analyze(tmp_path)
    assert ("pkg/use.py::run", "pkg/real.py::helper", "resolved") in edges_of(result, "calls")
    assert calls < 500
