from trigpoint.codemap.discovery import discover


def test_packages_languages_and_owners(ts_root):
    layout = discover(ts_root)
    assert [(p.id, p.name, p.kind) for p in layout.packages] == [
        (".", "demo", "npm"), ("apps/api", "@demo/api", "npm"),
        ("apps/web", "@demo/web", "npm"), ("packages/shared", "@demo/shared", "npm"),
    ]
    owner = {f.path: (f.package, f.language) for f in layout.files}
    assert owner["apps/api/src/server.ts"] == ("apps/api", "typescript")
    assert owner["apps/web/src/App.tsx"] == ("apps/web", "typescript")
    assert owner["scripts/build.js"] == (".", "javascript")  # outside every sub-package: the root's
    assert layout.workspaces["@demo/shared"] == "packages/shared"
    assert "apps/web/tsconfig.app.json" in layout.tsconfigs


def test_python_packages_and_the_root(sample_root):
    layout = discover(sample_root)
    assert {p.id for p in layout.packages} == {".", "shop"}  # shop is a top-level Python package
    owner = {f.path: f.package for f in layout.files}
    assert owner["shop/payments/gateway.py"] == "shop"
    assert owner["broken.py"] == "."


def test_skips_dependencies_build_output_and_declarations(tmp_path):
    for rel in ("node_modules/lib/index.js", "dist/app.js", ".venv/x.py", "src/types.d.ts",
                "src/vendor.min.js", ".pnp.cjs", "src/app.ts"):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text("export {}\n")
    assert [f.path for f in discover(tmp_path).files] == ["src/app.ts"]


def test_config_files_are_part_of_the_signature(ts_root):
    signature = discover(ts_root).signature
    assert "apps/api/tsconfig.json" in signature and "package.json" in signature
