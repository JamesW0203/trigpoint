"""The SCIP precision pass: reading SCIP, matching it to call sites, re-tiering."""
import json
import os
from pathlib import Path

import pytest

from trigpoint import precise
from trigpoint.precise import clang
from trigpoint.precise.scip_reader import read_index
from trigpoint.server import Project

# --------------------------------------------------------------------------- #
# a tiny protobuf writer, enough to produce SCIP files for tests
# --------------------------------------------------------------------------- #


def _varint(n: int) -> bytes:
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        out.append(b | (0x80 if n else 0))
        if not n:
            return bytes(out)


def _field(num: int, value) -> bytes:
    if isinstance(value, int):
        return _varint(num << 3) + _varint(value)
    if isinstance(value, str):
        value = value.encode()
    return _varint(num << 3 | 2) + _varint(len(value)) + value


def occurrence(line: int, col: int, end: int, symbol: str, roles: int = 0) -> bytes:
    packed = b"".join(_varint(x) for x in (line, col, end))
    return _field(1, packed) + _field(2, symbol) + (_field(3, roles) if roles else b"")


def document(path: str, occurrences: list[bytes]) -> bytes:
    return _field(1, path) + b"".join(_field(2, o) for o in occurrences) + _field(4, "python")


def write_index(path: Path, docs: list[bytes]) -> Path:
    path.write_bytes(_field(1, b"") + b"".join(_field(2, d) for d in docs))
    return path


def find(root: Path, rel: str, needle: str) -> tuple[int, int]:
    """Zero-based (line, col) of the first occurrence of ``needle``."""
    for i, line in enumerate((root / rel).read_text().splitlines()):
        if needle in line:
            return i, line.index(needle)
    raise AssertionError(needle)


SAVE = "scip-python python sample 0 `shop.models`/Base#save()."
RECORD = "scip-python python requests 2.31 `requests.sessions`/Session#record()."


def sample_index(root: Path, tmp_path: Path) -> Path:
    d_line, d_col = find(root, "shop/models.py", "def save")
    r_line, r_col = find(root, "shop/api.py", "order.save()")
    s_line, s_col = find(root, "shop/api.py", "session.record()")
    return write_index(tmp_path / "py.scip", [
        document("shop/models.py", [occurrence(d_line, d_col + 4, d_col + 8, SAVE, roles=1)]),
        document("shop/api.py", [
            occurrence(r_line, r_col + 6, r_col + 10, SAVE),
            occurrence(s_line, s_col + 8, s_col + 14, RECORD),
        ]),
    ])


def test_reader(sample_root, tmp_path):
    docs = {d.path: d for d in read_index(sample_index(sample_root, tmp_path))}
    assert set(docs) == {"shop/models.py", "shop/api.py"}
    occ = docs["shop/models.py"].occurrences[0]
    assert occ.symbol == SAVE and occ.roles == 1 and occ.end_col - occ.col == 4


def test_apply_upgrades_and_demotes(sample_root, tmp_path):
    project = Project(sample_root)
    project.ensure_index(force=True)
    ambiguous_before = project.store.summary()["call_sites"]["ambiguous"]
    before = {(c.caller, c.name): c.tier for c in project.store.call_sites()}
    assert before[("shop.api.checkout", "save")] == "ambiguous"  # `order` is an untyped local
    assert before[("shop.api.checkout", "record")] == "ambiguous"

    sites, stats = precise.apply_scip(sample_root, project.store, [sample_index(sample_root, tmp_path)])
    project.store.replace_calls(sites, {"indexers": ["test"], **stats})
    after = {(c.caller, c.name): c for c in project.store.call_sites()}
    save = after[("shop.api.checkout", "save")]
    assert (save.tier, save.targets, save.via) == ("resolved", ["shop.models.Base.save"], "scip")
    record = after[("shop.api.checkout", "record")]
    assert (record.tier, record.targets) == ("external", [])  # a dependency, not repo code
    assert stats["upgraded"] == 1 and stats["to_external"] == 1

    edges = {(r["src"], r["dst"], r["tier"]) for r in project.store.query("SELECT * FROM edges WHERE kind='calls'")}
    assert ("shop.api.checkout", "shop.models.Base.save", "resolved") in edges
    assert not any(dst.endswith(".record") for _, dst, _ in edges if _ == "shop.api.checkout")
    summary = project.store.summary()
    assert summary["call_sites"]["ambiguous"] == ambiguous_before - 2
    assert summary["precise"]["indexers"] == ["test"]
    # a fresh index forgets the precise pass (it no longer matches the code)
    project.ensure_index(force=True)
    assert project.store.precise_info() is None


def test_unmapped_repo_symbols_never_demote_rule_edges(sample_root, tmp_path):
    project = Project(sample_root)
    project.ensure_index(force=True)
    line, col = find(sample_root, "shop/api.py", "charge(order)")
    idx = write_index(tmp_path / "x.scip", [document("shop/api.py", [
        occurrence(line, col, col + 6, "scip-python python somepkg 1 `x`/charge()."),
    ])])
    sites, _ = precise.apply_scip(sample_root, project.store, [idx])
    charge = next(c for c in sites if c.name == "charge")
    assert charge.tier == "resolved" and charge.via == "rule"


def test_enable_endpoint_requires_header(sample_root):
    from fastapi.testclient import TestClient

    from trigpoint.server import create_app

    project = Project(sample_root)
    project.ensure_index()
    c = TestClient(create_app(project), base_url="http://127.0.0.1")
    assert c.post("/api/precise/enable").status_code == 403
    st = c.get("/api/status").json()["precise"]
    assert st["state"] == "idle" and st["enabled"] is False


# --------------------------------------------------------------------------- #
# end to end with the real indexers (CI installs them)
# --------------------------------------------------------------------------- #

E2E_HOME = os.environ.get("TRIGPOINT_E2E_HOME")


@pytest.fixture
def e2e_home(monkeypatch):
    if not E2E_HOME:
        pytest.skip("set TRIGPOINT_E2E_HOME to a home with the SCIP indexers installed")
    monkeypatch.setenv("TRIGPOINT_HOME", E2E_HOME)
    if not precise.installed():
        pytest.skip("SCIP indexers not installed in TRIGPOINT_E2E_HOME")
    return Path(E2E_HOME)


def run(root: Path) -> Project:
    project = Project(root)
    project.ensure_index(force=True)
    result = project.precise.run()
    assert result is not None, project.precise.detail
    assert not result["errors"], result["errors"]
    return project


def test_real_scip_python(e2e_home, sample_root):
    project = run(sample_root)
    sites = {(c.caller, c.name): c for c in project.store.call_sites()}
    save = sites[("shop.api.checkout", "save")]
    assert (save.tier, save.targets, save.via) == ("resolved", ["shop.models.Base.save"], "scip")
    assert sites[("shop.api.checkout", "record")].tier == "ambiguous"  # untyped parameter: still a guess


def test_real_scip_typescript(e2e_home, webapp_root):
    project = run(webapp_root)
    sites = {(c.caller, c.name): c for c in project.store.call_sites()}
    get = sites[("src/App.tsx#readSetting", "get")]
    assert (get.tier, get.targets, get.via) == ("resolved", ["src/utils.ts#Store.get"], "scip")
    assert sites[("src/App.tsx#App", "Button")].tier == "resolved"


# --------------------------------------------------------------------------- #
# scip-clang: compilation databases and orchestration
# --------------------------------------------------------------------------- #


def test_find_compdb(tmp_path, monkeypatch):
    monkeypatch.delenv("TRIGPOINT_COMPDB", raising=False)
    assert clang.find_compdb(tmp_path) is None
    (tmp_path / "out" / "Debug").mkdir(parents=True)
    deep = tmp_path / "out" / "Debug" / "compile_commands.json"
    deep.write_text("[]")
    assert clang.find_compdb(tmp_path) == deep
    (tmp_path / "compile_commands.json").write_text("[]")
    assert clang.find_compdb(tmp_path) == tmp_path / "compile_commands.json"  # the root wins
    monkeypatch.setenv("TRIGPOINT_COMPDB", str(tmp_path / "out" / "Debug"))
    assert clang.find_compdb(tmp_path) == deep


def test_filter_compdb_keeps_repo_sources(tmp_path):
    root = tmp_path / "repo"
    (root / "src").mkdir(parents=True)
    db = tmp_path / "db.json"
    entry = {"directory": str(root), "command": "c++ -c x"}
    db.write_text(json.dumps([
        {**entry, "file": "src/a.cpp"},
        {**entry, "file": str(root / "src" / "b.c")},
        {**entry, "file": "third_party/zlib/z.c"},  # vendored: we don't index it
        {**entry, "file": str(tmp_path / "_deps" / "catch2.cpp")},  # outside the repo
        {**entry, "file": "src/gen.proto"},
        {**entry, "file": "src/a.cpp"},  # duplicate
    ]))
    out = tmp_path / "filtered.json"
    assert clang.filter_compdb(root, db, out) == 2
    assert [e["file"] for e in json.loads(out.read_text())] == ["src/a.cpp", str(root / "src" / "b.c")]
    # with the indexed file set, exactly those files
    assert clang.filter_compdb(root, db, out, {"src/b.c"}) == 1


def test_filter_compdb_through_a_symlink(tmp_path):
    real = tmp_path / "real"
    (real / "src").mkdir(parents=True)
    (real / "src" / "a.c").write_text("int a;\n")
    link = tmp_path / "link"
    link.symlink_to(real)
    db = tmp_path / "db.json"  # configured through the link, analysed via the resolved root
    db.write_text(json.dumps([{"directory": str(link), "file": "src/a.c", "command": "cc -c src/a.c"}]))
    assert clang.filter_compdb(real.resolve(), db, tmp_path / "out.json", {"src/a.c"}) == 1


def test_failed_units_from_the_log():
    log = "Finished indexing 12 translation units in 3.1s (indexing: 3.0s, merging: 0.1s, num errored TUs: 2)."
    assert clang.failed_units(log) == 2 and clang.failed_units("garbage") == 0


def test_cmake_configure_and_reuse(tmp_path, monkeypatch):
    import shutil

    if not shutil.which("cmake"):
        pytest.skip("cmake not installed")
    monkeypatch.delenv("TRIGPOINT_COMPDB", raising=False)
    root = tmp_path / "proj"
    root.mkdir()
    (root / "a.c").write_text("int main(void) { return 0; }\n")
    (root / "CMakeLists.txt").write_text("cmake_minimum_required(VERSION 3.10)\nproject(p C)\nadd_executable(p a.c)\n")
    db, source = clang.compdb_for(root, tmp_path / "state")
    assert source == "cmake" and db.is_relative_to(tmp_path / "state")
    assert not (root / "compile_commands.json").exists()  # nothing written into the repo
    assert [Path(e["file"]).name for e in json.loads(db.read_text())] == ["a.c"]
    monkeypatch.setattr(clang, "cmake_compdb", lambda *a: pytest.fail("reconfigured although nothing changed"))
    assert clang.compdb_for(root, tmp_path / "state") == (db, "cmake")


def test_no_compdb_explains_how_to_get_one(tmp_path, monkeypatch):
    monkeypatch.delenv("TRIGPOINT_COMPDB", raising=False)
    monkeypatch.setattr(clang, "install", lambda *a: pytest.fail("downloaded before knowing there is a compdb"))
    with pytest.raises(precise.PreciseError, match="bear -- make"):
        clang.run(tmp_path, tmp_path, tmp_path / "state")


def test_explicit_compdb_path_must_exist(tmp_path, monkeypatch):
    (tmp_path / "CMakeLists.txt").write_text("project(p)\n")
    monkeypatch.setenv("TRIGPOINT_COMPDB", str(tmp_path / "nope"))
    monkeypatch.setattr(clang, "cmake_compdb", lambda *a: pytest.fail("fell back to CMake"))
    with pytest.raises(precise.PreciseError, match="TRIGPOINT_COMPDB"):
        clang.compdb_for(tmp_path, tmp_path / "state")


def test_cmake_runs_only_when_asked(tmp_path, monkeypatch):
    """Running a repository's CMake scripts needs the user's click (per repository);
    a background start reuses what an asked-for configure produced."""
    monkeypatch.delenv("TRIGPOINT_COMPDB", raising=False)
    root = tmp_path / "repo"
    root.mkdir()
    (root / "CMakeLists.txt").write_text("project(p)\n")
    state = tmp_path / "state"
    calls = []

    def failing(root, build, progress=None):
        calls.append(1)
        raise precise.PreciseError("CMake 配置失败：boom")

    monkeypatch.setattr(clang, "cmake_compdb", failing)
    with pytest.raises(precise.PreciseError, match="重试"):
        clang.compdb_for(root, state, allow_cmake=False)
    assert calls == []
    with pytest.raises(precise.PreciseError, match="boom"):
        clang.compdb_for(root, state)  # asked for
    with pytest.raises(precise.PreciseError, match="boom"):
        clang.compdb_for(root, state, allow_cmake=False)  # the remembered failure, no rerun
    assert calls == [1]
    with pytest.raises(precise.PreciseError, match="boom"):
        clang.compdb_for(root, state)  # asked again: retried
    assert calls == [1, 1]

    def working(root, build, progress=None):
        build.mkdir(parents=True, exist_ok=True)
        (build / "compile_commands.json").write_text("[]")
        return build / "compile_commands.json"

    monkeypatch.setattr(clang, "cmake_compdb", working)
    db, _ = clang.compdb_for(root, state)
    monkeypatch.setattr(clang, "cmake_compdb", lambda *a: pytest.fail("ran CMake in the background"))
    assert clang.compdb_for(root, state, allow_cmake=False) == (db, "cmake")


def test_no_cmake_on_platforms_without_scip_clang(tmp_path, monkeypatch):
    (tmp_path / "CMakeLists.txt").write_text("project(p)\n")
    monkeypatch.setattr(clang, "installed", lambda: False)
    monkeypatch.setattr(clang, "asset", lambda: None)
    monkeypatch.setattr(clang, "cmake_compdb", lambda *a: pytest.fail("configured for nothing"))
    with pytest.raises(precise.PreciseError, match="没有"):
        clang.run(tmp_path, tmp_path, tmp_path / "state")


def test_cmake_can_be_turned_off(tmp_path, monkeypatch):
    monkeypatch.delenv("TRIGPOINT_COMPDB", raising=False)
    monkeypatch.setenv("TRIGPOINT_CMAKE", "0")
    (tmp_path / "CMakeLists.txt").write_text("project(p)\n")
    monkeypatch.setattr(clang, "cmake_compdb", lambda *a: pytest.fail("TRIGPOINT_CMAKE=0 ignored"))
    with pytest.raises(precise.PreciseError, match="bear"):
        clang.compdb_for(tmp_path, tmp_path / "state")


def test_one_indexer_failing_keeps_the_others(sample_root, tmp_path, monkeypatch):
    """A mixed repo: scip-python works, scip-clang fails; the result is stored with the error."""
    (tmp_path / "repo").mkdir()
    import shutil

    root = tmp_path / "repo" / "mixed"
    shutil.copytree(sample_root, root)
    (root / "native.c").write_text("int f(void) { return 0; }\n")
    project = Project(root)
    project.ensure_index(force=True)
    monkeypatch.setattr(precise, "install", lambda *a: Path("node"))
    monkeypatch.setattr(precise, "run_python", lambda *a: [])
    monkeypatch.setattr(clang, "run", lambda *a: (_ for _ in ()).throw(precise.PreciseError("no compdb")))
    result = precise.run_precise(root, project.store, tmp_path)
    assert result["indexers"] == ["scip-python"] and result["errors"] == {"scip-clang": "no compdb"}
    assert project.store.precise_info()["errors"] == {"scip-clang": "no compdb"}


def test_c_only_repo_needs_no_node(native_root, tmp_path, monkeypatch):
    """Each indexer is installed only for its languages, and one failing doesn't stop the rest."""
    project = Project(native_root)
    project.ensure_index(force=True)
    monkeypatch.setattr(precise, "install", lambda *a: pytest.fail("Node indexers installed for a C/C++ repo"))
    calls = []

    def fake_clang(root, work, state_dir, progress=None, files=None, allow_cmake=True):
        calls.append((root, files))
        raise OSError("noexec")  # not only PreciseError: any failure is per indexer

    monkeypatch.setattr(clang, "run", fake_clang)
    with pytest.raises(precise.PreciseError, match="scip-clang：noexec"):
        precise.run_precise(native_root, project.store, tmp_path)
    assert calls == [(native_root.resolve(), {"clib/app.c", "clib/strbuf.c", "clib/strbuf.h",
                                              "include/geo/point.h", "src/main.cpp", "src/point.cpp"})]
    assert project.store.precise_info() is None  # nothing stored, so the next start retries


def test_apply_clang_symbols(native_root, tmp_path):
    """scip-clang symbols carry no package; defined-in-repo decides what is external."""
    project = Project(native_root)
    project.ensure_index(force=True)
    area = "cxx . . $ geo/Circle#area(9a1b2c)."
    d_line, d_col = find(native_root, "src/point.cpp", "Circle::area")
    u_line, u_col = find(native_root, "src/main.cpp", "made.area()")
    s_line, s_col = find(native_root, "src/main.cpp", "v.size()")
    idx = write_index(tmp_path / "clang.scip", [
        document("src/point.cpp", [occurrence(d_line, d_col + 8, d_col + 12, area, roles=1)]),
        document("src/main.cpp", [
            occurrence(u_line, u_col + 5, u_col + 9, area),
            occurrence(s_line, s_col + 2, s_col + 6, "cxx . . $ std/vector#size(5f)."),
        ]),
    ])
    before = {(c.caller, c.line): c.tier for c in project.store.call_sites()}
    assert before[("src/main.cpp#main", u_line + 1)] == "ambiguous"  # Circle::area or Square::area
    sites, stats = precise.apply_scip(native_root, project.store, [idx])
    made = next(c for c in sites if c.caller == "src/main.cpp#main" and c.line == u_line + 1)
    assert (made.tier, made.targets, made.via) == ("resolved", ["src/point.cpp#geo::Circle::area"], "scip")
    assert stats["upgraded"] == 1


@pytest.fixture
def clang_home(monkeypatch):
    if not E2E_HOME:
        pytest.skip("set TRIGPOINT_E2E_HOME to a home with scip-clang installed")
    monkeypatch.setenv("TRIGPOINT_HOME", E2E_HOME)
    if not clang.installed():
        pytest.skip("scip-clang not installed in TRIGPOINT_E2E_HOME")
    return Path(E2E_HOME)


def test_real_scip_clang(clang_home, native_root, tmp_path, monkeypatch):
    import shutil

    monkeypatch.delenv("TRIGPOINT_COMPDB", raising=False)
    root = tmp_path / "native"
    shutil.copytree(native_root, root)
    (root / "compile_commands.json").write_text(json.dumps([
        {"directory": str(root), "file": f, "arguments": [cc, "-Iinclude", "-c", f]}
        for f, cc in (("src/main.cpp", "c++"), ("src/point.cpp", "c++"), ("clib/app.c", "cc"),
                      ("clib/strbuf.c", "cc"))
    ]))
    project = run(root)
    assert project.store.precise_info()["clang"] == {"compdb": "existing", "units": 4, "failed_units": 0}
    made = next(c for c in project.store.call_sites()
                if c.caller == "src/main.cpp#main" and c.name == "area" and c.via == "scip"
                and c.line == find(root, "src/main.cpp", "made.area()")[0] + 1)
    assert (made.tier, made.targets) == ("resolved", ["src/point.cpp#geo::Circle::area"])
