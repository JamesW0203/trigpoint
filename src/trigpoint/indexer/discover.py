"""Find the source files Trigpoint understands, per language."""
from __future__ import annotations

import os
from pathlib import Path

SKIP_DIRS = {
    ".git", ".hg", ".svn", ".venv", "venv", "env", ".env", "node_modules", "bower_components",
    "__pycache__", ".tox", ".nox", ".mypy_cache", ".pytest_cache", ".ruff_cache",
    "build", "dist", "site-packages", ".eggs", ".idea", ".vscode", ".trigpoint",
    ".next", ".nuxt", ".svelte-kit", ".turbo", ".parcel-cache", ".output", "coverage",
    "storybook-static", "third_party", "third-party", "thirdparty", "3rdparty", "vendor",
}

# extension -> language. The language names are what the UI and summary show.
EXTENSIONS = {
    ".py": "python",
    ".ts": "typescript", ".tsx": "typescript", ".mts": "typescript", ".cts": "typescript",
    ".js": "javascript", ".jsx": "javascript", ".mjs": "javascript", ".cjs": "javascript",
    ".c": "c",
    ".cc": "cpp", ".cpp": "cpp", ".cxx": "cpp", ".c++": "cpp", ".hpp": "cpp", ".hh": "cpp", ".hxx": "cpp",
    ".h++": "cpp", ".ipp": "cpp", ".tpp": "cpp", ".inl": "cpp", ".cu": "cpp", ".cuh": "cpp",
    ".h": "c-header",  # C or C++: decided per repository (C++ if it has any C++ source)
}

# generated or declaration-only files that add noise, not structure
SKIP_SUFFIXES = (".d.ts", ".d.mts", ".d.cts", ".min.js", ".bundle.js", ".min.mjs")

LANG_LABEL = {"python": "Python", "typescript": "TypeScript", "javascript": "JavaScript", "c": "C", "cpp": "C++"}


def walk(root: Path):
    """Every file under ``root`` outside skipped/hidden directories."""
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(
            d for d in dirnames
            if d not in SKIP_DIRS and not d.startswith((".", "cmake-build")) and not d.endswith(".egg-info")
        )
        for name in sorted(filenames):
            yield Path(dirpath) / name


def language_of(path: Path) -> str | None:
    name = path.name
    if name.endswith(SKIP_SUFFIXES):
        return None
    return EXTENSIONS.get(path.suffix)


def iter_source_files(root: Path, langs: set[str] | None = None):
    """(path, language) for every supported source file."""
    for p in walk(root):
        lang = language_of(p)
        if lang and (langs is None or lang in langs):
            yield p, lang


def file_signature(root: Path) -> dict[str, tuple[int, int]]:
    out = {}
    for p, _ in iter_source_files(root):
        try:
            st = p.stat()
        except OSError:
            continue
        out[p.relative_to(root).as_posix()] = (st.st_size, st.st_mtime_ns)
    return out
