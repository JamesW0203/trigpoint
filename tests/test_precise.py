"""The SCIP precision pass: reading SCIP, matching it to call sites, re-tiering."""
import os
from pathlib import Path

import pytest

from trigpoint import precise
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
