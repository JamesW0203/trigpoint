"""Pull requests through the GitHub CLI (``gh``), with the user's own login. Only PR metadata is
read; the code itself comes from git."""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

from trigpoint.i18n import tr
from trigpoint.workspace.model import PullRequest, PullRequestsUnavailable, WorkspaceError

FIELDS = "number,title,author,headRefName,baseRefName,isDraft,isCrossRepository,url,updatedAt"
def no_gh() -> str:
    return tr(
        "没有找到 gh 命令。装上 GitHub CLI 并运行 gh auth login 之后才能列出 PR；手选分支对比不受影响",
        "The gh command was not found. Install the GitHub CLI and run gh auth login to list PRs; comparing with a branch works without it",
    )


class GhPullRequests:
    def __init__(self, root: Path):
        self.root = root

    def _gh(self, *args: str, timeout: int = 30, failure: type[WorkspaceError] = PullRequestsUnavailable) -> str:
        try:
            proc = subprocess.run(["gh", *args], cwd=self.root, capture_output=True, text=True,
                                  env={**os.environ, "GH_PROMPT_DISABLED": "1", "NO_COLOR": "1", "GIT_TERMINAL_PROMPT": "0"},
                                  timeout=timeout)
        except FileNotFoundError as e:
            raise PullRequestsUnavailable(no_gh()) from e
        except subprocess.TimeoutExpired as e:
            cmd = ' '.join(args[:2])
            raise failure(tr(f"gh {cmd} 超时，检查一下网络", f"gh {cmd} timed out; check the network")) from e
        if proc.returncode != 0:
            lines = (proc.stderr or proc.stdout).strip().splitlines()
            cmd = ' '.join(args[:2])
            why = lines[-1] if lines else tr(f"退出码 {proc.returncode}", f"exit code {proc.returncode}")
            raise failure(tr(f"gh {cmd} 失败：{why}", f"gh {cmd} failed: {why}"))
        return proc.stdout

    def list(self) -> list[PullRequest]:
        data = json.loads(self._gh("pr", "list", "--state", "open", "--limit", "100", "--json", FIELDS))
        return sorted((_pull_request(d) for d in data), key=lambda p: p.updated_at, reverse=True)

    def get(self, number: int) -> PullRequest:
        return _pull_request(json.loads(self._gh("pr", "view", str(number), "--json", FIELDS)))

    def check_out(self, number: int) -> None:
        # gh fetches the PR's head (also from a fork) and fast-forwards an existing local branch
        self._gh("pr", "checkout", str(number), timeout=180, failure=WorkspaceError)


def _pull_request(d: dict) -> PullRequest:
    author = d.get("author") or {}
    return PullRequest(
        number=int(d["number"]), title=d.get("title", ""), author=author.get("login", ""),
        head=d.get("headRefName", ""), base=d.get("baseRefName", ""), url=d.get("url", ""),
        draft=bool(d.get("isDraft")), from_fork=bool(d.get("isCrossRepository")), updated_at=d.get("updatedAt", ""),
    )
