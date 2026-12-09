"""What the workspace needs from version control and from the pull request service.
Implemented in trigpoint.adapters (git, gh, a plain directory)."""
from __future__ import annotations

from typing import Protocol

from trigpoint.workspace.model import Branch, Comparison, PullRequest, RepositoryState


class RepositoryFiles(Protocol):
    def list(self) -> list[str]:
        """Every file a person sees in the repository (not ignored ones), as paths relative to it."""

    def size(self, path: str, ref: str | None = None) -> int:
        """A file's size in bytes, as it is now, or at ``ref``."""

    def read(self, path: str, ref: str | None = None) -> bytes:
        """A file's bytes, as it is now, or at ``ref`` (a branch or commit)."""


class VersionControl(RepositoryFiles, Protocol):
    def state(self) -> RepositoryState: ...

    def branches(self) -> list[Branch]:
        """Local and remote branches, most recently committed first."""

    def switch(self, branch: Branch) -> None:
        """Check the branch out in the working tree (a remote branch gets a local tracking branch)."""

    def compare(self, base: str) -> Comparison:
        """The working tree against the commit where it diverged from ``base``."""

    def fetch_branch(self, name: str) -> str:
        """Bring a branch up to date from its remote; the ref to compare against afterwards."""


class PullRequestSource(Protocol):
    def list(self) -> list[PullRequest]:
        """The repository's open pull requests, most recently updated first."""

    def get(self, number: int) -> PullRequest: ...

    def check_out(self, number: int) -> None:
        """Put the pull request's branch, as it is on the server, in the working tree."""
