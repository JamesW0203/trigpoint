from trigpoint import cli


def test_index_command(sample_root, capsys):
    assert cli.main(["index", str(sample_root)]) == 0
    out = capsys.readouterr().out
    assert "个模块" in out and "broken" in out
    assert cli.NO_PACKAGE_WARNING not in out


def test_index_warns_when_no_package_found(tmp_path, capsys):
    (tmp_path / "script.py").write_text("print('hi')\n")
    assert cli.main(["index", str(tmp_path)]) == 0
    assert cli.NO_PACKAGE_WARNING in capsys.readouterr().out


def test_serve_refuses_dir_without_python(tmp_path, capsys):
    assert cli.main([str(tmp_path), "--no-open"]) == 1
