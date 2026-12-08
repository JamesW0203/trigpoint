"""Layer 1, the skeleton: which files exist, in which language, in which package.

Only the file tree and a few small manifest files are read here, never source code.
"""
from __future__ import annotations

import json
import os
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

from trigpoint.codemap.model import ROOT_PACKAGE, Package, SourceFile

LANGUAGE_OF_EXTENSION = {
    ".py": "python",
    ".ts": "typescript", ".tsx": "typescript", ".mts": "typescript", ".cts": "typescript",
    ".js": "javascript", ".jsx": "javascript", ".mjs": "javascript", ".cjs": "javascript",
}
DECLARATION_SUFFIXES = (".d.ts", ".d.mts", ".d.cts")  # types only, no code to map
MAX_SOURCE_BYTES = 1_000_000  # bigger files are bundles or generated code

SKIP_DIRS = {
    "node_modules", "__pycache__", "venv", "env", "site-packages", "build", "dist",
    "coverage", "bower_components", "jspm_packages",
}
# Changes to these alter how imports resolve, so they count as source changes.
CONFIG_FILE_NAMES = {"package.json", "pyproject.toml", "setup.py", "setup.cfg"}


def _is_skipped_dir(name: str) -> bool:
    return name in SKIP_DIRS or name.startswith(".") or name.endswith(".egg-info")


def _is_tsconfig(name: str) -> bool:
    return name.startswith("tsconfig") and name.endswith(".json")


def language_of(path: str) -> str | None:
    """The language of a source file the map covers, or None. Hidden files (.pnp.cjs,
    .eslintrc.js) are tool config or generated, like hidden directories."""
    name = path.rpartition("/")[2]
    if name.startswith(".") or name.endswith(DECLARATION_SUFFIXES) or name.endswith(".min.js"):
        return None
    return LANGUAGE_OF_EXTENSION.get(os.path.splitext(name)[1])


def iter_source_paths(root: Path) -> Iterator[str]:
    """Relative paths of every source file the map covers (for grep and the like)."""
    for directory, names in _walk(root):
        for name in names:
            if language_of(name):
                yield _join(directory, name)


def _walk(root: Path) -> Iterator[tuple[str, list[str]]]:
    """(relative directory, file names) for every directory that is not skipped."""
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if not _is_skipped_dir(d))
        rel = Path(dirpath).relative_to(root).as_posix()
        yield ("" if rel == "." else rel), sorted(filenames)


def _join(directory: str, name: str) -> str:
    return f"{directory}/{name}" if directory else name


def _npm_name(root: Path, directory: str) -> str | None:
    try:
        data = json.loads((root / directory / "package.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    name = data.get("name") if isinstance(data, dict) else None
    return name if isinstance(name, str) and name else None


@dataclass
class Layout:
    files: list[SourceFile] = field(default_factory=list)
    packages: list[Package] = field(default_factory=list)
    tsconfigs: list[str] = field(default_factory=list)  # paths of tsconfig*.json files
    workspaces: dict[str, str] = field(default_factory=dict)  # package.json name -> package id
    # (size, mtime) of every source and config file: when it changes, the map is stale
    signature: dict[str, tuple[int, int]] = field(default_factory=dict)

    def files_in(self, languages: frozenset[str]) -> list[SourceFile]:
        return [f for f in self.files if f.language in languages]


def discover(root: Path) -> Layout:
    """Find source files and split them into packages.

    A directory is a package when it has a package.json, a pyproject.toml or a
    setup.py, or when it is a top-level Python package (an ``__init__.py`` whose
    parent directory has none). Each file belongs to its nearest package; files
    outside every package belong to the root.
    """
    root = root.resolve()
    layout = Layout()
    packages: dict[str, Package] = {}
    found: list[tuple[str, str, int, int]] = []
    python_package_dirs: set[str] = set()

    for directory, names in _walk(root):
        name_set = set(names)
        package_id = directory or ROOT_PACKAGE
        directory_name = Path(directory).name or root.name
        if "package.json" in name_set:
            npm_name = _npm_name(root, directory)
            packages[package_id] = Package(package_id, npm_name or directory_name, "npm")
            if npm_name:  # importable by this name from the other workspace packages
                layout.workspaces.setdefault(npm_name, package_id)
        elif "pyproject.toml" in name_set or "setup.py" in name_set:
            packages[package_id] = Package(package_id, directory_name, "python")
        if "__init__.py" in name_set:
            python_package_dirs.add(directory)

        for name in names:
            language = language_of(name)
            is_config = name in CONFIG_FILE_NAMES or _is_tsconfig(name)
            if language is None and not is_config:
                continue
            rel = _join(directory, name)
            try:
                st = (root / rel).stat()
            except OSError:
                continue
            layout.signature[rel] = (st.st_size, st.st_mtime_ns)
            if _is_tsconfig(name):
                layout.tsconfigs.append(rel)
            if language and st.st_size <= MAX_SOURCE_BYTES:
                found.append((rel, language, st.st_size, st.st_mtime_ns))

    for directory in python_package_dirs:
        parent = directory.rpartition("/")[0]
        if directory and parent not in python_package_dirs and directory not in packages:
            packages[directory] = Package(directory, directory.rpartition("/")[2], "python")
    if ROOT_PACKAGE not in packages:
        packages[ROOT_PACKAGE] = Package(ROOT_PACKAGE, root.name, "root")

    for rel, language, size, mtime in found:
        layout.files.append(SourceFile(rel, language, size, mtime, package_of(rel, packages)))
    owners = {f.package for f in layout.files}
    layout.packages = sorted((p for p in packages.values() if p.id in owners), key=lambda p: p.id)
    return layout


def package_of(path: str, package_ids: dict[str, Package] | set[str]) -> str:
    """The nearest enclosing package directory of a file."""
    directory = path.rpartition("/")[0]
    while directory:
        if directory in package_ids:
            return directory
        directory = directory.rpartition("/")[0]
    return ROOT_PACKAGE
