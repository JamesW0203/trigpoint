from trigpoint import cli


def test_index_command(sample_root, capsys):
    assert cli.main(["index", str(sample_root)]) == 0
    out = capsys.readouterr().out
    assert "个模块" in out and "broken" in out


def test_serve_refuses_dir_without_python(tmp_path, capsys):
    assert cli.main([str(tmp_path), "--no-open"]) == 1
