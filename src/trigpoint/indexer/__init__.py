"""Index a repository: run each language frontend and merge into one result."""
from __future__ import annotations

from pathlib import Path

from trigpoint.indexer.discover import file_signature, iter_source_files
from trigpoint.indexer.model import IndexResult, finalize_calls
from trigpoint.indexer.store import IndexStore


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
    finalize_calls(result)
    return result


__all__ = ["IndexResult", "IndexStore", "file_signature", "index_repository"]
