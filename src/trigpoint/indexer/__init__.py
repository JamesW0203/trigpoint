"""Index a repository: run each language frontend and merge into one result."""
from __future__ import annotations

import re
from pathlib import Path

from trigpoint.indexer.discover import file_signature, iter_source_files
from trigpoint.indexer.model import IndexResult, finalize_calls
from trigpoint.indexer.store import IndexStore

_CPP_HINT = re.compile(rb"\b(namespace|template\s*<|class\s+\w+\s*[:{]|public:|private:|protected:)|\w::\w")


def _looks_cpp(path: Path) -> bool:
    try:
        with open(path, "rb") as f:
            return bool(_CPP_HINT.search(f.read(65536)))
    except OSError:
        return False


def index_repository(root: Path, progress=None) -> IndexResult:
    root = root.resolve()
    by_lang: dict[str, list[Path]] = {}
    for path, lang in iter_source_files(root):
        by_lang.setdefault(lang, []).append(path)
    result = IndexResult(root=root)
    if by_lang.get("python"):
        from trigpoint.indexer.python_ast import index_python
        result.merge(index_python(root, by_lang["python"], progress=progress))
    js = [(p, lang) for lang in ("typescript", "javascript") for p in by_lang.get(lang, [])]
    if js:
        from trigpoint.indexer.js_ts import index_js_ts
        js.sort()
        result.merge(index_js_ts(root, js, progress=progress))
    headers = by_lang.pop("c-header", [])
    if headers:
        # A .h is C++ if it uses C++ syntax, else follows the repository's majority
        cpp_repo = len(by_lang.get("cpp", [])) > len(by_lang.get("c", []))
        for h in headers:
            by_lang.setdefault("cpp" if cpp_repo or _looks_cpp(h) else "c", []).append(h)
    native = [(p, lang) for lang in ("c", "cpp") for p in by_lang.get(lang, [])]
    if native:
        from trigpoint.indexer.c_cpp import index_c_cpp
        native.sort()
        result.merge(index_c_cpp(root, native, progress=progress))
    finalize_calls(result)
    return result


__all__ = ["IndexResult", "IndexStore", "file_signature", "index_repository"]
