from trigpoint import cli


def test_index_command(sample_root, capsys):
    assert cli.main(["index", str(sample_root)]) == 0
    out = capsys.readouterr().out
    assert "个模块" in out and "broken" in out
    assert cli.NO_PACKAGE_WARNING[0] not in out


def test_index_warns_when_no_package_found(tmp_path, capsys):
    (tmp_path / "script.py").write_text("print('hi')\n")
    assert cli.main(["index", str(tmp_path)]) == 0
    assert cli.NO_PACKAGE_WARNING[0] in capsys.readouterr().out


def test_lang_switches_and_is_remembered(tmp_path, capsys):
    (tmp_path / "script.py").write_text("print('hi')\n")
    assert cli.main(["index", str(tmp_path), "--lang", "en"]) == 0
    out = capsys.readouterr().out
    assert "modules" in out and cli.NO_PACKAGE_WARNING[1] in out and "个模块" not in out
    assert cli.main(["index", str(tmp_path)]) == 0  # remembered
    assert "modules" in capsys.readouterr().out
    assert cli.main(["--lang=zh", "index", str(tmp_path)]) == 0
    assert "个模块" in capsys.readouterr().out
    import pytest
    for bad in (["--lang=fr"], ["--lang"], ["--la", "en"]):  # argparse says what is wrong; nothing is saved
        with pytest.raises(SystemExit):
            cli.main(["index", str(tmp_path), *bad])
    from trigpoint import config
    assert config.language() == "zh"


def test_lang_env_wins_over_the_setting(tmp_path, capsys, monkeypatch):
    from trigpoint import config
    config.set_language("zh")
    monkeypatch.setenv("TRIGPOINT_LANG", "en")
    assert config.language() == "en"
    monkeypatch.setenv("TRIGPOINT_LANG", "fr")  # not a language Trigpoint speaks: the setting
    assert config.language() == "zh"


def test_serve_refuses_dir_without_python(tmp_path, capsys):
    assert cli.main([str(tmp_path), "--no-open"]) == 1


def _server_json(root, port, pid):
    import json

    from trigpoint import config
    path = config.project_dir(root) / "server.json"
    path.write_text(json.dumps({"port": port, "pid": pid}))
    return path


def test_a_busy_trigpoint_counts_as_running_but_a_stale_file_does_not(sample_root, monkeypatch):
    import os
    import socket
    import subprocess
    import sys

    def slow(*a, **k):
        raise TimeoutError("timed out")

    monkeypatch.setattr(cli.urllib.request, "urlopen", slow)
    path = _server_json(sample_root, 7999, os.getpid())  # this process: alive
    assert cli._running_instance(sample_root) == "http://127.0.0.1:7999" and path.exists()
    import urllib.error

    def slow_connect(*a, **k):
        raise urllib.error.URLError(TimeoutError("timed out"))

    monkeypatch.setattr(cli.urllib.request, "urlopen", slow_connect)
    assert cli._running_instance(sample_root) == "http://127.0.0.1:7999" and path.exists()
    monkeypatch.setattr(cli.urllib.request, "urlopen", slow)
    dead = subprocess.Popen([sys.executable, "-c", "pass"])
    dead.wait()
    path = _server_json(sample_root, 7999, dead.pid)  # left behind by a killed Trigpoint
    assert cli._running_instance(sample_root) is None and not path.exists()
    monkeypatch.undo()
    with socket.socket() as s:  # nothing listening: refused, so not running
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    path = _server_json(sample_root, port, os.getpid())
    assert cli._running_instance(sample_root) is None and not path.exists()


def test_quick_switches_all_count():
    from trigpoint import config
    for lang in ("en", "zh", "en", "zh"):  # faster than the file's timestamp can tell apart
        config.set_language(lang)
        assert config.language() == lang


def test_a_choice_is_not_kept_while_the_env_decides(monkeypatch):
    from trigpoint import config
    monkeypatch.setenv("TRIGPOINT_LANG", "en")
    config.set_language("zh")
    monkeypatch.delenv("TRIGPOINT_LANG")
    assert "lang" not in config.load_config() and config.language() == "zh"
