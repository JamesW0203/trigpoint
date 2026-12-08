from trigpoint import cli


def test_index_command(sample_root, capsys):
    assert cli.main(["index", str(sample_root)]) == 0
    out = capsys.readouterr().out
    assert "2 个包" in out and "broken.py" in out
    assert "调用边解析率" not in out  # calls are only computed on demand
    assert cli.NO_PYTHON_PACKAGE_WARNING not in out


def test_index_with_calls_reports_coverage(sample_root, capsys):
    assert cli.main(["index", "--calls", str(sample_root)]) == 0
    assert "调用边解析率" in capsys.readouterr().out


def test_index_warns_when_no_python_package_found(tmp_path, capsys):
    (tmp_path / "script.py").write_text("print('hi')\n")
    assert cli.main(["index", str(tmp_path)]) == 0
    assert cli.NO_PYTHON_PACKAGE_WARNING in capsys.readouterr().out


def test_serve_refuses_dir_without_source_files(tmp_path, capsys):
    assert cli.main([str(tmp_path), "--no-open"]) == 1
