import argparse
import io
import json
import os
import subprocess
import sys
import tempfile
import time

import pytest

from commit_check.main import (
    StdinReader,
    _build_pre_commit_push_input,
    _resolve_stdin_for_non_message,
    main,
)

CMD = "commit-check"
FEATURE_TOPIC_BRANCH = "feature/topic"


@pytest.fixture(autouse=True)
def _stdin_gate_open(request, monkeypatch):
    """Force the stdin readiness gate open for tests that fake piped input.

    Tests in this file simulate a pipe by mocking ``sys.stdin.read``. The
    gate added to fix the idle-pipe hang consults ``select`` on the *real*
    stdin, which under pytest is not readable — so those mocks would never
    be reached. Opening the gate restores the semantics the mocks assume.

    Tests that exercise the gate itself opt out via ``real_stdin_gate``.
    """
    if request.node.get_closest_marker("real_stdin_gate"):
        yield
        return
    monkeypatch.setattr(
        StdinReader, "_has_pending_data", staticmethod(lambda timeout=0.1: True)
    )
    yield


@pytest.fixture
def pinned_author(mocker):
    """Pin the identity the engine resolves, so no verdict comes from the checkout.

    A message given on stdin or in a file describes a *prospective* commit, so
    ``_resolve_current_author`` reads ``git config user.name`` and falls back to
    the author of ``HEAD``. Both are ambient. A CI runner configures no identity,
    so the fallback always wins there, and when ``HEAD`` happens to be a bot's
    commit that name is in ``ignore_authors`` — every commit check skips, and a
    test asserting ``pass`` sees ``skip`` instead.

    That is not hypothetical: it turned ``main`` red the moment a dependabot
    merge landed, having passed on every pull request before it. Any test that
    supplies a message and asserts a verdict needs this, or it is really
    asserting something about whoever committed last.
    """
    mocker.patch("commit_check.engine.get_git_config_value", return_value="test-author")
    mocker.patch("commit_check.engine.get_commit_info", return_value="test-author")


class TestMain:
    @pytest.mark.benchmark
    def test_help(self, capfd, monkeypatch):
        monkeypatch.setattr("sys.argv", [CMD, "--help"])
        with pytest.raises(SystemExit):
            main()
        out, _ = capfd.readouterr()
        assert "usage:" in out

    @pytest.mark.benchmark
    def test_version(self, monkeypatch):
        # argparse defines --version
        monkeypatch.setattr("sys.argv", [CMD, "--version"])
        with pytest.raises(SystemExit):
            main()

    @pytest.mark.benchmark
    def test_no_args_shows_help(self, capfd, monkeypatch):
        """A bare run prints the one-screen intro, not the full help, and exits 0."""
        monkeypatch.setattr("sys.argv", [CMD])
        assert main() == 0
        out, _ = capfd.readouterr()
        assert "commit policy as code" in out
        assert "commit-check -m -b" in out
        assert "commit-check --help" in out
        assert "https://commit-check.com/getting-started/" in out
        assert "usage:" not in out
        assert len(out.splitlines()) <= 12

    def test_no_args_without_config_names_the_defaults(self, capfd, monkeypatch):
        """With no config file, the intro says the defaults apply."""
        monkeypatch.setattr("commit_check.main.find_config_path", lambda *a: None)
        monkeypatch.setattr("sys.argv", [CMD])
        assert main() == 0
        out, _ = capfd.readouterr()
        assert "none found, using the defaults" in out

    def test_no_args_names_the_config(self, capfd, monkeypatch, tmp_path):
        """With a config file, the intro names it, relative to where you are."""
        (tmp_path / "cchk.toml").write_text("[commit]\n")
        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr("sys.argv", [CMD, "-c", "cchk.toml"])
        assert main() == 0
        out, _ = capfd.readouterr()
        assert "Config  cchk.toml" in out

    def test_help_usage_is_one_line(self, capfd, monkeypatch):
        """--help opens with a one-line usage, not a wall of bracketed flags."""
        monkeypatch.setattr("sys.argv", [CMD, "--help"])
        with pytest.raises(SystemExit):
            main()
        out, _ = capfd.readouterr()
        assert out.splitlines()[0] == "usage: commit-check [options] [commit_msg_file]"

    @pytest.mark.benchmark
    def test_message_validation_with_valid_commit(self, mocker, monkeypatch):
        """Test that a valid commit message passes validation."""
        # Mock stdin to provide a valid commit message
        mocker.patch("sys.stdin.isatty", return_value=False)
        mocker.patch("sys.stdin.read", return_value="feat: add new feature\n")

        monkeypatch.setattr("sys.argv", [CMD, "-m"])
        assert main() == 0

    @pytest.mark.benchmark
    def test_message_validation_with_invalid_commit(self, mocker, monkeypatch):
        """Test that an invalid commit message fails validation."""
        # Mock stdin to provide an invalid commit message
        mocker.patch("sys.stdin.isatty", return_value=False)
        mocker.patch("sys.stdin.read", return_value="invalid commit message\n")

        # Mock git author to ensure it's not in any ignore list
        mocker.patch("commit_check.engine.get_commit_info", return_value="test-author")

        monkeypatch.setattr("sys.argv", [CMD, "-m"])
        assert main() == 1

    @pytest.mark.benchmark
    def test_message_validation_from_file(self, monkeypatch):
        """Test validation of commit message from a file."""
        with tempfile.NamedTemporaryFile(mode="w", delete=False) as f:
            f.write("fix: resolve bug")
            f.close()

            try:
                monkeypatch.setattr("sys.argv", [CMD, "-m", f.name])
                assert main() == 0
            finally:
                os.unlink(f.name)

    @pytest.mark.benchmark
    def test_branch_validation(self, mocker, monkeypatch):
        """Test branch name validation."""
        # Mock git command to return a valid branch name
        mocker.patch(
            "subprocess.run",
            return_value=type(
                "MockResult", (), {"stdout": "feature/test-branch", "returncode": 0}
            )(),
        )

        monkeypatch.setattr("sys.argv", [CMD, "-b"])
        assert main() == 0

    @pytest.mark.benchmark
    def test_author_name_validation(self, mocker, monkeypatch):
        """Test author name validation."""
        # Mock git command to return a valid author name
        mocker.patch(
            "subprocess.run",
            return_value=type(
                "MockResult", (), {"stdout": "John Doe", "returncode": 0}
            )(),
        )

        monkeypatch.setattr("sys.argv", [CMD, "-n"])
        assert main() == 0

    @pytest.mark.benchmark
    def test_author_email_validation(self, mocker, monkeypatch):
        """Test author email validation."""
        # Mock git command to return a valid author email
        mocker.patch(
            "subprocess.run",
            return_value=type(
                "MockResult", (), {"stdout": "john.doe@company.com", "returncode": 0}
            )(),
        )

        monkeypatch.setattr("sys.argv", [CMD, "-e"])
        assert main() == 0

    @pytest.mark.benchmark
    def test_dry_run_always_passes(self, mocker, monkeypatch):
        """Test that dry run mode always returns 0."""
        # Mock stdin to provide an invalid commit message
        mocker.patch("sys.stdin.isatty", return_value=False)
        mocker.patch("sys.stdin.read", return_value="invalid commit message\n")

        monkeypatch.setattr("sys.argv", [CMD, "-m", "--dry-run"])
        assert main() == 0

    def test_dry_run_runs_the_checks_and_reports_the_failure(
        self, mocker, capsys, monkeypatch, pinned_author
    ):
        """--dry-run used to return before loading anything, so nothing was
        checked and nothing was printed. The findings must be there; only
        the exit code is softened, and the softening must be announced."""
        mocker.patch("sys.stdin.isatty", return_value=False)
        mocker.patch("sys.stdin.read", return_value="invalid commit message\n")
        monkeypatch.setattr("sys.argv", [CMD, "-m", "--dry-run"])
        assert main() == 0
        out, err = capsys.readouterr()
        assert "CC001" in out + err
        assert "--dry-run forces exit code 0" in err

    def test_dry_run_is_silent_about_itself_when_everything_passes(
        self, mocker, capsys, monkeypatch
    ):
        mocker.patch("sys.stdin.isatty", return_value=False)
        mocker.patch("sys.stdin.read", return_value="feat: add x\n")
        monkeypatch.setattr("sys.argv", [CMD, "-m", "--dry-run"])
        assert main() == 0
        assert "dry run" not in capsys.readouterr().err

    def test_dry_run_json_keeps_the_real_status(
        self, mocker, capsys, monkeypatch, pinned_author
    ):
        """The JSON is the truth; the exit code is the only thing forced."""
        mocker.patch("sys.stdin.isatty", return_value=False)
        mocker.patch("sys.stdin.read", return_value="invalid commit message\n")
        monkeypatch.setattr("sys.argv", [CMD, "-m", "--dry-run", "--format", "json"])
        assert main() == 0
        out, err = capsys.readouterr()
        payload = json.loads(out)
        assert payload["status"] == "fail"
        assert payload["checks"][0]["status"] == "fail"
        assert "--dry-run forces exit code 0" in err

    def test_dry_run_does_not_hide_a_configuration_error(
        self, mocker, capsys, monkeypatch, tmp_path
    ):
        """A broken config means nothing ran, so there is nothing to preview;
        forcing 0 here would be exactly the false green --dry-run had."""
        mocker.patch("sys.stdin.isatty", return_value=False)
        mocker.patch("sys.stdin.read", return_value="feat: add x\n")
        cfg = tmp_path / "cchk.toml"
        cfg.write_text("[commit\n")
        monkeypatch.setattr("sys.argv", [CMD, "-m", "--dry-run", "--config", str(cfg)])
        assert main() == 2
        assert str(cfg) in capsys.readouterr().err


class TestStdinReader:
    """Test StdinReader edge cases."""

    @pytest.mark.benchmark
    def test_read_piped_input_with_exception(self, mocker):
        """Test StdinReader when stdin raises exception."""
        reader = StdinReader()

        mocker.patch("sys.stdin.isatty", return_value=False)
        mocker.patch("sys.stdin.read", side_effect=OSError("Broken pipe"))
        result = reader.read_piped_input()
        assert result is None

    @pytest.mark.benchmark
    def test_read_piped_input_with_ioerror(self, mocker):
        """Test StdinReader when stdin raises IOError."""
        reader = StdinReader()

        mocker.patch("sys.stdin.isatty", return_value=False)
        mocker.patch("sys.stdin.read", side_effect=OSError("Input error"))
        result = reader.read_piped_input()
        assert result is None

    @pytest.mark.real_stdin_gate
    @pytest.mark.skipif(sys.platform == "win32", reason="select() needs POSIX")
    def test_an_idle_open_pipe_returns_none_instead_of_hanging(self, monkeypatch):
        """The bug this guards against was a hang, not a wrong value.

        Under some CI runners stdin is a pipe that is open but that nothing
        will ever write to or close. ``read()`` there blocks forever, which
        in a workflow is a stuck step rather than a failed one.
        """
        read_fd, write_fd = os.pipe()
        try:
            with os.fdopen(read_fd, "r") as fake_stdin:
                monkeypatch.setattr(sys, "stdin", fake_stdin)
                start = time.monotonic()
                result = StdinReader.read_piped_input()
                elapsed = time.monotonic() - start
            assert result is None
            # ~0.1s select timeout; anything near a second means it blocked.
            assert elapsed < 2
        finally:
            os.close(write_fd)

    @pytest.mark.real_stdin_gate
    @pytest.mark.skipif(sys.platform == "win32", reason="select() needs POSIX")
    def test_piped_content_is_still_read(self, monkeypatch):
        """Real piped input predates the exec, so the gate must let it through."""
        read_fd, write_fd = os.pipe()
        os.write(write_fd, b"feat: add a thing\n")
        os.close(write_fd)
        with os.fdopen(read_fd, "r") as fake_stdin:
            monkeypatch.setattr(sys, "stdin", fake_stdin)
            assert StdinReader.read_piped_input() == "feat: add a thing"

    @pytest.mark.real_stdin_gate
    @pytest.mark.skipif(sys.platform == "win32", reason="select() needs POSIX")
    def test_piped_content_can_be_read_as_given(self, monkeypatch):
        read_fd, write_fd = os.pipe()
        os.write(write_fd, b"    indented\n")
        os.close(write_fd)
        with os.fdopen(read_fd, "r") as fake_stdin:
            monkeypatch.setattr(sys, "stdin", fake_stdin)
            assert StdinReader.read_piped_input(strip=False) == "    indented\n"

    @pytest.mark.real_stdin_gate
    @pytest.mark.skipif(sys.platform == "win32", reason="select() needs POSIX")
    def test_dev_null_stdin_reads_as_nothing_promptly(self, monkeypatch):
        """`< /dev/null` is immediate EOF: readable, empty, no hang."""
        with open(os.devnull, "r") as fake_stdin:
            monkeypatch.setattr(sys, "stdin", fake_stdin)
            start = time.monotonic()
            result = StdinReader.read_piped_input()
            elapsed = time.monotonic() - start
        assert result is None
        assert elapsed < 2


class TestPrintConfig:
    """--print-config prints the policy in force and what set each part of it."""

    @pytest.fixture(autouse=True)
    def _no_cchk_variables(self, monkeypatch):
        for name in list(os.environ):
            if name.startswith("CCHK_"):
                monkeypatch.delenv(name)

    @pytest.fixture
    def project(self, tmp_path, monkeypatch):
        (tmp_path / ".github").mkdir()
        (tmp_path / ".github" / "cchk.toml").write_text(
            'inherit_from = "org.toml"\nwarn = ["CC005"]\n'
            "[commit]\nsubject_max_length = 60\n",
            encoding="utf-8",
        )
        (tmp_path / ".github" / "org.toml").write_text(
            "[commit]\nsubject_max_length = 50\nsubject_min_length = 9\n"
            'require_body = true\nai_attribution = "forbid"\n',
            encoding="utf-8",
        )
        monkeypatch.chdir(tmp_path)

    @staticmethod
    def _run(monkeypatch, capsys, *args):
        monkeypatch.setattr("sys.argv", [CMD, "--print-config", *args])
        code = main()
        return code, capsys.readouterr()

    def test_settings_name_the_source_that_wins(self, project, monkeypatch, capsys):
        monkeypatch.setenv("CCHK_REQUIRE_BODY", "false")
        monkeypatch.setenv("CCHK_BODY_MAX_LINE_LENGTH", "")
        code, captured = self._run(monkeypatch, capsys, "--ai-attribution", "disclose")
        report = json.loads(captured.out)
        assert (code, captured.err) == (0, "")
        commit = report["settings"]["commit"]
        assert commit["subject_max_length"] == 60
        assert commit["subject_min_length"] == 9
        assert commit["require_body"] is False
        assert commit["ai_attribution"] == "disclose"
        # An empty number counts as unset, so nothing set that one.
        assert report["sources"] == {
            "warn": ".github/cchk.toml",
            "commit.subject_max_length": ".github/cchk.toml",
            "commit.subject_min_length": "org.toml",
            "commit.require_body": "CCHK_REQUIRE_BODY",
            "commit.ai_attribution": "--ai-attribution",
        }

    def test_rules_are_the_ones_the_settings_build(self, project, monkeypatch, capsys):
        _, captured = self._run(monkeypatch, capsys)
        rules = {r["rule_id"]: r for r in json.loads(captured.out)["rules"]}
        assert rules["CC004"] == {
            "rule_id": "CC004",
            "check": "subject_max_length",
            "severity": "error",
            "error": "Subject must be at most 60 characters",
            "suggest": "Shorten the subject to 60 characters or fewer",
            "docs_url": "https://commit-check.com/rules/#cc004",
        }
        assert rules["CC005"]["severity"] == "warn"
        assert "CC013" in rules
        assert "CC012" not in rules

    def test_the_defaults_have_no_source(self, tmp_path, monkeypatch, capsys):
        monkeypatch.chdir(tmp_path)
        code, captured = self._run(monkeypatch, capsys)
        report = json.loads(captured.out)
        assert (code, report["sources"], report["notices"]) == (0, {}, [])
        assert report["settings"]["commit"]["subject_max_length"] == 80

    def test_no_force_push_is_named_over_the_file(self, tmp_path, monkeypatch, capsys):
        monkeypatch.chdir(tmp_path)
        (tmp_path / "cchk.toml").write_text(
            "[push]\nallow_force_push = true\n", encoding="utf-8"
        )
        _, captured = self._run(monkeypatch, capsys, "--no-force-push")
        report = json.loads(captured.out)
        assert report["settings"]["push"]["allow_force_push"] is False
        assert report["sources"] == {"push.allow_force_push": "--no-force-push"}

    def test_size_caps_are_written_out(self, tmp_path, monkeypatch, capsys):
        monkeypatch.chdir(tmp_path)
        (tmp_path / "cchk.toml").write_text(
            "[pull_request]\nmax_changed_files = 50\nai_max_changed_files = 20\n"
            "ai_max_changed_lines = 400\n",
            encoding="utf-8",
        )
        _, captured = self._run(monkeypatch, capsys)
        rules = {r["rule_id"]: r for r in json.loads(captured.out)["rules"]}
        assert rules["CC504"]["error"] == (
            "The pull request changes more than 50 or 20 (AI-attributed) files"
        )
        assert "max_changed_files or ai_max_changed_files" in rules["CC504"]["suggest"]
        assert rules["CC505"]["error"] == (
            "The pull request changes more than 400 (AI-attributed) lines"
        )

    def test_a_toml_date_is_printed_as_text(self, tmp_path, monkeypatch, capsys):
        monkeypatch.chdir(tmp_path)
        (tmp_path / "cchk.toml").write_text(
            "[jira]\nsince = 2026-01-01\n", encoding="utf-8"
        )
        code, captured = self._run(monkeypatch, capsys)
        assert code == 0
        assert json.loads(captured.out)["settings"]["jira"] == {"since": "2026-01-01"}

    def test_nothing_is_checked(self, tmp_path, monkeypatch, capsys):
        """No repository is needed, and a message that would fail is not read."""
        monkeypatch.chdir(tmp_path)
        (tmp_path / "msg").write_text("wip", encoding="utf-8")
        code, captured = self._run(monkeypatch, capsys, "msg", "--branch")
        assert code == 0
        assert "checks" not in json.loads(captured.out)

    def test_a_parent_that_cannot_be_read_is_a_notice(
        self, project, tmp_path, monkeypatch, capsys
    ):
        (tmp_path / ".github" / "org.toml").unlink()
        code, captured = self._run(monkeypatch, capsys)
        report = json.loads(captured.out)
        assert code == 0
        assert [n["setting"] for n in report["notices"]] == ["inherit_from"]
        assert "org.toml" not in report["sources"].values()

    def test_an_invalid_setting_is_an_error(
        self, project, tmp_path, monkeypatch, capsys
    ):
        (tmp_path / "bad.toml").write_text('warn = ["nope"]\n', encoding="utf-8")
        code, captured = self._run(monkeypatch, capsys, "-c", "bad.toml")
        assert (code, captured.out) == (2, "")
        assert "nope" in captured.err


class TestRevOption:
    """--rev names the commit under test, end to end on a real repository."""

    @pytest.fixture
    def two_commit_repo(self, tmp_path, monkeypatch):
        """A repo whose HEAD is fine and whose first commit is not.

        The parent commit carries both a non-conventional message and a
        deliberately malformed author, so checks that quietly read HEAD (or
        the config) instead of the requested revision come out different.
        """
        subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
        monkeypatch.chdir(tmp_path)
        git = ["git", "-C", str(tmp_path)]
        subprocess.run(git + ["config", "user.name", "Good Author"], check=True)
        subprocess.run(git + ["config", "user.email", "good@company.com"], check=True)
        subprocess.run(
            git
            + [
                "-c",
                "user.name=bad",
                "-c",
                "user.email=nonsense",
                "commit",
                "-q",
                "--allow-empty",
                "-m",
                "updated the parser",
            ],
            check=True,
        )
        subprocess.run(
            git + ["commit", "-q", "--allow-empty", "-m", "feat: add a thing"],
            check=True,
        )
        return tmp_path

    def test_rev_checks_the_named_commits_message(self, two_commit_repo, monkeypatch):
        """HEAD passes, HEAD^ fails: the verdict must follow --rev."""
        monkeypatch.setattr("sys.argv", [CMD, "--message", "--rev", "HEAD"])
        assert main() == 0
        monkeypatch.setattr("sys.argv", [CMD, "--message", "--rev", "HEAD^"])
        assert main() == 1

    def test_rev_reads_the_commits_author_not_the_config(
        self, two_commit_repo, monkeypatch
    ):
        """The config identity is valid here, so a pass would mean the
        config was consulted -- the revision's own author must decide."""
        monkeypatch.setattr("sys.argv", [CMD, "--author-email", "--rev", "HEAD^"])
        assert main() == 1
        monkeypatch.setattr("sys.argv", [CMD, "--author-email", "--rev", "HEAD"])
        assert main() == 0

    def test_rev_that_does_not_resolve_is_a_clear_early_error(
        self, two_commit_repo, monkeypatch, capsys
    ):
        monkeypatch.setattr("sys.argv", [CMD, "--message", "--rev", "no-such-ref"])
        assert main() == 2
        assert "does not resolve" in capsys.readouterr().err

    def test_rev_empty_string_is_rejected_not_ignored(
        self, two_commit_repo, monkeypatch, capsys
    ):
        """An empty --rev must hit the same early error as a bad one, not
        fall through to the engine where git's own failure leaks into the
        checked value with a green exit."""
        monkeypatch.setattr("sys.argv", [CMD, "--message", "--rev", ""])
        assert main() == 2
        assert "does not resolve" in capsys.readouterr().err

    def test_rev_and_a_message_file_conflict(self, two_commit_repo, monkeypatch):
        monkeypatch.setattr("sys.argv", [CMD, "--rev", "HEAD", "some-file.txt"])
        with pytest.raises(SystemExit) as excinfo:
            main()
        assert excinfo.value.code == 2

    def test_rev_works_in_json_mode(self, two_commit_repo, monkeypatch, capsys):
        monkeypatch.setattr(
            "sys.argv", [CMD, "--message", "--rev", "HEAD^", "--format", "json"]
        )
        assert main() == 1
        payload = json.loads(capsys.readouterr().out)
        values = [c.get("value", "") for c in payload["checks"]]
        assert any("updated the parser" in v for v in values)


class TestRevRange:
    """--rev <base>..<head> checks every commit a branch adds, in one run."""

    @staticmethod
    def _git(*args):
        return subprocess.run(
            ["git", *args], check=True, capture_output=True, encoding="utf-8"
        ).stdout.strip()

    def _commit(self, message, *flags):
        self._git("commit", "-q", "--allow-empty", "-m", message, *flags)
        return self._git("rev-parse", "HEAD")

    @pytest.fixture
    def branch(self, tmp_path, monkeypatch):
        """main, and a branch with a bad, a good and a bad commit on it."""
        subprocess.run(["git", "init", "-q", "-b", "main", str(tmp_path)], check=True)
        monkeypatch.chdir(tmp_path)
        self._git("config", "user.name", "Good Author")
        self._git("config", "user.email", "good@company.com")
        self._commit("not checked: on main already")
        self._git("switch", "-q", "-c", "feature/parser")
        return [
            self._commit("updated the parser"),
            self._commit("feat: add a parser", "-m", "Body."),
            self._commit("wip", "--author", "x <nonsense>"),
        ]

    @staticmethod
    def _run(monkeypatch, *args):
        monkeypatch.setattr("sys.argv", [CMD, *args])
        return main()

    @pytest.mark.parametrize("dots", ["..", "..."])
    def test_every_commit_is_checked_and_named(self, branch, monkeypatch, capsys, dots):
        assert self._run(monkeypatch, "-m", "--rev", f"main{dots}HEAD") == 1
        out = capsys.readouterr().out
        assert out.startswith("✖ Commit rejected by Commit Check · 3 checks failed\n\n")
        assert out.count("rejected by") == 1
        assert f"\n{branch[0][:7]} updated the parser\n✖ CC001" in out
        assert f"\n{branch[2][:7]} wip\n" in out
        # A commit with nothing to report is not named, nor is one on main.
        assert "add a parser" not in out
        assert "on main already" not in out

    def test_a_clean_range_passes_in_silence(self, branch, monkeypatch, capsys):
        assert self._run(monkeypatch, "-m", "--rev", "HEAD~2..HEAD~1") == 0
        captured = capsys.readouterr()
        assert (captured.out, captured.err) == ("", "")

    def test_compact_has_no_header(self, branch, monkeypatch, capsys):
        assert self._run(monkeypatch, "-m", "--compact", "--rev", "main..HEAD~1") == 1
        assert capsys.readouterr().out.splitlines() == [
            f"{branch[0][:7]} updated the parser",
            "[FAIL] CC001 message: updated the parser",
        ]

    def test_json_reports_commit_by_commit(self, branch, monkeypatch, capsys):
        """The branch is judged once; each commit has a verdict of its own,
        the one a run on that commit alone gives."""
        flags = ["-m", "--author-email", "--format", "json"]
        assert self._run(monkeypatch, *flags, "-b", "--rev", "main..HEAD") == 1
        report = json.loads(capsys.readouterr().out)
        assert report["status"] == "fail"
        assert [c["check"] for c in report["checks"]] == ["branch"]
        assert [c["sha"] for c in report["commits"]] == branch
        assert [c["subject"] for c in report["commits"]] == [
            "updated the parser",
            "feat: add a parser",
            "wip",
        ]
        assert [c["status"] for c in report["commits"]] == ["fail", "pass", "fail"]
        for commit in report["commits"]:
            self._run(monkeypatch, *flags, "--rev", commit["sha"])
            alone = json.loads(capsys.readouterr().out)
            assert commit["checks"] == alone["checks"]
            assert commit["ai_tools"] == alone["ai_tools"]

    def test_json_names_the_ai_tools_of_the_whole_range(
        self, branch, monkeypatch, capsys
    ):
        self._commit("fix: a", "-m", "Assisted-by: Claude")
        self._commit("fix: b", "-m", "Assisted-by: Codex")
        flags = ["-m", "--format", "json", "--rev", "HEAD~2..HEAD"]
        assert self._run(monkeypatch, *flags) == 0
        report = json.loads(capsys.readouterr().out)
        per_commit = [c["ai_tools"] for c in report["commits"]]
        assert per_commit == [["Claude Code"], ["OpenAI Codex"]]
        assert report["ai_tools"] == ["Claude Code", "OpenAI Codex"]

    @pytest.mark.parametrize("rev", ["HEAD", "HEAD~1..HEAD"])
    def test_json_fixes_a_commit_in_the_name_of_its_author(
        self, branch, monkeypatch, capsys, rev
    ):
        """The sign-off added is the commit author's, not that of whoever runs
        the check."""
        sha = self._commit("Fix: a", "--author", "Ada Lovelace <ada@company.com>")
        flags = ["-m", "--require-signed-off-by=true", "--format", "json"]
        assert self._run(monkeypatch, *flags, "--rev", rev) == 1
        report = json.loads(capsys.readouterr().out)
        if ".." in rev:
            assert "fixed_message" not in report
            (report,) = report["commits"]
            assert report["sha"] == sha
        assert report["fixed_message"] == (
            "fix: a\n\nSigned-off-by: Ada Lovelace <ada@company.com>"
        )

    @pytest.mark.parametrize("rev", ["HEAD", "HEAD~1..HEAD"])
    def test_json_does_not_join_the_lines_under_a_subject(
        self, branch, monkeypatch, capsys, rev
    ):
        """git reads them as one long subject, which nobody wrote."""
        self._commit("Fix: a\n- drop the cache\n- add a test")
        flags = ["-m", "--format", "json", "--rev", rev]
        assert self._run(monkeypatch, *flags) == 1
        report = json.loads(capsys.readouterr().out)
        report = report["commits"][0] if ".." in rev else report
        assert report["fixed_message"] == ""

    @pytest.mark.parametrize("rev", ["HEAD", "main..HEAD"])
    def test_json_has_no_fix_for_a_merge_that_is_not_allowed(
        self, branch, monkeypatch, capsys, rev
    ):
        """Its subject can be corrected, and it is still a merge."""
        self._git("switch", "-q", "--detach", "main")
        self._git("merge", "-q", "--no-ff", "feature/parser", "-m", "Fix: bring it in")
        flags = ["-m", "--allow-merge-commits=false", "--format", "json"]
        assert self._run(monkeypatch, *flags, "--rev", rev) == 1
        report = json.loads(capsys.readouterr().out)
        report = report["commits"][-1] if ".." in rev else report
        failed = {
            c["check"]: c["fix"] for c in report["checks"] if c["status"] == "fail"
        }
        assert failed == {"message": "fix: bring it in", "allow_merge_commits": ""}
        assert report["fixed_message"] == ""

    def test_json_without_message_checks_names_no_ai_tools(
        self, branch, monkeypatch, capsys
    ):
        flags = ["--author-email", "--format", "json", "--rev", "main..HEAD~1"]
        assert self._run(monkeypatch, *flags) == 0
        report = json.loads(capsys.readouterr().out)
        assert "ai_tools" not in report
        assert all("ai_tools" not in c for c in report["commits"])

    def test_a_bad_branch_name_is_reported_once_above_the_commits(
        self, branch, monkeypatch, capsys
    ):
        self._git("branch", "-m", "nonsense")
        assert self._run(monkeypatch, "-m", "-b", "--rev", "main..HEAD~1") == 1
        out = capsys.readouterr().out
        assert out.startswith("✖ Rejected by Commit Check · 2 checks failed\n")
        assert out.count("CC201 branch") == 1
        assert out.index("CC201 branch") < out.index("updated the parser")

    @pytest.mark.parametrize("dots", ["..", "..."])
    def test_the_branch_is_judged_by_its_own_author(
        self, branch, tmp_path, monkeypatch, capsys, dots
    ):
        """Not by the newest commit on main, which three dots mean to git."""
        (tmp_path / "cchk.toml").write_text(
            '[branch]\nignore_authors = ["bot"]\n', encoding="utf-8"
        )
        self._git("branch", "-m", "nonsense")
        self._git("switch", "-q", "main")
        monkeypatch.setenv("GIT_COMMITTER_DATE", "2099-01-01T00:00:00Z")
        self._commit("chore: bump", "--author", "bot <bot@example.com>")
        self._git("switch", "-q", "nonsense")
        assert self._run(monkeypatch, "-b", "--rev", f"main{dots}HEAD") == 1
        assert "CC201 branch failed" in capsys.readouterr().out

    def test_each_commits_own_files_are_checked(
        self, branch, tmp_path, monkeypatch, capsys
    ):
        """A file one commit adds and the next removes is still in history."""
        (tmp_path / ".env").write_text("TOKEN=1\n", encoding="utf-8")
        self._git("add", ".env")
        added = self._commit("feat: add settings")
        self._git("rm", "-q", ".env")
        self._commit("fix: remove settings")
        flags = ["-f", "--files-prohibited-patterns", ".env", "--compact"]
        assert self._run(monkeypatch, *flags, "--rev", "main..HEAD") == 1
        assert capsys.readouterr().out.splitlines()[0] == (
            f"{added[:7]} feat: add settings"
        )

    def test_skips_and_warnings_name_the_commits(
        self, branch, tmp_path, monkeypatch, capsys
    ):
        (tmp_path / "cchk.toml").write_text(
            'warn = ["message"]\n[commit]\nignore_authors = ["bot"]\n',
            encoding="utf-8",
        )
        by_bot = [
            self._commit("anything", "--author", "bot <bot@example.com>")
            for _ in range(5)
        ]
        flags = ["-m", "--subject-min-length=0", "--rev", "main..HEAD"]
        assert self._run(monkeypatch, *flags) == 0
        captured = capsys.readouterr()
        assert "rejected" not in captured.out
        first, second, third = (sha[:7] for sha in by_bot[:3])
        assert f" in {first}, {second}, {third}, 2 more" in captured.err
        assert (
            f"⚠ warnings (not enforced): message in {branch[0][:7]}, {branch[2][:7]}\n"
            in captured.err
        )

    def test_a_subject_cannot_drive_the_terminal(self, branch, monkeypatch, capsys):
        self._commit("\x1b[31mred")
        self._run(monkeypatch, "-m", "--rev", "HEAD~1..HEAD")
        assert "\x1b[31mred" not in capsys.readouterr().out

    def test_dry_run_previews_a_range(self, branch, monkeypatch, capsys):
        assert self._run(monkeypatch, "-m", "--dry-run", "--rev", "main..HEAD") == 0
        assert "--dry-run forces exit code 0" in capsys.readouterr().err

    def test_an_empty_range_says_so(self, branch, monkeypatch, capsys):
        flags = ["-m", "--format", "json", "--rev", "HEAD..HEAD"]
        assert self._run(monkeypatch, *flags) == 0
        captured = capsys.readouterr()
        report = json.loads(captured.out)
        assert (report["status"], report["commits"]) == ("skip", [])
        assert report["notices"] == [
            {
                "setting": "--rev",
                "message": "no commits in HEAD..HEAD, so none was checked",
            }
        ]
        assert "no commits in HEAD..HEAD" in captured.err

    @pytest.mark.parametrize(
        ("rev", "message"),
        [
            # What "$BASE..HEAD" and "main..$HEAD" are with the variable unset.
            ("..HEAD", "missing an end"),
            ("main..", "missing an end"),
            ("main...", "missing an end"),
            ("nope..HEAD", "'nope' does not resolve"),
            ("main..nope", "'nope' does not resolve"),
        ],
    )
    def test_a_range_that_cannot_be_read_is_an_error(
        self, branch, monkeypatch, capsys, rev, message
    ):
        assert self._run(monkeypatch, "-m", "--rev", rev) == 2
        assert message in capsys.readouterr().err

    def test_a_revision_with_dots_that_names_one_commit_is_no_range(
        self, branch, monkeypatch, capsys
    ):
        self._commit("fix a..b")
        self._commit("feat: on top")
        assert self._run(monkeypatch, "-m", "--compact", "--rev", "HEAD^{/a..b}") == 1
        assert capsys.readouterr().out == "[FAIL] CC001 message: fix a..b\n"

    def test_a_shallow_clone_that_ends_inside_the_range_is_an_error(
        self, branch, tmp_path, monkeypatch, capsys
    ):
        """git lists what it has without an error; the rest would go unchecked."""
        clone = tmp_path / "clone"
        origin = tmp_path.as_uri()
        self._git("clone", "-q", "--depth=2", origin, str(clone))
        monkeypatch.chdir(clone)
        self._git("fetch", "-q", "--depth=1", "origin", "main:base")
        assert self._run(monkeypatch, "-m", "--rev", "base..HEAD") == 2
        assert "git fetch --unshallow" in capsys.readouterr().err

    def test_a_base_fetched_without_its_history_is_an_error(
        self, branch, tmp_path, monkeypatch, capsys
    ):
        """git cannot tell what base holds, and lists main's old commits as new."""
        self._git("switch", "-q", "main")
        self._commit("feat: main moves on")
        clone = tmp_path / "clone"
        origin = tmp_path.as_uri()
        self._git(
            "clone", "-q", "--single-branch", "-b", "feature/parser", origin, str(clone)
        )
        monkeypatch.chdir(clone)
        self._git("fetch", "-q", "--depth=1", "origin", "main:base")
        assert self._run(monkeypatch, "-m", "--rev", "base..HEAD") == 2
        assert "git fetch --unshallow" in capsys.readouterr().err

    def test_a_shallow_clone_that_holds_the_whole_range_is_checked(
        self, branch, tmp_path, monkeypatch, capsys
    ):
        self._git("switch", "-q", "-c", "feature/next")
        self._commit("feat: one more")
        clone = tmp_path / "clone"
        self._git("clone", "-q", "--depth=3", tmp_path.as_uri(), str(clone))
        monkeypatch.chdir(clone)
        assert self._run(monkeypatch, "-m", "--rev", "HEAD~1..HEAD") == 0
        assert capsys.readouterr().err == ""

    def test_git_failing_to_list_the_range_is_an_error(
        self, branch, monkeypatch, capsys
    ):
        monkeypatch.setattr("commit_check.main.commits_between", lambda *_: None)
        assert self._run(monkeypatch, "-m", "--rev", "main..HEAD") == 2
        assert "cannot be listed in full" in capsys.readouterr().err

    def test_messages_and_authors_are_read_in_one_call(self, branch, monkeypatch):
        """Each rule reads the message again; asked of git every time, a
        50-commit branch took a minute."""
        calls = []
        run = subprocess.run

        def counted(command, *args, **kwargs):
            if "log" in command:
                calls.append(command)
            return run(command, *args, **kwargs)

        monkeypatch.setattr(subprocess, "run", counted)
        self._run(monkeypatch, "-m", "--author-name", "--rev", "main..HEAD")
        assert len(calls) == 1


class TestFixOption:
    """--fix rewrites a message file whose every failure has a mechanical fix."""

    def _run(self, tmp_path, monkeypatch, message, *flags):
        path = tmp_path / "COMMIT_EDITMSG"
        path.write_text(message)
        monkeypatch.chdir(tmp_path)
        # The pending commit's author is whoever git would record, which on a
        # machine set up for an agent may itself be an AI tool (CC017).
        monkeypatch.setenv("GIT_AUTHOR_NAME", "Jane Dev")
        monkeypatch.setenv("GIT_AUTHOR_EMAIL", "jane@example.com")
        monkeypatch.setattr("sys.argv", [CMD, "--message", "--fix", *flags, str(path)])
        return main(), path.read_text()

    @pytest.mark.parametrize(
        "message, flags, fixed",
        [
            ("Fix: add x\n", (), "fix: add x\n"),
            # A subject fix keeps the body.
            (
                "Fix: add x\n\nbody\n",
                ("--subject-capitalized=true",),
                "fix: Add x\n\nbody\n",
            ),
            # Nor does it lose what Bitbucket Data Center wrote for a squash.
            (
                "Pull request #12: fix: add x\n\nSquashed commit of the following:\n",
                ("--subject-capitalized=true",),
                "Pull request #12: fix: Add x\n\nSquashed commit of the following:\n",
            ),
            # CC001 has no fix for "WIP: ...", but dropping the marker is one.
            ("WIP: fix: add x\n", ("--allow-wip-commits=false",), "fix: add x\n"),
            # The value is the trailer; the fix is the whole message.
            (
                "fix: add x\n\nCo-Authored-By: Claude Opus 5 <noreply@anthropic.com>\n",
                ("--ai-attribution=disclose",),
                "fix: add x\n\nAssisted-by: Claude Opus 5\n",
            ),
        ],
    )
    def test_a_fixable_message_is_rewritten(
        self, tmp_path, monkeypatch, capfd, message, flags, fixed
    ):
        rc, text = self._run(tmp_path, monkeypatch, message, *flags)
        assert (rc, text) == (0, fixed)
        assert "✎ fixed the commit message" in capfd.readouterr().err

    def test_the_comment_block_and_diff_are_kept(self, tmp_path, monkeypatch, mocker):
        """git strips them after the hook, so they stay; none are checked."""
        mocker.patch("commit_check.util.get_git_config_value", return_value="")
        comments = (
            "# Please enter the commit message for your changes.\n"
            "#\n"
            "# ------------------------ >8 ------------------------\n"
            "diff --git a/f b/f\n"
            "+Fix: not the subject\n"
        )
        rc, text = self._run(tmp_path, monkeypatch, f"Fix: add x\n\n{comments}")
        assert (rc, text) == (0, f"fix: add x\n\n{comments}")

    def test_a_passing_message_is_not_touched(self, tmp_path, monkeypatch, capfd):
        rc, text = self._run(tmp_path, monkeypatch, "fix: add x\n")
        assert (rc, text) == (0, "fix: add x\n")
        assert "✎" not in capfd.readouterr().err

    def test_an_unfixable_message_is_left_alone(self, tmp_path, monkeypatch):
        rc, text = self._run(tmp_path, monkeypatch, "add streaming support\n")
        assert (rc, text) == (1, "add streaming support\n")

    def test_dry_run_rewrites_nothing(self, tmp_path, monkeypatch):
        rc, text = self._run(tmp_path, monkeypatch, "Fix: add x\n", "--dry-run")
        assert (rc, text) == (0, "Fix: add x\n")

    def test_a_fix_that_never_satisfies_its_rule_is_not_written(
        self, tmp_path, monkeypatch, mocker, capfd
    ):
        """A sign-off from an identity with no usable email never passes CC012.

        The fix keeps being offered and keeps failing until the attempts run
        out; the file is left as it was rather than written half-fixed.
        """
        mocker.patch(
            "commit_check.engine.get_git_user_identity",
            return_value=("Ada Lovelace", "ada"),
        )
        rc, text = self._run(
            tmp_path, monkeypatch, "fix: add x\n", "--require-signed-off-by=true"
        )
        assert (rc, text) == (1, "fix: add x\n")
        assert "✎" not in capfd.readouterr().err

    def test_needs_a_message_file(self, mocker, monkeypatch):
        mocker.patch("sys.stdin.isatty", return_value=False)
        mocker.patch("sys.stdin.read", return_value="Fix: add x")
        monkeypatch.setattr("sys.argv", [CMD, "--message", "--fix"])
        with pytest.raises(SystemExit) as exc:
            main()
        assert exc.value.code == 2


class TestPipedMessageWithOtherChecks:
    """Next to --message, piped stdin is the message; the other checks read git.

    ``printf 'feat: ...' | commit-check -m -b`` used to fail CC201 on the
    message text. Without --message, a check still reads what is piped to it.
    """

    MESSAGE = "feat: add streaming support\n\nSigned-off-by: Dev <dev@example.com>\n"

    @pytest.fixture
    def repo(self, tmp_path, monkeypatch):
        """Git holds a valid branch, an identity and a tag, none of them the message."""
        git = ["git", "-C", str(tmp_path)]
        subprocess.run(
            git + ["init", "-q", "-b", "feature/streaming-support"], check=True
        )
        subprocess.run(git + ["config", "user.name", "Good Author"], check=True)
        subprocess.run(git + ["config", "user.email", "good@company.com"], check=True)
        subprocess.run(
            git + ["commit", "-q", "--allow-empty", "-m", "chore: x"], check=True
        )
        subprocess.run(git + ["tag", "v1.0.0"], check=True)
        monkeypatch.chdir(tmp_path)
        return tmp_path

    def _run(self, mocker, monkeypatch, capsys, piped, *flags):
        mocker.patch("sys.stdin.isatty", return_value=False)
        mocker.patch("sys.stdin.read", return_value=piped)
        monkeypatch.setattr("sys.argv", [CMD, *flags, "--format", "json"])
        rc = main()
        checks = json.loads(capsys.readouterr().out)["checks"]
        return rc, {c["check"]: c for c in checks}

    @pytest.mark.parametrize(
        "flag, check, from_git",
        [
            ("--branch", "branch", "feature/streaming-support"),
            ("--author-name", "author_name", "Good Author"),
            ("--author-email", "author_email", "good@company.com"),
            ("--tag", "tag", "v1.0.0"),
        ],
    )
    def test_other_checks_read_git(
        self, repo, mocker, monkeypatch, capsys, flag, check, from_git
    ):
        rc, checks = self._run(mocker, monkeypatch, capsys, self.MESSAGE, "-m", flag)
        assert rc == 0
        assert checks["message"]["value"] == self.MESSAGE.strip()
        assert checks[check]["value"] == from_git

    def test_a_bad_branch_still_fails(self, repo, mocker, monkeypatch, capsys):
        subprocess.run(
            ["git", "-C", str(repo), "checkout", "-q", "-b", "bad_branch"], check=True
        )
        rc, checks = self._run(mocker, monkeypatch, capsys, self.MESSAGE, "-m", "-b")
        assert rc == 1
        assert checks["branch"]["value"] == "bad_branch"

    def test_no_force_push_compares_with_the_upstream(
        self, repo, mocker, monkeypatch, capsys
    ):
        mocker.patch("commit_check.engine.get_upstream_branch", return_value="origin/x")
        mocker.patch("commit_check.engine.get_upstream_remote_sha", return_value="")
        mocker.patch("commit_check.engine.git_merge_base", return_value=1)
        rc, checks = self._run(
            mocker, monkeypatch, capsys, self.MESSAGE, "-m", "--no-force-push"
        )
        assert rc == 1
        assert (
            checks["no_force_push"]["value"] == "feature/streaming-support -> origin/x"
        )

    @pytest.mark.parametrize(
        "flag, check, piped",
        [
            ("--message", "message", "feat: add streaming support"),
            ("--branch", "branch", "feature/from-stdin"),
            ("--author-name", "author_name", "Piped Author"),
            ("--author-email", "author_email", "piped@company.com"),
            ("--tag", "tag", "v9.9.9"),
        ],
    )
    def test_a_lone_check_reads_what_is_piped(
        self, repo, mocker, monkeypatch, capsys, flag, check, piped
    ):
        rc, checks = self._run(mocker, monkeypatch, capsys, piped, flag)
        assert rc == 0
        assert checks[check]["value"] == piped


class TestMainFunctionEdgeCases:
    """Test main function edge cases for better coverage."""

    def test_stdin_is_not_read_without_a_check_that_takes_it(self, mocker):
        """Only the branch, tag, file, author and push checks read stdin here."""
        args = argparse.Namespace(
            branch=False,
            tag=False,
            files=False,
            author_name=False,
            author_email=False,
            no_force_push=False,
        )
        reader = mocker.Mock(spec=StdinReader)

        assert _resolve_stdin_for_non_message(args, reader) == (None, False)
        reader.read_piped_input.assert_not_called()

    @pytest.mark.benchmark
    def test_main_with_message_file_argument(self, monkeypatch):
        """Test main function with --message pointing to a file."""
        with tempfile.NamedTemporaryFile(mode="w", delete=False) as f:
            f.write("feat: add new feature")
            f.close()

            try:
                monkeypatch.setattr("sys.argv", ["commit-check", "--message", f.name])
                result = main()
                assert result == 0
            finally:
                os.unlink(f.name)

    @pytest.mark.benchmark
    def test_main_with_message_empty_string_and_stdin(self, mocker, monkeypatch):
        """Test main function with --message (empty) and stdin input."""
        mocker.patch("sys.stdin.isatty", return_value=False)
        mocker.patch("sys.stdin.read", return_value="feat: Add new feature\n")

        monkeypatch.setattr("sys.argv", ["commit-check", "--message"])
        result = main()
        assert result == 0

    @pytest.mark.benchmark
    def test_main_with_message_empty_string_no_stdin_with_git(
        self, mocker, monkeypatch
    ):
        """Test main function with --message (empty), no stdin, git fallback."""
        mocker.patch("sys.stdin.isatty", return_value=True)
        mocker.patch(
            "commit_check.engine.get_commit_info", return_value="feat: add feature"
        )

        monkeypatch.setattr("sys.argv", ["commit-check", "--message"])
        result = main()
        assert result == 0

    # Removed problematic config and multi-check tests due to complex validation dependencies

    @pytest.mark.benchmark
    def test_main_with_invalid_config_file(self, mocker, monkeypatch):
        """Test main function with invalid config file."""
        mocker.patch("sys.stdin.isatty", return_value=False)
        mocker.patch("sys.stdin.read", return_value="feat: Test feature\n")
        monkeypatch.setattr(
            "sys.argv",
            [
                "commit-check",
                "--config",
                "/nonexistent/config.toml",
                "--message",  # empty -> read from stdin
            ],
        )

        # A missing config file is a configuration error, not a verdict
        result = main()
        assert result == 2

    # Removed problematic tests that had configuration dependency issues

    @pytest.mark.benchmark
    def test_main_with_dry_run_all_checks(self, mocker, monkeypatch, tmp_path):
        """Test main function with dry run and all checks."""
        message_file = tmp_path / "COMMIT_EDITMSG"
        message_file.write_text("invalid commit message\n")
        # Mock git operations
        mocker.patch(
            "subprocess.run",
            return_value=mocker.MagicMock(stdout="invalid-branch-name", returncode=0),
        )
        mocker.patch("commit_check.util.has_commits", return_value=True)
        mocker.patch("commit_check.util.get_commit_info", return_value="Invalid Name")

        monkeypatch.setattr(
            "sys.argv",
            [
                "commit-check",
                "--message",
                str(message_file),
                "--branch",
                "--author-name",
                "--author-email",
                "--dry-run",
            ],
        )
        result = main()
        assert result == 0  # Dry run always returns 0

    @pytest.mark.benchmark
    def test_main_error_handling_subprocess_failure(self, mocker, capsys, monkeypatch):
        """Test main function when subprocess operations fail."""
        # Mock subprocess to fail
        mocker.patch("subprocess.run", side_effect=Exception("Git command failed"))

        monkeypatch.setattr("sys.argv", ["commit-check", "--branch"])

        # Should handle the error gracefully
        result = main()
        # Even if subprocess fails, main should not crash
        assert result in [0, 1]  # Either passes or fails gracefully

    @pytest.mark.benchmark
    def test_nonexistent_config_file_error(self, capsys, monkeypatch, tmp_path):
        """Test that specifying a non-existent config file returns error."""
        message_file = tmp_path / "COMMIT_EDITMSG"
        message_file.write_text("feat: test\n")
        monkeypatch.setattr(
            "sys.argv",
            [
                "commit-check",
                "--config",
                "/nonexistent/config.toml",
                "--message",
                str(message_file),
            ],
        )

        result = main()
        assert result == 2

        captured = capsys.readouterr()
        assert (
            "Error: Specified config file not found: /nonexistent/config.toml"
            in captured.err
        )

    @pytest.mark.benchmark
    def test_invalid_toml_names_the_file_and_exits_2(
        self, mocker, capsys, monkeypatch, tmp_path
    ):
        """TOMLDecodeError has a line and column but no file name; the CLI
        may be reading any of four default locations, so it must add it."""
        mocker.patch("sys.stdin.isatty", return_value=False)
        mocker.patch("sys.stdin.read", return_value="feat: add x\n")
        cfg = tmp_path / "cchk.toml"
        cfg.write_text("[commit\nsubject_max_length = 50\n")
        monkeypatch.setattr("sys.argv", [CMD, "-m", "--config", str(cfg)])
        assert main() == 2
        err = capsys.readouterr().err
        assert err.startswith("Error: ")
        assert str(cfg) in err
        assert "line 1" in err

    # No benchmark mark: CodSpeed executes marked tests more than once against
    # the same tmp_path, and the mkdir below only works on a fresh one.
    def test_invalid_default_config_names_the_file_too(
        self, mocker, capsys, monkeypatch, tmp_path
    ):
        """Without --config the file was found by search; name which one."""
        mocker.patch("sys.stdin.isatty", return_value=False)
        mocker.patch("sys.stdin.read", return_value="feat: add x\n")
        monkeypatch.chdir(tmp_path)
        (tmp_path / ".github").mkdir()
        (tmp_path / ".github" / "commit-check.toml").write_text("= broken\n")
        monkeypatch.setattr("sys.argv", [CMD, "-m"])
        assert main() == 2
        found = os.path.join(".github", "commit-check.toml")
        assert f"{found}: " in capsys.readouterr().err


class TestCLIArgumentIntegration:
    """Test CLI argument integration with the new config merger."""

    @pytest.mark.benchmark
    def test_cli_subject_imperative_true(self, mocker, monkeypatch):
        """Test --subject-imperative=true rejects non-imperative commit."""
        mocker.patch("sys.stdin.isatty", return_value=False)
        mocker.patch("sys.stdin.read", return_value="feat: Added feature\n")
        mocker.patch("commit_check.engine.get_commit_info", return_value="test-user")

        monkeypatch.setattr(
            "sys.argv", ["commit-check", "--message", "--subject-imperative=true"]
        )
        result = main()
        assert result == 1  # Should fail due to non-imperative mood

    @pytest.mark.benchmark
    def test_cli_subject_imperative_false(self, mocker, monkeypatch):
        """Test --subject-imperative=false allows non-imperative commit."""
        mocker.patch("sys.stdin.isatty", return_value=False)
        mocker.patch("sys.stdin.read", return_value="feat: Added feature\n")

        monkeypatch.setattr(
            "sys.argv", ["commit-check", "--message", "--subject-imperative=false"]
        )
        result = main()
        assert result == 0  # Should pass

    @pytest.mark.benchmark
    def test_cli_subject_max_length(self, mocker, monkeypatch):
        """Test --subject-max-length limits commit subject."""
        mocker.patch("sys.stdin.isatty", return_value=False)
        mocker.patch(
            "sys.stdin.read",
            return_value="feat: This is a very long commit message that exceeds the limit\n",
        )
        mocker.patch("commit_check.engine.get_commit_info", return_value="test-user")

        monkeypatch.setattr(
            "sys.argv", ["commit-check", "--message", "--subject-max-length=30"]
        )
        result = main()
        assert result == 1  # Should fail due to length

    @pytest.mark.benchmark
    def test_cli_allow_commit_types(self, mocker, monkeypatch):
        """Test --allow-commit-types restricts commit types."""
        mocker.patch("sys.stdin.isatty", return_value=False)
        mocker.patch("sys.stdin.read", return_value="chore: do something\n")
        mocker.patch("commit_check.engine.get_commit_info", return_value="test-user")

        monkeypatch.setattr(
            "sys.argv", ["commit-check", "--message", "--allow-commit-types=feat,fix"]
        )
        result = main()
        assert result == 1  # Should fail because 'chore' is not in allowed types

    @pytest.mark.benchmark
    def test_cli_allow_merge_commits_false(self, mocker, monkeypatch):
        """Test --allow-merge-commits=false rejects merge commits."""
        mocker.patch("sys.stdin.isatty", return_value=False)
        mocker.patch(
            "sys.stdin.read", return_value="Merge branch 'feature' into main\n"
        )
        mocker.patch("commit_check.engine.get_commit_info", return_value="test-user")

        monkeypatch.setattr(
            "sys.argv", ["commit-check", "--message", "--allow-merge-commits=false"]
        )
        result = main()
        assert result == 1  # Should fail

    @pytest.mark.benchmark
    def test_cli_multiple_args_combined(self, mocker, monkeypatch):
        """Test multiple CLI arguments work together."""
        mocker.patch("sys.stdin.isatty", return_value=False)
        mocker.patch("sys.stdin.read", return_value="feat: Add feature\n")

        monkeypatch.setattr(
            "sys.argv",
            [
                "commit-check",
                "--message",
                "--subject-imperative=true",
                "--subject-max-length=100",
                "--allow-commit-types=feat,fix,docs",
            ],
        )
        result = main()
        assert result == 0  # Should pass all checks


class TestEnvironmentVariableIntegration:
    """Test environment variable integration with the new config merger."""

    @pytest.mark.benchmark
    def test_env_subject_imperative(self, mocker, monkeypatch):
        """Test CCHK_SUBJECT_IMPERATIVE environment variable."""
        monkeypatch.setenv("CCHK_SUBJECT_IMPERATIVE", "true")
        mocker.patch("sys.stdin.isatty", return_value=False)
        mocker.patch("sys.stdin.read", return_value="feat: Added feature\n")
        mocker.patch("commit_check.engine.get_commit_info", return_value="test-user")

        monkeypatch.setattr("sys.argv", ["commit-check", "--message"])
        result = main()
        assert result == 1  # Should fail due to non-imperative

    @pytest.mark.benchmark
    def test_env_subject_max_length(self, mocker, monkeypatch):
        """Test CCHK_SUBJECT_MAX_LENGTH environment variable."""
        monkeypatch.setenv("CCHK_SUBJECT_MAX_LENGTH", "30")
        mocker.patch("sys.stdin.isatty", return_value=False)
        mocker.patch(
            "sys.stdin.read",
            return_value="feat: This is a very long commit message\n",
        )
        mocker.patch("commit_check.engine.get_commit_info", return_value="test-user")

        monkeypatch.setattr("sys.argv", ["commit-check", "--message"])
        result = main()
        assert result == 1  # Should fail due to length

    @pytest.mark.benchmark
    def test_ai_check_alone_with_length_rules_off(self, mocker, monkeypatch):
        """Only the AI check runs when the length rules are set to 0.

        The setup a project uses to enforce its AI policy and nothing else:
        a long subject passes, an AI co-author still fails.
        """
        monkeypatch.setenv("CCHK_AI_ATTRIBUTION", "forbid")
        monkeypatch.setenv("CCHK_CONVENTIONAL_COMMITS", "false")
        monkeypatch.setenv("CCHK_SUBJECT_MAX_LENGTH", "0")
        monkeypatch.setenv("CCHK_SUBJECT_MIN_LENGTH", "0")
        mocker.patch("sys.stdin.isatty", return_value=False)
        mocker.patch("commit_check.engine.get_commit_info", return_value="test-user")
        monkeypatch.setattr("sys.argv", ["commit-check", "--message"])
        subject = "Update dependency org.example:some-long-artifact-name " * 3

        mocker.patch("sys.stdin.read", return_value=f"{subject}\n")
        assert main() == 0

        mocker.patch(
            "sys.stdin.read",
            return_value=f"{subject}\n\nCo-authored-by: Claude <noreply@anthropic.com>\n",
        )
        assert main() == 1

    @pytest.mark.benchmark
    def test_env_allow_commit_types(self, mocker, monkeypatch):
        """Test CCHK_ALLOW_COMMIT_TYPES environment variable."""
        monkeypatch.setenv("CCHK_ALLOW_COMMIT_TYPES", "feat,fix")
        mocker.patch("sys.stdin.isatty", return_value=False)
        mocker.patch("sys.stdin.read", return_value="chore: do something\n")
        mocker.patch("commit_check.engine.get_commit_info", return_value="test-user")

        monkeypatch.setattr("sys.argv", ["commit-check", "--message"])
        result = main()
        assert result == 1  # Should fail


class TestConfigPriority:
    """Test configuration priority: CLI > Env > TOML > Defaults."""

    @pytest.mark.benchmark
    def test_cli_overrides_env(self, mocker, monkeypatch):
        """Test that CLI arguments override environment variables."""
        # Set env var to true
        monkeypatch.setenv("CCHK_SUBJECT_IMPERATIVE", "true")
        mocker.patch("sys.stdin.isatty", return_value=False)
        mocker.patch("sys.stdin.read", return_value="feat: Added feature\n")

        # Override with CLI to false
        monkeypatch.setattr(
            "sys.argv", ["commit-check", "--message", "--subject-imperative=false"]
        )
        result = main()
        assert result == 0  # CLI wins, should pass

    @pytest.mark.benchmark
    def test_env_overrides_default(self, mocker, monkeypatch):
        """Test that environment variables override defaults."""
        # Default subject_max_length is 80
        monkeypatch.setenv("CCHK_SUBJECT_MAX_LENGTH", "30")
        mocker.patch("sys.stdin.isatty", return_value=False)
        mocker.patch(
            "sys.stdin.read",
            return_value="feat: This is a commit message that is longer than 30 chars\n",
        )
        mocker.patch("commit_check.engine.get_commit_info", return_value="test-user")

        monkeypatch.setattr("sys.argv", ["commit-check", "--message"])
        result = main()
        assert result == 1  # Env var wins, should fail


class TestPositionalArgumentFeature:
    """Test positional commit_msg_file argument for pre-commit compatibility."""

    @pytest.mark.benchmark
    def test_positional_arg_without_message_flag(self, monkeypatch):
        """Test using just the positional argument without --message flag."""
        with tempfile.NamedTemporaryFile(mode="w", delete=False) as f:
            f.write("feat: add positional argument support")
            f.close()

            try:
                # Use positional argument only (no --message flag)
                monkeypatch.setattr("sys.argv", ["commit-check", f.name])
                result = main()
                assert result == 0  # Should pass validation
            finally:
                os.unlink(f.name)

    @pytest.mark.benchmark
    def test_positional_arg_with_message_flag(self, monkeypatch):
        """Test using positional argument with --message flag."""
        with tempfile.NamedTemporaryFile(mode="w", delete=False) as f:
            f.write("fix: resolve bug in validation")
            f.close()

            try:
                # Use both positional argument and --message flag
                monkeypatch.setattr("sys.argv", ["commit-check", "--message", f.name])
                result = main()
                assert result == 0  # Should pass validation
            finally:
                os.unlink(f.name)

    @pytest.mark.benchmark
    def test_positional_arg_with_branch_flag(self, mocker, monkeypatch):
        """Test positional argument with other check flags (edge case)."""
        # Mock git command to return a valid branch name
        mocker.patch(
            "subprocess.run",
            return_value=type(
                "MockResult", (), {"stdout": "feature/test-branch", "returncode": 0}
            )(),
        )

        with tempfile.NamedTemporaryFile(mode="w", delete=False) as f:
            f.write("chore: update documentation")
            f.close()

            try:
                # Use positional argument with --branch flag
                monkeypatch.setattr("sys.argv", ["commit-check", "--branch", f.name])
                result = main()
                # Should validate both commit message and branch name
                assert result == 0  # Should pass both validations
            finally:
                os.unlink(f.name)

    @pytest.mark.benchmark
    def test_positional_arg_invalid_commit(self, mocker, monkeypatch):
        """Test that positional argument correctly rejects invalid commits."""
        # Mock git author to ensure it's not in any ignore list
        mocker.patch("commit_check.engine.get_commit_info", return_value="test-author")

        with tempfile.NamedTemporaryFile(mode="w", delete=False) as f:
            f.write("invalid commit message without type")
            f.close()

            try:
                # Use positional argument with invalid message
                monkeypatch.setattr("sys.argv", ["commit-check", f.name])
                result = main()
                assert result == 1  # Should fail validation
            finally:
                os.unlink(f.name)

    @pytest.mark.benchmark
    def test_positional_arg_nonexistent_file(self, mocker, capsys, monkeypatch):
        """A message file that is not there is a setup error, not HEAD's message.

        Falling back to git judged the last commit in its place, so a mistyped
        path, or a message's text passed where a path goes, passed silently.
        """
        get_commit_info = mocker.patch("commit_check.engine.get_commit_info")
        monkeypatch.setattr(
            "sys.argv", ["commit-check", "-m", "/nonexistent/commit_msg.txt"]
        )
        assert main() == 2
        get_commit_info.assert_not_called()
        err = capsys.readouterr().err
        assert "no commit message file at '/nonexistent/commit_msg.txt'" in err
        assert "commit-check -m" in err


class TestJsonFormat:
    """Tests for --format json machine-readable output."""

    @pytest.mark.benchmark
    def test_json_format_valid_message_returns_pass(
        self, mocker, capsys, monkeypatch, pinned_author
    ):
        """JSON output for a valid commit message has status=pass."""
        mocker.patch("sys.stdin.isatty", return_value=False)
        mocker.patch("sys.stdin.read", return_value="feat: add new feature\n")

        monkeypatch.setattr("sys.argv", [CMD, "-m", "--format", "json"])
        rc = main()

        out, _ = capsys.readouterr()
        data = json.loads(out)
        assert rc == 0
        assert data["status"] == "pass"
        assert isinstance(data["checks"], list)
        assert all("check" in c and "status" in c for c in data["checks"])

    @pytest.mark.benchmark
    def test_json_output_survives_an_unknown_env_var(
        self, mocker, capsys, monkeypatch, pinned_author
    ):
        """The unknown-variable notice goes to stderr, so stdout is still JSON."""
        mocker.patch("sys.stdin.isatty", return_value=False)
        mocker.patch("sys.stdin.read", return_value="feat: add new feature\n")
        monkeypatch.setenv("CCHK_SUBJECT_MAX_LENGHT", "3")

        monkeypatch.setattr("sys.argv", [CMD, "-m", "--format", "json"])
        rc = main()

        out, err = capsys.readouterr()
        data = json.loads(out)
        assert rc == 0
        assert data["status"] == "pass"
        assert "⚠ unknown setting CCHK_SUBJECT_MAX_LENGHT is ignored" in err

    @pytest.mark.benchmark
    def test_invalid_env_var_exits_2(
        self, mocker, capsys, monkeypatch, pinned_author, tmp_path
    ):
        """A value that cannot be parsed is a broken setup, as in the TOML file."""
        monkeypatch.chdir(tmp_path)
        mocker.patch("sys.stdin.isatty", return_value=False)
        mocker.patch("sys.stdin.read", return_value="feat: add new feature\n")
        monkeypatch.setenv("CCHK_SUBJECT_MAX_LENGTH", "abc")

        monkeypatch.setattr("sys.argv", [CMD, "-m"])
        assert main() == 2
        assert capsys.readouterr().err == (
            "Error: CCHK_SUBJECT_MAX_LENGTH: Cannot parse 'abc' as integer\n"
        )

    @pytest.mark.benchmark
    def test_json_format_pass_reports_checked_value(
        self, mocker, capsys, monkeypatch, pinned_author
    ):
        """JSON output reports the checked value even when the check passed."""
        mocker.patch("sys.stdin.isatty", return_value=False)
        mocker.patch("sys.stdin.read", return_value="feat: add new feature\n")

        monkeypatch.setattr("sys.argv", [CMD, "-m", "--format", "json"])
        main()

        out, _ = capsys.readouterr()
        data = json.loads(out)
        passed_with_value = [
            c for c in data["checks"] if c["status"] == "pass" and c["value"]
        ]
        assert passed_with_value
        assert all(c["value"] == "feat: add new feature" for c in passed_with_value)

    @pytest.mark.benchmark
    def test_json_format_invalid_message_returns_fail(
        self, mocker, capsys, monkeypatch
    ):
        """JSON output for an invalid commit message has status=fail."""
        mocker.patch("sys.stdin.isatty", return_value=False)
        mocker.patch("sys.stdin.read", return_value="invalid commit message\n")
        mocker.patch("commit_check.engine.get_commit_info", return_value="test-author")

        monkeypatch.setattr("sys.argv", [CMD, "-m", "--format", "json"])
        rc = main()

        out, _ = capsys.readouterr()
        data = json.loads(out)
        assert rc == 1
        assert data["status"] == "fail"
        failed = [c for c in data["checks"] if c["status"] == "fail"]
        assert len(failed) >= 1
        assert failed[0]["check"] == "message"
        assert "error" in failed[0] and failed[0]["error"]
        assert "suggest" in failed[0] and failed[0]["suggest"]

    @pytest.mark.benchmark
    def test_json_format_no_ascii_art_in_stdout(self, mocker, capsys, monkeypatch):
        """JSON mode must not include ASCII art / colour codes in stdout."""
        mocker.patch("sys.stdin.isatty", return_value=False)
        mocker.patch("sys.stdin.read", return_value="bad commit\n")
        mocker.patch("commit_check.engine.get_commit_info", return_value="test-author")

        monkeypatch.setattr("sys.argv", [CMD, "-m", "--format", "json"])
        main()

        out, _ = capsys.readouterr()
        # Must be valid JSON
        json.loads(out)
        # No ANSI codes or ASCII art strings in the JSON output
        assert "Commit rejected" not in out
        assert "\033[" not in out

    @pytest.mark.benchmark
    def test_json_format_from_file(self, capsys, monkeypatch, pinned_author):
        """JSON mode works when reading commit message from a file."""
        with tempfile.NamedTemporaryFile(mode="w", suffix=".txt", delete=False) as f:
            f.write("fix: resolve null pointer in auth module")
            tmp_path = f.name

        try:
            monkeypatch.setattr("sys.argv", [CMD, "-m", tmp_path, "--format", "json"])
            rc = main()
            out, _ = capsys.readouterr()
            data = json.loads(out)
            assert rc == 0
            assert data["status"] == "pass"
        finally:
            os.unlink(tmp_path)

    @pytest.mark.benchmark
    def test_json_format_exit_code_matches_status(
        self, mocker, capsys, monkeypatch, pinned_author
    ):
        """Exit code 1 when JSON status is fail, exit code 0 when pass."""
        # --- pass case ---
        mocker.patch("sys.stdin.isatty", return_value=False)
        mocker.patch("sys.stdin.read", return_value="chore: update dependencies\n")
        monkeypatch.setattr("sys.argv", [CMD, "-m", "--format", "json"])
        rc_pass = main()
        out, _ = capsys.readouterr()
        assert rc_pass == 0
        assert json.loads(out)["status"] == "pass"

        # --- fail case ---
        mocker.patch("sys.stdin.isatty", return_value=False)
        mocker.patch("sys.stdin.read", return_value="not a conventional commit\n")
        mocker.patch("commit_check.engine.get_commit_info", return_value="author")
        monkeypatch.setattr("sys.argv", [CMD, "-m", "--format", "json"])
        rc_fail = main()
        out, _ = capsys.readouterr()
        assert rc_fail == 1
        assert json.loads(out)["status"] == "fail"

    @pytest.mark.benchmark
    def test_json_format_skips_when_head_author_is_ignored(
        self, mocker, capsys, monkeypatch, tmp_path
    ):
        """An unconfigured identity falls back to HEAD's author, ignore list and all.

        The counterpart to ``pinned_author``: rather than let this behaviour
        stay ambient — where it silently decides other tests' verdicts — it is
        asserted here. With no ``user.name`` configured, as on a CI runner, the
        author of ``HEAD`` decides, so a bot's merge commit skips every check
        even though the message under test is a perfectly valid one.

        Exit code stays 0: a skip is not a failure.
        """
        mocker.patch("commit_check.engine.get_git_config_value", return_value="")
        mocker.patch(
            "commit_check.engine.get_commit_info", return_value="dependabot[bot]"
        )
        mocker.patch("sys.stdin.isatty", return_value=False)
        mocker.patch("sys.stdin.read", return_value="feat: add new feature\n")

        config = tmp_path / "cchk.toml"
        config.write_text('[commit]\nignore_authors = ["dependabot[bot]"]\n')
        monkeypatch.setattr(
            "sys.argv", [CMD, "-m", "--format", "json", "--config", str(config)]
        )
        rc = main()

        out, _ = capsys.readouterr()
        data = json.loads(out)
        assert rc == 0
        assert data["status"] == "skip"
        assert all(c["status"] == "skip" for c in data["checks"])


class TestNoticesInJson:
    """A setting that is not in force is in the JSON result, not only on stderr.

    Each case below used to print its line and return ``pass`` with nothing
    in the result to say a setting had been left out, so the Action's
    summary, an agent and any other reader of ``--format json`` saw a plain
    pass.
    """

    def _run(self, mocker, capsys, monkeypatch, tmp_path, toml, *argv):
        config = tmp_path / "cchk.toml"
        config.write_text(toml)
        monkeypatch.chdir(tmp_path)
        mocker.patch("sys.stdin.isatty", return_value=False)
        mocker.patch("sys.stdin.read", return_value="feat: add new feature\n")
        monkeypatch.setattr(
            "sys.argv", [CMD, "-m", "--format", "json", "--config", str(config), *argv]
        )
        rc = main()
        out, err = capsys.readouterr()
        return rc, json.loads(out), err

    def test_every_result_carries_notices(
        self, mocker, capsys, monkeypatch, pinned_author, tmp_path
    ):
        """An empty list when every setting is in force, as warnings is 0."""
        rc, data, err = self._run(
            mocker, capsys, monkeypatch, tmp_path, "[commit]\nsubject_max_length = 72\n"
        )
        assert rc == 0
        assert data["notices"] == []
        assert err == ""

    @pytest.mark.parametrize(
        ("toml", "notice"),
        [
            (
                "[commit]\nsubject_max_lenght = 10\n",
                {
                    "setting": "[commit] subject_max_lenght",
                    "message": (
                        "unknown setting [commit] subject_max_lenght is ignored; "
                        "did you mean subject_max_length?"
                    ),
                },
            ),
            (
                '[pull_request]\nai_declaration_checkbox = ["No AI tools were used"]\n',
                {
                    "setting": "[pull_request] ai_declaration_checkbox",
                    "message": (
                        "unknown setting [pull_request] ai_declaration_checkbox is "
                        "ignored; did you mean ai_declaration_checkboxes?"
                    ),
                },
            ),
            (
                'files = "x"\n',
                {
                    "setting": "[files]",
                    "message": (
                        "[files] must be a table, got 'x'; the file rules are disabled"
                    ),
                },
            ),
            (
                '[files]\nmax_size = "5M"\n',
                {
                    "setting": "[files] max_size",
                    "message": (
                        "[files] max_size = '5M' is not usable; "
                        "CC302 file-size is disabled"
                    ),
                },
            ),
        ],
        ids=[
            "unknown-key",
            "unknown-pull-request-key",
            "files-not-a-table",
            "max-size",
        ],
    )
    def test_a_setting_out_of_force_is_a_notice(
        self, mocker, capsys, monkeypatch, pinned_author, tmp_path, toml, notice
    ):
        rc, data, err = self._run(mocker, capsys, monkeypatch, tmp_path, toml)
        assert data["notices"] == [notice]
        # The verdict is the one it was: the setting is still left out.
        assert (rc, data["status"]) == (0, "pass")
        # And stderr still has the line, mark and all.
        assert err.splitlines()[0].endswith(notice["message"])

    def test_notices_follow_stderr_in_order(
        self, mocker, capsys, monkeypatch, pinned_author, tmp_path
    ):
        """One entry per line printed, in the same order, with the mark removed.

        The control on the instrument: every notice line on stderr has its
        entry, so a site that printed without collecting would show here.
        """
        monkeypatch.setenv("CCHK_SUBJECT_MAX_LENGHT", "10")
        rc, data, err = self._run(
            mocker,
            capsys,
            monkeypatch,
            tmp_path,
            'inherit_from = "missing-parent.toml"\n'
            "[commit]\nsubject_max_lenght = 10\n"
            '[files]\nmax_size = "lots"\n',
        )
        assert rc == 0
        assert [n["setting"] for n in data["notices"]] == [
            "inherit_from",
            "[commit] subject_max_lenght",
            "CCHK_SUBJECT_MAX_LENGHT",
            "[files] max_size",
        ]
        marks = ["⊘", "⚠", "⚠", "⊘"]
        assert err.splitlines() == [
            f"{mark} {n['message']}" for mark, n in zip(marks, data["notices"])
        ]
        assert data["notices"][0]["message"].startswith(
            'inherit_from "missing-parent.toml" could not be loaded: '
        )
        assert data["notices"][2]["message"] == (
            "unknown setting CCHK_SUBJECT_MAX_LENGHT is ignored; "
            "did you mean CCHK_SUBJECT_MAX_LENGTH?"
        )

    def test_a_nested_inherit_from_is_a_notice(
        self, mocker, capsys, monkeypatch, pinned_author, tmp_path
    ):
        (tmp_path / "parent.toml").write_text('inherit_from = "grandparent.toml"\n')
        _, data, _ = self._run(
            mocker, capsys, monkeypatch, tmp_path, 'inherit_from = "parent.toml"\n'
        )
        assert data["notices"] == [
            {
                "setting": "inherit_from",
                "message": (
                    'inherit_from "grandparent.toml" in the parent config '
                    '"parent.toml" is ignored: only one level of inherit_from '
                    "is followed"
                ),
            }
        ]

    def test_jira_is_still_not_checked(
        self, mocker, capsys, monkeypatch, pinned_author, tmp_path
    ):
        """[jira] is the GitHub App's; its keys are left alone, as before."""
        _, data, _ = self._run(
            mocker, capsys, monkeypatch, tmp_path, "[jira]\nanything = true\n"
        )
        assert data["notices"] == []

    def test_files_with_nothing_configured_is_a_notice_and_a_skip(
        self, capfd, monkeypatch, tmp_path
    ):
        """No check ran, so the run is a skip, not a pass; the exit code stays 0."""
        subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr("sys.argv", [CMD, "--files", "--format", "json"])
        assert main() == 0
        out, err = capfd.readouterr()
        data = json.loads(out)
        assert data["status"] == "skip"
        assert data["checks"] == []
        hint = (
            "--files requested but nothing is configured in the [files] or "
            "[agent] section"
        )
        assert data["notices"] == [{"setting": "--files", "message": hint}]
        assert f"⊘ {hint}" in err

    def test_branch_with_no_branch_rules_is_a_notice_and_a_skip(
        self, capsys, monkeypatch, tmp_path
    ):
        config = tmp_path / "cchk.toml"
        config.write_text("[branch]\nconventional_branch = false\n")
        monkeypatch.setattr(
            "sys.argv", [CMD, "--branch", "--format", "json", "--config", str(config)]
        )
        assert main() == 0
        data = json.loads(capsys.readouterr().out)
        assert data["status"] == "skip"
        assert data["notices"] == [
            {
                "setting": "--branch",
                "message": TestBranchUnconfigured.HINT.removeprefix("⊘ "),
            }
        ]


class TestNoBanner:
    """Tests for --no-banner flag."""

    @pytest.mark.benchmark
    def test_no_banner_suppresses_ascii_art(self, mocker, capsys, monkeypatch):
        """--no-banner must suppress the ASCII art / teddy bear header."""
        mocker.patch("sys.stdin.isatty", return_value=False)
        mocker.patch("sys.stdin.read", return_value="invalid commit message\n")
        mocker.patch("commit_check.engine.get_commit_info", return_value="test-author")

        monkeypatch.setattr("sys.argv", [CMD, "-m", "--no-banner"])
        rc = main()

        out, _ = capsys.readouterr()
        assert rc == 1
        assert "Commit rejected by Commit Check" not in out
        assert "(c).-.(c)" not in out
        # Error details should still appear
        assert " failed: " in out

    @pytest.mark.benchmark
    def test_no_banner_still_shows_error_details(self, mocker, capsys, monkeypatch):
        """--no-banner keeps error messages and suggestions."""
        mocker.patch("sys.stdin.isatty", return_value=False)
        mocker.patch("sys.stdin.read", return_value="invalid commit message\n")
        mocker.patch("commit_check.engine.get_commit_info", return_value="test-author")

        monkeypatch.setattr("sys.argv", [CMD, "-m", "--no-banner"])
        main()

        out, _ = capsys.readouterr()
        assert " failed: " in out
        assert "Suggest:" in out

    @pytest.mark.benchmark
    def test_no_banner_passes_valid_commit(self, mocker, monkeypatch):
        """--no-banner with a valid commit should still return 0."""
        mocker.patch("sys.stdin.isatty", return_value=False)
        mocker.patch("sys.stdin.read", return_value="feat: add new feature\n")

        monkeypatch.setattr("sys.argv", [CMD, "-m", "--no-banner"])
        assert main() == 0


class TestCompact:
    """Tests for --compact flag."""

    @pytest.mark.benchmark
    def test_compact_suppresses_ascii_art(self, mocker, capsys, monkeypatch):
        """--compact must not include ASCII art in output."""
        mocker.patch("sys.stdin.isatty", return_value=False)
        mocker.patch("sys.stdin.read", return_value="invalid commit message\n")
        mocker.patch("commit_check.engine.get_commit_info", return_value="test-author")

        monkeypatch.setattr("sys.argv", [CMD, "-m", "--compact"])
        rc = main()

        out, _ = capsys.readouterr()
        assert rc == 1
        assert "Commit rejected by Commit Check" not in out
        assert "(c).-.(c)" not in out

    @pytest.mark.benchmark
    def test_compact_shows_one_line_per_failure(self, mocker, capsys, monkeypatch):
        """--compact outputs one [FAIL] line per failing check."""
        mocker.patch("sys.stdin.isatty", return_value=False)
        mocker.patch("sys.stdin.read", return_value="invalid commit message\n")
        mocker.patch("commit_check.engine.get_commit_info", return_value="test-author")

        monkeypatch.setattr("sys.argv", [CMD, "-m", "--compact"])
        main()

        out, _ = capsys.readouterr()
        lines = [line for line in out.splitlines() if line.strip()]
        assert all(line.startswith("[FAIL]") for line in lines)
        assert len(lines) >= 1

    @pytest.mark.benchmark
    def test_compact_names_checks_the_way_the_default_output_does(
        self, mocker, capsys, monkeypatch
    ):
        """--compact prints the kebab-case name, not the config key.

        Both are text written for a person, so they have to agree. This
        assertion is the one the suite was missing: --compact shipped
        printing ``subject_imperative`` while the default output printed
        ``subject-imperative``, and nothing here noticed.
        """
        mocker.patch("sys.stdin.isatty", return_value=False)
        mocker.patch("sys.stdin.read", return_value="docs: revamped the profile\n")
        mocker.patch("commit_check.engine.get_commit_info", return_value="test-author")

        # A check whose name contains an underscore, so the two forms differ.
        monkeypatch.setattr(
            "sys.argv", [CMD, "-m", "--compact", "--subject-imperative=true"]
        )
        main()

        out, _ = capsys.readouterr()
        assert "CC003 subject-imperative:" in out, (
            f"--compact should print the display name: {out!r}"
        )
        assert "subject_imperative" not in out, (
            f"--compact printed the config key: {out!r}"
        )

    @pytest.mark.benchmark
    def test_compact_no_suggestions(self, mocker, capsys, monkeypatch):
        """--compact output must not include 'Suggest:' lines."""
        mocker.patch("sys.stdin.isatty", return_value=False)
        mocker.patch("sys.stdin.read", return_value="invalid commit message\n")
        mocker.patch("commit_check.engine.get_commit_info", return_value="test-author")

        monkeypatch.setattr("sys.argv", [CMD, "-m", "--compact"])
        main()

        out, _ = capsys.readouterr()
        assert "Suggest:" not in out

    @pytest.mark.benchmark
    def test_compact_passes_valid_commit(self, mocker, monkeypatch):
        """--compact with a valid commit should still return 0."""
        mocker.patch("sys.stdin.isatty", return_value=False)
        mocker.patch("sys.stdin.read", return_value="feat: add new feature\n")

        monkeypatch.setattr("sys.argv", [CMD, "-m", "--compact"])
        assert main() == 0


class TestNoForcePushFlag:
    """Tests for the --no-force-push CLI flag."""

    ZERO_SHA = "0000000000000000000000000000000000000000"

    @pytest.mark.benchmark
    def test_no_force_push_new_branch_passes(self, mocker, monkeypatch):
        """Push to a new remote branch (zero SHA) always passes."""
        push_info = (
            f"refs/heads/feature/new abc123 refs/heads/feature/new {self.ZERO_SHA}"
        )
        mocker.patch("sys.stdin.isatty", return_value=False)
        mocker.patch("sys.stdin.read", return_value=push_info)

        monkeypatch.setattr("sys.argv", [CMD, "--no-force-push"])
        assert main() == 0

    @pytest.mark.benchmark
    def test_no_force_push_fast_forward_passes(self, mocker, monkeypatch):
        """Fast-forward push (remote is ancestor of local) passes."""
        push_info = "refs/heads/main abc123 refs/heads/main def456"
        mocker.patch("sys.stdin.isatty", return_value=False)
        mocker.patch("sys.stdin.read", return_value=push_info)
        mocker.patch("commit_check.engine.git_merge_base", return_value=0)

        monkeypatch.setattr("sys.argv", [CMD, "--no-force-push"])
        assert main() == 0

    @pytest.mark.benchmark
    def test_no_force_push_force_push_fails(self, mocker, monkeypatch):
        """Force push (remote is not ancestor of local) fails."""
        push_info = "refs/heads/main abc123 refs/heads/main def456"
        mocker.patch("sys.stdin.isatty", return_value=False)
        mocker.patch("sys.stdin.read", return_value=push_info)
        mocker.patch("commit_check.engine.git_merge_base", return_value=1)

        monkeypatch.setattr("sys.argv", [CMD, "--no-force-push"])
        assert main() == 1

    @pytest.mark.benchmark
    def test_no_force_push_no_stdin_skips(self, mocker, monkeypatch, capfd):
        """When no stdin and no upstream are available, the check is skipped."""
        mocker.patch("sys.stdin.isatty", return_value=True)
        mocker.patch("commit_check.engine.get_upstream_branch", return_value="")

        monkeypatch.setattr("sys.argv", [CMD, "--no-force-push"])
        assert main() == 0
        # Exit 0 either way; the notice is what tells a skip from a pass.
        assert "⊘ skipped (not validated): no-force-push" in capfd.readouterr().err

    @pytest.mark.benchmark
    def test_no_force_push_no_stdin_uses_upstream_fallback(self, mocker, monkeypatch):
        """Without stdin, the CLI falls back to checking the current upstream."""
        mocker.patch("sys.stdin.isatty", return_value=True)
        mocker.patch(
            "commit_check.engine.get_upstream_branch", return_value="origin/main"
        )
        mocker.patch("commit_check.engine.git_merge_base", return_value=0)

        monkeypatch.setattr("sys.argv", [CMD, "--no-force-push"])
        assert main() == 0

    @pytest.mark.benchmark
    def test_no_force_push_no_stdin_blocks_non_fast_forward_upstream(
        self, mocker, monkeypatch
    ):
        """Without stdin, a non-fast-forward upstream relationship fails."""
        mocker.patch("sys.stdin.isatty", return_value=True)
        mocker.patch(
            "commit_check.engine.get_upstream_branch", return_value="origin/main"
        )
        mocker.patch("commit_check.engine.get_branch_name", return_value="main")
        mocker.patch("commit_check.engine.git_merge_base", return_value=1)

        monkeypatch.setattr("sys.argv", [CMD, "--no-force-push"])
        assert main() == 1

    @pytest.mark.benchmark
    def test_no_force_push_uses_pre_commit_env_before_upstream(
        self, mocker, monkeypatch
    ):
        """pre-commit pre-push metadata drives the check when stdin is unavailable."""
        mocker.patch("sys.stdin.isatty", return_value=True)
        # Only these PRE_COMMIT_* values; PATH stays so git can still be found.
        for name in list(os.environ):
            if name.startswith("PRE_COMMIT_"):
                monkeypatch.delenv(name)
        mocker.patch.dict(
            os.environ,
            {
                "PRE_COMMIT_LOCAL_BRANCH": FEATURE_TOPIC_BRANCH,
                "PRE_COMMIT_REMOTE_BRANCH": "main",
                "PRE_COMMIT_TO_REF": "local-sha",
                "PRE_COMMIT_FROM_REF": "remote-sha",
            },
        )
        mock_merge = mocker.patch("commit_check.engine.git_merge_base", return_value=1)
        mock_upstream = mocker.patch("commit_check.engine.get_upstream_branch")

        monkeypatch.setattr("sys.argv", [CMD, "--no-force-push"])
        assert main() == 1

        mock_merge.assert_called_once_with("remote-sha", "local-sha")
        mock_upstream.assert_not_called()

    @pytest.mark.benchmark
    def test_no_force_push_pre_commit_env_fetches_remote_sha(self, mocker, monkeypatch):
        """pre-commit metadata can resolve the remote tip when FROM_REF is absent."""
        mocker.patch("sys.stdin.isatty", return_value=True)
        mocker.patch.dict(
            os.environ,
            {
                "PRE_COMMIT_REMOTE_NAME": "upstream",
                "PRE_COMMIT_LOCAL_BRANCH": FEATURE_TOPIC_BRANCH,
                "PRE_COMMIT_REMOTE_BRANCH": "main",
                "PRE_COMMIT_TO_REF": "local-sha",
            },
            clear=True,
        )
        mock_run = mocker.patch(
            "subprocess.run",
            return_value=subprocess.CompletedProcess(
                args=[],
                returncode=0,
                stdout="remote-sha\trefs/heads/main\n",
                stderr="",
            ),
        )
        mock_merge = mocker.patch("commit_check.engine.git_merge_base", return_value=0)
        mocker.patch("commit_check.main.git_repository_error", return_value=None)

        monkeypatch.setattr("sys.argv", [CMD, "--no-force-push"])
        assert main() == 0

        mock_run.assert_called_once_with(
            ["git", "ls-remote", "--exit-code", "upstream", "refs/heads/main"],
            capture_output=True,
            check=False,
            encoding="utf-8",
        )
        mock_merge.assert_called_once_with("remote-sha", "local-sha")

    @pytest.mark.benchmark
    def test_build_pre_commit_push_input_normalizes_branch_names(self, mocker):
        """pre-commit branch names are converted to git pre-push ref rows."""
        mocker.patch.dict(
            os.environ,
            {
                "PRE_COMMIT_LOCAL_BRANCH": FEATURE_TOPIC_BRANCH,
                "PRE_COMMIT_REMOTE_BRANCH": "main",
                "PRE_COMMIT_TO_REF": "local-sha",
                "PRE_COMMIT_FROM_REF": "remote-sha",
            },
            clear=True,
        )

        assert (
            _build_pre_commit_push_input()
            == "refs/heads/feature/topic local-sha refs/heads/main remote-sha"
        )

    @pytest.mark.benchmark
    def test_build_pre_commit_push_input_prefers_remote_sha(self, mocker):
        """The real remote tip is preferred over pre-commit's FROM_REF range."""
        mocker.patch.dict(
            os.environ,
            {
                "PRE_COMMIT_REMOTE_NAME": "upstream",
                "PRE_COMMIT_LOCAL_BRANCH": FEATURE_TOPIC_BRANCH,
                "PRE_COMMIT_REMOTE_BRANCH": "main",
                "PRE_COMMIT_TO_REF": "local-sha",
                "PRE_COMMIT_FROM_REF": "range-base-sha",
            },
            clear=True,
        )
        mocker.patch(
            "subprocess.run",
            return_value=subprocess.CompletedProcess(
                args=[],
                returncode=0,
                stdout="remote-sha\trefs/heads/main\n",
                stderr="",
            ),
        )

        assert (
            _build_pre_commit_push_input()
            == "refs/heads/feature/topic local-sha refs/heads/main remote-sha"
        )

    def test_build_pre_commit_push_input_without_a_remote_tip_is_none(self, mocker):
        """No remote to ask and no FROM_REF leaves nothing to compare against."""
        mocker.patch.dict(
            os.environ,
            {
                "PRE_COMMIT_LOCAL_BRANCH": FEATURE_TOPIC_BRANCH,
                "PRE_COMMIT_REMOTE_BRANCH": "main",
                "PRE_COMMIT_TO_REF": "local-sha",
            },
            clear=True,
        )
        mock_run = mocker.patch("subprocess.run")

        assert _build_pre_commit_push_input() is None
        mock_run.assert_not_called()

    @pytest.mark.benchmark
    def test_no_force_push_flag_in_help(self, capfd, monkeypatch):
        """The --no-force-push flag appears in help output."""
        monkeypatch.setattr("sys.argv", [CMD, "--help"])
        with pytest.raises(SystemExit):
            main()
        out, _ = capfd.readouterr()
        assert "--no-force-push" in out
        assert "current branch against its upstream" in out


class TestReconfigureIO:
    """Tests for _reconfigure_io()."""

    @pytest.mark.benchmark
    def test_reconfigure_io_does_not_crash(self):
        """Calling _reconfigure_io() should never raise."""
        from commit_check.main import _reconfigure_io

        _reconfigure_io()  # no assert needed — just must not raise

    @pytest.mark.benchmark
    def test_reconfigure_io_sets_utf8_encoding(self, monkeypatch):
        """After _reconfigure_io(), stdout/stderr/stdin use UTF-8.

        On fresh streams: pytest's own stdin cannot be reconfigured and keeps
        the console encoding, CP1252 on Windows.
        """
        from commit_check.main import _reconfigure_io

        for name in ("stdout", "stderr", "stdin"):
            stream = io.TextIOWrapper(io.BytesIO(), encoding="cp1252")
            monkeypatch.setattr(sys, name, stream)
        _reconfigure_io()
        assert sys.stdout.encoding.upper() == "UTF-8"
        assert sys.stderr.encoding.upper() == "UTF-8"
        assert sys.stdin.encoding.upper() == "UTF-8"


class TestTagFlag:
    """Tests for the -t/--tag check type."""

    def test_tag_flag_in_help(self, capfd, monkeypatch):
        """The --tag flag and its option group appear in help output."""
        monkeypatch.setattr("sys.argv", [CMD, "--help"])
        with pytest.raises(SystemExit):
            main()
        out, _ = capfd.readouterr()
        assert "--tag" in out
        assert "--tag-regex" in out
        assert "tag(s) pointing at HEAD" in out

    def test_tag_in_requested_checks(self):
        """-t requests exactly the tag check."""
        from commit_check.main import _get_parser, _get_requested_checks

        args = _get_parser().parse_args(["-t"])
        assert _get_requested_checks(args) == {"tag"}

    def test_tag_combines_with_branch(self):
        """-b -t requests branch, merge_base and tag checks."""
        from commit_check.main import _get_parser, _get_requested_checks

        args = _get_parser().parse_args(["-b", "-t"])
        assert _get_requested_checks(args) == {"branch", "merge_base", "tag"}

    def test_tag_regex_reaches_config(self):
        """--tag-regex overrides the [tag] section pattern."""
        from commit_check.config_merger import ConfigMerger
        from commit_check.main import _get_parser

        args = _get_parser().parse_args(["-t", "--tag-regex", r"^rel-\d+$"])
        config = ConfigMerger.parse_cli_args(args)
        assert config["tag"]["regex"] == r"^rel-\d+$"


class TestFilesFlag:
    """Tests for the -f/--files check type."""

    def test_files_flag_in_help(self, capfd, monkeypatch):
        monkeypatch.setattr("sys.argv", [CMD, "--help"])
        with pytest.raises(SystemExit):
            main()
        out, _ = capfd.readouterr()
        assert "--files" in out
        assert "--files-max-size" in out
        assert "--files-prohibited-patterns" in out
        assert "--files-max-path-length" in out

    def test_files_in_requested_checks(self):
        from commit_check.main import _get_parser, _get_requested_checks

        args = _get_parser().parse_args(["-f"])
        assert _get_requested_checks(args) == {
            "file_size",
            "file_pattern",
            "path_length",
            "agent_mcp_auto_approve",
            "agent_api_endpoint",
            "agent_full_access",
            "agent_unrestricted_trigger",
        }

    def test_files_cli_options_reach_config(self):
        from commit_check.config_merger import ConfigMerger
        from commit_check.main import _get_parser

        args = _get_parser().parse_args(
            [
                "-f",
                "--files-max-size",
                "5MB",
                "--files-prohibited-patterns",
                "*.pem,.env",
                "--files-max-path-length",
                "200",
            ]
        )
        config = ConfigMerger.parse_cli_args(args)
        assert config["files"] == {
            "max_size": "5MB",
            "prohibited_patterns": ["*.pem", ".env"],
            "max_path_length": 200,
        }

    def test_files_unconfigured_prints_hint(self, capfd, monkeypatch, tmp_path):
        """--files with an empty [files] section says so instead of passing silently."""
        subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr("sys.argv", [CMD, "--files"])
        assert main() == 0
        _, err = capfd.readouterr()
        assert (
            "⊘ --files requested but nothing is configured in the [files] or "
            "[agent] section" in err
        )


class TestBranchUnconfigured:
    """--branch with every branch rule switched off says so, like --files does."""

    HINT = (
        "⊘ --branch requested but no branch rules are configured "
        "(conventional_branch = false and no require_rebase_target)"
    )

    def test_no_branch_rules_prints_hint_and_passes(self, capfd, monkeypatch, tmp_path):
        """Before, this run validated nothing and said nothing: in CI it was
        indistinguishable from a real pass."""
        cfg = tmp_path / "cchk.toml"
        cfg.write_text("[branch]\nconventional_branch = false\n")
        monkeypatch.setattr("sys.argv", [CMD, "--branch", "--config", str(cfg)])
        assert main() == 0
        out, err = capfd.readouterr()
        assert self.HINT in err
        assert out == ""

    def test_a_built_branch_rule_silences_the_hint(self, mocker, capfd, monkeypatch):
        mocker.patch(
            "subprocess.run",
            return_value=type(
                "MockResult", (), {"stdout": "feature/test-branch", "returncode": 0}
            )(),
        )
        monkeypatch.setattr("sys.argv", [CMD, "--branch"])
        assert main() == 0
        _, err = capfd.readouterr()
        assert "--branch requested" not in err


class TestBannerHeadline:
    """The banner's first line names what was rejected."""

    def test_bad_branch_is_a_branch_rejection(
        self, mocker, capsys, monkeypatch, tmp_path
    ):
        # A terminal on stdin, so the name comes from git and not from a pipe;
        # an explicit config, so the checkout's own cchk.toml (which turns
        # conventional branches off) does not decide the verdict.
        mocker.patch("sys.stdin.isatty", return_value=True)
        mocker.patch(
            "subprocess.run",
            return_value=type(
                "MockResult", (), {"stdout": "my_bad_branch", "returncode": 0}
            )(),
        )
        cfg = tmp_path / "cchk.toml"
        cfg.write_text("[branch]\nconventional_branch = true\n")
        monkeypatch.setattr("sys.argv", [CMD, "--branch", "--config", str(cfg)])
        assert main() == 1
        out, _ = capsys.readouterr()
        assert out.startswith("✖ Branch rejected by Commit Check")
        assert out.count("rejected") == 1
        assert "CC201 branch failed: my_bad_branch" in out

    def test_bad_message_is_a_commit_rejection(
        self, mocker, capsys, monkeypatch, pinned_author
    ):
        mocker.patch("sys.stdin.isatty", return_value=False)
        mocker.patch("sys.stdin.read", return_value="bad commit\n")
        monkeypatch.setattr("sys.argv", [CMD, "-m"])
        assert main() == 1
        out, _ = capsys.readouterr()
        assert out.startswith("✖ Commit rejected by Commit Check")
        assert out.count("rejected") == 1


class TestDynamicWordingInJson:
    """The measured or configured facts reach the JSON error/suggest fields."""

    def _run(self, mocker, monkeypatch, capsys, tmp_path, toml, message):
        cfg = tmp_path / "cchk.toml"
        cfg.write_text(toml)
        mocker.patch("sys.stdin.isatty", return_value=False)
        mocker.patch("sys.stdin.read", return_value=message)
        monkeypatch.setattr(
            "sys.argv", [CMD, "-m", "--config", str(cfg), "--format", "json"]
        )
        rc = main()
        data = json.loads(capsys.readouterr().out)
        assert rc == 1
        return {c["check"]: c for c in data["checks"] if c["status"] == "fail"}

    def test_custom_message_pattern_is_named(
        self, mocker, monkeypatch, capsys, tmp_path, pinned_author
    ):
        failed = self._run(
            mocker,
            monkeypatch,
            capsys,
            tmp_path,
            '[commit]\nmessage_pattern = "^JIRA-\\\\d+: .+"\n',
            "fix login bug\n",
        )
        assert failed["message"]["error"] == (
            r"The commit message does not match the required pattern: ^JIRA-\d+: .+"
        )
        assert failed["message"]["suggest"] == (
            r"Write the message so that it matches ^JIRA-\d+: .+ "
            "(set by message_pattern in the [commit] config)"
        )
        assert "Conventional Commits" not in failed["message"]["error"]

    def test_subject_length_is_measured(
        self, mocker, monkeypatch, capsys, tmp_path, pinned_author
    ):
        failed = self._run(
            mocker,
            monkeypatch,
            capsys,
            tmp_path,
            "[commit]\nsubject_max_length = 20\n",
            "feat: this subject is definitely longer than twenty characters\n",
        )
        assert failed["subject_max_length"]["error"] == (
            "Subject is 62 characters; it must be at most 20 characters"
        )
        assert failed["subject_max_length"]["suggest"] == (
            "Shorten the subject by 42 characters, to 20 or fewer"
        )

    def test_files_pre_commit_env_validates_pushed_sha(
        self, mocker, monkeypatch, tmp_path, capfd
    ):
        """Under the pre-commit framework --files checks the pushed sha, not HEAD."""
        git = lambda *a: subprocess.run(
            ["git", *a],
            cwd=tmp_path,
            capture_output=True,
            check=False,
            encoding="utf-8",
        )
        git("init", "-q")
        git("config", "user.name", "T")
        git("config", "user.email", "t@company.com")
        (tmp_path / "cchk.toml").write_text('[files]\nmax_size = "1KB"\n')
        git("add", "cchk.toml")
        git("commit", "-qm", "feat: config")
        (tmp_path / "big.bin").write_bytes(b"x" * 4096)
        git("add", "big.bin")
        git("commit", "-qm", "feat: big file")
        pushed = git("rev-parse", "HEAD").stdout.strip()
        git("rm", "-q", "big.bin")
        git("commit", "-qm", "chore: remove big file")

        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr("sys.argv", [CMD, "--files"])
        # The framework consumed git's stdin; only the environment remains.
        mocker.patch.object(StdinReader, "read_piped_input", return_value=None)
        monkeypatch.setenv("PRE_COMMIT_LOCAL_BRANCH", "refs/heads/topic")
        monkeypatch.setenv("PRE_COMMIT_REMOTE_BRANCH", "refs/heads/topic")
        monkeypatch.setenv("PRE_COMMIT_TO_REF", pushed)
        monkeypatch.setenv("PRE_COMMIT_FROM_REF", "a" * 40)
        monkeypatch.delenv("PRE_COMMIT_REMOTE_NAME", raising=False)
        monkeypatch.delenv("PRE_COMMIT_REMOTE_URL", raising=False)

        # HEAD only deletes the file, so a HEAD check would skip; failing
        # proves the pushed sha was validated.
        assert main() == 1
        out, _ = capfd.readouterr()
        assert "big.bin" in out


class TestPushChecksUnderPreCommit:
    """Push checks under the pre-commit framework, which consumes git's stdin.

    pre-commit passes on one ref of a push through its PRE_COMMIT_*
    variables: the first that carries commits the remote lacks.
    """

    @staticmethod
    def _repo(tmp_path):
        """A branch with a commit to push and a later one left behind."""

        def git(*a):
            return subprocess.run(
                ["git", *a],
                cwd=tmp_path,
                capture_output=True,
                check=False,
                encoding="utf-8",
            ).stdout.strip()

        git("init", "-q")
        git("config", "user.name", "T")
        git("config", "user.email", "t@company.com")
        git("commit", "-q", "--allow-empty", "-m", "feat: base")
        git("checkout", "-q", "-b", "feature/topic")
        base = git("rev-parse", "HEAD")
        git("commit", "-q", "--allow-empty", "-m", "feat: pushed")
        pushed = git("rev-parse", "HEAD")
        git("commit", "-q", "--allow-empty", "-m", "feat: not pushed")
        return git, base, pushed

    @staticmethod
    def _pre_commit_env(mocker, monkeypatch, ref, to_ref, from_ref):
        # The framework consumed git's stdin; only the environment remains.
        mocker.patch.object(StdinReader, "read_piped_input", return_value=None)
        monkeypatch.setenv("PRE_COMMIT_LOCAL_BRANCH", ref)
        monkeypatch.setenv("PRE_COMMIT_REMOTE_BRANCH", ref)
        monkeypatch.setenv("PRE_COMMIT_TO_REF", to_ref)
        monkeypatch.setenv("PRE_COMMIT_FROM_REF", from_ref)
        monkeypatch.delenv("PRE_COMMIT_REMOTE_NAME", raising=False)
        monkeypatch.delenv("PRE_COMMIT_REMOTE_URL", raising=False)

    def test_tag_on_a_branch_push_checks_the_pushed_commit(
        self, mocker, monkeypatch, tmp_path, capfd
    ):
        """``git push --follow-tags`` sends the tag after the branch, so
        pre-commit names only the branch. The tags on the commit it pushes
        are checked, not those on HEAD, which this push leaves behind."""
        git, base, pushed = self._repo(tmp_path)
        git("tag", "-a", "-m", "release", "release_1", pushed)
        git("tag", "v1.0.0")
        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr("sys.argv", [CMD, "--tag"])
        self._pre_commit_env(
            mocker, monkeypatch, "refs/heads/feature/topic", pushed, base
        )

        assert main() == 1
        out, _ = capfd.readouterr()
        assert "release_1" in out

    def test_tag_on_an_earlier_commit_of_a_branch_push_is_checked(
        self, mocker, monkeypatch, tmp_path, capfd
    ):
        """A release commit followed by another before the push still has
        its tag sent by ``git push --follow-tags``, so the tags on every
        commit the push carries are checked, not only the tip's."""
        git, base, tagged = self._repo(tmp_path)
        git("tag", "-a", "-m", "release", "release_1", tagged)
        tip = git("rev-parse", "HEAD")
        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr("sys.argv", [CMD, "--tag"])
        self._pre_commit_env(mocker, monkeypatch, "refs/heads/feature/topic", tip, base)

        assert main() == 1
        out, _ = capfd.readouterr()
        assert "release_1" in out

    def test_tag_on_a_tag_push_checks_the_pushed_tag(
        self, mocker, monkeypatch, tmp_path
    ):
        """A tag that carries commits the remote lacks is the ref pre-commit
        names, and it is the tag checked: not another tag on its commit, and
        not a tag on HEAD."""
        git, base, pushed = self._repo(tmp_path)
        git("tag", "v1.0.0", pushed)
        git("tag", "wip", pushed)
        git("tag", "wip_head")
        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr("sys.argv", [CMD, "--tag"])
        self._pre_commit_env(mocker, monkeypatch, "refs/tags/v1.0.0", pushed, base)

        assert main() == 0

    @pytest.mark.parametrize("push_flag", ["--tag", "--files"])
    def test_branch_beside_a_push_check_reads_git(
        self, mocker, monkeypatch, tmp_path, push_flag
    ):
        """The push line rebuilt for the push check is no branch name."""
        _git, base, pushed = self._repo(tmp_path)
        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr("sys.argv", [CMD, "--branch", push_flag])
        self._pre_commit_env(
            mocker, monkeypatch, "refs/heads/feature/topic", pushed, base
        )

        assert main() == 0


class TestWarnLevel:
    """``warn = [...]`` in the config reports a rule without failing the run."""

    def _config(self, tmp_path):
        cfg = tmp_path / "cchk.toml"
        cfg.write_text(
            'warn = ["subject_imperative"]\n\n[commit]\nsubject_imperative = true\n'
        )
        return str(cfg)

    def test_json_reports_the_warning_and_exits_zero(
        self, mocker, capsys, monkeypatch, tmp_path, pinned_author
    ):
        mocker.patch("sys.stdin.isatty", return_value=False)
        mocker.patch("sys.stdin.read", return_value="feat: added x\n")
        monkeypatch.setattr(
            "sys.argv",
            [CMD, "-m", "--format", "json", "--config", self._config(tmp_path)],
        )
        rc = main()
        data = json.loads(capsys.readouterr().out)
        assert rc == 0
        assert data["status"] == "pass"
        assert data["warnings"] == 1
        by_check = {c["check"]: c for c in data["checks"]}
        assert by_check["subject_imperative"]["status"] == "warn"
        assert by_check["subject_imperative"]["error"]

    def test_text_mode_exits_zero_with_a_notice(
        self, mocker, capsys, monkeypatch, tmp_path, pinned_author
    ):
        mocker.patch("sys.stdin.isatty", return_value=False)
        mocker.patch("sys.stdin.read", return_value="feat: added x\n")
        monkeypatch.setattr("sys.argv", [CMD, "-m", "--config", self._config(tmp_path)])
        rc = main()
        out, err = capsys.readouterr()
        assert rc == 0
        assert "subject-imperative warning: feat: added x" in out
        assert "Commit rejected" not in out
        assert "⚠ warnings (not enforced): subject-imperative" in err

    def test_unknown_warn_name_is_a_config_error(
        self, mocker, capsys, monkeypatch, tmp_path
    ):
        mocker.patch("sys.stdin.isatty", return_value=False)
        mocker.patch("sys.stdin.read", return_value="feat: add x\n")
        cfg = tmp_path / "cchk.toml"
        cfg.write_text('warn = ["branchh"]\n')
        monkeypatch.setattr("sys.argv", [CMD, "-m", "--config", str(cfg)])
        rc = main()
        assert rc == 2
        err = capsys.readouterr().err
        assert "unknown rule 'branchh'" in err
        # The merged config no longer knows the file; main() must add it.
        assert f"Error: {cfg}: warn names" in err


class TestInvalidUserRegexIsAConfigError:
    """#570 made exit code 2 mean "the policy is broken, nothing was judged".

    A pattern the user wrote that does not compile is exactly that, and used
    to come back as exit code 1 with a bare re.error text.
    """

    def test_message_pattern_names_the_setting_and_exits_two(
        self, mocker, capsys, monkeypatch, tmp_path
    ):
        mocker.patch("sys.stdin.isatty", return_value=False)
        mocker.patch("sys.stdin.read", return_value="feat: add x\n")
        cfg = tmp_path / "cchk.toml"
        cfg.write_text('[commit]\nmessage_pattern = "^(unclosed"\n')
        monkeypatch.setattr("sys.argv", [CMD, "-m", "--config", str(cfg)])
        rc = main()
        err = capsys.readouterr().err
        assert rc == 2
        assert "[commit] message_pattern is not a valid regex" in err
        assert "'^(unclosed'" in err
        assert "unterminated subpattern" in err

    def test_a_pattern_from_a_flag_does_not_blame_the_config_file(
        self, mocker, capsys, monkeypatch, tmp_path
    ):
        # The bad value came from the command line; naming the unrelated
        # file that is also present would send the reader to the wrong place.
        mocker.patch("sys.stdin.isatty", return_value=False)
        mocker.patch("sys.stdin.read", return_value="feat: add x\n")
        cfg = tmp_path / "cchk.toml"
        cfg.write_text("[commit]\nconventional_commits = true\n")
        monkeypatch.setattr(
            "sys.argv",
            [CMD, "--author-name", "--author-name-pattern", "[", "--config", str(cfg)],
        )
        rc = main()
        err = capsys.readouterr().err
        assert rc == 2
        assert "[commit] author_name_pattern is not a valid regex" in err
        assert str(cfg) not in err

    def test_tag_regex_from_a_flag_exits_two(self, capsys, monkeypatch, tmp_path):
        cfg = tmp_path / "cchk.toml"
        cfg.write_text("[commit]\nconventional_commits = true\n")
        monkeypatch.setattr(
            "sys.argv",
            [CMD, "--tag", "--tag-regex", "^(unclosed", "--config", str(cfg)],
        )
        rc = main()
        err = capsys.readouterr().err
        assert rc == 2
        assert "[tag] regex is not a valid regex" in err


class TestAiDisclosurePolicy:
    """``--ai-attribution disclose`` end to end: the three rules, and their settings."""

    CLAUDE = (
        "feat: add caching\n\nCo-Authored-By: Claude Opus 4.5 <noreply@anthropic.com>\n"
    )
    COPILOT = (
        "feat: add caching\n\n"
        "Co-authored-by: Copilot <175728472+Copilot@users.noreply.github.com>\n"
    )

    def _run_json(self, mocker, capsys, monkeypatch, message, *argv):
        mocker.patch("sys.stdin.isatty", return_value=False)
        mocker.patch("sys.stdin.read", return_value=message)
        monkeypatch.setattr("sys.argv", [CMD, "-m", "--format", "json", *argv])
        rc = main()
        data = json.loads(capsys.readouterr().out)
        return rc, {c["rule_id"]: c for c in data["checks"]}, data

    @pytest.mark.parametrize(
        ("message", "expected"),
        [("feat: add caching\n", 1), ("feat: add caching\n\nAssisted-by: none\n", 0)],
    )
    def test_require_asks_every_commit(
        self, mocker, capsys, monkeypatch, pinned_author, message, expected
    ):
        rc, by_id, _ = self._run_json(
            mocker, capsys, monkeypatch, message, "--ai-attribution", "require"
        )
        assert rc == expected
        assert by_id["CC014"]["status"] == ("fail" if expected else "pass")

    def test_a_vendor_co_author_line_fails_two_rules_with_one_fix(
        self, mocker, capsys, monkeypatch, pinned_author
    ):
        rc, by_id, data = self._run_json(
            mocker, capsys, monkeypatch, self.CLAUDE, "--ai-attribution", "disclose"
        )
        assert rc == 1
        assert data["status"] == "fail"
        assert "CC013" not in by_id
        fixed = "feat: add caching\n\nAssisted-by: Claude Opus 4.5"
        assert by_id["CC014"]["status"] == "fail"
        assert by_id["CC014"]["fix"] == fixed
        assert by_id["CC014"]["docs_url"] == "https://commit-check.com/rules/#cc014"
        assert by_id["CC015"]["status"] == "fail"
        assert by_id["CC015"]["fix"] == fixed
        assert by_id["CC016"]["status"] == "pass"

    def test_a_disclosed_commit_passes(
        self, mocker, capsys, monkeypatch, pinned_author
    ):
        rc, by_id, data = self._run_json(
            mocker,
            capsys,
            monkeypatch,
            "feat: add caching\n\nAssisted-by: LLM coccinelle sparse\n",
            "--ai-attribution",
            "disclose",
        )
        assert rc == 0
        assert data["status"] == "pass"
        assert {by_id[r]["status"] for r in ("CC014", "CC015", "CC016")} == {"pass"}

    def test_the_settings_reach_the_rules_from_the_environment(
        self, mocker, capsys, monkeypatch, pinned_author
    ):
        monkeypatch.setenv("CCHK_AI_ATTRIBUTION", "disclose")
        monkeypatch.setenv("CCHK_AI_DISCLOSURE_TRAILERS", "Assisted-by,Co-authored-by")
        rc, by_id, _ = self._run_json(mocker, capsys, monkeypatch, self.COPILOT)
        assert rc == 0
        assert by_id["CC014"]["status"] == "pass"

    def test_an_unknown_policy_in_the_config_names_the_setting_and_exits_two(
        self, mocker, capsys, monkeypatch, tmp_path
    ):
        mocker.patch("sys.stdin.isatty", return_value=False)
        mocker.patch("sys.stdin.read", return_value="feat: add x\n")
        cfg = tmp_path / "cchk.toml"
        cfg.write_text('[commit]\nai_attribution = "block"\n')
        monkeypatch.setattr("sys.argv", [CMD, "-m", "--config", str(cfg)])
        rc = main()
        err = capsys.readouterr().err
        assert rc == 2
        assert (
            "Error: [commit] ai_attribution must be one of ignore, forbid, "
            "disclose, require, got 'block'"
        ) in err
        # The setting has a flag and an env var, so the file is not blamed.
        assert str(cfg) not in err

    def test_a_bad_pattern_from_a_flag_exits_two(
        self, mocker, capsys, monkeypatch, pinned_author
    ):
        mocker.patch("sys.stdin.isatty", return_value=False)
        mocker.patch("sys.stdin.read", return_value="feat: add x\n")
        monkeypatch.setattr(
            "sys.argv",
            [
                CMD,
                "-m",
                "--ai-attribution",
                "disclose",
                "--ai-disclosure-pattern",
                "^(",
            ],
        )
        rc = main()
        err = capsys.readouterr().err
        assert rc == 2
        assert "Error: [commit] ai_disclosure_pattern is not a valid regex: '^('" in err


class TestWrongTypeSettingIsAConfigError:
    """A setting of the wrong type exits 2 and names the setting."""

    def test_numeric_message_pattern_exits_two(
        self, mocker, capsys, monkeypatch, tmp_path
    ):
        mocker.patch("sys.stdin.isatty", return_value=False)
        mocker.patch("sys.stdin.read", return_value="feat: add x\n")
        cfg = tmp_path / "cchk.toml"
        cfg.write_text("[commit]\nmessage_pattern = 5\n")
        monkeypatch.setattr("sys.argv", [CMD, "-m", "--config", str(cfg)])
        rc = main()
        err = capsys.readouterr().err
        assert rc == 2
        assert "Error: [commit] message_pattern must be a string, got 5" in err


class TestUnreadableRepository:
    """A check that reads git exits 2 when git cannot read the repository.

    Each check used to read the git failure as "nothing to check" and skip,
    so a CI job in a directory git refuses (not a repository, or "dubious
    ownership" in a container) exited 0 having checked nothing.
    """

    @pytest.fixture
    def outside_a_repository(self, tmp_path, monkeypatch, mocker):
        monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.parent))
        monkeypatch.chdir(tmp_path)
        mocker.patch("sys.stdin.isatty", return_value=True)
        return tmp_path

    @pytest.mark.parametrize(
        "flags",
        [
            ["-m"],
            ["-b"],
            ["-n"],
            ["-e"],
            ["-t"],
            ["-f", "--files-max-size=1MB"],
            ["--no-force-push"],
            ["--rev", "HEAD", "-m"],
            ["--pr-files", "main...HEAD"],
        ],
    )
    def test_a_check_that_reads_git_exits_two(
        self, outside_a_repository, capsys, monkeypatch, flags
    ):
        monkeypatch.setattr("sys.argv", [CMD, *flags])
        assert main() == 2
        err = capsys.readouterr().err
        assert "Error: git cannot read a repository here" in err
        assert "not a git repository" in err

    def test_git_reason_is_printed_as_given(self, mocker, capsys, monkeypatch):
        reason = "fatal: detected dubious ownership in repository at '/src'"
        mocker.patch("commit_check.main.git_repository_error", return_value=reason)
        mocker.patch("sys.stdin.isatty", return_value=True)
        monkeypatch.setattr("sys.argv", [CMD, "-b"])
        assert main() == 2
        assert reason in capsys.readouterr().err

    def test_a_message_file_needs_no_repository(
        self, outside_a_repository, monkeypatch, pinned_author
    ):
        msg = outside_a_repository / "msg.txt"
        msg.write_text("feat: add x\n")
        monkeypatch.setattr("sys.argv", [CMD, str(msg)])
        assert main() == 0

    def test_a_piped_branch_name_needs_no_repository(
        self, outside_a_repository, mocker, monkeypatch
    ):
        mocker.patch("sys.stdin.isatty", return_value=False)
        mocker.patch("sys.stdin.read", return_value="bad_branch\n")
        monkeypatch.setattr(
            "sys.argv", [CMD, "-b", "--conventional-branch=true", "--compact"]
        )
        assert main() == 1

    def test_beside_a_piped_message_the_branch_still_reads_git(
        self, outside_a_repository, mocker, monkeypatch
    ):
        mocker.patch("sys.stdin.isatty", return_value=False)
        mocker.patch("sys.stdin.read", return_value="feat: add x\n")
        monkeypatch.setattr("sys.argv", [CMD, "-m", "-b"])
        assert main() == 2


class TestLastResortErrorIsNeverBlank:
    """An exception with no text is reported by its type, not as "Error: "."""

    @pytest.mark.parametrize(
        ("exc", "expected"),
        [
            (MemoryError(), "Error: MemoryError\n"),
            (RuntimeError("boom"), "Error: boom\n"),
        ],
    )
    def test_the_message_or_the_type_is_printed(
        self, mocker, capsys, monkeypatch, tmp_path, exc, expected
    ):
        monkeypatch.chdir(tmp_path)
        mocker.patch("sys.stdin.isatty", return_value=False)
        mocker.patch("sys.stdin.read", return_value="feat: add x\n")
        mocker.patch("commit_check.main.RuleBuilder.build_all_rules", side_effect=exc)
        monkeypatch.setattr("sys.argv", [CMD, "-m", "--no-banner"])
        assert main() == 1
        assert capsys.readouterr().err == expected


class TestPrBody:
    """``--pr-body``: every rule a pull or merge request description can meet."""

    @staticmethod
    def _config(tmp_path, extra=""):
        config = tmp_path / "cchk.toml"
        config.write_text(
            '[commit]\nai_attribution = "forbid"\n\n'
            "[pull_request]\n"
            'ai_declaration_checkboxes = ["No AI tools were used", "AI tools were used"]\n'
            "require_issue_reference = true\n" + extra
        )
        return str(config)

    def _run_json(self, mocker, capsys, monkeypatch, text, *argv):
        mocker.patch("sys.stdin.isatty", return_value=False)
        mocker.patch("sys.stdin.read", return_value=text)
        monkeypatch.setattr("sys.argv", [CMD, "--format", "json", *argv])
        rc = main()
        return rc, json.loads(capsys.readouterr().out)

    def test_the_ai_rules_and_the_pull_request_rules_run(
        self, mocker, capsys, monkeypatch, pinned_author, tmp_path
    ):
        rc, data = self._run_json(
            mocker,
            capsys,
            monkeypatch,
            "Adds a parser. Fixes #12\n\n- [x] No AI tools were used\n",
            "--pr-body",
            "--config",
            self._config(tmp_path),
        )
        assert rc == 0
        assert sorted(c["rule_id"] for c in data["checks"]) == [
            "CC013",
            "CC501",
            "CC502",
        ]

    @pytest.mark.parametrize("flag", ["--pr-body", "--ai-attribution-only"])
    def test_ai_attribution_ignore_leaves_the_declaration_out(
        self, mocker, capsys, monkeypatch, pinned_author, tmp_path, flag
    ):
        """The AI switch off in commit-check-ci, the Action and the App."""
        rc, data = self._run_json(
            mocker,
            capsys,
            monkeypatch,
            "Adds a parser. Fixes #12\n",
            flag,
            "--ai-attribution",
            "ignore",
            "--config",
            self._config(tmp_path),
        )
        assert rc == 0
        assert "CC501" not in [c["rule_id"] for c in data["checks"]]

    def test_ai_attribution_ignore_in_the_config_keeps_the_declaration(
        self, mocker, capsys, monkeypatch, pinned_author, tmp_path
    ):
        """Only the flag leaves it out: "ignore" is the config's default."""
        config = tmp_path / "cchk.toml"
        config.write_text(
            '[commit]\nai_attribution = "ignore"\n\n[pull_request]\n'
            'ai_declaration_checkboxes = ["No AI tools were used", "AI tools were used"]\n'
        )
        rc, data = self._run_json(
            mocker,
            capsys,
            monkeypatch,
            "Adds a parser.\n",
            "--pr-body",
            "--config",
            str(config),
        )
        assert rc == 1
        assert [c["rule_id"] for c in data["checks"]] == ["CC501"]

    def test_a_description_without_an_issue_fails(
        self, mocker, capsys, monkeypatch, pinned_author, tmp_path
    ):
        rc, data = self._run_json(
            mocker,
            capsys,
            monkeypatch,
            "Adds a parser.\n\n- [x] No AI tools were used\n",
            "--pr-body",
            "--config",
            self._config(tmp_path),
        )
        assert rc == 1
        assert [c["rule_id"] for c in data["checks"] if c["status"] == "fail"] == [
            "CC502"
        ]

    def test_a_first_line_indented_as_code_keeps_its_indent(
        self, mocker, capsys, monkeypatch, pinned_author, tmp_path
    ):
        """Piped text is not stripped, so the indent still makes it code."""
        config = tmp_path / "cchk.toml"
        config.write_text("[pull_request]\ndescription_min_length = 1\n")
        rc, data = self._run_json(
            mocker,
            capsys,
            monkeypatch,
            "    # explanation\n",
            "--pr-body",
            "--config",
            str(config),
        )
        assert rc == 0
        assert [(c["rule_id"], c["status"]) for c in data["checks"]] == [
            ("CC503", "pass")
        ]

    @pytest.mark.parametrize("piped", ["", "\n"])
    def test_an_empty_description_names_no_issue(
        self, mocker, capsys, monkeypatch, pinned_author, tmp_path, piped
    ):
        """It is not read from HEAD, whose message may name one."""
        head = mocker.patch(
            "commit_check.engine.get_commit_info", return_value="fix: x (#3)"
        )
        rc, data = self._run_json(
            mocker,
            capsys,
            monkeypatch,
            piped,
            "--pr-body",
            "--config",
            self._config(tmp_path),
        )
        assert rc == 1
        assert "CC502" in [
            c["rule_id"] for c in data["checks"] if c["status"] == "fail"
        ]
        head.assert_not_called()

    def test_ai_attribution_only_leaves_the_issue_reference_out(
        self, mocker, capsys, monkeypatch, pinned_author, tmp_path
    ):
        """--ai-attribution-only keeps the rules it shipped with."""
        rc, data = self._run_json(
            mocker,
            capsys,
            monkeypatch,
            "Adds a parser.\n\n- [x] No AI tools were used\n",
            "--ai-attribution-only",
            "--config",
            self._config(tmp_path),
        )
        assert rc == 0
        assert "CC502" not in [c["rule_id"] for c in data["checks"]]

    def test_a_commit_is_not_asked_for_an_issue(
        self, mocker, capsys, monkeypatch, pinned_author, tmp_path
    ):
        rc, data = self._run_json(
            mocker,
            capsys,
            monkeypatch,
            "feat: add a parser\n",
            "--message",
            "--config",
            self._config(tmp_path),
        )
        assert rc == 0
        assert "CC502" not in [c["rule_id"] for c in data["checks"]]

    @pytest.mark.parametrize(
        "argv",
        [
            ["--pr-body", "--pr-title"],
            ["--pr-body", "--rev", "HEAD"],
            ["--pr-body", "msg.txt"],
        ],
    )
    def test_it_names_its_own_text(self, monkeypatch, capsys, argv):
        monkeypatch.setattr("sys.argv", [CMD, *argv])
        with pytest.raises(SystemExit) as exc:
            main()
        assert exc.value.code == 2
        assert "--pr-" in capsys.readouterr().err


class TestAiAttributionOnly:
    """``--ai-attribution-only``: the AI rules on text that is not a commit message."""

    BODY = (
        "This adds a parser.\n\n"
        "🤖 Generated with [Claude Code](https://claude.com/claude-code)\n"
    )

    def _run_json(self, mocker, capsys, monkeypatch, message, *argv):
        mocker.patch("sys.stdin.isatty", return_value=False)
        mocker.patch("sys.stdin.read", return_value=message)
        monkeypatch.setattr("sys.argv", [CMD, "--format", "json", *argv])
        rc = main()
        return rc, json.loads(capsys.readouterr().out)

    def test_only_the_ai_rules_run(self, mocker, capsys, monkeypatch, pinned_author):
        """A description is not held to the commit-message format."""
        rc, data = self._run_json(
            mocker,
            capsys,
            monkeypatch,
            self.BODY,
            "--ai-attribution-only",
            "--ai-attribution",
            "forbid",
        )
        assert rc == 1
        assert [(c["rule_id"], c["status"]) for c in data["checks"]] == [
            ("CC013", "fail")
        ]
        # Not a commit, so the advice does not say to re-commit.
        assert data["checks"][0]["suggest"] == (
            "This project does not accept AI attribution. Remove the AI lines."
        )
        assert data["checks"][0]["fix"] == "This adds a parser."
        assert data["ai_tools"] == ["Claude Code"]

    def test_under_disclose_the_three_rules_run(
        self, mocker, capsys, monkeypatch, pinned_author
    ):
        rc, data = self._run_json(
            mocker,
            capsys,
            monkeypatch,
            "This adds a parser.\n\nAssisted-by: Claude Code\n",
            "--ai-attribution-only",
            "--ai-attribution",
            "disclose",
        )
        assert rc == 0
        assert sorted(c["rule_id"] for c in data["checks"]) == [
            "CC014",
            "CC015",
            "CC016",
        ]

    def test_ignore_runs_nothing_but_still_names_the_tools(
        self, mocker, capsys, monkeypatch, pinned_author
    ):
        """Label-only: no verdict, so a skip, but the tools are reported."""
        rc, data = self._run_json(
            mocker, capsys, monkeypatch, self.BODY, "--ai-attribution-only"
        )
        assert rc == 0
        assert data["status"] == "skip"
        assert data["checks"] == []
        assert data["ai_tools"] == ["Claude Code"]

    def test_the_author_is_not_judged(self, mocker, capsys, monkeypatch):
        """A description has no commit author, so an AI identity does not count."""
        mocker.patch(
            "commit_check.engine.get_pending_author_identity",
            return_value=("google-labs-jules[bot]", ""),
        )
        rc, data = self._run_json(
            mocker,
            capsys,
            monkeypatch,
            "This adds a parser.\n",
            "--ai-attribution-only",
            "--ai-attribution",
            "forbid",
        )
        assert rc == 0
        assert data["ai_tools"] == []

    @pytest.mark.parametrize("piped", ["", "\n", "  \n\n"])
    def test_an_empty_description_is_not_read_from_head(
        self, mocker, capsys, monkeypatch, pinned_author, piped
    ):
        """A pull request with no description has nothing to judge.

        Falling back to the last commit, as ``--message`` does, would judge
        that commit's trailers in the description's place.
        """
        head = mocker.patch(
            "commit_check.engine.get_commit_info",
            return_value="Co-authored-by: Claude <noreply@anthropic.com>",
        )
        rc, data = self._run_json(
            mocker,
            capsys,
            monkeypatch,
            piped,
            "--ai-attribution-only",
            "--ai-attribution",
            "forbid",
        )
        assert rc == 0
        assert data["status"] == "pass"
        assert data["ai_tools"] == []
        head.assert_not_called()

    @staticmethod
    def _declaration_config(tmp_path):
        config = tmp_path / "cchk.toml"
        config.write_text(
            "[pull_request]\n"
            'ai_declaration_checkboxes = ["No AI tools were used", "AI tools were used"]\n'
        )
        return str(config)

    def test_the_ai_declaration_runs_on_a_description(
        self, mocker, capsys, monkeypatch, pinned_author, tmp_path
    ):
        """CC501 joins the AI rules for a description once its boxes are named."""
        config = self._declaration_config(tmp_path)
        rc, data = self._run_json(
            mocker,
            capsys,
            monkeypatch,
            "Adds a parser.\n\n- [x] No AI tools were used\n- [ ] AI tools were used\n",
            "--ai-attribution-only",
            "--config",
            config,
        )
        assert rc == 0
        assert [(c["rule_id"], c["status"]) for c in data["checks"]] == [
            ("CC501", "pass")
        ]

        rc, data = self._run_json(
            mocker, capsys, monkeypatch, "", "--ai-attribution-only", "--config", config
        )
        assert rc == 1
        assert data["checks"][0]["error"] == (
            "The pull request description has no AI declaration"
        )

    def test_the_ai_declaration_is_not_asked_of_a_commit(
        self, mocker, capsys, monkeypatch, pinned_author, tmp_path
    ):
        """A commit message has no template boxes, so --message never runs CC501."""
        rc, data = self._run_json(
            mocker,
            capsys,
            monkeypatch,
            "feat: add a parser\n",
            "--message",
            "--config",
            self._declaration_config(tmp_path),
        )
        assert rc == 0
        assert "CC501" not in [c["rule_id"] for c in data["checks"]]

    def test_the_old_name_still_works(self, mocker, capsys, monkeypatch, pinned_author):
        """``--ai-only``, the name it shipped with in 2.20.1, is a hidden alias."""
        rc, data = self._run_json(
            mocker,
            capsys,
            monkeypatch,
            self.BODY,
            "--ai-only",
            "--ai-attribution",
            "forbid",
        )
        assert rc == 1
        assert [c["rule_id"] for c in data["checks"]] == ["CC013"]

    def test_the_old_name_is_not_in_the_help(self, capsys, monkeypatch):
        monkeypatch.setattr("sys.argv", [CMD, "--help"])
        with pytest.raises(SystemExit):
            main()
        out = capsys.readouterr().out
        assert "--ai-attribution-only" in out
        assert "--ai-only" not in out


class TestPrTitle:
    """``--pr-title``: the message rules a one-line pull request title can meet."""

    def _run_json(self, mocker, capsys, monkeypatch, title, *argv):
        mocker.patch("sys.stdin.isatty", return_value=False)
        mocker.patch("sys.stdin.read", return_value=title)
        monkeypatch.setattr("sys.argv", [CMD, "--format", "json", *argv])
        rc = main()
        return rc, json.loads(capsys.readouterr().out)

    @staticmethod
    def _strict_config(tmp_path):
        config = tmp_path / "cchk.toml"
        config.write_text(
            "[commit]\n"
            "require_body = true\n"
            "require_signed_off_by = true\n"
            'ai_attribution = "forbid"\n'
        )
        return str(config)

    def test_the_commit_only_rules_do_not_run(
        self, mocker, capsys, monkeypatch, tmp_path
    ):
        """A title has no body, no sign-off and no author of its own.

        In a CI job git has no identity configured, so the author of a piped
        message falls back to HEAD's: an AI agent's commit there must not fail
        the title (CC017), nor may the body and sign-off rules (CC011, CC012).
        """
        mocker.patch(
            "commit_check.engine.get_pending_author_identity",
            return_value=("Claude", "noreply@anthropic.com"),
        )
        rc, data = self._run_json(
            mocker,
            capsys,
            monkeypatch,
            "feat: add a login form\n",
            "--pr-title",
            "--config",
            self._strict_config(tmp_path),
        )
        assert rc == 0
        ran = {c["rule_id"] for c in data["checks"]}
        assert "CC001" in ran
        assert ran.isdisjoint({"CC011", "CC012", "CC017"})
        assert data["ai_tools"] == []

    def test_the_same_title_as_a_message_fails_those_rules(
        self, mocker, capsys, monkeypatch, tmp_path
    ):
        """The contrast: piped to --message, the title is held to them."""
        mocker.patch(
            "commit_check.engine.get_pending_author_identity",
            return_value=("Claude", "noreply@anthropic.com"),
        )
        rc, data = self._run_json(
            mocker,
            capsys,
            monkeypatch,
            "feat: add a login form\n",
            "--message",
            "--config",
            self._strict_config(tmp_path),
        )
        assert rc == 1
        failed = {c["rule_id"] for c in data["checks"] if c["status"] == "fail"}
        assert {"CC011", "CC012", "CC017"} <= failed

    def test_a_title_off_the_format_fails(
        self, mocker, capsys, monkeypatch, pinned_author
    ):
        rc, data = self._run_json(
            mocker, capsys, monkeypatch, "Added a login form\n", "--pr-title"
        )
        assert rc == 1
        failed = [c["rule_id"] for c in data["checks"] if c["status"] == "fail"]
        assert "CC001" in failed

    @pytest.mark.parametrize(
        ("flag", "text"),
        [
            ("--pr-title", "Added a login form\n"),
            (
                "--ai-attribution-only",
                "🤖 Generated with [Claude Code](https://claude.com/claude-code)\n",
            ),
        ],
    )
    def test_the_header_does_not_call_the_text_a_commit(
        self, mocker, capsys, monkeypatch, pinned_author, flag, text
    ):
        """A pull request title or description is no commit to go looking for."""
        mocker.patch("sys.stdin.isatty", return_value=False)
        mocker.patch("sys.stdin.read", return_value=text)
        argv = [CMD, flag, "--ai-attribution", "forbid"]
        monkeypatch.setattr("sys.argv", argv)
        assert main() == 1
        out = capsys.readouterr().out
        assert out.startswith("✖ Rejected by Commit Check · ")
        assert "Commit rejected" not in out

    def test_ai_attribution_in_a_title_fails_without_recommit_advice(
        self, mocker, capsys, monkeypatch, pinned_author
    ):
        rc, data = self._run_json(
            mocker,
            capsys,
            monkeypatch,
            "feat: add a parser 🤖 Generated with [Claude Code](https://claude.com/claude-code)\n",
            "--pr-title",
            "--ai-attribution",
            "forbid",
        )
        assert rc == 1
        (failure,) = [c for c in data["checks"] if c["rule_id"] == "CC013"]
        assert failure["status"] == "fail"
        assert failure["suggest"] == (
            "This project does not accept AI attribution. Remove the AI lines."
        )
        assert data["ai_tools"] == ["Claude Code"]

    def test_an_empty_title_is_not_read_from_head(
        self, mocker, capsys, monkeypatch, pinned_author, tmp_path
    ):
        config = tmp_path / "cchk.toml"
        config.write_text("[commit]\nallow_empty_commits = false\n")
        head = mocker.patch(
            "commit_check.engine.get_commit_info", return_value="feat: add x"
        )
        rc, data = self._run_json(
            mocker, capsys, monkeypatch, "", "--pr-title", "--config", str(config)
        )
        assert rc == 1
        assert data["checks"][0]["value"] == ""
        head.assert_not_called()

    @pytest.mark.parametrize(
        "other", [["--rev", "HEAD"], ["--ai-attribution-only"], ["msg.txt"]]
    )
    def test_it_names_its_own_text(self, capsys, monkeypatch, other):
        """Each of these names a different text to check, so they are refused."""
        monkeypatch.setattr("sys.argv", [CMD, "--pr-title", *other])
        with pytest.raises(SystemExit) as exc:
            main()
        assert exc.value.code == 2
        assert "--pr-title checks a title piped on stdin" in capsys.readouterr().err


class TestAiToolsInJson:
    """``ai_tools`` names the AI tools of a checked message, whatever the policy."""

    def _run_json(self, mocker, capsys, monkeypatch, message, *argv):
        mocker.patch("sys.stdin.isatty", return_value=False)
        mocker.patch("sys.stdin.read", return_value=message)
        monkeypatch.setattr("sys.argv", [CMD, "--format", "json", *argv])
        main()
        return json.loads(capsys.readouterr().out)

    def test_a_clean_message_names_none(
        self, mocker, capsys, monkeypatch, pinned_author
    ):
        data = self._run_json(mocker, capsys, monkeypatch, "feat: add a parser\n", "-m")
        assert data["ai_tools"] == []

    def test_message_and_author_are_both_read(self, mocker, capsys, monkeypatch):
        mocker.patch(
            "commit_check.engine.get_pending_author_identity",
            return_value=("google-labs-jules[bot]", ""),
        )
        data = self._run_json(
            mocker,
            capsys,
            monkeypatch,
            "feat: add a parser\n\nCo-authored-by: Claude <noreply@anthropic.com>\n",
            "-m",
        )
        assert data["ai_tools"] == ["Claude Code", "Jules"]

    def test_absent_when_no_message_is_checked(
        self, mocker, capsys, monkeypatch, pinned_author
    ):
        mocker.patch("commit_check.engine.get_branch_name", return_value="feature/x")
        data = self._run_json(mocker, capsys, monkeypatch, "", "-b")
        assert "ai_tools" not in data


class TestFixedMessageInJson:
    """``fixed_message``: one text that passes, when every failure has a fix.

    Each check's own ``fix`` repairs only what that check found, so a message
    that breaks two rules has none that would pass.
    """

    CLAUDE = "Co-authored-by: Claude <noreply@anthropic.com>"

    @pytest.fixture
    def run(self, mocker, capsys, monkeypatch, pinned_author, tmp_path):
        subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
        monkeypatch.chdir(tmp_path)

        def _run(text, *argv):
            mocker.patch("sys.stdin.isatty", return_value=False)
            mocker.patch("sys.stdin.read", return_value=text)
            monkeypatch.setattr("sys.argv", [CMD, "--format", "json", *argv])
            return main(), json.loads(capsys.readouterr().out)

        return _run

    def test_it_corrects_every_failure_and_passes(self, run):
        flags = ("-m", "--ai-attribution=forbid")
        rc, data = run(f"Fix: add x\n\nWhy.\n\n{self.CLAUDE}\n", *flags)
        assert rc == 1
        assert data["fixed_message"] == "fix: add x\n\nWhy."
        assert data["fixed_message"] not in [c["fix"] for c in data["checks"]]
        assert run(data["fixed_message"], *flags)[0] == 0

    def test_text_git_could_not_decode_is_not_handed_back(self, run):
        data = run("fix: add x\n\n\ufffd\ufffd", "-m", "--subject-capitalized=true")[1]
        assert data["fixed_message"] == ""

    def test_empty_when_one_failure_needs_a_judgment(self, run):
        """Which type the commit is cannot be worked out: half a fix is none."""
        rc, data = run(f"add x\n\n{self.CLAUDE}\n", "-m", "--ai-attribution=forbid")
        assert rc == 1
        assert any(c["fix"] for c in data["checks"])
        assert data["fixed_message"] == ""

    def test_one_fix_can_answer_for_a_failure_without_its_own(self, run):
        """The type is there to read once the marker before it is gone, as
        ``--fix`` finds."""
        flags = ("-m", "--allow-wip-commits=false")
        _, data = run("[WIP] Fix: add x\n", *flags)
        assert "" in [c["fix"] for c in data["checks"] if c["status"] == "fail"]
        assert data["fixed_message"] == "fix: add x"
        assert run(data["fixed_message"], *flags)[0] == 0

    def test_empty_when_nothing_failed(self, run):
        rc, data = run("fix: add x\n", "-m")
        assert (rc, data["fixed_message"]) == (0, "")

    def test_a_pull_request_title_has_one(self, run):
        _, data = run("Fix: add x\n", "--pr-title", "--subject-capitalized=true")
        assert data["fixed_message"] == "fix: Add x"

    def test_a_first_line_that_names_the_ai_tool_is_not_taken_for_a_subject(self, run):
        """The value found is the first line, the fix is still the whole text."""
        body = f"Claude Code\n\nKeep this.\n\n{self.CLAUDE}\n"
        _, data = run(body, "--pr-body", "--ai-attribution=forbid")
        assert data["fixed_message"] == "Claude Code\n\nKeep this."

    def test_a_failing_branch_does_not_stand_in_its_way(self, run):
        subprocess.run(["git", "checkout", "-q", "-b", "nonsense"], check=True)
        who = ["-c", "user.name=a", "-c", "user.email=a@company.com"]
        commit = ["commit", "-q", "--allow-empty", "-m", "first"]
        subprocess.run(["git", *who, *commit], check=True)
        _, data = run("Fix: add x\n", "-m", "-b")
        assert "branch" in [c["check"] for c in data["checks"] if c["status"] == "fail"]
        assert data["fixed_message"] == "fix: add x"

    def test_absent_when_no_message_is_checked(self, run, mocker):
        mocker.patch("commit_check.engine.get_branch_name", return_value="feature/x")
        assert "fixed_message" not in run("", "-b")[1]


class TestBodyMaxLineLength:
    """``--body-max-line-length`` reaches CC018 from the command line."""

    MESSAGE = (
        "feat: add a login form\n\n"
        "This line was never wrapped, so it runs on well past the seventy-two columns.\n"
    )

    def _run(self, mocker, monkeypatch, capsys, *argv):
        monkeypatch.setenv("GIT_AUTHOR_NAME", "Jane Dev")
        monkeypatch.setenv("GIT_AUTHOR_EMAIL", "jane@example.com")
        mocker.patch("sys.stdin.isatty", return_value=False)
        mocker.patch("sys.stdin.read", return_value=self.MESSAGE)
        monkeypatch.setattr("sys.argv", [CMD, "--format", "json", *argv])
        rc = main()
        return rc, json.loads(capsys.readouterr().out)

    def test_the_flag_turns_the_rule_on(self, mocker, monkeypatch, capsys):
        rc, data = self._run(
            mocker, monkeypatch, capsys, "--message", "--body-max-line-length", "72"
        )
        assert rc == 1
        failed = [c for c in data["checks"] if c["status"] == "fail"]
        assert [c["rule_id"] for c in failed] == ["CC018"]

    def test_off_by_default(self, mocker, monkeypatch, capsys):
        rc, data = self._run(mocker, monkeypatch, capsys, "--message")
        assert rc == 0
        assert "CC018" not in {c.get("rule_id") for c in data["checks"]}

    def test_a_pull_request_title_is_not_judged_by_it(
        self, mocker, monkeypatch, capsys
    ):
        rc, data = self._run(
            mocker, monkeypatch, capsys, "--pr-title", "--body-max-line-length", "72"
        )
        assert rc == 0
        assert "CC018" not in {c.get("rule_id") for c in data["checks"]}


class TestAllowAiSessionLinks:
    """``--allow-ai-session-links false`` reaches CC019 from the command line."""

    MESSAGE = (
        "feat: add a login form\n\n"
        "Claude-Session: https://claude.ai/code/session_01ABC\n"
    )
    OFF = ("--allow-ai-session-links", "false")

    @pytest.fixture(autouse=True)
    def _author(self, monkeypatch):
        monkeypatch.setenv("GIT_AUTHOR_NAME", "Jane Dev")
        monkeypatch.setenv("GIT_AUTHOR_EMAIL", "jane@example.com")

    @pytest.mark.parametrize(
        "scope",
        [
            ("--message",),
            ("--pr-title",),
            ("--ai-attribution-only",),
            # The setting is its own switch: leaving the AI attribution rules
            # out of a description does not turn it off.
            ("--pr-body", "--ai-attribution", "ignore"),
        ],
    )
    def test_every_text_scope_runs_it(self, mocker, monkeypatch, capsys, scope):
        mocker.patch("sys.stdin.isatty", return_value=False)
        mocker.patch("sys.stdin.read", return_value=self.MESSAGE)
        monkeypatch.setattr("sys.argv", [CMD, "--format", "json", *scope, *self.OFF])
        assert main() == 1
        data = json.loads(capsys.readouterr().out)
        failed = [c["rule_id"] for c in data["checks"] if c["status"] == "fail"]
        assert failed == ["CC019"]

    def test_fix_discloses_before_it_drops_the_link(self, monkeypatch, tmp_path):
        path = tmp_path / "COMMIT_EDITMSG"
        path.write_text(self.MESSAGE, encoding="utf-8")
        argv = [CMD, "--message", "--fix", "--ai-attribution", "disclose", *self.OFF]
        monkeypatch.setattr("sys.argv", [*argv, str(path)])
        assert main() == 0
        assert path.read_text(encoding="utf-8").strip() == (
            "feat: add a login form\n\nAssisted-by: Claude Code"
        )


class TestPrFiles:
    """--pr-files counts the files a pull request changes (CC504)."""

    @pytest.fixture
    def repo(self, tmp_path, monkeypatch, mocker):
        """main, and a branch that adds two files; a config capping it at 1."""
        monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
        monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
        monkeypatch.chdir(tmp_path)
        mocker.patch("sys.stdin.isatty", return_value=True)
        git = ["git", "-c", "user.name=Dev", "-c", "user.email=dev@example.com"]
        subprocess.run([*git, "init", "-q", "-b", "main"], check=True)
        subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "a"], check=True)
        subprocess.run([*git, "checkout", "-q", "-b", "work"], check=True)
        (tmp_path / "x").write_text("x")
        (tmp_path / "y").write_text("y")
        subprocess.run([*git, "add", "x", "y"], check=True)
        subprocess.run([*git, "commit", "-q", "-m", "b"], check=True)
        config = tmp_path.parent / "cchk.toml"
        config.write_text("[pull_request]\nmax_changed_files = 1\n")
        return str(config)

    def test_the_count_and_the_cap_reach_json(self, repo, monkeypatch, capsys):
        monkeypatch.setattr(
            "sys.argv",
            [CMD, "--pr-files", "main...HEAD", "--config", repo, "--format", "json"],
        )
        assert main() == 1
        (check,) = json.loads(capsys.readouterr().out)["checks"]
        assert (check["rule_id"], check["value"], check["error"]) == (
            "CC504",
            "2 files",
            "The pull request changes more than 1 files",
        )

    def test_a_line_cap_runs_with_the_file_cap(self, repo, monkeypatch, capsys):
        with open(repo, "a", encoding="utf-8") as f:
            f.write("max_changed_lines = 1\n")
        monkeypatch.setattr(
            "sys.argv",
            [CMD, "--pr-files", "main...HEAD", "--config", repo, "--format", "json"],
        )
        assert main() == 1
        checks = json.loads(capsys.readouterr().out)["checks"]
        assert [(c["rule_id"], c["value"], c["error"]) for c in checks] == [
            ("CC504", "2 files", "The pull request changes more than 1 files"),
            ("CC505", "2 lines", "The pull request changes more than 1 lines"),
        ]

    @pytest.mark.parametrize("value", ["main..HEAD", "main...", "...HEAD"])
    def test_a_range_not_written_base_dots_head_is_refused(
        self, repo, monkeypatch, value
    ):
        monkeypatch.setattr("sys.argv", [CMD, "--pr-files", value])
        with pytest.raises(SystemExit) as excinfo:
            main()
        assert excinfo.value.code == 2

    def test_an_end_that_does_not_resolve_exits_two(self, repo, monkeypatch, capsys):
        monkeypatch.setattr("sys.argv", [CMD, "--pr-files", "main...nope"])
        assert main() == 2
        assert "--pr-files 'nope' does not resolve" in capsys.readouterr().err

    def test_without_a_cap_it_says_so(self, repo, monkeypatch, capsys, tmp_path):
        empty = tmp_path.parent / "empty.toml"
        empty.write_text("")
        monkeypatch.setattr(
            "sys.argv", [CMD, "--pr-files", "main...HEAD", "--config", str(empty)]
        )
        assert main() == 0
        assert (
            "none of max_changed_files, ai_max_changed_files, max_changed_lines "
            "and ai_max_changed_lines is set"
        ) in capsys.readouterr().err

    def test_a_skip_names_its_reason(self, repo, monkeypatch, capsys):
        with open(repo, "a", encoding="utf-8") as f:
            f.write('[commit]\nignore_authors = ["Bot"]\n')
        monkeypatch.setenv("GIT_AUTHOR_NAME", "Bot")
        monkeypatch.setattr(
            "sys.argv", [CMD, "--pr-files", "main...HEAD", "--config", repo]
        )
        assert main() == 0
        assert (
            "⊘ skipped (not validated): max-changed-files "
            "(author Bot is in [commit].ignore_authors)"
        ) in capsys.readouterr().err
