"""Decoration macros are neutralised before tree-sitter parses C/C++."""
from trigpoint.indexer import index_repository
from trigpoint.indexer.c_macros import Macros

SRC = """\
#if defined(_WIN32)
#define API __declspec(dllexport)
#else
#define API __attribute__((visibility("default")))
#endif
#define FORCE_INLINE inline __attribute__((always_inline))
#define HOT FORCE_INLINE
#define NONNULL(...) __attribute__((nonnull(__VA_ARGS__)))
#define PICK(a, b) a
#define REAL double
#define MYLIB_NAMESPACE_BEGIN namespace mylib { inline namespace v2 {
#define MYLIB_NAMESPACE_END } }
#define MYLIB_TEMPLATE_HEADER template <typename A, typename B, typename C>
#define MULTI \\
    API int
MYLIB_NAMESPACE_BEGIN
class API widget {};
HOT NONNULL(1) int f(int* p) { return PICK(g(p), 0); }
REAL h();
MYLIB_TEMPLATE_HEADER
class box {};
MYLIB_NAMESPACE_END
"""


def test_blanking_keeps_positions_and_real_code():
    m = Macros()
    m.scan(SRC)
    out = m.compile().apply(SRC.encode()).decode()
    assert len(out) == len(SRC) and out.count("\n") == SRC.count("\n")
    lines = out.splitlines()
    assert lines[15].rstrip() == "namespace mylib{"
    assert lines[16].split() == ["class", "widget", "{};"]
    assert lines[17].split() == ["int", "f(int*", "p)", "{", "return", "PICK(g(p),", "0);", "}"]  # PICK wraps code
    assert lines[18] == "REAL h();"  # a type, not a decoration
    assert lines[19].rstrip() == "template<class T>"
    assert lines[21].rstrip() == "}"
    assert lines[:15] == SRC.splitlines()[:15]  # directives and their continuations are untouched


def test_crlf_continuation_lines_stay_untouched():
    src = b"#define API\r\n#define BODY \\\r\n    API int x\r\nclass API w {};\r\n"
    m = Macros()
    m.scan(src.decode())
    out = m.compile().apply(src)
    lines = out.split(b"\r\n")
    assert lines[2] == b"    API int x"  # inside a multi-line #define
    assert lines[3] == b"class     w {};"


def test_closer_needs_a_rewritten_opener():
    m = Macros()
    m.scan("#define X_BEGIN namespace a_very_long_namespace_name {\n#define X_END }\nX_BEGIN\nX_END\n")
    b = m.compile()
    assert b.rewrite == {}  # the opener does not fit in its name, so the closer is left alone too


def test_opener_needs_a_rewritten_closer():
    m = Macros()
    # the closer also restores warnings, so it is not a bare "}": leave both alone
    m.scan("#define LIB_NAMESPACE_BEGIN namespace lib {\n#define LIB_NAMESPACE_END } RESTORE_WARNINGS\n")
    assert m.compile().rewrite == {}


def test_falls_back_to_the_raw_parse_when_blanking_hurts(tmp_path, monkeypatch):
    import trigpoint.indexer.c_cpp as cc

    (tmp_path / "a.cpp").write_text("int f() { return 1; }\nint g() { return f(); }\n")

    class Breaker:
        def apply(self, src):
            return src.replace(b"int g()", b"} } }  ")  # a "rewrite" that wrecks the parse

    monkeypatch.setattr(cc.Macros, "compile", lambda self: Breaker())
    r = index_repository(tmp_path)
    assert "a.cpp#g" in r.symbols


def test_defines_in_comments_define_nothing():
    m = Macros()
    m.scan("/* to export, add:\n#define WIDGET inline\n*/\nWIDGET f();\n")
    assert not m.compile()


def test_doc_comments_keep_their_macro_names(tmp_path):
    (tmp_path / "a.hpp").write_text("#define API\n/** Returns the API version. */\nAPI int version();\n"
                                    "/** Holds API state. */\nclass API State {};\n")
    r = index_repository(tmp_path)
    assert r.symbols["a.hpp#State"].doc == "Holds API state."


def test_conflicting_definitions_are_left_alone():
    m = Macros()
    m.scan("#ifdef A\n#define MAYBE inline\n#else\n#define MAYBE int\n#endif\nMAYBE f();\n")
    assert not m.compile()


def test_export_macros_no_longer_hide_classes(tmp_path):
    (tmp_path / "lib.hpp").write_text(
        "#define LIB_API __attribute__((visibility(\"default\")))\n"
        "#define LIB_INLINE inline\n"
        "namespace lib {\n"
        "class LIB_API Logger {\n public:\n  void log();\n  void flush() { log(); }\n};\n"
        "LIB_INLINE void Logger::log() {}\n"
        "}\n"
    )
    (tmp_path / "main.cpp").write_text('#include "lib.hpp"\nint main() { lib::Logger l; l.flush(); }\n')
    r = index_repository(tmp_path)
    assert r.symbols["lib.hpp#lib::Logger"].kind == "class"
    assert "lib.hpp#lib::Logger::log" in r.symbols  # defined after an inline macro
    flush = next(c for c in r.call_sites if c.caller == "main.cpp#main" and c.name == "flush")
    assert flush.targets == ["lib.hpp#lib::Logger::flush"]
