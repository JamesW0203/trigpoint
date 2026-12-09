"""The repository as a person browses it: files, branches, pull requests, and what changed
between two versions. Rules only: no git or gh commands here (those are in trigpoint.adapters)."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from trigpoint.i18n import tr

ChangeStatus = Literal["added", "modified", "deleted"]


class WorkspaceError(Exception):
    """A version-control operation failed. The message is meant for the user."""


class NotARepository(WorkspaceError):
    def __init__(self) -> None:
        super().__init__(tr("这个目录不在 git 仓库里，没有分支可切，也没有可对比的版本", "This folder is not in a git repository: there are no branches to switch to and no versions to compare"))


class UncommittedChanges(WorkspaceError):
    """Switching would carry these uncommitted edits to the other branch, or fail halfway."""

    def __init__(self, files: list[str]) -> None:
        self.files = files
        more = len(files) > 5
        shown = tr("、", ", ").join(files[:5]) + (tr(f" 等 {len(files)} 个文件", f" and more, {len(files)} files") if more else "")
        super().__init__(tr(f"有没提交的改动：{shown}。先提交或 stash，再切换分支", f"Uncommitted changes: {shown}. Commit or stash them before switching branches"))


class PullRequestsUnavailable(WorkspaceError):
    """The pull request service can't be reached (no gh, not logged in, not a GitHub repository)."""


@dataclass(frozen=True)
class Branch:
    name: str  # what `git switch` takes: "main", or "origin/feature" for a remote branch
    remote: bool
    upstream: str | None  # the remote branch a local branch tracks
    updated_at: int  # unix time of its last commit
    subject: str  # its last commit's subject


@dataclass(frozen=True)
class RepositoryState:
    branch: str | None  # None when HEAD is detached
    commit: str  # HEAD's short hash; empty in a repository without commits
    uncommitted: list[str]  # tracked files with changes that are not committed


@dataclass(frozen=True)
class PullRequest:
    number: int
    title: str
    author: str
    head: str  # the branch with the changes
    base: str  # the branch it merges into
    url: str
    draft: bool
    from_fork: bool
    updated_at: str


@dataclass(frozen=True)
class Hunk:
    """One changed region of a file, in the current file's line numbers. A hunk that only removed
    lines has new_count 0: the lines were removed after line new_start."""

    new_start: int
    new_count: int
    old_count: int  # 0: the lines were only inserted, nothing they replace
    added: tuple[str, ...] = ()  # its lines in the current file
    removed: tuple[str, ...] = ()  # the older lines it replaced or removed


@dataclass
class FileChange:
    path: str
    status: ChangeStatus  # a renamed file is "modified", with old_path
    old_path: str | None = None
    added_lines: int = 0
    deleted_lines: int = 0  # for a deleted file: all its lines
    hunks: list[Hunk] = field(default_factory=list)


@dataclass
class Comparison:
    """The current code (with uncommitted edits) against ``base``, from where the two diverged:
    what GitHub shows for a pull request of this branch into ``base``."""

    base: str
    head: str  # the current branch, or HEAD's short hash when detached
    merge_base: str
    files: list[FileChange]


@dataclass(frozen=True)
class SymbolSpan:
    """Where a class or function of the current code is: what changes are matched against."""

    id: str
    file: str
    line: int
    end_line: int
    indent: int = 0  # of its first line: lines removed right after its end belong to it when deeper


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip())


def symbol_changes(comparison: Comparison, spans: list[SymbolSpan]) -> dict[str, ChangeStatus]:
    """The classes and functions a comparison touches.

    A symbol is added when all of its lines are new and its first line (``def x():``, ``class Y``)
    is not one of the lines they replaced; otherwise it is modified when some of its lines changed
    or lines were removed from inside it. (A diff joins a new function with an edit right next to
    it into one hunk, so "new lines only" is not enough to tell.) Every symbol of an added file is
    added. Symbols of deleted files are not in the current code, so they never show up here.
    """
    by_file = {c.path: c for c in comparison.files if c.status != "deleted"}
    out: dict[str, ChangeStatus] = {}
    for s in spans:
        change = by_file.get(s.file)
        if change is None:
            continue
        status = "added" if change.status == "added" else _span_status(s, change.hunks)
        if status:
            out[s.id] = status
    return out


def _span_status(s: SymbolSpan, hunks: list[Hunk]) -> ChangeStatus | None:
    touched = False
    new_lines = 0
    first_line_is_new = False
    for h in hunks:
        if h.new_count == 0:
            # lines removed between two of its lines; or right after its last line, when they were
            # its own (indented deeper than its first line: a Python body has no closing line);
            first_removed = next((r for r in h.removed if r.strip()), None)
            # or a decorator removed right above its first line
            touched |= s.line <= h.new_start < s.end_line or (
                h.new_start == s.end_line and first_removed is not None and _indent(first_removed) > s.indent
            ) or (h.new_start == s.line - 1 and first_removed is not None and first_removed.lstrip().startswith("@"))
            continue
        last = h.new_start + h.new_count - 1
        overlap = min(last, s.end_line) - max(h.new_start, s.line) + 1
        if overlap <= 0:
            continue
        touched = True
        new_lines += overlap
        if h.new_start <= s.line <= last:
            offset = s.line - h.new_start
            first = h.added[offset].strip() if offset < len(h.added) else ""
            first_line_is_new = first not in {line.strip() for line in h.removed}
    if not touched:
        return None
    return "added" if new_lines == s.end_line - s.line + 1 and first_line_is_new else "modified"
