import hashlib
import io
import sys

import pytest

from trigpoint import runtime


def test_parse_version():
    assert runtime._parse_version("v22.19.0\n") == (22, 19, 0)
    assert runtime._parse_version("garbage") is None


def test_find_node_rejects_old_node(monkeypatch, tmp_path):
    monkeypatch.setattr(runtime, "node_version", lambda n: (20, 1, 0))
    monkeypatch.setattr(runtime.shutil, "which", lambda n: "/usr/bin/node")
    assert runtime.find_node() is None
    monkeypatch.setattr(runtime, "node_version", lambda n: (24, 0, 0))
    assert runtime.find_node() is not None


def test_download_rejects_bad_checksum(monkeypatch):
    tag, ext = runtime._platform_tag()
    name = f"node-v{runtime.NODE_VERSION}-{tag}.{ext}"

    def fake_download(url, dest, progress=None):
        dest.write_bytes(b"tampered")

    sums = f"{hashlib.sha256(b'original').hexdigest()}  {name}\n".encode()
    monkeypatch.setattr(runtime, "_download", fake_download)
    monkeypatch.setattr(runtime.urllib.request, "urlopen", lambda url, timeout=0: io.BytesIO(sums))
    with pytest.raises(runtime.RuntimeSetupError, match="SHA256"):
        runtime.download_node()


def test_pi_version_is_pinned():
    v = runtime.pi_version()
    assert v[0].isdigit() and "^" not in v and "~" not in v


def test_runtime_reports_error(monkeypatch):
    monkeypatch.setattr(runtime, "find_node", lambda: None)

    def boom(progress=None):
        raise runtime.RuntimeSetupError("offline")

    monkeypatch.setattr(runtime, "download_node", boom)
    rt = runtime.Runtime()
    rt.prepare()
    assert rt.state == "error" and "offline" in rt.detail


def test_versions_with_suffixes_parse():
    assert runtime._parse_version("1.8.0-beta.1") == (1, 8, 0)
    assert runtime._parse_version("v1.7.0+build.5\n") == (1, 7, 0)


def test_a_named_pi_that_does_not_work_is_an_error_not_a_download(monkeypatch, tmp_path):
    monkeypatch.setenv("TRIGPOINT_PI", str(tmp_path / "no-such-pi"))

    def no_download(progress=None):
        raise AssertionError("must not download")

    monkeypatch.setattr(runtime, "download_node", no_download)
    monkeypatch.setattr(runtime, "install_pi", no_download)
    rt = runtime.Runtime()
    assert rt.state == "error" and "TRIGPOINT_PI" in rt.detail
    rt.prepare()
    assert rt.state == "error" and "TRIGPOINT_PI" in rt.detail
