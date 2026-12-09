"""The explorer's backend: files, branches, comparing versions and pull requests, on a real git repository."""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from trigpoint.adapters.git_cli import GitCli, _hunks, _unquote
from trigpoint.adapters.github_cli import GhPullRequests, no_gh
from trigpoint.server import Project, create_app
from trigpoint.workspace.model import (
    Comparison,
    FileChange,
    Hunk,
    PullRequest,
    PullRequestsUnavailable,
    SymbolSpan,
    UncommittedChanges,
    WorkspaceError,
    symbol_changes,
)
from trigpoint.workspace.use_cases import MAX_SHOWN_BYTES, Workspace

GIT_ENV = {
    **os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com", "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@example.com", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
}

MODELS = """class Order:
    def total(self):
        return 1


def helper():
    return 2
"""


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, env=GIT_ENV, check=True, capture_output=True, text=True).stdout


def write(root: Path, rel: str, text: str) -> None:
    (root / rel).parent.mkdir(parents=True, exist_ok=True)
    (root / rel).write_text(text)


@pytest.fixture
def repo(tmp_path) -> Path:
    """main, and a branch `feature` that modifies, adds, deletes and renames files; main moved on since."""
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    write(root, ".gitignore", "secret.env\n")
    write(root, "secret.env", "TOKEN=x\n")
    write(root, "README.md", "# shop\n")
    write(root, "shop/__init__.py", "")
    write(root, "shop/models.py", MODELS)
    write(root, "shop/old.py", "def gone():\n    return 0\n")
    write(root, "shop/rename_me.py", "def same():\n    return 3\n")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "start")
    git(root, "switch", "-qc", "feature")
    write(root, "shop/models.py", MODELS.replace("return 2", "return 22") + "\n\ndef fresh():\n    return 4\n")
    (root / "shop/old.py").unlink()
    write(root, "shop/new.py", "def brand_new():\n    return 5\n")
    git(root, "mv", "shop/rename_me.py", "shop/renamed.py")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "feature work")
    git(root, "switch", "-q", "main")
    write(root, "README.md", "# shop\n\nmain moved on\n")
    git(root, "commit", "-qam", "main moves on")
    git(root, "switch", "-q", "feature")
    return root


def client_for(root: Path) -> tuple[Project, TestClient]:
    project = Project(root)
    project.ensure_index()
    return project, TestClient(create_app(project), base_url="http://127.0.0.1")


# -- rules ---------------------------------------------------------------------------------------
def test_symbol_changes_tell_new_code_from_edited_code():
    span = lambda sid, a, b: SymbolSpan(sid, "m.py", a, b)  # noqa: E731
    comparison = Comparison("main", "feature", "abc", [FileChange("m.py", "modified", hunks=[
        Hunk(new_start=10, new_count=5, old_count=0),  # inserted lines 10-14
        Hunk(new_start=22, new_count=1, old_count=1),  # line 22 replaced
        Hunk(new_start=31, new_count=0, old_count=2),  # two lines removed after line 31
    ])])
    spans = [span("new", 10, 14), span("grew", 8, 16), span("edited", 20, 25), span("shrunk", 30, 35),
             span("untouched", 40, 50), span("ends_before_removal", 26, 31)]
    assert symbol_changes(comparison, spans) == {"new": "added", "grew": "modified", "edited": "modified",
                                                 "shrunk": "modified"}
    added = Comparison("main", "feature", "abc", [FileChange("m.py", "added")])
    assert symbol_changes(added, [span("x", 1, 2)]) == {"x": "added"}


def test_lines_removed_at_the_end_of_a_python_body_belong_to_it():
    # -U0 puts a pure deletion "after line N": after a function's last line it may be the
    # function's own last lines, or the next definition; their indent tells which
    cut_body = Hunk(new_start=12, new_count=0, old_count=1, removed=("        print('done')",))
    cut_method = Hunk(new_start=22, new_count=0, old_count=3, removed=("", "    def last(self):", "        pass"))
    comparison = Comparison("main", "feature", "abc", [FileChange("m.py", "modified", hunks=[cut_body, cut_method])])
    spans = [SymbolSpan("m.A", "m.py", 1, 22, 0), SymbolSpan("m.A.run", "m.py", 10, 12, 4),
             SymbolSpan("m.A.other", "m.py", 15, 22, 4)]
    assert symbol_changes(comparison, spans) == {"m.A": "modified", "m.A.run": "modified"}


def test_removing_a_decorator_changes_what_it_decorated():
    gone = Hunk(new_start=7, new_count=0, old_count=1, removed=("@app.route('/a')",))
    comparison = Comparison("main", "feature", "abc", [FileChange("m.py", "modified", hunks=[gone])])
    spans = [SymbolSpan("m.before", "m.py", 1, 5, 0), SymbolSpan("m.page", "m.py", 8, 9, 0)]
    assert symbol_changes(comparison, spans) == {"m.page": "modified"}


def test_a_new_function_next_to_an_edit_is_still_new():
    span = lambda sid, a, b: SymbolSpan(sid, "m.py", a, b)  # noqa: E731
    # the diff joins "return 2 -> return 22" and the new function below it into one hunk
    joined = Hunk(7, 5, 1, added=("    return 22", "", "", "def fresh():", "    return 4"), removed=("    return 2",))
    # a body rewritten under the same def line is an edit, not a new function
    rewritten = Hunk(20, 2, 2, added=("def f():", "    return 9"), removed=("def f():", "    return 1"))
    comparison = Comparison("main", "feature", "abc", [FileChange("m.py", "modified", hunks=[joined, rewritten])])
    assert symbol_changes(comparison, [span("helper", 6, 7), span("fresh", 10, 11), span("f", 20, 21)]) == {
        "helper": "modified", "fresh": "added", "f": "modified"}


def test_unquotes_git_paths():
    assert _unquote("b/plain.py") == "b/plain.py"
    assert _unquote('"b/with \\"quote\\".py"') == 'b/with "quote".py'
    assert _unquote('"b/\\344\\270\\255.py"') == "b/中.py"  # octal UTF-8 bytes


# -- files and branches ----------------------------------------------------------------------------
def test_reads_hunks_whose_lines_look_like_headers():
    patch = "\n".join([
        "diff --git a/notes.md b/notes.md", "index 1..2 100644", "--- a/notes.md", "+++ b/notes.md",
        "@@ -3 +3,2 @@ title",
        "---- a rule", "+++ b/looks like a header", "+@@ -1 +1 @@ too", "\\ No newline at end of file",
        "diff --git a/x.py b/x.py", "--- a/x.py", "+++ b/x.py",
        "@@ -5,2 +4,0 @@", "-a = 1\f", "-b = 2", "",
    ])
    hunks = _hunks(patch)
    assert hunks["notes.md"] == [Hunk(3, 2, 1, ("++ b/looks like a header", "@@ -1 +1 @@ too"), ("--- a rule",))]
    assert hunks["x.py"] == [Hunk(4, 0, 2, (), ("a = 1\f", "b = 2"))]


def test_files_are_what_git_shows(repo):
    files = GitCli(repo).list()
    assert {"README.md", ".gitignore", "shop/models.py", "shop/new.py", "shop/renamed.py"} <= set(files)
    assert "secret.env" not in files and "shop/old.py" not in files
    assert not any(f.startswith(".git/") for f in files)


def test_switching_refuses_uncommitted_changes(repo):
    ws = Workspace(GitCli(repo), GitCli(repo))
    assert {b.name for b in ws.branches()} >= {"main", "feature"}
    assert ws.state().branch == "feature" and ws.state().uncommitted == []
    write(repo, "shop/models.py", MODELS + "# wip\n")
    with pytest.raises(UncommittedChanges) as e:
        ws.switch_branch("main")
    assert e.value.files == ["shop/models.py"] and ws.state().branch == "feature"
    git(repo, "checkout", "--", "shop/models.py")
    ws.switch_branch("main")
    assert ws.state().branch == "main" and (repo / "shop/old.py").exists()


def test_a_remote_branch_gets_a_local_tracking_branch(repo, tmp_path):
    clone = tmp_path / "clone"
    git(tmp_path, "clone", "-q", str(repo), str(clone))
    ws = Workspace(GitCli(clone), GitCli(clone))
    assert ws.state().branch == "feature"
    remote = {b.name for b in ws.branches() if b.remote}
    assert "origin/main" in remote and "origin/HEAD" not in remote
    ws.switch_branch("origin/main")
    assert ws.state().branch == "main"
    assert GitCli(clone).fetch_branch("main") == "origin/main"


# -- comparing ---------------------------------------------------------------------------------------
def test_compares_from_where_the_branches_diverged(repo):
    c = GitCli(repo).compare("main")
    files = {f.path: f for f in c.files}
    assert c.head == "feature"
    assert "README.md" not in files  # changed on main after the branches diverged: not this branch's change
    assert files["shop/models.py"].status == "modified"
    assert (files["shop/old.py"].status, files["shop/old.py"].deleted_lines) == ("deleted", 2)
    assert files["shop/new.py"].status == "added"
    assert (files["shop/renamed.py"].status, files["shop/renamed.py"].old_path) == ("modified", "shop/rename_me.py")


def test_the_map_shows_changes_and_deleted_files(repo):
    _, c = client_for(repo)
    ov = c.get("/api/overview", params={"base": "main"}).json()
    comparison = ov["comparison"]
    assert comparison["symbols"] == {"shop.models.helper": "modified", "shop.models.fresh": "added",
                                     "shop.new.brand_new": "added"}
    ghost = next(n for n in ov["nodes"] if n["id"] == "deleted:shop/old.py")
    assert ghost["deleted"] and ghost["group"] == "pkg:shop" and ghost["loc"] == 2
    assert not any(n["deleted"] for n in c.get("/api/overview").json()["nodes"])
    assert c.get("/api/overview", params={"base": "nope"}).status_code == 400
    assert c.get("/api/overview", params={"base": "--output=x"}).status_code == 400


def test_uncommitted_edits_count_too(repo):
    _, c = client_for(repo)
    write(repo, "shop/models.py", MODELS.replace("return 1", "return 11").replace("return 2", "return 22")
          + "\n\ndef fresh():\n    return 4\n")
    symbols = c.get("/api/overview", params={"base": "main"}).json()["comparison"]["symbols"]
    assert symbols["shop.models.Order.total"] == "modified"


def test_a_changed_decorator_changes_what_it_decorates(repo):
    write(repo, "shop/routes.py", "def route(p):\n    return lambda f: f\n\n\n@route(\n    '/a',\n)\ndef page():\n    return 1\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "routes")
    git(repo, "switch", "-qc", "retarget")
    write(repo, "shop/routes.py", "def route(p):\n    return lambda f: f\n\n\n@route(\n    '/b',\n)\ndef page():\n    return 1\n")
    _, c = client_for(repo)
    symbols = c.get("/api/overview", params={"base": "feature"}).json()["comparison"]["symbols"]
    assert symbols == {"shop.routes.page": "modified"}


def test_cutting_the_last_lines_of_a_function(repo):
    write(repo, "shop/steps.py", "def run():\n    a = 1\n    print(a)\n\n\ndef after():\n    return 0\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "steps")
    git(repo, "switch", "-qc", "trim")
    write(repo, "shop/steps.py", "def run():\n    a = 1\n\n\ndef after():\n    return 0\n")
    _, c = client_for(repo)
    assert c.get("/api/overview", params={"base": "feature"}).json()["comparison"]["symbols"] == {"shop.steps.run": "modified"}


def test_git_failures_name_the_files(repo):
    write(repo, "shop/old.py", "untracked here, tracked on main\n")
    with pytest.raises(WorkspaceError) as e:
        Workspace(GitCli(repo), GitCli(repo)).switch_branch("main")
    assert "shop/old.py" in str(e.value) and str(e.value).count("\n") >= 1


def test_a_folder_inside_the_repository(repo):
    _, c = client_for(repo / "shop")
    files = c.get("/api/workspace").json()["files"]
    assert "models.py" in files and "README.md" not in files
    paths = {f["path"] for f in c.get("/api/overview", params={"base": "main"}).json()["comparison"]["files"]}
    assert paths == {"models.py", "old.py", "new.py", "renamed.py"}
    assert "def gone" in c.get("/api/file", params={"path": "old.py", "ref": "main"}).json()["text"]


# -- the HTTP API -------------------------------------------------------------------------------------
def test_switching_from_the_page(repo):
    project, c = client_for(repo)
    assert c.post("/api/branches/switch", json={"name": "main"}).status_code == 403  # needs the page's header
    r = c.post("/api/branches/switch", json={"name": "main"}, headers={"X-Trigpoint": "1"}).json()
    assert r["workspace"]["branch"] == "main"
    assert any(n["id"] == "shop.old" for n in c.get("/api/overview").json()["nodes"])  # re-indexed
    write(repo, "README.md", "edited\n")
    r = c.post("/api/branches/switch", json={"name": "feature"}, headers={"X-Trigpoint": "1"})
    assert r.status_code == 409 and "README.md" in r.json()["detail"]


def test_reading_files_for_the_side_panel(repo):
    _, c = client_for(repo)
    assert c.get("/api/file", params={"path": "README.md"}).json()["text"] == "# shop\n"
    assert c.get("/api/file", params={"path": "secret.env"}).status_code == 400  # ignored: never served
    assert c.get("/api/file", params={"path": "../outside"}).status_code == 400
    write(repo, "big.bin", "x" * (MAX_SHOWN_BYTES + 1))  # too big: its size is checked, it is never read
    assert c.get("/api/file", params={"path": "big.bin"}).json()["text"] is None
    for path in ("secret.env", "../outside", "shop/../README.md", "/etc/passwd"):  # with a ref: tracked files only
        assert c.get("/api/file", params={"path": path, "ref": "main"}).status_code == 400
    assert "def gone" in c.get("/api/file", params={"path": "shop/old.py", "ref": "main"}).json()["text"]


def test_a_plain_folder_has_files_but_no_branches(tmp_path):
    write(tmp_path, "app.py", "def run():\n    pass\n")
    write(tmp_path, "notes.txt", "hello\n")
    _, c = client_for(tmp_path)
    ws = c.get("/api/workspace").json()
    assert ws["repository"] is False and {"app.py", "notes.txt"} <= set(ws["files"])
    assert c.get("/api/branches").status_code == 400
    assert c.get("/api/overview", params={"base": "main"}).status_code == 400


# -- pull requests -------------------------------------------------------------------------------------
class FakePullRequests:
    def __init__(self, repo: Path):
        self.repo = repo
        self.checked_out: list[int] = []

    def list(self):
        return [self.get(7)]

    def get(self, number):
        return PullRequest(number, "Feature", "someone", "feature", "main", "https://x/7", False, False, "")

    def check_out(self, number):
        self.checked_out.append(number)
        git(self.repo, "switch", "-q", "feature")


def test_opening_a_pull_request_checks_out_its_branch(repo):
    git(repo, "switch", "-q", "main")
    prs = FakePullRequests(repo)
    ws = Workspace(GitCli(repo), GitCli(repo), prs)
    write(repo, "README.md", "wip\n")
    with pytest.raises(UncommittedChanges):
        ws.open_pull_request(7)
    assert prs.checked_out == []
    git(repo, "checkout", "--", "README.md")
    pr, base = ws.open_pull_request(7)
    assert (pr.number, base) == (7, "main")  # no remote: the local base branch
    assert ws.state().branch == "feature"


def fake_gh(tmp_path: Path, monkeypatch, script: str) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    gh.write_text(f"#!{sys.executable}\nimport json, sys\n{script}\n")
    gh.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")


def test_pull_requests_come_from_gh(repo, tmp_path, monkeypatch):
    rows = [{"number": 3, "title": "Old", "author": {"login": "a"}, "headRefName": "x", "baseRefName": "main",
             "isDraft": False, "isCrossRepository": False, "url": "u3", "updatedAt": "2026-01-01T00:00:00Z"},
            {"number": 9, "title": "New", "author": {"login": "b"}, "headRefName": "y", "baseRefName": "main",
             "isDraft": True, "isCrossRepository": True, "url": "u9", "updatedAt": "2026-02-01T00:00:00Z"}]
    fake_gh(tmp_path, monkeypatch, f"print(json.dumps({rows!r}))")
    prs = GhPullRequests(repo).list()
    assert [(p.number, p.author, p.draft, p.from_fork) for p in prs] == [(9, "b", True, True), (3, "a", False, False)]


def test_without_gh_pull_requests_say_how_to_get_them(repo, tmp_path, monkeypatch):
    only_git = tmp_path / "only-git"
    only_git.mkdir()
    (only_git / "git").symlink_to(shutil.which("git"))
    monkeypatch.setenv("PATH", str(only_git))
    with pytest.raises(PullRequestsUnavailable, match="gh"):
        GhPullRequests(repo).list()
    _, c = client_for(repo)
    assert c.get("/api/pull-requests").status_code == 403  # runs gh: needs the page's header
    r = c.get("/api/pull-requests", headers={"X-Trigpoint": "1"})
    assert r.status_code == 503 and r.json()["detail"] == no_gh()


def test_gh_failures_reach_the_page(repo, tmp_path, monkeypatch):
    fake_gh(tmp_path, monkeypatch, "sys.stderr.write('To get started with GitHub CLI, please run:  gh auth login\\n'); sys.exit(4)")
    _, c = client_for(repo)
    r = c.get("/api/pull-requests", headers={"X-Trigpoint": "1"})
    assert r.status_code == 503 and "gh auth login" in r.json()["detail"]
    assert json.loads(json.dumps(r.json()))  # well-formed for the page
