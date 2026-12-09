"""Version control through the git command line.

The analysed root may be a folder inside a repository: file lists and diffs are relative to it
(``--relative``), while branches and uncommitted changes are the whole repository's.
"""
from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path, PurePosixPath

from trigpoint.adapters.plain_directory import read_inside, size_inside
from trigpoint.i18n import tr
from trigpoint.workspace.model import (
    Branch,
    ChangeStatus,
    Comparison,
    FileChange,
    Hunk,
    RepositoryState,
    WorkspaceError,
)

TIMEOUT = 60
HUNK = re.compile(r"^@@ -\d+(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
NAME_STATUS: dict[str, ChangeStatus] = {"A": "added", "C": "added", "D": "deleted", "M": "modified",
                                        "R": "modified", "T": "modified", "U": "modified"}


def _env() -> dict[str, str]:
    # never ask for credentials on a terminal nobody sees; reads must not take the index lock an editor may want
    return {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0"}



COUNT_AT_MOST = 32 << 20  # bytes: a big untracked dump is counted this far, not read whole


def _count_lines(path: Path) -> int:
    n = read = 0
    with path.open("rb") as f:
        while read < COUNT_AT_MOST and (chunk := f.read(1 << 20)):
            n += chunk.count(b"\n")
            read += len(chunk)
    return n


def _reason(stderr: str) -> str:
    """Why git failed: from its first ``error:``/``fatal:`` line on (the files it names follow it,
    the last line is often just "Aborting"); else its last line."""
    lines = [line.rstrip() for line in stderr.strip().splitlines() if line.strip()]
    first = next((i for i, line in enumerate(lines) if line.startswith(("error:", "fatal:"))), None)
    if first is None:
        return lines[-1] if lines else ""
    shown = lines[first:first + 12]
    return "\n".join(shown) + ("\n…" if len(lines) > first + 12 else "")

class GitCli:
    def __init__(self, root: Path):
        self.root = root

    @classmethod
    def open(cls, root: Path) -> GitCli | None:
        """The repository ``root`` is in, or None when it isn't in one (or git isn't installed)."""
        try:
            proc = subprocess.run(["git", "rev-parse", "--is-inside-work-tree"], cwd=root, env=_env(),
                                  capture_output=True, text=True, timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            return None
        return cls(root) if proc.returncode == 0 and proc.stdout.strip() == "true" else None

    # -- running git -------------------------------------------------------------
    def _run(self, *args: str, timeout: int = TIMEOUT) -> bytes:
        try:
            proc = subprocess.run(["git", "-c", "core.quotePath=false", *args], cwd=self.root, env=_env(),
                                  capture_output=True, timeout=timeout)
        except subprocess.TimeoutExpired as e:
            raise WorkspaceError(tr(f"git {args[0]} 超时", f"git {args[0]} timed out")) from e
        if proc.returncode != 0:
            why = _reason(proc.stderr.decode("utf-8", "replace")) or tr(f"退出码 {proc.returncode}", f"exit code {proc.returncode}")
            raise WorkspaceError(tr(f"git {args[0]} 失败：{why}", f"git {args[0]} failed: {why}"))
        return proc.stdout

    def _text(self, *args: str, timeout: int = TIMEOUT) -> str:
        return self._run(*args, timeout=timeout).decode("utf-8", "replace")

    def _succeeds(self, *args: str) -> bool:
        try:
            self._run(*args)
        except WorkspaceError:
            return False
        return True

    @staticmethod
    def _check_ref(ref: str) -> None:
        # a ref is passed to git as an argument: one that starts with "-" would be read as an option
        if not ref or ref.startswith("-") or any(c.isspace() or ord(c) < 32 for c in ref):
            raise WorkspaceError(tr(f"不是合法的分支名或提交：{ref!r}", f"Not a valid branch name or commit: {ref!r}"))

    # -- files -------------------------------------------------------------------
    def list(self) -> list[str]:
        out = self._text("ls-files", "-z", "--cached", "--others", "--exclude-standard")
        # tracked files deleted in the working tree are still in the index; submodules are folders
        return sorted(p for p in set(out.split("\0")) if p and (self.root / p).is_file())

    def size(self, path: str, ref: str | None = None) -> int:
        if ref is None:
            return size_inside(self.root, path)
        return int(self._text("cat-file", "-s", self._object_at(ref, path)).strip())

    def read(self, path: str, ref: str | None = None) -> bytes:
        if ref is None:
            return read_inside(self.root, path)
        return self._run("show", self._object_at(ref, path))

    def _object_at(self, ref: str, path: str) -> str:
        """``ref:./path`` for a file git tracked there, inside the root: never ../ out of it, never
        an ignored file. (./ : relative to the root, not the repository's top.)"""
        self._check_ref(ref)
        parts = PurePosixPath(path).parts
        tracked = bool(parts) and not path.startswith("/") and ".." not in parts and \
            self._text("ls-tree", "--name-only", ref, "--", f"./{path}").strip() != ""
        if not tracked:
            raise WorkspaceError(tr(f"{ref} 里没有 {path}", f"{ref} has no {path}"))
        return f"{ref}:./{path}"

    # -- branches ----------------------------------------------------------------
    def state(self) -> RepositoryState:
        try:
            branch: str | None = self._text("symbolic-ref", "--short", "-q", "HEAD").strip() or None
        except WorkspaceError:
            branch = None  # detached HEAD
        try:
            commit = self._text("rev-parse", "--short", "HEAD").strip()
        except WorkspaceError:
            commit = ""  # no commits yet
        entries = self._text("status", "--porcelain=v1", "-z", "--untracked-files=no").split("\0")
        uncommitted, i = [], 0
        while i < len(entries) and entries[i]:
            code, path = entries[i][:2], entries[i][3:]
            uncommitted.append(path)
            i += 2 if "R" in code or "C" in code else 1  # a rename is followed by its old path
        return RepositoryState(branch=branch, commit=commit, uncommitted=uncommitted)

    def branches(self) -> list[Branch]:
        fmt = "%(refname)%00%(refname:short)%00%(upstream:short)%00%(committerdate:unix)%00%(contents:subject)"
        out = self._text("for-each-ref", "--sort=-committerdate", f"--format={fmt}", "refs/heads", "refs/remotes")
        branches = []
        for line in out.splitlines():
            full, short, upstream, when, subject = (line.split("\0") + [""] * 5)[:5]
            if full.startswith("refs/remotes/") and full.endswith("/HEAD"):
                continue  # origin/HEAD only points at another remote branch
            branches.append(Branch(name=short, remote=full.startswith("refs/remotes/"), upstream=upstream or None,
                                   updated_at=int(when or 0), subject=subject))
        return branches

    def switch(self, branch: Branch) -> None:
        if not branch.remote:
            self._run("switch", branch.name)
            return
        local = branch.name.split("/", 1)[1]
        if self._succeeds("show-ref", "--verify", "--quiet", f"refs/heads/{local}"):
            self._run("switch", local)  # already has a local branch: switch to it as it is
        else:
            self._run("switch", "-c", local, "--track", branch.name)

    def fetch_branch(self, name: str) -> str:
        self._check_ref(name)
        remotes = self._text("remote").split()
        if not remotes:
            return name
        remote = "origin" if "origin" in remotes else remotes[0]
        try:
            self._run("fetch", "--quiet", "--no-tags", remote, name, timeout=120)
        except WorkspaceError:
            pass  # offline: compare against the copy we have
        tracking = f"{remote}/{name}"
        return tracking if self._succeeds("rev-parse", "--verify", "--quiet", f"refs/remotes/{tracking}") else name

    # -- comparing ---------------------------------------------------------------
    def compare(self, base: str) -> Comparison:
        self._check_ref(base)
        if not self._succeeds("rev-parse", "--verify", "--quiet", f"{base}^{{commit}}"):
            raise WorkspaceError(tr(f"找不到分支或提交 {base}", f"No branch or commit named {base}"))
        try:
            merge_base = self._text("merge-base", base, "HEAD").strip()
        except WorkspaceError as e:
            raise WorkspaceError(tr(f"{base} 和当前代码没有共同的祖先提交，没法对比", f"{base} shares no ancestor commit with the current code, so it cannot be compared")) from e
        state = self.state()
        diff = ("diff", "--relative", "-M", "--no-ext-diff", "--no-color")
        changes = _name_status(self._text(*diff, "--name-status", "-z", merge_base))
        counts = _numstat(self._text(*diff, "--numstat", "-z", merge_base))
        hunks = _hunks(self._text(*diff, "-U0", "--src-prefix=a/", "--dst-prefix=b/", merge_base))
        for c in changes:
            c.added_lines, c.deleted_lines = counts.get(c.path, (0, 0))
            c.hunks = hunks.get(c.path, [])
        known = {c.path for c in changes}
        for path in self._text("ls-files", "-z", "--others", "--exclude-standard").split("\0"):
            if path and path not in known:  # new files not yet added to git: all their lines are new
                try:
                    lines = _count_lines(self.root / path)
                except OSError:
                    continue
                changes.append(FileChange(path, "added", added_lines=lines))
        changes.sort(key=lambda c: c.path)
        return Comparison(base=base, head=state.branch or state.commit, merge_base=merge_base[:12], files=changes)


def _name_status(raw: str) -> list[FileChange]:
    fields = raw.split("\0")
    out, i = [], 0
    while i < len(fields) and fields[i]:
        code = fields[i][0]
        if code in "RC":  # R100\0old\0new
            old, new = fields[i + 1], fields[i + 2]
            i += 3
            out.append(FileChange(new, NAME_STATUS[code], old_path=old if code == "R" else None))
        else:
            out.append(FileChange(fields[i + 1], NAME_STATUS.get(code, "modified")))
            i += 2
    return out


def _numstat(raw: str) -> dict[str, tuple[int, int]]:
    fields = raw.split("\0")
    out, i = {}, 0
    while i < len(fields) and fields[i]:
        added, deleted, path = fields[i].split("\t", 2)
        i += 1
        if not path:  # a rename: the old and new paths follow
            path = fields[i + 1]
            i += 2
        out[path] = (int(added) if added.isdigit() else 0, int(deleted) if deleted.isdigit() else 0)
    return out


def _hunks(patch: str) -> dict[str, list[Hunk]]:
    """The hunks of a ``-U0`` patch per file, with their added and removed lines."""
    out: dict[str, list[Hunk]] = {}
    current: str | None = None
    hunk: dict | None = None  # the hunk being read: its numbers, and its lines as they come
    in_header = False  # "+++ " only names the file in a header: in a hunk it is an added line

    def close() -> None:
        nonlocal hunk
        if hunk is not None and current is not None:
            out[current].append(Hunk(hunk["new_start"], hunk["new_count"], hunk["old_count"],
                                     tuple(hunk["added"]), tuple(hunk["removed"])))
        hunk = None

    for line in patch.split("\n"):  # not splitlines(): a form feed in code is not a line break
        if line.startswith("diff --git "):
            close()
            in_header, current = True, None
        elif in_header and line.startswith("+++ "):
            target = _unquote(line[4:])
            current = None if target == "/dev/null" else target[2:]  # drop "b/"
            if current is not None:
                out.setdefault(current, [])
        elif line.startswith("@@") and current is not None:
            close()
            in_header = False
            m = HUNK.match(line)
            if m:
                hunk = {"old_count": int(m.group(1)) if m.group(1) is not None else 1,
                        "new_start": int(m.group(2)),
                        "new_count": int(m.group(3)) if m.group(3) is not None else 1,
                        "added": [], "removed": []}
        elif hunk is not None and line[:1] in "+-" and line:
            hunk["added" if line[0] == "+" else "removed"].append(line[1:])
    close()
    return out


C_ESCAPES = {ord("a"): 7, ord("b"): 8, ord("t"): 9, ord("n"): 10, ord("v"): 11, ord("f"): 12, ord("r"): 13}


def _unquote(name: str) -> str:
    """git quotes paths with unusual characters C-style (octal bytes, \\t, \\", ...), even with
    core.quotePath off."""
    if not (len(name) >= 2 and name.startswith('"') and name.endswith('"')):
        return name
    raw = name[1:-1].encode("utf-8")
    out = bytearray()
    i = 0
    while i < len(raw):
        if raw[i] == ord("\\") and i + 1 < len(raw):
            octal = raw[i + 1:i + 4]
            if len(octal) == 3 and all(ord("0") <= b <= ord("7") for b in octal):
                out.append(int(octal, 8))
                i += 4
                continue
            out.append(C_ESCAPES.get(raw[i + 1], raw[i + 1]))
            i += 2
            continue
        out.append(raw[i])
        i += 1
    return out.decode("utf-8", "replace")
