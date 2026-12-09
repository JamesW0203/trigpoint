"""A folder outside any git repository: its files as the map's own file walk sees them."""
from __future__ import annotations

from pathlib import Path

from trigpoint.i18n import tr
from trigpoint.indexer.discover import walk
from trigpoint.workspace.model import NotARepository, WorkspaceError


def read_inside(root: Path, path: str) -> bytes:
    """A file's bytes, refusing paths that lead out of ``root``."""
    full = (root / path).resolve()
    if root.resolve() not in full.parents:
        raise WorkspaceError(tr(f"{path} 不在仓库里", f"{path} is not in the repository"))
    try:
        return full.read_bytes()
    except OSError as e:
        raise WorkspaceError(tr(f"读不了 {path}：{e.strerror}", f"Cannot read {path}: {e.strerror}")) from e


class PlainDirectory:
    def __init__(self, root: Path):
        self.root = root

    def list(self) -> list[str]:
        return [p.relative_to(self.root).as_posix() for p in walk(self.root)]

    def read(self, path: str, ref: str | None = None) -> bytes:
        if ref is not None:
            raise NotARepository()
        return read_inside(self.root, path)
