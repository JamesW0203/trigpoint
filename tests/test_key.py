import os
import stat

import pytest
from fastapi.testclient import TestClient

from trigpoint import cli, config
from trigpoint.server import Project, create_app

H = {"X-Trigpoint": "1"}
KEY = "sk-ant-api03-abcdefghijklmnop-WXYZ"


def test_check_api_key_normalises_and_rejects():
    assert config.check_api_key(f"  {KEY}\n") == KEY
    assert config.check_api_key(f'export ANTHROPIC_API_KEY="{KEY}"') == KEY
    for bad in ["", "short", "sk-ant has space in it 1234567", "sk-ant-钥匙钥匙钥匙钥匙钥匙钥匙钥匙"]:
        with pytest.raises(ValueError):
            config.check_api_key(bad)


def test_saved_key_persists_privately():
    config.save_api_key(KEY)
    path = config.home() / "config.json"
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert config.api_key() == KEY and config.key_source() == "saved" and config.key_hint() == "…WXYZ"
    config.grant_consent(config.home())  # other settings survive key changes
    config.save_api_key(None)
    assert config.api_key() is None and config.load_config()["agent_consent"]


def test_env_key_wins(monkeypatch):
    config.save_api_key(KEY)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-from-env-0000000000000")
    assert config.key_source() == "env" and config.api_key().startswith("sk-from-env")


def test_key_endpoint(sample_root):
    project = Project(sample_root)
    project.ensure_index()
    c = TestClient(create_app(project), base_url="http://127.0.0.1")
    assert c.post("/api/agent/key", json={"key": KEY}).status_code == 403  # needs the local header
    r = c.post("/api/agent/key", json={"key": "oops"}, headers=H)
    assert r.status_code == 422 and "太短" in r.json()["detail"]
    s = c.post("/api/agent/key", json={"key": KEY}, headers=H).json()
    assert s["has_key"] and s["key_source"] == "saved" and s["key_hint"] == "…WXYZ"
    assert KEY not in c.get("/api/status").text  # the full key never goes back to the page
    # a fresh server (next `trigpoint` run) still has it
    assert Project(sample_root).agent.status()["has_key"]
    s = c.post("/api/agent/key", json={"key": None}, headers=H).json()
    assert s["key_source"] is None


def test_set_key_cli(monkeypatch, capsys):
    monkeypatch.setattr(cli.getpass, "getpass", lambda prompt: KEY + "\n")
    assert cli.main(["set-key"]) == 0
    assert config.api_key() == KEY
    assert cli.main(["set-key", "--clear"]) == 0
    assert config.api_key() is None
