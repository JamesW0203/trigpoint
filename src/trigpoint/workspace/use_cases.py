"""What a person can do with the repository from the map: browse its files, switch branches, and
compare the current code with a branch or a pull request's base."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from trigpoint.i18n import tr
from trigpoint.workspace.model import (
    Branch,
    ChangeStatus,
    Comparison,
    NotARepository,
    PullRequest,
    PullRequestsUnavailable,
    RepositoryState,
    SymbolSpan,
    UncommittedChanges,
    WorkspaceError,
    symbol_changes,
)
from trigpoint.workspace.ports import PullRequestSource, RepositoryFiles, VersionControl

MAX_SHOWN_BYTES = 1_000_000  # larger files are not shown in the side panel


@dataclass(frozen=True)
class FileText:
    path: str
    text: str | None  # None when the file is binary or too large to show
    reason: str = ""  # why there is no text


class Workspace:
    def __init__(self, files: RepositoryFiles, vcs: VersionControl | None = None,
                 pull_requests: PullRequestSource | None = None):
        self._files = files
        self._vcs = vcs
        self._pull_requests = pull_requests

    @property
    def is_repository(self) -> bool:
        return self._vcs is not None

    def files(self) -> list[str]:
        return self._files.list()

    def read_file(self, path: str, ref: str | None = None) -> FileText:
        """A file for the side panel. Without a ref only files the tree lists can be read, with one
        only files git tracked there, so ignored files (.env and the like) are never served."""
        if ref is None and path not in set(self._files.list()):
            raise WorkspaceError(tr(f"仓库里没有 {path}（或者它被 .gitignore 忽略了）", f"The repository has no {path} (or .gitignore ignores it)"))
        if ref is not None and self._vcs is None:
            raise NotARepository()
        source = self._vcs or self._files
        size = source.size(path, ref)  # before reading: a big file is never loaded whole
        if size > MAX_SHOWN_BYTES:
            return FileText(path, None, tr(f"文件太大（{size // 1024} KB），这里不显示", f"Too large to show ({size // 1024} KB)"))
        data = source.read(path, ref)
        if b"\0" in data[:8000]:
            return FileText(path, None, tr("二进制文件，不显示内容", "Binary file, not shown"))
        return FileText(path, data.decode("utf-8", errors="replace"))

    # -- branches --------------------------------------------------------------
    def state(self) -> RepositoryState | None:
        return self._vcs.state() if self._vcs else None

    def branches(self) -> list[Branch]:
        return self._require_vcs().branches()

    def switch_branch(self, name: str) -> None:
        vcs = self._require_vcs()
        branch = next((b for b in vcs.branches() if b.name == name), None)
        if branch is None:
            raise WorkspaceError(tr(f"没有叫 {name} 的分支", f"No branch named {name}"))
        self._refuse_uncommitted(vcs)
        vcs.switch(branch)

    # -- comparing ---------------------------------------------------------------
    def compare(self, base: str, spans_in: Callable[[list[str]], list[SymbolSpan]]
                ) -> tuple[Comparison, dict[str, ChangeStatus]]:
        """The current code against ``base``, and the classes and functions that changed.
        ``spans_in`` gives the symbols of the current code in the files it is passed."""
        comparison = self._require_vcs().compare(base)
        changed = [c.path for c in comparison.files if c.status != "deleted"]
        return comparison, symbol_changes(comparison, spans_in(changed) if changed else [])

    def pull_requests(self) -> list[PullRequest]:
        return self._require_pull_requests().list()

    def open_pull_request(self, number: int) -> tuple[PullRequest, str]:
        """Check out a pull request's branch; returns it and the ref to compare it against (its
        base branch, freshly fetched)."""
        vcs = self._require_vcs()
        source = self._require_pull_requests()
        pr = source.get(number)
        self._refuse_uncommitted(vcs)
        source.check_out(number)
        return pr, vcs.fetch_branch(pr.base)

    # -- rules -------------------------------------------------------------------
    @staticmethod
    def _refuse_uncommitted(vcs: VersionControl) -> None:
        """Never switch over uncommitted edits: they would follow to the other branch or block it."""
        changed = vcs.state().uncommitted
        if changed:
            raise UncommittedChanges(changed)

    def _require_vcs(self) -> VersionControl:
        if self._vcs is None:
            raise NotARepository()
        return self._vcs

    def _require_pull_requests(self) -> PullRequestSource:
        if self._vcs is None:
            raise NotARepository()
        if self._pull_requests is None:
            raise PullRequestsUnavailable(tr("没有配置 PR 来源", "No PR source is configured"))
        return self._pull_requests
