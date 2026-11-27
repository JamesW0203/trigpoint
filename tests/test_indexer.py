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
