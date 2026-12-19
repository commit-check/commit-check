"""CC305 test_deletion and CC306 continue_on_error, on real git repositories."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from commit_check import DEFAULT_TEST_PATTERNS, engine
from commit_check.config import ConfigError
from commit_check.engine import (
    ContinueOnErrorValidator,
    DeletedTestValidator,
    ValidationContext,
    ValidationResult,
    _matching_pattern,
)
from commit_check.main import main
from commit_check.rule_builder import RuleBuilder, ValidationRule
from commit_check.util import get_changed_paths, get_deleted_files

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
ON_ERROR = "        continue-on-error: true\n"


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


#: AI-assisted commits may not make either change.
AI_OFF = "[files]\nai_allow_test_deletion = false\nai_allow_continue_on_error = false\n"
#: No commit may make either change.
ALL_OFF = "[files]\nallow_test_deletion = false\nallow_continue_on_error = false\n"
BOTH_OFF = AI_OFF + "allow_test_deletion = false\nallow_continue_on_error = false\n"
AI_ERRORS = (
    "Only people may delete test files, and this commit is AI-assisted",
    "Only people may let a failing step pass, and this commit is AI-assisted",
)
ALL_ERRORS = ("Test files may not be deleted", "A failing step may not pass")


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
    def test_ai_off_fails_an_ai_assisted_commit(self, repo, monkeypatch, capsys):
        _price_fix(repo)
        code, out = _run(monkeypatch, capsys, config=AI_OFF)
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

    @pytest.mark.parametrize(
        ("config", "ai", "errors"),
        [
            ("", True, ()),
            ("", False, ()),
            (AI_OFF, True, AI_ERRORS),
            (AI_OFF, False, ()),
            (ALL_OFF, True, ALL_ERRORS),
            (ALL_OFF, False, ALL_ERRORS),
            # The setting without ai_ wins.
            (BOTH_OFF, True, ALL_ERRORS),
            (BOTH_OFF, False, ALL_ERRORS),
        ],
    )
    def test_every_combination(self, repo, monkeypatch, capsys, config, ai, errors):
        _price_fix(repo, trailer=AI if ai else "")
        code, out = _run(monkeypatch, capsys, config=config)
        assert code == (1 if errors else 0), out
        for error in errors:
            assert error in out
        if errors == ALL_ERRORS:
            assert "Suggest: Keep the test\n" in out

    def test_an_ai_author_counts_as_ai_assisted(self, repo, monkeypatch, capsys):
        _git(repo, "rm", "-q", "tests/legacy.test.ts")
        _commit(
            repo,
            "chore: drop a test",
            "--author=google-labs-jules[bot] <bot@example.com>",
        )
        code, out = _run(monkeypatch, capsys, config=AI_OFF)
        assert code == 1
        assert "CC305" in out

    @pytest.mark.parametrize(
        ("prefix", "errors"), [("", ALL_ERRORS), ("ai-", AI_ERRORS)]
    )
    def test_flags_set_both(self, repo, monkeypatch, capsys, prefix, errors):
        _price_fix(repo)
        code, out = _run(
            monkeypatch,
            capsys,
            f"--files-{prefix}allow-test-deletion=false",
            f"--files-{prefix}allow-continue-on-error=false",
        )
        assert code == 1
        assert all(error in out for error in errors)

    @pytest.mark.parametrize(
        ("prefix", "errors"), [("", ALL_ERRORS), ("AI_", AI_ERRORS)]
    )
    def test_env_sets_both(self, repo, monkeypatch, capsys, prefix, errors):
        _price_fix(repo)
        monkeypatch.setenv(f"CCHK_FILES_{prefix}ALLOW_TEST_DELETION", "false")
        monkeypatch.setenv(f"CCHK_FILES_{prefix}ALLOW_CONTINUE_ON_ERROR", "false")
        code, out = _run(monkeypatch, capsys)
        assert code == 1
        assert all(error in out for error in errors)

    def test_a_non_boolean_env_value_is_a_config_error(self, repo, monkeypatch, capsys):
        monkeypatch.setenv("CCHK_FILES_AI_ALLOW_CONTINUE_ON_ERROR", "maybe")
        code, _out = _run(monkeypatch, capsys)
        assert code == 2

    def test_a_non_boolean_toml_value_is_a_config_error(
        self, repo, monkeypatch, capsys
    ):
        config = '[files]\nai_allow_test_deletion = "humans"\n'
        code, _out = _run(monkeypatch, capsys, config=config)
        assert code == 2

    def test_ignored_authors_are_checked_too(self, repo, monkeypatch, capsys):
        _price_fix(repo)
        config = ALL_OFF + '[commit]\nignore_authors = ["Dev"]\n'
        code, out = _run(monkeypatch, capsys, config=config)
        assert code == 1
        assert "CC305" in out and "CC306" in out


class TestDeletion:
    def test_a_rename_is_not_a_deletion(self, repo, monkeypatch, capsys):
        _git(repo, "mv", "tests/legacy.test.ts", "tests/price.test.ts")
        _commit(repo, "test: rename" + AI)
        assert get_deleted_files() == []
        code, out = _run(monkeypatch, capsys, config=ALL_OFF)
        assert code == 0, out

    def test_test_patterns_replace_the_defaults(self, repo, monkeypatch, capsys):
        _write(repo, "e2e/cart.cy.ts", "x\n")
        _commit(repo, "test: add")
        _git(repo, "rm", "-q", "e2e/cart.cy.ts", "tests/legacy.test.ts")
        _commit(repo, "test: remove")
        config = '[files]\nallow_test_deletion = false\ntest_patterns = ["*.cy.ts"]\n'
        code, out = _run(monkeypatch, capsys, config=config)
        assert code == 1
        assert "CC305 test-deletion failed: e2e/cart.cy.ts\n" in out

    def test_several_deletions_are_counted(self, repo, monkeypatch, capsys):
        _write(repo, "pkg/test_cart.py", "x\n")
        _commit(repo, "test: add")
        _git(repo, "rm", "-q", "pkg/test_cart.py", "tests/legacy.test.ts")
        _write(repo, "notes.txt", "unrelated notes\n")
        _commit(repo, "test: remove")
        code, out = _run(monkeypatch, capsys, config=ALL_OFF)
        assert code == 1
        assert "pkg/test_cart.py (+1 more)" in out

    def test_an_unresolvable_rev_cannot_be_read(self, repo):
        assert get_deleted_files("nope") is None
        assert get_changed_paths("nope") is None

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
        code, out = _run(monkeypatch, capsys, config=AI_OFF)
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
        code, out = _run(monkeypatch, capsys, config=ALL_OFF)
        assert code == 0, out

    def test_gitlab_allow_failure(self, repo, monkeypatch, capsys):
        base = "test:\n  script: npm test\n"
        self._add_lines(
            repo, ".gitlab-ci.yml", "  allow_failure: true  # flaky\n", base
        )
        code, out = _run(monkeypatch, capsys, config=ALL_OFF)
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
        code, out = _run(monkeypatch, capsys, config=ALL_OFF)
        assert code == 0, out

    @pytest.mark.parametrize(
        "path", ["docs/ci.yml", ".github/workflows/old/ci.yml", "sub/.gitlab-ci.yml"]
    )
    def test_other_files_are_not_read(self, repo, monkeypatch, capsys, path):
        self._add_lines(
            repo, path, "        continue-on-error: true\n        allow_failure: true\n"
        )
        code, out = _run(monkeypatch, capsys, config=ALL_OFF)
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
        code, out = _run(monkeypatch, capsys, config=ALL_OFF)
        assert code == 0, out

    def test_several_findings_are_listed(self, repo, monkeypatch, capsys):
        self._add_lines(
            repo,
            ".github/workflows/ci.yml",
            "        continue-on-error: true\n      - run: lint\n        continue-on-error: true\n",
        )
        code, out = _run(monkeypatch, capsys, config=ALL_OFF)
        assert code == 1
        assert "CC306 continue-on-error failed: 2 settings" in out
        assert ".github/workflows/ci.yml:10" in out
        assert ".github/workflows/ci.yml:12" in out

    def test_a_deleted_workflow_passes(self, repo, monkeypatch, capsys):
        _git(repo, "rm", "-q", ".github/workflows/ci.yml")
        _commit(repo, "ci: drop" + AI)
        code, out = _run(monkeypatch, capsys, "--files-allow-continue-on-error=false")
        assert code == 0, out

    def test_a_renamed_workflow_passes(self, repo, monkeypatch, capsys):
        self._add_lines(repo, ".github/workflows/ci.yml", ON_ERROR)
        _git(repo, "mv", ".github/workflows/ci.yml", ".github/workflows/test.yml")
        _commit(repo, "ci: rename" + AI)
        assert get_changed_paths() == [
            (".github/workflows/ci.yml", ".github/workflows/test.yml")
        ]
        code, out = _run(monkeypatch, capsys, config=ALL_OFF)
        assert code == 0, out

    def test_a_setting_new_in_a_renamed_workflow_fails(self, repo, monkeypatch, capsys):
        self._add_lines(repo, ".github/workflows/ci.yml", ON_ERROR)
        _git(repo, "mv", ".github/workflows/ci.yml", ".github/workflows/test.yml")
        _write(
            repo,
            ".github/workflows/test.yml",
            WORKFLOW + ON_ERROR + "      - run: lint\n" + ON_ERROR,
        )
        _commit(repo, "ci: rename" + AI)
        code, out = _run(monkeypatch, capsys, config=ALL_OFF)
        assert code == 1
        assert "continue-on-error: true at .github/workflows/test.yml:12" in out
        assert "test.yml:10" not in out

    @pytest.mark.parametrize(
        ("path", "text"),
        [
            (
                ".github/workflows/ci.yml",
                WORKFLOW + "      - run: |\n          cat > x.yml <<EOF\n"
                "          continue-on-error: true\n          EOF\n",
            ),
            (
                ".github/workflows/ci.yml",
                WORKFLOW + "      - run: >-\n\n          continue-on-error: true\n",
            ),
            (
                ".gitlab-ci.yml",
                "test:\n  script: |\n    allow_failure: true\n",
            ),
        ],
    )
    def test_text_in_a_block_scalar_is_not_a_setting(
        self, repo, monkeypatch, capsys, path, text
    ):
        _write(repo, path, text)
        _commit(repo, "ci: heredoc" + AI)
        code, out = _run(monkeypatch, capsys, config=ALL_OFF)
        assert code == 0, out

    def test_a_setting_after_a_block_scalar_counts(self, repo, monkeypatch, capsys):
        text = WORKFLOW + "      - run: |\n          npm run lint\n" + ON_ERROR
        self._add_lines(repo, ".github/workflows/ci.yml", "", base=text)
        code, out = _run(monkeypatch, capsys, config=ALL_OFF)
        assert code == 1
        assert "ci.yml:12" in out

    def test_a_setting_a_block_no_longer_hides_is_shown(
        self, repo, monkeypatch, capsys
    ):
        block = (
            WORKFLOW
            + "      - run: |\n          echo\n          continue-on-error: true\n"
        )
        self._add_lines(repo, ".github/workflows/ci.yml", "", base=block)
        _write(repo, ".github/workflows/ci.yml", block.replace("run: |", "run: echo"))
        _commit(repo, "ci: inline" + AI)
        code, out = _run(monkeypatch, capsys, config=ALL_OFF)
        assert code == 1
        assert "ci.yml:12" in out

    def test_run_from_a_subdirectory(self, repo, monkeypatch, capsys):
        self._add_lines(repo, ".github/workflows/ci.yml", ON_ERROR)
        (repo / "src").mkdir()
        Path("cchk.toml").write_text(ALL_OFF)
        monkeypatch.chdir(repo / "src")
        monkeypatch.setattr(
            "sys.argv",
            ["commit-check", "--files", "--rev", "HEAD", "--config", "../cchk.toml"],
        )
        assert main() == 1
        assert "ci.yml:10" in capsys.readouterr().out


class TestUnreadable:
    def _validator(self) -> ContinueOnErrorValidator:
        return ContinueOnErrorValidator(
            ValidationRule(check="continue_on_error", value={"ai_only": False})
        )

    @pytest.mark.parametrize("check", ["test_deletion", "continue_on_error"])
    def test_no_commits_is_a_skip(self, tmp_path, monkeypatch, check):
        _git(tmp_path, "init", "-q")
        monkeypatch.chdir(tmp_path)
        validator = engine.ValidationEngine.VALIDATOR_MAP[check](
            ValidationRule(check=check, value={"ai_only": False, "patterns": []})
        )
        assert validator.validate(ValidationContext()) == ValidationResult.SKIP
        assert validator._skip_reason == "could not read HEAD"

    def test_a_failing_diff_cannot_be_read(self, repo, mocker):
        mocker.patch("commit_check.util._git_stdout", return_value=None)
        assert get_deleted_files() is None
        assert get_changed_paths() is None

    @pytest.mark.parametrize("unread", ["before", "after"])
    def test_a_file_that_cannot_be_read_is_a_skip(self, repo, mocker, unread):
        _write(repo, ".github/workflows/ci.yml", WORKFLOW + ON_ERROR)
        _commit(repo, "ci: change")
        real = engine.get_file_text
        mocker.patch(
            "commit_check.engine.get_file_text",
            side_effect=lambda rev, path: (
                None if rev.endswith("^") == (unread == "before") else real(rev, path)
            ),
        )
        validator = self._validator()
        assert validator.validate(ValidationContext()) == ValidationResult.SKIP

    def test_a_commit_that_cannot_be_read_is_named(self, repo, mocker):
        mocker.patch(
            "commit_check.engine.get_push_commits", return_value=["HEAD", "nope"]
        )
        validator = self._validator()
        context = ValidationContext(
            stdin_text="refs/heads/main aaa refs/heads/main bbb"
        )
        assert validator.validate(context) == ValidationResult.PASS
        assert validator._checked_value == "1 commit(s); could not read nope"


class TestPrePush:
    def test_nothing_pushed_is_a_skip(self, mocker):
        mocker.patch("commit_check.engine.get_push_commits", return_value=[])
        validator = DeletedTestValidator(
            ValidationRule(
                check="test_deletion", value={"ai_only": False, "patterns": []}
            )
        )
        context = ValidationContext(
            stdin_text="refs/heads/main aaa refs/heads/main bbb"
        )
        assert validator.validate(context) == ValidationResult.SKIP


class TestRuleBuilder:
    def _rules(self, files: dict) -> dict[str, ValidationRule]:
        return {r.check: r for r in RuleBuilder({"files": files}).build_all_rules()}

    def test_defaults_build_nothing(self):
        rules = self._rules({})
        assert "test_deletion" not in rules and "continue_on_error" not in rules

    def test_values(self):
        rules = self._rules(
            {"ai_allow_test_deletion": False, "allow_continue_on_error": False}
        )
        assert rules["test_deletion"].rule_id == "CC305"
        assert rules["test_deletion"].value == {
            "ai_only": True,
            "patterns": DEFAULT_TEST_PATTERNS,
        }
        assert rules["continue_on_error"].rule_id == "CC306"
        assert rules["continue_on_error"].value == {"ai_only": False}
        assert rules["continue_on_error"].suggest == "Remove it and fix what fails"

    @pytest.mark.parametrize(
        "key", ["allow_test_deletion", "ai_allow_continue_on_error"]
    )
    @pytest.mark.parametrize("value", ["humans", 0, ["false"]])
    def test_non_booleans_are_refused(self, key, value):
        with pytest.raises(
            ConfigError, match=rf"\[files\] {key} must be true or false"
        ):
            self._rules({key: value})

    def test_test_patterns_must_be_strings(self):
        with pytest.raises(ConfigError, match=r"\[files\] test_patterns"):
            self._rules({"allow_test_deletion": False, "test_patterns": [1]})
