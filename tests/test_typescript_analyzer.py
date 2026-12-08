"""The TypeScript/JavaScript analyser against tests/fixtures/ts_monorepo (no node_modules)."""
import pytest

from trigpoint.adapters.typescript.analyzer import TypeScriptAnalyzer
from trigpoint.codemap.discovery import discover

pytestmark = pytest.mark.usefixtures("typescript_runtime")


@pytest.fixture
def analyzed(ts_root):
    layout = discover(ts_root)
    analyzer = TypeScriptAnalyzer()
    try:
        scan = analyzer.scan(ts_root, layout)
        calls = analyzer.analyze_calls(ts_root, layout, [f.path for f in layout.files], scan.symbols)
    finally:
        analyzer.close()
    return scan, calls


def edges_of(result, kind):
    return {(e.src, e.dst, e.tier) for e in result.edges if e.kind == kind}


def test_symbols(analyzed):
    scan, _ = analyzed
    symbols = {s.id: s for s in scan.symbols}
    assert symbols["packages/shared/src/money.ts::formatMoney"].doc == "Format cents as a price."
    assert symbols["packages/shared/src/money.ts::formatMoney"].signature == \
        "export function formatMoney(cents: number): string"
    assert symbols["packages/shared/src/logger.ts::Logger.log"].kind == "method"
    assert symbols["apps/api/src/orders/service.ts::OrderService.handle"].kind == "method"  # arrow-function property
    assert symbols["apps/api/src/orders/service.ts::createOrder"].kind == "function"  # const arrow function
    assert symbols["scripts/build.js::helper"].kind == "function"  # function inside module.exports = {...}
    assert symbols["apps/web/src/App.tsx::App"].language == "typescript"
    assert symbols["scripts/util.js::slugify"].language == "javascript"
    assert not scan.parse_errors


def test_imports_resolve_without_node_modules(analyzed):
    scan, _ = analyzed
    imports = {(s, d) for s, d, _ in edges_of(scan, "imports")}
    assert ("apps/api/src/server.ts", "packages/shared/src/index.ts") in imports  # workspace package by name
    assert ("apps/api/src/server.ts", "apps/api/src/orders/service.ts") in imports  # tsconfig paths alias
    assert ("apps/web/src/App.tsx", "packages/shared/src/money.ts") in imports  # alias in a referenced tsconfig
    assert ("scripts/build.js", "scripts/util.js") in imports  # CommonJS require


def test_calls_follow_the_type_checker(analyzed):
    _, calls = analyzed
    resolved = edges_of(calls, "calls")
    start = "apps/api/src/server.ts::start"
    assert (start, "packages/shared/src/money.ts::formatMoney", "resolved") in resolved  # through the barrel file
    assert (start, "packages/shared/src/logger.ts::Logger", "resolved") in resolved  # new Logger()
    assert (start, "packages/shared/src/logger.ts::Logger.log", "resolved") in resolved  # method by the variable's type
    assert ("apps/api/src/orders/service.ts::OrderService.total",
            "apps/api/src/orders/base.ts::BaseService.validate", "resolved") in resolved  # inherited this.validate()
    assert ("apps/web/src/App.tsx::App", "apps/web/src/App.tsx::Price", "resolved") in resolved  # <Price />
    assert ("scripts/build.js::run", "scripts/util.js::slugify", "resolved") in resolved  # const { slugify } = require()
    assert ("scripts/build.js::helper", "scripts/build.js::run", "resolved") in resolved
    assert ("apps/api/src/orders/service.ts::OrderService", "apps/api/src/orders/base.ts::BaseService",
            "resolved") in edges_of(calls, "inherits")


def test_library_calls_are_external(analyzed):
    _, calls = analyzed
    server = calls.stats["apps/api/src/server.ts"]
    # express(), app.listen() and router.get() all work on values from express, which is not even
    # installed: none may be guessed by name (OrderService has a `get` method too).
    assert (server.external, server.ambiguous, server.unresolved) == (3, 0, 0)
    assert ("apps/api/src/server.ts::start", "apps/api/src/orders/service.ts::OrderService.get",
            "resolved") in edges_of(calls, "calls")  # only the real service.get() call
    assert not any(e.tier == "ambiguous" for e in calls.edges)


def test_local_functions_stay_inside_their_owner(analyzed):
    _, calls = analyzed
    # `add` inside summarize() is local; the checker knows, so the top-level add() in money.ts is not a candidate
    assert not any(e.src.endswith("::summarize") for e in calls.edges)
    assert calls.stats["apps/api/src/orders/service.ts"].ambiguous == 0
