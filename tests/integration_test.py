"""Integration tests that operate on real (ephemeral) Git repositories.

These tests create temporary Git repositories, make real commits, and run
commit-check against them — complementing the mock-based unit tests by
catching regressions in git-interaction code paths.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from commit_check.main import main

# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _git(*args: str, cwd: Path) -> subprocess.CompletedProcess:
    """Run a git command inside *cwd* and return the result."""
    return subprocess.run(
        ("git", *args),
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=False,
    )


def _init_repo(tmp: Path) -> None:
    """Initialise a minimal Git repository at *tmp* with a first commit."""
    _git("init", "--initial-branch=main", cwd=tmp)
    _git("config", "user.name", "Test User", cwd=tmp)
    _git("config", "user.email", "test@example.com", cwd=tmp)
    (tmp / "README.md").write_text("# test")
    _git("add", ".", cwd=tmp)
    _git("commit", "-m", "chore: initial commit", cwd=tmp)


# ---------------------------------------------------------------------------
# Fixture: run inside the temp repo
# ---------------------------------------------------------------------------


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Create a fresh Git repo in *tmp_path* and chdir into it."""
    _init_repo(tmp_path)
    monkeypatch.chdir(tmp_path)
    return tmp_path


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class TestIntegration:
    """Integration tests using a real (ephemeral) Git repository."""

    # ── message validation ──────────────────────────────────────────────

    @pytest.mark.benchmark
    def test_message_valid_conventional_commit(
        self,
        repo: Path,
        monkeypatch: pytest.MonkeyPatch,
    ):
        """A valid conventional commit message passes --message."""
        _git("commit", "--allow-empty", "-m", "feat: add new endpoint", cwd=repo)
        monkeypatch.setattr(sys, "argv", ["commit-check", "--message"])
        assert main() == 0

    @pytest.mark.benchmark
    def test_message_invalid_commit_fails(
        self,
        repo: Path,
        monkeypatch: pytest.MonkeyPatch,
    ):
        """A commit that does not follow Conventional Commits fails."""
        _git("config", "user.name", "Dev User", cwd=repo)
        _git("commit", "--allow-empty", "-m", "bad commit message", cwd=repo)
        monkeypatch.setattr(sys, "argv", ["commit-check", "--message"])
        assert main() == 1

    @pytest.mark.benchmark
    def test_message_with_custom_config(
        self,
        repo: Path,
        monkeypatch: pytest.MonkeyPatch,
    ):
        """cchk.toml in the repo root is picked up automatically."""
        (repo / "cchk.toml").write_text("[commit]\nsubject_imperative = false\n")
        _git("config", "user.name", "Dev User", cwd=repo)
        _git("commit", "--allow-empty", "-m", "feat: added the feature", cwd=repo)
        # 'added' is not imperative, but cchk.toml disabled that check
        monkeypatch.setattr(sys, "argv", ["commit-check", "--message"])
        assert main() == 0

    def test_a_subject_typed_with_m_is_checked_though_it_starts_with_a_hash(
        self,
        repo: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ):
        """git commit -m "#42 ..." records that subject, so the hook judges it."""
        message = repo / ".git" / "COMMIT_EDITMSG"
        message.write_text("#42 whatever i want\n")
        # What git sets for the hooks of a commit that opens no editor.
        monkeypatch.setenv("GIT_EDITOR", ":")
        monkeypatch.setattr(sys, "argv", ["commit-check", "--message", str(message)])

        assert main() == 1
        assert "CC001 message failed: #42 whatever i want" in capsys.readouterr().out

    def test_a_paragraph_typed_with_m_is_the_body_though_it_starts_with_a_hash(
        self,
        repo: Path,
        monkeypatch: pytest.MonkeyPatch,
    ):
        """git commit -m "feat: add x" -m "#123 ..." records a body."""
        (repo / "cchk.toml").write_text("[commit]\nrequire_body = true\n")
        message = repo / ".git" / "COMMIT_EDITMSG"
        message.write_text("feat: add x\n\n#123 is the issue this closes\n")
        monkeypatch.setenv("GIT_EDITOR", ":")
        monkeypatch.setattr(sys, "argv", ["commit-check", "--message", str(message)])

        assert main() == 0

    # ── branch validation ───────────────────────────────────────────────

    @pytest.mark.benchmark
    def test_branch_valid_conventional_branch(
        self,
        repo: Path,
        monkeypatch: pytest.MonkeyPatch,
    ):
        """A branch named feature/xxx passes --branch."""
        _git("checkout", "-b", "feature/add-streaming", cwd=repo)
        monkeypatch.setattr(sys, "argv", ["commit-check", "--branch"])
        assert main() == 0

    @pytest.mark.benchmark
    def test_branch_invalid_branch_fails(
        self,
        repo: Path,
        monkeypatch: pytest.MonkeyPatch,
    ):
        """An unconventionally-named branch fails --branch."""
        _git("checkout", "-b", "wrong-branch-name", cwd=repo)
        monkeypatch.setattr(sys, "argv", ["commit-check", "--branch"])
        assert main() == 1

    @pytest.mark.benchmark
    def test_branch_detached_ci_checkout_reads_ci_variable(
        self,
        repo: Path,
        monkeypatch: pytest.MonkeyPatch,
    ):
        """A detached GitLab checkout is judged by the branch GitLab names.

        git reports no branch on a detached HEAD; without the CI variable the
        name would fall back to ``HEAD``, which is always allowed, and a bad
        branch would pass unnoticed.
        """
        _git("checkout", "--detach", cwd=repo)
        # Variables read ahead of CI_COMMIT_BRANCH, which the host CI may set.
        for name in (
            "GITHUB_HEAD_REF",
            "GITHUB_REF_NAME",
            "CI_MERGE_REQUEST_SOURCE_BRANCH_NAME",
        ):
            monkeypatch.delenv(name, raising=False)
        monkeypatch.setenv("CI_COMMIT_BRANCH", "wrong-branch-name")
        monkeypatch.setattr(sys, "argv", ["commit-check", "--branch"])
        assert main() == 1

    # ── author validation ───────────────────────────────────────────────

    @pytest.mark.benchmark
    def test_author_name_configured(
        self,
        repo: Path,
        monkeypatch: pytest.MonkeyPatch,
    ):
        """--author-name passes when user.name is set."""
        _git("config", "user.name", "Alice Smith", cwd=repo)
        monkeypatch.setattr(sys, "argv", ["commit-check", "--author-name"])
        assert main() == 0

    @pytest.mark.benchmark
    def test_author_email_configured(
        self,
        repo: Path,
        monkeypatch: pytest.MonkeyPatch,
    ):
        """--author-email passes when user.email is set."""
        _git("config", "user.email", "alice@company.com", cwd=repo)
        monkeypatch.setattr(sys, "argv", ["commit-check", "--author-email"])
        assert main() == 0

    def test_author_is_checked_before_the_first_commit(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ):
        """The author hooks judge the identity the first commit will carry."""
        _git("init", "--initial-branch=main", cwd=tmp_path)
        _git("config", "user.name", "claude", cwd=tmp_path)
        _git("config", "user.email", "test@example.com", cwd=tmp_path)
        (tmp_path / "cchk.toml").write_text(
            '[commit]\nauthor_name_pattern = "^[A-Z][a-z]+ [A-Z][a-z]+$"\n'
        )
        monkeypatch.chdir(tmp_path)
        monkeypatch.delenv("GIT_AUTHOR_NAME", raising=False)
        monkeypatch.setattr(sys, "argv", ["commit-check", "--author-name"])

        assert main() == 1
        assert "CC101 author-name failed: claude" in capsys.readouterr().out

    def test_an_empty_author_email_fails(
        self,
        repo: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ):
        """A commit recorded with no author email does not pass CC102."""
        _git(
            "commit",
            "--allow-empty",
            "--author=Jo Doe <>",
            "-m",
            "feat: add x",
            cwd=repo,
        )
        assert _git("log", "-1", "--format=%ae", cwd=repo).stdout.strip() == ""
        monkeypatch.setattr(
            sys, "argv", ["commit-check", "--author-email", "--rev", "HEAD"]
        )

        assert main() == 1
        out = capsys.readouterr().out
        assert "CC102 author-email failed" in out
        assert "The author email is empty" in out

    def test_an_empty_author_email_fails_a_custom_pattern(
        self,
        repo: Path,
        monkeypatch: pytest.MonkeyPatch,
    ):
        """A pattern that names the company domain is not met by no address."""
        (repo / "cchk.toml").write_text(
            "[commit]\nauthor_email_pattern = '^.+@company\\.com$'\n"
        )
        _git(
            "commit",
            "--allow-empty",
            "--author=Jo Doe <>",
            "-m",
            "feat: add x",
            cwd=repo,
        )
        monkeypatch.setattr(
            sys, "argv", ["commit-check", "--author-email", "--rev", "HEAD"]
        )

        assert main() == 1

    def test_an_empty_author_email_fails_in_a_hook(
        self,
        repo: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ):
        """``git commit --author="Jo Doe <>"`` is stopped by the hooks.

        git hands them an empty GIT_AUTHOR_EMAIL, and that is what the commit
        will carry, not user.email.
        """
        _git("config", "user.email", "jo@company.com", cwd=repo)
        monkeypatch.setenv("GIT_AUTHOR_NAME", "Jo Doe")
        monkeypatch.setenv("GIT_AUTHOR_EMAIL", "")
        monkeypatch.setattr(sys, "argv", ["commit-check", "--author-email"])

        assert main() == 1
        assert "The author email is empty" in capsys.readouterr().out

    # ── combined checks ─────────────────────────────────────────────────

    @pytest.mark.benchmark
    def test_full_validation_all_pass(
        self,
        repo: Path,
        monkeypatch: pytest.MonkeyPatch,
    ):
        """message + branch + author all pass on a well-configured repo."""
        _git("checkout", "-b", "feature/add-streaming", cwd=repo)
        _git("config", "user.name", "Alice Smith", cwd=repo)
        _git("config", "user.email", "alice@company.com", cwd=repo)
        _git("commit", "--allow-empty", "-m", "feat: add streaming support", cwd=repo)
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "commit-check",
                "--message",
                "--branch",
                "--author-name",
                "--author-email",
            ],
        )
        assert main() == 0

    @pytest.mark.benchmark
    def test_full_validation_message_fails(
        self,
        repo: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ):
        """Only the message fails; other checks still report individually."""
        _git("checkout", "-b", "feature/add-streaming", cwd=repo)
        _git("config", "user.name", "Alice Smith", cwd=repo)
        _git("config", "user.email", "alice@company.com", cwd=repo)
        _git("commit", "--allow-empty", "-m", "bad message", cwd=repo)
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "commit-check",
                "--message",
                "--branch",
                "--author-name",
                "--author-email",
            ],
        )
        assert main() == 1
        output = capsys.readouterr().out
        assert "CC001 message failed" in output
        assert "1 check failed" in output

    # ── signoff validation ──────────────────────────────────────────────

    @pytest.mark.benchmark
    def test_signoff_required_passes(
        self,
        repo: Path,
        monkeypatch: pytest.MonkeyPatch,
    ):
        """A commit with Signed-off-by trailer passes."""
        (repo / "cchk.toml").write_text("[commit]\nrequire_signed_off_by = true\n")
        _git(
            "commit",
            "--allow-empty",
            "-m",
            "feat: add feature\n\nSigned-off-by: Test User <test@example.com>",
            cwd=repo,
        )
        monkeypatch.setattr(sys, "argv", ["commit-check", "--message"])
        assert main() == 0

    @pytest.mark.benchmark
    def test_signoff_required_fails(
        self,
        repo: Path,
        monkeypatch: pytest.MonkeyPatch,
    ):
        """A commit without Signed-off-by trailer fails."""
        (repo / "cchk.toml").write_text("[commit]\nrequire_signed_off_by = true\n")
        _git("commit", "--allow-empty", "-m", "feat: add feature", cwd=repo)
        monkeypatch.setattr(sys, "argv", ["commit-check", "--message"])
        assert main() == 1

    # ── dry-run ─────────────────────────────────────────────────────────

    @pytest.mark.benchmark
    def test_dry_run_always_passes(
        self,
        repo: Path,
        monkeypatch: pytest.MonkeyPatch,
    ):
        """--dry-run forces exit code 0 even for invalid input."""
        _git("commit", "--allow-empty", "-m", "bad message", cwd=repo)
        monkeypatch.setattr(
            sys,
            "argv",
            ["commit-check", "--message", "--dry-run"],
        )
        assert main() == 0

    @pytest.mark.benchmark
    def test_dry_run_still_reports_what_would_fail(
        self,
        repo: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ):
        """The checks run against the real commit; only the verdict is softened."""
        _git("commit", "--allow-empty", "-m", "bad message", cwd=repo)
        monkeypatch.setattr(
            sys,
            "argv",
            ["commit-check", "--message", "--dry-run", "--compact"],
        )
        assert main() == 0
        out, err = capsys.readouterr()
        assert "[FAIL] CC001 message: bad message" in out
        assert "--dry-run forces exit code 0" in err

    # ── json format ─────────────────────────────────────────────────────

    @pytest.mark.benchmark
    def test_json_format_valid(
        self,
        repo: Path,
        monkeypatch: pytest.MonkeyPatch,
    ):
        """--format json produces parsable output on a valid commit."""
        _git("commit", "--allow-empty", "-m", "feat: add json support", cwd=repo)
        monkeypatch.setattr(
            sys,
            "argv",
            ["commit-check", "--message", "--format", "json"],
        )
        assert main() == 0


class TestAiDisclosurePolicy:
    """``ai_attribution = "disclose"`` against commits a real repository holds."""

    @pytest.mark.benchmark
    def test_a_vendor_co_author_line_fails_and_a_disclosure_passes(
        self,
        repo: Path,
        monkeypatch: pytest.MonkeyPatch,
    ):
        (repo / "cchk.toml").write_text('[commit]\nai_attribution = "disclose"\n')
        monkeypatch.setattr(sys, "argv", ["commit-check", "--message"])

        _git(
            "commit",
            "--allow-empty",
            "-m",
            "feat: add caching\n\nCo-authored-by: Claude <noreply@anthropic.com>",
            cwd=repo,
        )
        assert main() == 1

        _git(
            "commit",
            "--allow-empty",
            "-m",
            "feat: add caching\n\nAssisted-by: Claude Code\n\n"
            "Signed-off-by: Test User <test@example.com>",
            cwd=repo,
        )
        assert main() == 0
