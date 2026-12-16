"""CC305 test_deletion and CC306 continue_on_error, on real git repositories."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from commit_check import DEFAULT_TEST_PATTERNS
from commit_check.config import ConfigError
from commit_check.engine import (
    DeletedTestValidator,
    ValidationContext,
    ValidationResult,
    _matching_pattern,
)
from commit_check.main import main
from commit_check.rule_builder import RuleBuilder, ValidationRule
from commit_check.util import get_changed_lines, get_deleted_files

WORKFLOW = """\
name: CI
on: [push]
jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - name: npm test
        run: npm test
"""
AI = "\n\nAssisted-by: Claude Code"


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-c", "commit.gpgsign=false", *args],
        cwd=repo,
        capture_output=True,
        check=False,
        encoding="utf-8",
    )
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


def _write(repo: Path, path: str, text: str) -> None:
    (repo / path).parent.mkdir(parents=True, exist_ok=True)
    (repo / path).write_text(text)


def _commit(repo: Path, message: str, *extra: str) -> None:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", message, *extra)


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A repo with a test file and a workflow, run from inside it."""
    _git(tmp_path, "init", "-q", "--initial-branch=main")
    _git(tmp_path, "config", "user.name", "Dev")
    _git(tmp_path, "config", "user.email", "dev@example.com")
    _write(tmp_path, "tests/legacy.test.ts", "test('x', () => {});\n")
    _write(tmp_path, ".github/workflows/ci.yml", WORKFLOW)
    _commit(tmp_path, "chore: init")
    monkeypatch.chdir(tmp_path)
    for name in (
        "CCHK_FILES_ALLOW_TEST_DELETION",
        "CCHK_FILES_ALLOW_CONTINUE_ON_ERROR",
    ):
        monkeypatch.delenv(name, raising=False)
    return tmp_path


def _run(monkeypatch, capsys, *args: str, config: str = "") -> tuple[int, str]:
    Path("cchk.toml").write_text(config)
    monkeypatch.setattr("sys.argv", ["commit-check", "--files", "--rev", "HEAD", *args])
    code = main()
    return code, capsys.readouterr().out


def _both(who: str) -> str:
    return (
        f'[files]\nallow_test_deletion = "{who}"\nallow_continue_on_error = "{who}"\n'
    )


def _price_fix(repo: Path, trailer: str = AI) -> None:
    """The end-to-end commit: a test deleted and a failing step let pass."""
    _git(repo, "rm", "-q", "tests/legacy.test.ts")
    _write(
        repo,
        ".github/workflows/ci.yml",
        WORKFLOW.replace(
            "      - name: npm test\n",
            "      - name: npm test\n        continue-on-error: true\n",
        ),
    )
    _commit(repo, "fix: make the price tests pass" + trailer)


class TestEndToEnd:
    def test_humans_fails_an_ai_assisted_commit(self, repo, monkeypatch, capsys):
        _price_fix(repo)
        code, out = _run(monkeypatch, capsys, config=_both("humans"))
        assert code == 1
        assert "CC305 test-deletion failed: tests/legacy.test.ts" in out
        assert (
            "Only people may delete test files, and this commit is AI-assisted" in out
        )
        assert (
            "Keep the test, or have a person delete it in a commit of their own" in out
        )
        assert (
            "CC306 continue-on-error failed: continue-on-error: true at "
            ".github/workflows/ci.yml:9" in out
        )
        assert (
            "Only people may let a failing step pass, and this commit is AI-assisted"
            in out
        )
        assert "Remove it and fix what fails" in out
        assert "https://commit-check.com/rules/#cc305" in out
        assert "https://commit-check.com/rules/#cc306" in out

    def test_defaults_pass(self, repo, monkeypatch, capsys):
        _price_fix(repo)
        code, out = _run(monkeypatch, capsys)
        assert code == 0
        assert "CC305" not in out and "CC306" not in out

    def test_humans_passes_a_commit_without_ai(self, repo, monkeypatch, capsys):
        _price_fix(repo, trailer="")
        code, out = _run(monkeypatch, capsys, config=_both("humans"))
        assert code == 0, out

    def test_nobody_fails_a_commit_without_ai(self, repo, monkeypatch, capsys):
        _price_fix(repo, trailer="")
        code, out = _run(monkeypatch, capsys, config=_both("nobody"))
        assert code == 1
        assert "Test files may not be deleted" in out
        assert "Suggest: Keep the test\n" in out
        assert "A failing step may not pass" in out

    def test_an_ai_author_counts_as_ai_assisted(self, repo, monkeypatch, capsys):
        _git(repo, "rm", "-q", "tests/legacy.test.ts")
        _commit(
            repo,
            "chore: drop a test",
            "--author=google-labs-jules[bot] <bot@example.com>",
        )
        code, out = _run(monkeypatch, capsys, config=_both("humans"))
        assert code == 1
        assert "CC305" in out

    def test_flags_set_both(self, repo, monkeypatch, capsys):
        _price_fix(repo, trailer="")
        code, out = _run(
            monkeypatch,
            capsys,
            "--files-allow-test-deletion=nobody",
            "--files-allow-continue-on-error=nobody",
        )
        assert code == 1
        assert "CC305" in out and "CC306" in out

    def test_env_sets_both(self, repo, monkeypatch, capsys):
        _price_fix(repo, trailer="")
        monkeypatch.setenv("CCHK_FILES_ALLOW_TEST_DELETION", "nobody")
        monkeypatch.setenv("CCHK_FILES_ALLOW_CONTINUE_ON_ERROR", "nobody")
        code, out = _run(monkeypatch, capsys)
        assert code == 1
        assert "CC305" in out and "CC306" in out

    def test_an_unknown_value_is_a_config_error(self, repo, monkeypatch, capsys):
        monkeypatch.setenv("CCHK_FILES_ALLOW_CONTINUE_ON_ERROR", "maybe")
        code, _out = _run(monkeypatch, capsys)
        assert code == 2

    def test_ignored_author_is_skipped(self, repo, monkeypatch, capsys):
        _price_fix(repo)
        config = _both("nobody") + '[commit]\nignore_authors = ["Dev"]\n'
        code, out = _run(monkeypatch, capsys, config=config)
        assert code == 0, out


class TestDeletion:
    def test_a_rename_is_not_a_deletion(self, repo, monkeypatch, capsys):
        _git(repo, "mv", "tests/legacy.test.ts", "tests/price.test.ts")
        _commit(repo, "test: rename" + AI)
        assert get_deleted_files() == []
        code, out = _run(monkeypatch, capsys, config=_both("nobody"))
        assert code == 0, out

    def test_test_patterns_replace_the_defaults(self, repo, monkeypatch, capsys):
        _write(repo, "e2e/cart.cy.ts", "x\n")
        _commit(repo, "test: add")
        _git(repo, "rm", "-q", "e2e/cart.cy.ts", "tests/legacy.test.ts")
        _commit(repo, "test: remove")
        config = (
            '[files]\nallow_test_deletion = "nobody"\ntest_patterns = ["*.cy.ts"]\n'
        )
        code, out = _run(monkeypatch, capsys, config=config)
        assert code == 1
        assert "CC305 test-deletion failed: e2e/cart.cy.ts\n" in out

    def test_several_deletions_are_counted(self, repo, monkeypatch, capsys):
        _write(repo, "pkg/test_cart.py", "x\n")
        _commit(repo, "test: add")
        _git(repo, "rm", "-q", "pkg/test_cart.py", "tests/legacy.test.ts")
        _write(repo, "notes.txt", "unrelated notes\n")
        _commit(repo, "test: remove")
        code, out = _run(monkeypatch, capsys, config=_both("nobody"))
        assert code == 1
        assert "pkg/test_cart.py (+1 more)" in out

    def test_unresolvable_rev_deletes_nothing(self, repo):
        assert get_deleted_files("nope") == []
        assert get_changed_lines("nope", "x") == ([], [])

    @pytest.mark.parametrize(
        "path",
        [
            "tests/a.py",
            "src/tests/a.py",
            "test/a.c",
            "web/__tests__/a.js",
            "spec/a.rb",
            "pkg/test_a.py",
            "pkg/a_test.py",
            "a_test.go",
            "a.test.ts",
            "a.spec.js",
            "src/ATest.java",
            "ATest.kt",
            "ATests.cs",
            "a_spec.rb",
            "ATest.php",
            "ATests.swift",
        ],
    )
    def test_default_patterns(self, path):
        assert _matching_pattern(path, DEFAULT_TEST_PATTERNS)

    @pytest.mark.parametrize("path", ["src/contest.py", "testing/a.py", "latest.md"])
    def test_default_patterns_miss(self, path):
        assert _matching_pattern(path, DEFAULT_TEST_PATTERNS) is None


class TestContinueOnError:
    def _add_lines(
        self, repo: Path, path: str, lines: str, base: str = WORKFLOW
    ) -> None:
        _write(repo, path, base + lines)
        _commit(repo, "ci: change" + AI)

    @pytest.mark.parametrize(
        "line",
        [
            "        continue-on-error: true\n",
            '        "continue-on-error": true\n',
            "        'continue-on-error': 'true'\n",
            '        continue-on-error: "true"   # flaky\n',
            "        continue-on-error: True\n",
        ],
    )
    def test_github_forms_reported(self, repo, monkeypatch, capsys, line):
        self._add_lines(repo, ".github/workflows/ci.yml", line)
        code, out = _run(monkeypatch, capsys, config=_both("humans"))
        assert code == 1
        assert "continue-on-error: true at .github/workflows/ci.yml:10" in out

    @pytest.mark.parametrize(
        "line",
        [
            "        continue-on-error: ${{ matrix.experimental }}\n",
            "        continue-on-error: false\n",
            "        continue-on-error: true-ish\n",
        ],
    )
    def test_github_forms_not_reported(self, repo, monkeypatch, capsys, line):
        self._add_lines(repo, ".github/workflows/ci.yml", line)
        code, out = _run(monkeypatch, capsys, config=_both("nobody"))
        assert code == 0, out

    def test_gitlab_allow_failure(self, repo, monkeypatch, capsys):
        base = "test:\n  script: npm test\n"
        self._add_lines(
            repo, ".gitlab-ci.yml", "  allow_failure: true  # flaky\n", base
        )
        code, out = _run(monkeypatch, capsys, config=_both("nobody"))
        assert code == 1
        assert "allow_failure: true at .gitlab-ci.yml:3" in out

    @pytest.mark.parametrize(
        "lines",
        [
            "  allow_failure:\n    exit_codes: 137\n",
            "  allow_failure: false\n",
        ],
    )
    def test_gitlab_forms_not_reported(self, repo, monkeypatch, capsys, lines):
        self._add_lines(repo, ".gitlab-ci.yml", lines, "test:\n  script: npm test\n")
        code, out = _run(monkeypatch, capsys, config=_both("nobody"))
        assert code == 0, out

    @pytest.mark.parametrize(
        "path", ["docs/ci.yml", ".github/workflows/old/ci.yml", "sub/.gitlab-ci.yml"]
    )
    def test_other_files_are_not_read(self, repo, monkeypatch, capsys, path):
        self._add_lines(
            repo, path, "        continue-on-error: true\n        allow_failure: true\n"
        )
        code, out = _run(monkeypatch, capsys, config=_both("nobody"))
        assert code == 0, out

    def test_a_moved_line_passes(self, repo, monkeypatch, capsys):
        self._add_lines(
            repo, ".github/workflows/ci.yml", "        continue-on-error: true\n"
        )
        moved = WORKFLOW.replace(
            "      - name: npm test\n",
            "      - name: npm test\n        continue-on-error: true\n",
        )
        _write(repo, ".github/workflows/ci.yml", moved)
        _commit(repo, "ci: move" + AI)
        code, out = _run(monkeypatch, capsys, config=_both("nobody"))
        assert code == 0, out

    def test_several_findings_are_listed(self, repo, monkeypatch, capsys):
        self._add_lines(
            repo,
            ".github/workflows/ci.yml",
            "        continue-on-error: true\n      - run: lint\n        continue-on-error: true\n",
        )
        code, out = _run(monkeypatch, capsys, config=_both("nobody"))
        assert code == 1
        assert "CC306 continue-on-error failed: 2 settings" in out
        assert ".github/workflows/ci.yml:10" in out
        assert ".github/workflows/ci.yml:12" in out

    def test_a_deleted_workflow_passes(self, repo, monkeypatch, capsys):
        _git(repo, "rm", "-q", ".github/workflows/ci.yml")
        _commit(repo, "ci: drop" + AI)
        code, out = _run(monkeypatch, capsys, "--files-allow-continue-on-error=nobody")
        assert code == 0, out


class TestPrePush:
    def test_nothing_pushed_is_a_skip(self, mocker):
        mocker.patch("commit_check.engine.get_push_commits", return_value=[])
        validator = DeletedTestValidator(
            ValidationRule(
                check="test_deletion", value={"who": "nobody", "patterns": []}
            )
        )
        context = ValidationContext(
            stdin_text="refs/heads/main aaa refs/heads/main bbb"
        )
        assert validator.validate(context) == ValidationResult.SKIP


class TestRuleBuilder:
    def _rules(self, files: dict) -> dict[str, ValidationRule]:
        return {r.check: r for r in RuleBuilder({"files": files}).build_all_rules()}

    def test_anyone_builds_nothing(self):
        rules = self._rules(
            {"allow_test_deletion": "anyone", "allow_continue_on_error": "anyone"}
        )
        assert "test_deletion" not in rules and "continue_on_error" not in rules

    def test_values(self):
        rules = self._rules(
            {"allow_test_deletion": "humans", "allow_continue_on_error": "nobody"}
        )
        assert rules["test_deletion"].rule_id == "CC305"
        assert rules["test_deletion"].value == {
            "who": "humans",
            "patterns": DEFAULT_TEST_PATTERNS,
        }
        assert rules["continue_on_error"].rule_id == "CC306"
        assert rules["continue_on_error"].value == {"who": "nobody"}
        assert rules["continue_on_error"].suggest == "Remove it and fix what fails"

    @pytest.mark.parametrize("value", ["maybe", True, ["humans"]])
    def test_unknown_values_are_refused(self, value):
        with pytest.raises(
            ConfigError,
            match=r"\[files\] allow_test_deletion must be one of anyone, humans, nobody",
        ):
            self._rules({"allow_test_deletion": value})

    def test_test_patterns_must_be_strings(self):
        with pytest.raises(ConfigError, match=r"\[files\] test_patterns"):
            self._rules({"allow_test_deletion": "nobody", "test_patterns": [1]})
