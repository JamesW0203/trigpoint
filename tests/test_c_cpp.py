"""The C/C++ frontend on tests/fixtures/native (tree-sitter + include graph rules)."""
import json

import pytest

from trigpoint.indexer import index_repository


@pytest.fixture(scope="module")
def result(native_root):
    return index_repository(native_root)


def site(result, caller, name):
    return next(c for c in result.call_sites if c.caller == caller and c.name == name)


def test_symbols_and_languages(result):
    s = result.symbols
    assert s["include/geo/point.h"].lang == "cpp"  # C++ syntax in a .h
    assert s["clib/strbuf.h"].lang == "c"  # plain C header in a repo with equal C and C++ sources
    assert s["clib/strbuf.c#sb_append"].kind == "function"
    assert s["include/geo/point.h#geo::Circle"].kind == "class"
    assert s["include/geo/point.h#geo::Circle::scaled"].parent == "include/geo/point.h#geo::Circle"
    # defined outside the class, in another file: a method, parented to its own file
    norm = s["src/point.cpp#geo::Point::norm"]
    assert norm.kind == "method" and norm.parent == "src/point.cpp"
    assert s["src/point.cpp#geo::dist"].kind == "function"
    assert s["include/geo/point.h"].doc == "Points and shapes."
    assert s["include/geo/point.h#geo::Circle::scaled"].doc == "Scaled copy, defined inline."


def test_includes_and_inheritance(result):
    imports = {(e.src, e.dst) for e in result.edges if e.kind == "imports"}
    assert ("src/main.cpp", "include/geo/point.h") in imports  # <geo/point.h> via the include/ root
    assert ("clib/app.c", "clib/strbuf.h") in imports
    inherits = {(e.src, e.dst) for e in result.edges if e.kind == "inherits"}
    assert ("include/geo/point.h#geo::Circle", "include/geo/point.h#geo::Shape") in inherits


def test_c_calls(result):
    # declared in an included header, defined once in the repo
    assert site(result, "clib/app.c#run", "sb_append").targets == ["clib/strbuf.c#sb_append"]
    # two `static log_msg`s: each file calls its own
    assert site(result, "clib/app.c#run", "log_msg").targets == ["clib/app.c#log_msg"]
    assert site(result, "clib/strbuf.c#sb_append", "log_msg").targets == ["clib/strbuf.c#log_msg"]
    assert site(result, "clib/strbuf.c#sb_append", "memcpy").tier == "external"


def test_cpp_calls(result):
    main = "src/main.cpp#main"
    assert site(result, main, "dist").targets == ["src/point.cpp#geo::dist"]  # ns::f()
    assert site(result, main, "norm").targets == ["src/point.cpp#geo::Point::norm"]  # local of a repo class
    assert site(result, main, "area").targets == ["src/point.cpp#geo::Circle::area"]  # auto* c = new Circle
    assert site(result, main, "Circle").targets == ["include/geo/point.h#geo::Circle"]  # new
    assert site(result, main, "size").tier == "external"  # std::vector<int> v; v.size()
    grow = "include/geo/point.h#geo::Circle::grow"
    assert site(result, grow, "bump").targets == ["include/geo/point.h#geo::Circle::bump"]  # implicit this
    # a member of a repo class type, used inside a method
    assert site(result, "include/geo/point.h#geo::Circle::bump", "norm").tier == "resolved"
    assert site(result, "src/point.cpp#geo::dist", "norm").tier == "resolved"


def test_compile_commands_include_roots(tmp_path):
    (tmp_path / "lib" / "api").mkdir(parents=True)
    (tmp_path / "lib" / "api" / "util.h").write_text("int util(void);\n")
    (tmp_path / "aaa").mkdir()
    (tmp_path / "aaa" / "util.h").write_text("int other(void);\n")  # same name: only -I disambiguates
    (tmp_path / "lib" / "util.c").write_text('#include "util.h"\nint util(void) { return 1; }\n')
    (tmp_path / "app.c").write_text('#include "util.h"\nint main(void) { return util(); }\n')
    (tmp_path / "compile_commands.json").write_text(json.dumps([
        {"directory": str(tmp_path), "file": "app.c", "command": "cc -Ilib/api -c app.c"},
    ]))
    r = index_repository(tmp_path)
    assert ("app.c", "lib/api/util.h") in {(e.src, e.dst) for e in r.edges if e.kind == "imports"}
    assert site(r, "app.c#main", "util").targets == ["lib/util.c#util"]
