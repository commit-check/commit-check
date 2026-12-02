"""Tests for ``commit-check-report``, which counts AI assistance in history.

Each test builds a real repository whose ``main`` holds pull requests merged
the way GitHub, GitLab, Bitbucket Cloud and Bitbucket Data Center merge them,
then runs the report on it.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from commit_check import report

CLAUDE = "Co-Authored-By: Claude Opus 4.5 <noreply@anthropic.com>"
COPILOT = "Co-authored-by: Copilot <175728472+Copilot@users.noreply.github.com>"
CURSOR = "Co-authored-by: Cursor Agent <cursoragent@cursor.com>"


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in list(os.environ):
        if name.startswith("CCHK_"):
            monkeypatch.delenv(name)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("NO_COLOR", "1")


class Repo:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.git("init", "--quiet", "--initial-branch=main", ".")
        self.when = "2026-09-01T10:00:00Z"
        self.commit("chore: start")

    def git(self, *args: str, when: str | None = None) -> str:
        env = {
            **os.environ,
            "GIT_AUTHOR_DATE": when or "2026-09-01T10:00:00Z",
            "GIT_COMMITTER_DATE": when or "2026-09-01T10:00:00Z",
        }
        result = subprocess.run(
            [
                "git",
                "-c",
                "user.name=Dev One",
                "-c",
                "user.email=dev@example.com",
                *args,
            ],
            cwd=self.path,
            capture_output=True,
            text=True,
            check=True,
            env=env,
        )
        return result.stdout.strip()

    def commit(self, message: str, when: str | None = None, **author: str) -> str:
        args = ["commit", "--quiet", "--allow-empty", "-m", message]
        if author:
            args += ["--author", f"{author['name']} <{author['email']}>"]
        self.git(*args, when=when or self.when)
        return self.git("rev-parse", "HEAD")

    def merge(self, branch: list[str], *message: str, when: str) -> str:
        """A merge commit on main of a branch holding *branch*'s commits."""
        self.git("checkout", "--quiet", "-b", "topic")
        for text in branch:
            self.commit(text, when=when)
        self.git("checkout", "--quiet", "main")
        args = [arg for text in message for arg in ("-m", text)]
        self.git("merge", "--quiet", "--no-ff", "topic", *args, when=when)
        self.git("branch", "--quiet", "-D", "topic")
        return self.git("rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Repo:
    monkeypatch.chdir(tmp_path)
    return Repo(tmp_path)


def run(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str]:
    code = report.main(list(argv))
    captured = capsys.readouterr()
    return code, captured.out + captured.err


def forge_history(repo: Repo) -> None:
    """One pull request merged each forge's way, and a direct push."""
    repo.merge(
        [f"feat: add a\n\n{CLAUDE}", "test: cover a"],
        "Merge pull request #101 in PROJ/app from feature/a to main",
        "* commit 'abc1234':\n  feat: add a",
        when="2026-10-05T10:00:00Z",
    )
    repo.merge(
        ["fix: b\n\nAssisted-by: none", "fix: b again\n\nAssisted-by: none"],
        "Merge pull request #102 in PROJ/app from bugfix/b to main",
        when="2026-10-10T10:00:00Z",
    )
    repo.commit(
        "Merge pull request #103 in PROJ/app from feature/c to main\n\n"
        "Add the c endpoint\n\nSquashed commit of the following:\n\n"
        "commit 1111111\nAuthor: Dev One\n\n    feat: c\n\n    Assisted-by: Rovo Dev",
        when="2026-10-20T10:00:00Z",
    )
    repo.commit(
        f"fix: d handling (#104)\n\n* fix: d\n\n{COPILOT}",
        when="2026-11-02T10:00:00Z",
    )
    repo.merge(
        ["feat: e"],
        "Merge branch 'feature/e' into 'main'",
        "Add e",
        "See merge request team/app!105",
        when="2026-11-12T10:00:00Z",
    )
    repo.merge(
        [f"feat: f\n\n{CURSOR}"],
        "Merged in feature/f (pull request #106)",
        "Add f",
        "Approved-by: Lead",
        when="2026-11-20T10:00:00Z",
    )
    repo.commit("docs: fix a typo", when="2026-11-25T10:00:00Z")


def test_every_forge_merge_is_a_pull_request(repo, capsys):
    forge_history(repo)
    code, out = run(capsys, "--since", "2026-10-01", "--format", "json")
    assert code == 0
    data = json.loads(out)
    rows = {r["number"]: r for r in data["pull_request_list"]}
    assert {n: (r["status"], r["tools"], r["commits"]) for n, r in rows.items()} == {
        "101": ("ai", ["Claude Code"], 2),
        "102": ("none", [], 2),
        "103": ("ai", ["Rovo Dev"], 1),
        "104": ("ai", ["GitHub Copilot"], 1),
        "105": ("undeclared", [], 1),
        "106": ("ai", ["Cursor"], 1),
    }
    assert {n: r["title"] for n, r in rows.items()} == {
        "101": "Merge pull request #101 in PROJ/app from feature/a to main",
        "102": "Merge pull request #102 in PROJ/app from bugfix/b to main",
        "103": "Add the c endpoint",
        "104": "fix: d handling",
        "105": "Add e",
        "106": "Add f",
    }
    assert data["pull_requests"] == {"total": 6, "ai": 4, "none": 1, "undeclared": 1}
    assert data["commits"] == {"total": 9, "ai": 4, "none": 2, "undeclared": 3}
    assert data["direct_commits"] == 1


def test_the_text_report(repo, capsys):
    forge_history(repo)
    code, out = run(capsys, "--since", "2026-10-01", "--until", "2026-11-30")
    assert code == 0
    assert out.splitlines()[:12] == [
        "AI assistance on HEAD · 2026-10-01 to 2026-11-30",
        "",
        "Pull requests           6",
        "  AI-assisted           4   67%",
        "  No AI (declared)      1   17%",
        "  Not declared          1   17%",
        "",
        "Commits                 9",
        "  AI-assisted           4   44%",
        "  No AI (declared)      2   22%",
        "  Not declared          3   33%",
        "",
    ]
    assert "1 commit reached HEAD without a pull request" in out
    assert "set require_ai_disclosure to make every commit say" in out


def test_the_date_range_is_when_it_was_merged(repo, capsys):
    forge_history(repo)
    _, out = run(
        capsys, "--since", "2026-11-01", "--until", "2026-11-15", "--format", "json"
    )
    numbers = [r["number"] for r in json.loads(out)["pull_request_list"]]
    assert numbers == ["105", "104"]


def test_csv_lists_every_pull_request(repo, capsys):
    forge_history(repo)
    _, out = run(capsys, "--since", "2026-11-15", "--format", "csv")
    lines = out.splitlines()
    assert lines[0] == "number,title,merged,sha,status,tools,commits"
    assert lines[1].startswith("106,Add f,2026-11-20T10:00:00+00:00,")
    assert lines[1].endswith(",ai,Cursor,1")
    assert len(lines) == 2


def test_an_ai_author_counts(repo, capsys):
    repo.merge(
        ["feat: g"],
        "Merge pull request #7 from o/g",
        "Add g",
        when="2026-10-01T10:00:00Z",
    )
    repo.git("checkout", "--quiet", "-b", "topic")
    repo.commit(
        "feat: h",
        when="2026-10-02T10:00:00Z",
        name="google-labs-jules[bot]",
        email="161369871+google-labs-jules[bot]@users.noreply.github.com",
    )
    repo.git("checkout", "--quiet", "main")
    repo.git(
        "merge",
        "--quiet",
        "--no-ff",
        "topic",
        "-m",
        "Merge pull request #8 from o/h",
        when="2026-10-02T10:00:00Z",
    )
    _, out = run(capsys, "--format", "json")
    rows = {r["number"]: r for r in json.loads(out)["pull_request_list"]}
    assert rows["8"]["tools"] == ["Jules"]
    assert rows["7"]["status"] == "undeclared"


def test_a_merge_that_names_no_request_still_counts(repo, capsys):
    repo.merge(
        ["feat: x\n\nAssisted-by: none"],
        "Merge branch 'x'",
        when="2026-10-01T10:00:00Z",
    )
    _, out = run(capsys, "--format", "json")
    (row,) = json.loads(out)["pull_request_list"]
    assert (row["number"], row["title"], row["status"]) == (
        "",
        "Merge branch 'x'",
        "none",
    )


def test_a_squash_that_says_none_is_declared(repo, capsys):
    repo.commit("fix: y (#9)\n\nAssisted-by: none", when="2026-10-01T10:00:00Z")
    _, out = run(capsys, "--format", "json")
    (row,) = json.loads(out)["pull_request_list"]
    assert row["status"] == "none"


def test_a_project_trailer_is_read(repo, capsys, tmp_path):
    (tmp_path / "cchk.toml").write_text(
        '[commit]\nai_attribution = "disclose"\nai_disclosure_trailers = "AI-Tool"\n'
    )
    repo.commit("fix: z (#10)\n\nAI-Tool: none", when="2026-10-01T10:00:00Z")
    _, out = run(capsys, "--format", "json")
    (row,) = json.loads(out)["pull_request_list"]
    assert row["status"] == "none"


def test_no_history_in_range(repo, capsys):
    code, out = run(capsys, "--since", "2030-01-01")
    assert code == 0
    assert "Pull requests           0" in out
    assert "  AI-assisted           0     -" in out
    assert "Tools" not in out
    assert "without a pull request" not in out


def test_all_history_is_named(repo, capsys):
    _, out = run(capsys)
    assert out.splitlines()[0] == "AI assistance on HEAD · all history"
    assert "1 commit reached HEAD without a pull request" in out


def test_a_bad_revision_stops(repo, capsys):
    code, out = run(capsys, "--rev", "no-such-branch")
    assert code == 2
    assert out == "Error: 'no-such-branch' is not a commit in this repository\n"


def test_an_option_in_place_of_a_revision_is_refused(repo, capsys, tmp_path):
    code, out = run(capsys, f"--rev=--output={tmp_path / 'x'}")
    assert code == 2
    assert out.startswith("Error: '--output=")
    assert not (tmp_path / "x").exists()


def test_a_bad_config_stops(repo, capsys, tmp_path):
    (tmp_path / "cchk.toml").write_text("[commit\n")
    code, out = run(capsys)
    assert code == 2
    assert out.startswith("Error: ")


def test_commits_git_wrote_are_not_counted(repo, capsys):
    repo.merge(
        ["feat: k\n\nAssisted-by: none", "Merge branch 'main' into topic"],
        "Merge pull request #11 from o/k",
        when="2026-10-01T10:00:00Z",
    )
    _, out = run(capsys, "--format", "json")
    data = json.loads(out)
    assert data["pull_request_list"][0]["commits"] == 1
    assert data["pull_request_list"][0]["status"] == "none"


def test_a_gitlab_merge_that_links_its_request(repo, capsys):
    """GitLab now names the request by URL, and credits Duo as a reviewer."""
    repo.merge(
        ["feat: m"],
        "Merge branch 'feat/m' into 'main'",
        "feat: add m",
        "See merge request https://gitlab.com/group/app/-/merge_requests/4579\n\n"
        "Approved-by: GitLab Duo <gitlab-duo@gitlab.com>\n"
        "Reviewed-by: GitLab Duo <gitlab-duo@gitlab.com>",
        when="2026-10-01T10:00:00Z",
    )
    _, out = run(capsys, "--format", "json")
    (row,) = json.loads(out)["pull_request_list"]
    assert (row["number"], row["title"], row["status"]) == (
        "4579",
        "feat: add m",
        "undeclared",
    )


def test_a_tool_named_only_in_a_fixup_still_counts(repo, capsys):
    repo.merge(
        ["feat: n\n\nAssisted-by: none", f"fixup! feat: n\n\n{CLAUDE}"],
        "Merge pull request #12 from o/n",
        when="2026-10-01T10:00:00Z",
    )
    _, out = run(capsys, "--format", "json")
    (row,) = json.loads(out)["pull_request_list"]
    assert (row["status"], row["tools"], row["commits"]) == ("ai", ["Claude Code"], 1)


def test_a_project_trailer_that_names_a_tool(repo, capsys, tmp_path):
    (tmp_path / "cchk.toml").write_text(
        '[commit]\nai_attribution = "disclose"\n'
        'ai_disclosure_trailers = ["AI-Tool", "Co-authored-by"]\n'
    )
    repo.commit(
        "fix: p (#13)\n\nAI-Tool: Internal Assistant\n"
        "Co-authored-by: Jane Dev <jane@example.com>",
        when="2026-10-01T10:00:00Z",
    )
    _, out = run(capsys, "--format", "json")
    (row,) = json.loads(out)["pull_request_list"]
    assert row["tools"] == ["Internal Assistant"]


def test_csv_never_writes_a_formula(repo, capsys):
    repo.commit('=HYPERLINK("x") (#14)', when="2026-10-01T10:00:00Z")
    _, out = run(capsys, "--format", "csv")
    assert out.splitlines()[1].startswith('14,"\'=HYPERLINK(""x"")",')


def test_a_shallow_clone_stops(repo, capsys, tmp_path):
    for day in (1, 2, 3):
        repo.commit(f"fix: q{day} (#{day})", when=f"2026-10-0{day}T10:00:00Z")
    clone = tmp_path / "shallow"
    subprocess.run(
        ["git", "clone", "--quiet", "--depth=1", f"file://{repo.path}", str(clone)],
        check=True,
    )
    os.chdir(clone)
    code, out = run(capsys)
    assert code == 2
    assert out.startswith("Error: this clone is shallow")


def test_an_older_date_on_the_way_does_not_end_the_range(repo, capsys):
    repo.commit("fix: r (#15)", when="2026-11-10T10:00:00Z")
    repo.commit("fix: s (#16)", when="2026-09-30T10:00:00Z")
    repo.commit("fix: t (#17)", when="2026-11-20T10:00:00Z")
    _, out = run(capsys, "--since", "2026-11-01", "--format", "json")
    numbers = [r["number"] for r in json.loads(out)["pull_request_list"]]
    assert numbers == ["17", "15"]


def test_a_message_with_control_characters_is_read_whole(repo, capsys):
    repo.commit("fix: u (#18)\n\nraw \x1e and \x1f bytes", when="2026-10-01T10:00:00Z")
    _, out = run(capsys, "--format", "json")
    (row,) = json.loads(out)["pull_request_list"]
    assert (row["number"], row["title"]) == ("18", "fix: u")


def test_an_octopus_merge_reads_every_branch(repo, capsys):
    when = "2026-10-01T10:00:00Z"
    for name, text in (
        ("one", "feat: v\n\nAssisted-by: none"),
        ("two", f"feat: w\n\n{CLAUDE}"),
    ):
        repo.git("checkout", "--quiet", "-b", name, "main")
        repo.commit(text, when=when)
    repo.git("checkout", "--quiet", "main")
    repo.git(
        "merge",
        "--quiet",
        "--no-ff",
        "one",
        "two",
        "-m",
        "Merge pull request #19 from o/v",
        when=when,
    )
    _, out = run(capsys, "--format", "json")
    (row,) = json.loads(out)["pull_request_list"]
    assert (row["status"], row["tools"], row["commits"]) == ("ai", ["Claude Code"], 2)


def test_a_fixup_squash_is_not_counted(repo, capsys):
    repo.commit(f"fixup! feat: n (#12)\n\n{CLAUDE}", when="2026-10-01T10:00:00Z")
    _, out = run(capsys, "--format", "json")
    data = json.loads(out)
    (row,) = data["pull_request_list"]
    assert (row["tools"], row["commits"]) == (["Claude Code"], 0)
