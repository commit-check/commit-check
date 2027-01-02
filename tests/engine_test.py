"""Tests for commit_check.engine module."""

import os
import subprocess
import tempfile
import time
from typing import ClassVar
from unittest.mock import mock_open, patch

import pytest

from commit_check.config_merger import get_default_config
from commit_check.engine import (
    AiAttributionValidator,
    AiAuthorValidator,
    AiDeclarationValidator,
    AuthorValidator,
    BaseValidator,
    BodyLineLengthValidator,
    BodyValidator,
    BranchValidator,
    ChangedFilesValidator,
    ChangedLinesValidator,
    CommitMessageValidator,
    CommitTypeValidator,
    DescriptionLengthValidator,
    FilesValidator,
    ForcePushValidator,
    IssueReferenceValidator,
    MergeBaseValidator,
    SignoffValidator,
    SubjectCapitalizationValidator,
    SubjectImperativeValidator,
    SubjectLengthValidator,
    SubjectValidator,
    TagValidator,
    ValidationContext,
    ValidationEngine,
    ValidationResult,
    declaration_boxes,
    is_autosquash_subject,
    is_merge_subject,
    is_revert_subject,
    long_body_lines,
    own_words,
    visible_text,
)
from commit_check.rule_builder import RuleBuilder, ValidationRule
from commit_check.rules_catalog import MESSAGE_CHECKS, RULES_BY_CHECK

# String constants used across tests (defined once to avoid duplication)
GIT_CONFIG_VALUE = "commit_check.engine.get_git_config_value"
FETCH_REMOTE_REF = "commit_check.engine.fetch_remote_ref"
GET_GIT_REMOTES = "commit_check.engine.get_git_remotes"
REFS_HEADS_MAIN = "refs/heads/main"
CONVENTIONAL_COMMIT_REGEX = r"^(feat|fix): .+"
BAD_COMMIT_MSG = "Bad commit"
USE_CONVENTIONAL_FORMAT = "Use conventional format"


def _pull_request_shaped_clone(tmp_path):
    """Build a clone shaped like a CI checkout of a pull request.

    One commit on origin/main, one commit of work on top, then every local
    branch removed and HEAD detached — so the target exists only as a
    remote-tracking ref and the branch name resolves to nothing.

    Returns the clone path.
    """
    import subprocess as sp

    def git(*args, cwd):
        return sp.run(
            ["git", *args],
            cwd=cwd,
            check=True,
            capture_output=True,
            text=True,
        )

    origin = tmp_path / "origin"
    origin.mkdir()
    git("init", "-q", "-b", "main", ".", cwd=origin)
    git("config", "user.name", "Dev", cwd=origin)
    git("config", "user.email", "dev@example.com", cwd=origin)
    git("commit", "-q", "--allow-empty", "-m", "feat: base", cwd=origin)

    clone = tmp_path / "clone"
    git("clone", "-q", str(origin), str(clone), cwd=tmp_path)
    git("config", "user.name", "Dev", cwd=clone)
    git("config", "user.email", "dev@example.com", cwd=clone)
    git("checkout", "-q", "-b", "feat/work", cwd=clone)
    git("commit", "-q", "--allow-empty", "-m", "feat: work", cwd=clone)
    return clone, git


def _diverged_merge_ref_clone(tmp_path):
    """Extend the pull-request shape into the one that hides false passes.

    Publishes feat/work, moves main past it so the branch is genuinely behind,
    then detaches at a merge of the two — the shape of GitHub's synthetic merge
    commit, whose first parent is the target tip. Every local branch is removed,
    so the branch resolves only through refs/remotes/origin/feat/work.
    """
    clone, git = _pull_request_shaped_clone(tmp_path)
    git("push", "-q", "origin", "feat/work", cwd=clone)
    origin = tmp_path / "origin"
    git("commit", "-q", "--allow-empty", "-m", "feat: main moved on", cwd=origin)
    git("fetch", "-q", "origin", cwd=clone)
    git("checkout", "-q", "--detach", "origin/main", cwd=clone)
    git(
        "merge",
        "-q",
        "--no-ff",
        "-m",
        "Merge feat/work into main",
        "feat/work",
        cwd=clone,
    )
    git("branch", "-q", "-D", "main", "feat/work", cwd=clone)
    return clone, git


def _diverged_topic_repo(path):
    """A repo whose ``topic`` branch and ``main`` each hold one commit of
    their own, so merging them makes a commit with two parents.

    Returns a ``git`` runner bound to the repo.
    """

    def git(*args):
        subprocess.run(["git", *args], cwd=path, check=True, capture_output=True)

    git("init", "-q", "-b", "main")
    git("config", "user.name", "Dev")
    git("config", "user.email", "dev@example.com")
    empty = ("commit", "-q", "--allow-empty", "-m")
    git(*empty, "feat: base")
    git("checkout", "-q", "-b", "topic")
    git(*empty, "feat: topic work")
    git("checkout", "-q", "main")
    git(*empty, "feat: main work")
    return git


def _merge_verdict(value, **context):
    """CC006's verdict, with merges allowed or not, in the current repo."""
    validator = CommitTypeValidator(
        ValidationRule(check="allow_merge_commits", value=value)
    )
    validator._suppress_output = True
    return validator.validate(ValidationContext(**context))


def _validate_merge_base(clone, branch="feat/work", target="main"):
    """Run MergeBaseValidator inside ``clone`` as a CI checkout would."""
    cwd = os.getcwd()
    try:
        os.chdir(clone)
        with patch.dict(os.environ, {"GITHUB_HEAD_REF": branch}):
            validator = MergeBaseValidator(
                ValidationRule(check="merge_base", regex=target)
            )
            return validator.validate(ValidationContext(no_banner=True))
    finally:
        os.chdir(cwd)


def _bitbucket_pull_request_clone(tmp_path, rebased):
    """The checkout of a Bitbucket Pipelines pull request step.

    Bitbucket clones the source branch, resets it to the pushed commit and
    then runs ``git merge <destination commit> --no-edit`` on that local
    branch, so the branch name resolves to a commit that contains the target
    whether or not the author rebased. Returns the clone and the pushed tip.
    """
    clone, git = _pull_request_shaped_clone(tmp_path)
    origin = tmp_path / "origin"
    git("commit", "-q", "--allow-empty", "-m", "feat: main moved on", cwd=origin)
    git("fetch", "-q", "origin", cwd=clone)
    if rebased:
        git("rebase", "-q", "origin/main", cwd=clone)
    tip = git("rev-parse", "HEAD", cwd=clone).stdout.strip()
    git("merge", "-q", "--no-edit", "origin/main", cwd=clone)
    # Bitbucket clones only the source branch: no local main.
    git("branch", "-q", "-D", "main", cwd=clone)
    return clone, tip


def _validate_merge_base_with_env(clone, env, target="main"):
    """Run MergeBaseValidator inside ``clone`` with only ``env`` as CI variables."""
    cwd = os.getcwd()
    ci_names = (
        "GITHUB_HEAD_REF",
        "GITHUB_REF_NAME",
        "BITBUCKET_PR_ID",
        "BITBUCKET_COMMIT",
        "CI_MERGE_REQUEST_SOURCE_BRANCH_SHA",
    )
    clean = {name: "" for name in ci_names}
    try:
        os.chdir(clone)
        with patch.dict(os.environ, {**clean, **env}):
            validator = MergeBaseValidator(
                ValidationRule(check="merge_base", regex=target)
            )
            return validator.validate(ValidationContext(no_banner=True))
    finally:
        os.chdir(cwd)


class TestMergeBaseOnCiMergeBuilds:
    """CC202 judges the pushed commit when a CI system builds a merge."""

    def test_bitbucket_pull_request_behind_the_target_fails(self, tmp_path):
        """Before, the local branch held the merge and every branch passed."""
        clone, tip = _bitbucket_pull_request_clone(tmp_path, rebased=False)
        env = {"BITBUCKET_PR_ID": "7", "BITBUCKET_COMMIT": tip}
        assert _validate_merge_base_with_env(clone, env) == ValidationResult.FAIL

    def test_bitbucket_pull_request_rebased_passes(self, tmp_path):
        clone, tip = _bitbucket_pull_request_clone(tmp_path, rebased=True)
        env = {"BITBUCKET_PR_ID": "7", "BITBUCKET_COMMIT": tip}
        assert _validate_merge_base_with_env(clone, env) == ValidationResult.PASS

    def test_bitbucket_branch_step_judges_the_branch(self, tmp_path):
        """With no pull request, BITBUCKET_COMMIT is HEAD and is not consulted."""
        clone, tip = _bitbucket_pull_request_clone(tmp_path, rebased=False)
        env = {"BITBUCKET_COMMIT": tip}
        # The local branch holds the merge, so without a pull request id the
        # branch itself is what is judged, as before.
        assert _validate_merge_base_with_env(clone, env) == ValidationResult.PASS

    def test_gitlab_merged_results_behind_the_target_fails(self, tmp_path):
        clone, git = _diverged_merge_ref_clone(tmp_path)
        tip = git("rev-parse", "HEAD^2", cwd=clone).stdout.strip()
        env = {
            "GITHUB_HEAD_REF": "feat/work",
            "CI_MERGE_REQUEST_SOURCE_BRANCH_SHA": tip,
        }
        assert _validate_merge_base_with_env(clone, env) == ValidationResult.FAIL

    def test_an_unknown_source_commit_falls_back_to_the_branch(self, tmp_path):
        """A commit the clone does not have is ignored, not an error."""
        clone, _ = _bitbucket_pull_request_clone(tmp_path, rebased=False)
        env = {"BITBUCKET_PR_ID": "7", "BITBUCKET_COMMIT": "0" * 40}
        assert _validate_merge_base_with_env(clone, env) == ValidationResult.PASS


class TestValidationResult:
    @pytest.mark.benchmark
    def test_validation_result_enum(self):
        """Test ValidationResult enum values."""
        assert ValidationResult.PASS.value == 0
        assert ValidationResult.FAIL.value == 1


class TestValidationContext:
    @pytest.mark.benchmark
    def test_validation_context_creation(self):
        """Test ValidationContext creation and properties."""
        context = ValidationContext(
            stdin_text="test message", commit_file="/path/to/commit"
        )
        assert context.stdin_text == "test message"
        assert context.commit_file == "/path/to/commit"

    @pytest.mark.benchmark
    def test_validation_context_defaults(self):
        """Test ValidationContext with default values."""
        context = ValidationContext()
        assert context.stdin_text is None
        assert context.commit_file is None


class TestBaseValidator:
    @pytest.mark.benchmark
    def test_base_validator_is_abstract(self):
        """Test that BaseValidator cannot be instantiated directly."""
        with pytest.raises(TypeError):
            BaseValidator()


class TestCommitMessageValidator:
    @pytest.mark.benchmark
    def test_commit_message_validator_valid_conventional_commit(self):
        """Test CommitMessageValidator with valid conventional commit."""
        rule = ValidationRule(
            check="message",
            regex=r"^(feat|fix|docs|style|refactor|test|chore)(\(.+\))?: .+",
        )
        validator = CommitMessageValidator(rule)
        context = ValidationContext(stdin_text="feat: add new feature")

        result = validator.validate(context)
        assert result == ValidationResult.PASS

    @pytest.mark.benchmark
    def test_revert_subject_passes_under_the_default_config(self):
        """A git-written revert is exempt from CC001; CC007 decides its fate."""
        from commit_check.rule_builder import RuleBuilder
        from commit_check.rules_catalog import RuleCatalogEntry

        rule = RuleBuilder({})._build_conventional_commit_rule(
            RuleCatalogEntry(check="message", regex="", error="", suggest="")
        )
        assert rule is not None
        validator = CommitMessageValidator(rule)
        context = ValidationContext(stdin_text='Revert "feat: init"')

        assert validator.validate(context) == ValidationResult.PASS

    @pytest.mark.parametrize(
        "message",
        [
            # git 2.43+ writes "Reapply" when the commit reverted is a revert.
            'Reapply "feat: init"\n\nThis reverts commit 3032208.',
            # The Conventional Commits FAQ's way to write a revert by hand.
            "revert: let us never again speak of the noodle incident",
            "revert(parser): restore the old tables",
        ],
    )
    def test_reverts_pass_under_the_default_config(self, message):
        from commit_check.rule_builder import RuleBuilder
        from commit_check.rules_catalog import RuleCatalogEntry

        rule = RuleBuilder({})._build_conventional_commit_rule(
            RuleCatalogEntry(check="message", regex="", error="", suggest="")
        )
        assert rule is not None
        validator = CommitMessageValidator(rule)
        context = ValidationContext(stdin_text=message)

        assert validator.validate(context) == ValidationResult.PASS

    @pytest.mark.benchmark
    def test_commit_message_validator_invalid_commit(self):
        """Test CommitMessageValidator with invalid commit message."""
        rule = ValidationRule(
            check="message",
            regex=r"^(feat|fix|docs|style|refactor|test|chore)(\(.+\))?: .+",
        )
        validator = CommitMessageValidator(rule)
        context = ValidationContext(stdin_text="invalid commit message")

        result = validator.validate(context)
        assert result == ValidationResult.FAIL

    @pytest.mark.benchmark
    def test_commit_message_validator_with_file(self):
        """Test CommitMessageValidator reading from file."""
        rule = ValidationRule(check="message", regex=r"^(feat|fix):")
        validator = CommitMessageValidator(rule)

        with tempfile.NamedTemporaryFile(mode="w", delete=False) as f:
            f.write("fix: resolve issue")
            f.close()

            try:
                context = ValidationContext(commit_file=f.name)
                result = validator.validate(context)
                assert result == ValidationResult.PASS
            finally:
                os.unlink(f.name)

    @patch("commit_check.engine.get_commit_info")
    @pytest.mark.benchmark
    def test_commit_message_validator_file_not_found(self, mock_get_commit_info):
        """Test CommitMessageValidator with non-existent file."""
        # Mock git fallback to return a message that doesn't match regex
        mock_get_commit_info.side_effect = lambda format_str: {
            "s": "invalid commit message",
            "b": "",
            "an": "author",
        }[format_str]

        rule = ValidationRule(check="message", regex=r"^feat:")
        validator = CommitMessageValidator(rule)
        context = ValidationContext(commit_file="/nonexistent/file")

        result = validator.validate(context)
        assert result == ValidationResult.FAIL

    @patch("commit_check.engine.get_commit_info")
    @pytest.mark.benchmark
    def test_commit_message_validator_from_git(self, mock_get_commit_info):
        """Test CommitMessageValidator reading from git."""
        # Mock both subject ("s") and body ("b") calls
        mock_get_commit_info.side_effect = lambda format_str: {
            "s": "feat: add feature from git",
            "b": "",
        }.get(format_str, "")

        rule = ValidationRule(check="message", regex=r"^feat:")
        validator = CommitMessageValidator(rule)
        context = ValidationContext()

        result = validator.validate(context)
        assert result == ValidationResult.PASS
        # Should call get_commit_info twice: subject and body
        # (author lookup is skipped when ignore_authors list is empty)
        assert mock_get_commit_info.call_count == 2

    @patch("commit_check.engine.has_commits")
    @patch("commit_check.engine.get_commit_info")
    @pytest.mark.benchmark
    def test_commit_message_validator_empty_message_passes(
        self, mock_get_commit_info, mock_has_commits
    ):
        """CommitMessageValidator returns PASS when message is empty."""
        mock_has_commits.return_value = True
        mock_get_commit_info.side_effect = lambda fmt: {
            "s": "",
            "b": "",
            "an": "author",
        }.get(fmt, "")

        rule = ValidationRule(check="message", regex=r"^feat:")
        validator = CommitMessageValidator(rule)
        context = ValidationContext()

        result = validator.validate(context)
        assert result == ValidationResult.PASS

    @pytest.mark.benchmark
    def test_commit_message_validator_custom_pattern_jira(self):
        """Test CommitMessageValidator with a custom JIRA-style regex."""
        rule = ValidationRule(
            check="message",
            regex=r"^PROJ-\d+: .+",
        )
        validator = CommitMessageValidator(rule)

        # Valid JIRA-style message
        context = ValidationContext(stdin_text="PROJ-123: Fix login bug")
        result = validator.validate(context)
        assert result == ValidationResult.PASS

        # Invalid message (no issue key)
        context = ValidationContext(stdin_text="fix: login bug")
        result = validator.validate(context)
        assert result == ValidationResult.FAIL

    @pytest.mark.benchmark
    def test_commit_message_validator_custom_pattern_github_issue(self):
        """Test CommitMessageValidator with a GitHub issue reference pattern."""
        rule = ValidationRule(
            check="message",
            regex=r".+#\d+.*",
        )
        validator = CommitMessageValidator(rule)

        context = ValidationContext(stdin_text="Fix login bug #123")
        result = validator.validate(context)
        assert result == ValidationResult.PASS

        context = ValidationContext(stdin_text="Fix login bug")
        result = validator.validate(context)
        assert result == ValidationResult.FAIL


class TestBranchValidator:
    @patch("commit_check.engine.has_commits")
    @patch("commit_check.engine.get_branch_name")
    @pytest.mark.benchmark
    def test_branch_validator_valid_branch(
        self, mock_get_branch_name, mock_has_commits
    ):
        """Test BranchValidator with valid branch name."""
        mock_has_commits.return_value = True
        mock_get_branch_name.return_value = "feature/new-feature"
        rule = ValidationRule(check="branch", regex=r"^(feature|bugfix|hotfix)/.+")
        validator = BranchValidator(rule)
        config = {"branch": {"ignore_authors": ["ignored"]}}
        context = ValidationContext(config=config)
        result = validator.validate(context)
        assert result == ValidationResult.PASS
        assert result == ValidationResult.PASS
        assert result == ValidationResult.PASS

    @patch("commit_check.engine.has_commits")
    @patch("commit_check.engine.get_branch_name")
    @pytest.mark.benchmark
    def test_branch_validator_invalid_branch(
        self, mock_get_branch_name, mock_has_commits
    ):
        """Test BranchValidator with invalid branch name."""
        mock_has_commits.return_value = True
        mock_get_branch_name.return_value = "invalid-branch-name"
        rule = ValidationRule(check="branch", regex=r"^(feature|bugfix|hotfix)/.+")
        validator = BranchValidator(rule)
        config = {"branch": {"ignore_authors": ["ignored"]}}
        context = ValidationContext(config=config)
        result = validator.validate(context)
        assert result == ValidationResult.FAIL

    @patch("commit_check.engine.get_branch_name")
    @patch("commit_check.engine.get_git_config_value")
    @patch("commit_check.engine.get_commit_info")
    @pytest.mark.benchmark
    def test_branch_validator_ignored_author(
        self, mock_get_commit_info, mock_get_git_config_value, mock_get_branch_name
    ):
        """Test BranchValidator skips validation for ignored author."""
        mock_get_branch_name.return_value = "invalid-branch-name"
        mock_get_commit_info.return_value = "ignored"
        mock_get_git_config_value.return_value = ""
        rule = ValidationRule(check="branch", regex=r"^(feature|bugfix|hotfix)/.+")
        validator = BranchValidator(rule)
        config = {"branch": {"ignore_authors": ["ignored"]}}
        context = ValidationContext(config=config)
        result = validator.validate(context)
        assert result == ValidationResult.SKIP

    @pytest.mark.benchmark
    def test_validate_with_stdin_text(self):
        """Test branch validation with stdin_text."""
        rule = ValidationRule(check="branch", regex=r"^feature/")
        validator = BranchValidator(rule)
        context = ValidationContext(stdin_text="feature/new-feature")

        validator.validate(context)

    @patch("commit_check.engine.has_commits")
    @patch("commit_check.engine.get_branch_name")
    @pytest.mark.benchmark
    def test_pre_commit_push_line_is_not_the_branch(
        self, mock_get_branch_name, mock_has_commits
    ):
        """The line rebuilt from pre-commit's environment is for the push
        checks run alongside; the branch name still comes from git."""
        mock_has_commits.return_value = True
        mock_get_branch_name.return_value = "feature/topic"
        rule = ValidationRule(check="branch", regex=r"^feature/.+")
        validator = BranchValidator(rule)
        context = ValidationContext(
            stdin_text="refs/heads/feature/topic abc123 refs/heads/feature/topic def456",
            push_from_pre_commit=True,
        )
        assert validator.validate(context) == ValidationResult.PASS
        assert validator._checked_value == "feature/topic"

    @patch("commit_check.engine.has_commits")
    @patch("commit_check.engine.get_branch_name")
    @pytest.mark.benchmark
    def test_branch_validator_develop_branch_allowed(
        self, mock_get_branch_name, mock_has_commits
    ):
        """Test BranchValidator with develop branch when it's in allow_branch_names."""
        mock_has_commits.return_value = True
        mock_get_branch_name.return_value = "develop"
        # Regex pattern that includes develop as an allowed branch name
        rule = ValidationRule(
            check="branch",
            regex=r"^(feature|bugfix|hotfix)\/.+|(master)|(main)|(HEAD)|(PR-.+)|(develop)",
        )
        validator = BranchValidator(rule)
        config = {"branch": {"ignore_authors": []}}
        context = ValidationContext(config=config)
        result = validator.validate(context)
        assert result == ValidationResult.PASS

    @patch("commit_check.engine.has_commits")
    @patch("commit_check.engine.get_branch_name")
    @pytest.mark.benchmark
    def test_branch_validator_staging_branch_allowed(
        self, mock_get_branch_name, mock_has_commits
    ):
        """Test BranchValidator with staging branch when it's in allow_branch_names."""
        mock_has_commits.return_value = True
        mock_get_branch_name.return_value = "staging"
        # Regex pattern that includes staging as an allowed branch name
        rule = ValidationRule(
            check="branch",
            regex=r"^(feature|bugfix|hotfix)\/.+|(master)|(main)|(HEAD)|(PR-.+)|(staging)|(develop)",
        )
        validator = BranchValidator(rule)
        config = {"branch": {"ignore_authors": []}}
        context = ValidationContext(config=config)
        result = validator.validate(context)
        assert result == ValidationResult.PASS

    @patch("commit_check.engine.has_commits")
    @patch("commit_check.engine.get_branch_name")
    @pytest.mark.benchmark
    def test_branch_validator_dependabot_branch_allowed(
        self, mock_get_branch_name, mock_has_commits
    ):
        """Test BranchValidator with dependabot branch (default type)."""
        mock_has_commits.return_value = True
        mock_get_branch_name.return_value = "dependabot/go_modules/go-deps-c57c3fe1e0"
        # Regex pattern that includes dependabot as a type prefix
        rule = ValidationRule(
            check="branch",
            regex=r"^(feature|bugfix|hotfix|dependabot)\/.+",
        )
        validator = BranchValidator(rule)
        config = {"branch": {"ignore_authors": []}}
        context = ValidationContext(config=config)
        result = validator.validate(context)
        assert result == ValidationResult.PASS

    @patch("commit_check.engine.has_commits")
    @patch("commit_check.engine.get_branch_name")
    @pytest.mark.benchmark
    def test_branch_validator_renovate_branch_allowed(
        self, mock_get_branch_name, mock_has_commits
    ):
        """Test BranchValidator with renovate branch (default type)."""
        mock_has_commits.return_value = True
        mock_get_branch_name.return_value = "renovate/lodash-5.x"
        rule = ValidationRule(
            check="branch",
            regex=r"^(feature|bugfix|hotfix|dependabot|renovate)\/.+",
        )
        validator = BranchValidator(rule)
        config = {"branch": {"ignore_authors": []}}
        context = ValidationContext(config=config)
        result = validator.validate(context)
        assert result == ValidationResult.PASS

    @patch("commit_check.engine.has_commits")
    @patch("commit_check.engine.get_branch_name")
    @pytest.mark.benchmark
    def test_branch_validator_develop_branch_not_allowed(
        self, mock_get_branch_name, mock_has_commits
    ):
        """Test BranchValidator rejects develop when the rule's regex leaves it out."""
        mock_has_commits.return_value = True
        mock_get_branch_name.return_value = "develop"
        # Regex pattern that does NOT include develop as an allowed branch name
        rule = ValidationRule(
            check="branch",
            regex=r"^(feature|bugfix|hotfix)\/.+|(master)|(main)|(HEAD)|(PR-.+)",
        )
        validator = BranchValidator(rule)
        config = {"branch": {"ignore_authors": []}}
        context = ValidationContext(config=config)
        result = validator.validate(context)
        assert result == ValidationResult.FAIL

    @pytest.mark.benchmark
    def test_validate_without_regex(self):
        """Test branch validation without regex (should pass)."""
        rule = ValidationRule(check="branch")
        validator = BranchValidator(rule)
        context = ValidationContext()

        result = validator.validate(context)
        assert result == ValidationResult.PASS

    @pytest.mark.benchmark
    def test_branch_ignored_author_uses_git_config_when_stdin(self):
        """
        Bug-fix guard (branch side): when stdin is piped, the last commit's
        author must NOT suppress branch-author skip logic.
        """
        rule = ValidationRule(check="branch", regex=r"^feature/")
        validator = BranchValidator(rule)

        config = {"branch": {"ignore_authors": ["pre-commit-ci[bot]"]}}
        context = ValidationContext(stdin_text="feature/valid-branch", config=config)

        with (
            patch(
                "commit_check.engine.get_commit_info", return_value="pre-commit-ci[bot]"
            ),
            patch(
                "commit_check.engine.get_git_config_value",
                return_value="Alice Developer",
            ),
        ):
            result = validator.validate(context)
        # Not skipped — Alice is not in ignore_authors for branches
        assert result == ValidationResult.PASS  # branch name is valid

    @pytest.mark.benchmark
    def test_branch_ignored_author_uses_commit_author_when_no_stdin(self):
        """
        Regression guard (branch side): when validating the current branch
        (no stdin), the check must use the last commit's author for
        ignore_authors, not the local git config.
        """
        rule = ValidationRule(check="branch", regex=r"^feature/")
        validator = BranchValidator(rule)

        config = {"branch": {"ignore_authors": ["dependabot[bot]"]}}
        context = ValidationContext(config=config)

        with (
            patch("commit_check.engine.has_commits", return_value=True),
            patch(
                "commit_check.engine.get_branch_name",
                return_value="dependabot/go-mod-upgrade",
            ),
            patch(
                "commit_check.engine.get_commit_info", return_value="dependabot[bot]"
            ),
            patch(
                "commit_check.engine.get_git_config_value",
                return_value="Alice Developer",
            ),
        ):
            result = validator.validate(context)
        # Skipped — the commit's author (dependabot[bot]) is in ignore_authors
        assert result == ValidationResult.SKIP
        assert validator._skip_reason == (
            "author dependabot[bot] is in [branch].ignore_authors"
        )


class TestAuthorValidator:
    @pytest.mark.parametrize(
        ("check", "env", "expected"),
        [
            ("author_email", {"GIT_AUTHOR_EMAIL": "work@corp.com"}, "work@corp.com"),
            ("author_name", {"GIT_AUTHOR_NAME": "Work Name"}, "Work Name"),
        ],
    )
    def test_git_author_variables_win_over_the_config(
        self, monkeypatch, check, env, expected
    ):
        """``git commit --author`` reaches the hooks as GIT_AUTHOR_*."""
        for key, value in env.items():
            monkeypatch.setenv(key, value)
        with patch(
            "commit_check.engine.get_git_config_value", return_value="me@home.org"
        ):
            value = AuthorValidator(ValidationRule(check=check))._get_author_value(
                ValidationContext()
            )
        assert value == expected

    def test_an_empty_git_author_email_is_the_email(self, monkeypatch):
        """``git commit --author="Name <>"`` gives the hooks an empty
        GIT_AUTHOR_EMAIL, and records it: user.email is not asked."""
        monkeypatch.setenv("GIT_AUTHOR_EMAIL", "")
        with patch(
            "commit_check.engine.get_git_config_value", return_value="me@home.org"
        ):
            value = AuthorValidator(
                ValidationRule(check="author_email")
            )._get_author_value(ValidationContext())
        assert value == ""

    def test_an_empty_git_author_name_is_left_to_the_config(self, monkeypatch):
        """git refuses an empty GIT_AUTHOR_NAME, so it names no author."""
        monkeypatch.setenv("GIT_AUTHOR_NAME", "")
        with patch("commit_check.engine.get_git_config_value", return_value="Me Home"):
            value = AuthorValidator(
                ValidationRule(check="author_name")
            )._get_author_value(ValidationContext())
        assert value == "Me Home"

    def test_author_email_config_wins_over_user_email(self, monkeypatch):
        """git records author.email over user.email, and so does the check."""
        monkeypatch.delenv("GIT_AUTHOR_EMAIL", raising=False)
        config = {"author.email": "work@corp.com", "user.email": "me@home.org"}
        with patch(
            "commit_check.engine.get_git_config_value",
            side_effect=lambda key: config.get(key, ""),
        ):
            value = AuthorValidator(
                ValidationRule(check="author_email")
            )._get_author_value(ValidationContext())
        assert value == "work@corp.com"

    @patch("commit_check.engine.has_commits")
    @patch(GIT_CONFIG_VALUE)
    @patch("commit_check.engine.get_commit_info")
    @pytest.mark.benchmark
    def test_author_validator_name_valid(
        self, mock_get_commit_info, mock_get_git_config_value, mock_has_commits
    ):
        """Test AuthorValidator for author name."""
        mock_has_commits.return_value = True
        mock_get_commit_info.return_value = "John Doe"
        mock_get_git_config_value.return_value = ""
        rule = ValidationRule(check="author_name", regex=r"^[A-Z][a-z]+ [A-Z][a-z]+$")
        validator = AuthorValidator(rule)
        config = {"commit": {"ignore_authors": ["ignored"]}}
        context = ValidationContext(config=config)
        result = validator.validate(context)
        assert result == ValidationResult.PASS

    @patch("commit_check.engine.has_commits")
    @patch(GIT_CONFIG_VALUE)
    @patch("commit_check.engine.get_commit_info")
    @pytest.mark.benchmark
    def test_author_validator_email_valid(
        self, mock_get_commit_info, mock_get_git_config_value, mock_has_commits
    ):
        """Test AuthorValidator for author email."""
        mock_has_commits.return_value = True
        mock_get_commit_info.return_value = "john.doe@example.com"
        mock_get_git_config_value.return_value = ""
        rule = ValidationRule(
            check="author_email",
            regex=r"^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$",
        )
        validator = AuthorValidator(rule)
        config = {"commit": {"ignore_authors": ["ignored"]}}
        context = ValidationContext(config=config)
        result = validator.validate(context)
        assert result == ValidationResult.PASS
        # Called once for skip logic ("an"), once for co-author check ("b"), once for value ("ae")
        assert mock_get_commit_info.call_count == 3
        assert mock_get_commit_info.call_args_list[0][0][0] == "an"
        assert mock_get_commit_info.call_args_list[2][0][0] == "ae"
        assert result == ValidationResult.PASS
        # Called once for skip logic ("an"), once for co-author check ("b"), once for value ("ae")
        assert mock_get_commit_info.call_count == 3
        assert mock_get_commit_info.call_args_list[0][0][0] == "an"
        assert mock_get_commit_info.call_args_list[2][0][0] == "ae"

    @patch("commit_check.engine.has_commits")
    @patch(GIT_CONFIG_VALUE)
    @patch("commit_check.engine.get_commit_info")
    @pytest.mark.benchmark
    def test_pre_commit_push_line_is_not_the_author(
        self, mock_get_commit_info, mock_get_git_config_value, mock_has_commits
    ):
        """The line rebuilt from pre-commit's environment names refs, not an
        author; the configured identity is checked as it is without it."""
        mock_has_commits.return_value = True
        mock_get_commit_info.return_value = ""
        mock_get_git_config_value.return_value = "John Doe"
        rule = ValidationRule(check="author_name", regex=r"^[A-Z][a-z]+ [A-Z][a-z]+$")
        validator = AuthorValidator(rule)
        context = ValidationContext(
            stdin_text="refs/heads/main abc123 refs/heads/main def456",
            push_from_pre_commit=True,
        )
        assert validator.validate(context) == ValidationResult.PASS
        assert validator._checked_value == "John Doe"

    @patch("commit_check.engine.get_git_config_value")
    @patch("commit_check.engine.get_commit_info")
    @pytest.mark.benchmark
    def test_author_validator_ignored_author(
        self, mock_get_commit_info, mock_get_git_config_value
    ):
        """Test AuthorValidator skips validation for ignored author."""
        mock_get_commit_info.return_value = "ignored"
        mock_get_git_config_value.return_value = ""
        rule = ValidationRule(check="author_name", regex=r"^[A-Z][a-z]+ [A-Z][a-z]+$")
        validator = AuthorValidator(rule)
        config = {"commit": {"ignore_authors": ["ignored"]}}
        context = ValidationContext(config=config)
        result = validator.validate(context)
        assert result == ValidationResult.SKIP

    @pytest.mark.benchmark
    def test_validate_author_with_allowed_list(self):
        """Test author validation with allowed list."""
        rule = ValidationRule(check="author_name", allowed=["John Doe", "Jane Smith"])
        validator = AuthorValidator(rule)

        # Mock author value
        with patch.object(validator, "_get_author_value", return_value="John Doe"):
            context = ValidationContext()
            result = validator.validate(context)
            assert result == ValidationResult.PASS

    @pytest.mark.benchmark
    def test_validate_author_not_in_allowed_list(self):
        """Test author validation with name not in allowed list."""
        rule = ValidationRule(check="author_name", allowed=["John Doe", "Jane Smith"])
        validator = AuthorValidator(rule)

        # Mock author value and print function
        with (
            patch.object(validator, "_get_author_value", return_value="Unknown User"),
            patch("commit_check.engine._print_failure"),
        ):
            context = ValidationContext()
            result = validator.validate(context)
            assert result == ValidationResult.FAIL

    @pytest.mark.benchmark
    def test_validate_author_in_ignored_list(self):
        """Test author validation with ignored authors."""
        rule = ValidationRule(check="author_name", ignored=["Bot User", "CI User"])
        validator = AuthorValidator(rule)

        # Mock author value
        with patch.object(validator, "_get_author_value", return_value="Bot User"):
            context = ValidationContext()
            result = validator.validate(context)
            assert result == ValidationResult.SKIP

    @pytest.mark.benchmark
    def test_get_author_value_with_email_format(self):
        """Test _get_author_value with email format."""
        rule = ValidationRule(check="author_email")
        validator = AuthorValidator(rule)
        context = ValidationContext()

        with (
            patch(GIT_CONFIG_VALUE, return_value=""),
            patch(
                "commit_check.engine.get_commit_info", return_value="test@example.com"
            ),
        ):
            # has_head: a commit exists, so git is not asked whether one does.
            author_value = validator._get_author_value(context, has_head=True)
            assert author_value == "test@example.com"

    def test_an_empty_author_name_is_judged_by_the_pattern(self):
        """No configured identity and a last commit with no author name: it fails."""
        validator = AuthorValidator(
            ValidationRule(check="author_name", regex=r"^[A-Z][a-z]+$")
        )
        validator._suppress_output = True

        with (
            patch("commit_check.engine.has_commits", return_value=True),
            patch(GIT_CONFIG_VALUE, return_value=""),
            patch("commit_check.engine.get_commit_info", return_value=""),
        ):
            result = validator.validate(ValidationContext())

        assert result == ValidationResult.FAIL
        assert validator._last_failure["error"] == "The author name is empty"

    def test_an_empty_author_email_passes_a_pattern_that_accepts_it(self):
        """The pattern decides: one written to allow no address is met."""
        validator = AuthorValidator(
            ValidationRule(check="author_email", regex=r"^$|@company\.com$")
        )

        with patch("commit_check.engine.get_commit_info", return_value=""):
            result = validator.validate(ValidationContext(rev="HEAD"))

        assert result == ValidationResult.PASS
        assert validator._last_failure is None

    @pytest.mark.parametrize(
        ("check", "regex", "configured"),
        [
            ("author_name", r"^[A-Z][a-z]+ [A-Z][a-z]+$", "claude"),
            ("author_email", r"^.+@example\.com$", "bot@x"),
        ],
    )
    def test_the_configured_identity_is_checked_before_the_first_commit(
        self, monkeypatch, check, regex, configured
    ):
        """The first commit carries user.name and user.email like any other."""
        monkeypatch.delenv("GIT_AUTHOR_NAME", raising=False)
        monkeypatch.delenv("GIT_AUTHOR_EMAIL", raising=False)
        validator = AuthorValidator(ValidationRule(check=check, regex=regex))
        config = {"user.name": "claude", "user.email": "bot@x"}

        with (
            patch("commit_check.engine.has_commits", return_value=False),
            patch(GIT_CONFIG_VALUE, side_effect=lambda key: config.get(key, "")),
            patch("commit_check.engine.get_commit_info") as mock_info,
            patch("commit_check.engine._print_failure"),
        ):
            result = validator.validate(ValidationContext())

        assert result == ValidationResult.FAIL
        assert validator._checked_value == configured
        mock_info.assert_not_called()

    def test_ignore_authors_reads_the_identity_of_the_first_commit(self, monkeypatch):
        """With no commit author to read, the ignore list gets the pending one."""
        monkeypatch.delenv("GIT_AUTHOR_NAME", raising=False)
        validator = AuthorValidator(
            ValidationRule(check="author_name", regex=r"^[A-Z][a-z]+ [A-Z][a-z]+$")
        )
        config = {"user.name": "dependabot[bot]"}
        context = ValidationContext(
            config={"commit": {"ignore_authors": ["dependabot[bot]"]}}
        )

        with (
            patch("commit_check.engine.has_commits", return_value=False),
            patch(GIT_CONFIG_VALUE, side_effect=lambda key: config.get(key, "")),
            # What git log prints on a repository with no commits.
            patch(
                "commit_check.engine.get_commit_info",
                return_value="fatal: your current branch 'main' does not have "
                "any commits yet",
            ),
        ):
            result = validator.validate(context)

        assert result == ValidationResult.SKIP
        assert validator._skip_reason == (
            "author dependabot[bot] is in [commit].ignore_authors"
        )

    def test_a_supplied_message_with_no_identity_and_no_commit_is_skipped(
        self, monkeypatch
    ):
        """The commit-msg hook on a first commit, with nothing configured."""
        monkeypatch.delenv("GIT_AUTHOR_NAME", raising=False)
        validator = AuthorValidator(
            ValidationRule(check="author_name", regex=r"^never matches$")
        )

        with (
            patch("commit_check.engine.has_commits", return_value=False),
            patch(GIT_CONFIG_VALUE, return_value=""),
            patch("commit_check.engine.get_commit_info") as mock_info,
        ):
            result = validator.validate(
                ValidationContext(commit_file=".git/COMMIT_EDITMSG")
            )

        assert result == ValidationResult.SKIP
        mock_info.assert_not_called()

    def test_no_identity_and_no_commit_is_skipped(self, monkeypatch):
        """Nothing is configured and there is no commit to read an author from."""
        monkeypatch.delenv("GIT_AUTHOR_NAME", raising=False)
        validator = AuthorValidator(
            ValidationRule(check="author_name", regex=r"^never matches$")
        )

        with (
            patch("commit_check.engine.has_commits", return_value=False),
            patch(GIT_CONFIG_VALUE, return_value=""),
            patch("commit_check.engine.get_commit_info") as mock_info,
        ):
            result = validator.validate(ValidationContext())

        assert result == ValidationResult.SKIP
        assert validator._last_failure is None
        # git log on a repository with no commits prints an error, which
        # would be read as the author's name.
        mock_info.assert_not_called()

    def test_a_check_with_no_identity_source_reads_nothing(self):
        """Only author_name and author_email map to a git config key and a log field."""
        validator = AuthorValidator(ValidationRule(check="author_nickname"))

        with (
            patch(GIT_CONFIG_VALUE) as mock_config,
            patch("commit_check.engine.get_commit_info") as mock_info,
        ):
            assert validator._get_author_value(ValidationContext()) == ""

        mock_config.assert_not_called()
        mock_info.assert_not_called()


class TestAuthorPatternConfig:
    """Tests for configurable author_name_pattern / author_email_pattern.

    Rules are built through RuleBuilder so the actual config resolution
    (custom pattern override + fallback to the built-in catalog regex) is
    exercised, not just an inline regex.
    """

    @staticmethod
    def _author_rule(commit_config, check):
        builder = RuleBuilder({"commit": commit_config})
        rules = builder.build_all_rules()
        return next(r for r in rules if r.check == check)

    @staticmethod
    def _validate(rule, author_value):
        validator = AuthorValidator(rule)
        with patch("commit_check.engine._print_failure"):
            return validator.validate(ValidationContext(stdin_text=author_value))

    @pytest.mark.benchmark
    def test_custom_name_pattern_pass_and_fail(self):
        """A custom author_name_pattern accepts matches and rejects non-matches."""
        rule = self._author_rule(
            {"author_name_pattern": r"^[A-Z][a-z]+ [A-Z][a-z]+$"}, "author_name"
        )
        assert self._validate(rule, "Jane Doe") == ValidationResult.PASS
        assert self._validate(rule, "jane") == ValidationResult.FAIL

    @pytest.mark.benchmark
    def test_custom_email_pattern_enforces_domain(self):
        """A custom author_email_pattern can enforce a company domain."""
        rule = self._author_rule(
            {"author_email_pattern": r"^.+@company\.com$"}, "author_email"
        )
        assert self._validate(rule, "bob@company.com") == ValidationResult.PASS
        assert self._validate(rule, "bob@gmail.com") == ValidationResult.FAIL

    @pytest.mark.parametrize("config", [{}, {"author_email_pattern": ""}])
    @pytest.mark.parametrize(
        "email",
        [
            "you@example.com",
            "you@example.net",
            "you@example.org",
            "codex@example.com",
            "You@Example.COM",
            "ci@mail.example.com",
            "bot@acme.example",
            "root@localhost",
            "agent@sandbox.localhost",
            "agent@agents.invalid",
            "e2e@app.test",
            "no-at-sign",
        ],
    )
    def test_default_email_pattern_rejects_placeholders(self, config, email):
        """No mailbox can exist at a reserved domain, so nobody owns the commit."""
        rule = self._author_rule(config, "author_email")
        assert self._validate(rule, email) == ValidationResult.FAIL

    @pytest.mark.parametrize(
        "email",
        [
            "jane@company.com",
            "3353385+jane@users.noreply.github.com",
            # A reserved name that is only part of the domain or the mailbox.
            "jane@myexample.com",
            "jane@example.company.com",
            "jane@test.company.com",
            "jane@latest",
            "you.example.com@company.com",
            "localhost@company.com",
            # What git makes up from the name of a person's own machine.
            "jane@MacBook-Pro.local",
            "jane@workstation",
            "jane@localhost.localdomain",
        ],
    )
    def test_default_email_pattern_accepts_the_rest(self, email):
        """An address a person's own machine or account can carry passes."""
        rule = self._author_rule({}, "author_email")
        assert self._validate(rule, email) == ValidationResult.PASS

    def test_custom_email_pattern_can_accept_a_reserved_domain(self):
        """A project whose network does use such a name sets its own pattern."""
        rule = self._author_rule({"author_email_pattern": r"^.+@.+$"}, "author_email")
        assert self._validate(rule, "jane@build.test") == ValidationResult.PASS

    @pytest.mark.benchmark
    def test_default_name_pattern_uses_builtin_regex(self):
        """With no custom pattern, the built-in catalog regex still applies.

        Regression guard: an empty/omitted author_name_pattern must not disable
        the check — it should fall back to the shipped default so an invalid
        name is still rejected.
        """
        rule = self._author_rule({}, "author_name")
        assert self._validate(rule, "Jane Doe") == ValidationResult.PASS
        assert self._validate(rule, "12345 !!!") == ValidationResult.FAIL

    @pytest.mark.parametrize(
        "name",
        [
            "张三",
            "Иван Петров",
            "Nguyễn Văn An",
            # The same name in decomposed form: base letters plus combining
            # marks, which is how macOS hands the text over.
            "Nguye\u0302\u0303n Va\u0306n An",
            "José Muñoz",
            "John Smith",
            "Zoë O'Brien-Smith",
            "J. R. R. Tolkien",
            "Mary-Jane Watson, Jr.",
            "dependabot[bot]",
        ],
    )
    def test_default_name_pattern_accepts_names_in_any_script(self, name):
        """The shipped default once covered Latin scripts only, so --author-name
        rejected a large share of the world's real names out of the box."""
        rule = self._author_rule({}, "author_name")
        assert self._validate(rule, name) == ValidationResult.PASS

    @pytest.mark.parametrize("name", ["bad*name!", "123", "_x", "9lives", "Jane!"])
    def test_default_name_pattern_still_rejects_non_names(self, name):
        rule = self._author_rule({}, "author_name")
        assert self._validate(rule, name) == ValidationResult.FAIL

    def test_default_name_pattern_rejects_an_empty_name(self):
        """An empty name matches neither alternative of the default regex."""
        import re

        rule = self._author_rule({}, "author_name")
        assert re.match(rule.regex, "") is None
        assert re.match(rule.regex, "张三") is not None

    def test_custom_name_pattern_still_overrides_the_unicode_default(self):
        rule = self._author_rule({"author_name_pattern": r"^[a-z]+$"}, "author_name")
        assert self._validate(rule, "张三") == ValidationResult.FAIL
        assert self._validate(rule, "jane") == ValidationResult.PASS


class TestCommitTypeValidator:
    def test_supplied_empty_message_reaches_the_empty_commit_rule(self):
        """allow_empty_commits=False must actually reject an empty message.

        The early return on a falsy message used to make this unreachable, so
        the rejecting branch of _is_empty_commit_allowed was dead code. Patches
        get_commit_info to prove the verdict comes from the supplied message
        and not from the repository's own HEAD commit.
        """
        rule = ValidationRule(check="allow_empty_commits", value=False)
        validator = CommitTypeValidator(rule)
        with patch("commit_check.engine.get_commit_info") as mock_commit_info:
            mock_commit_info.return_value = "feat: something from git"
            result = validator.validate(
                ValidationContext(stdin_text="", no_banner=True)
            )
        assert result == ValidationResult.FAIL
        mock_commit_info.assert_not_called()

    def test_absent_message_still_skips_the_empty_commit_rule(self):
        """A message git never supplied is nothing to check -- and now the
        status says so, instead of dressing the non-verdict up as a pass."""
        rule = ValidationRule(check="allow_empty_commits", value=False)
        validator = CommitTypeValidator(rule)
        with (
            patch("commit_check.engine.get_commit_info", return_value=""),
            patch("commit_check.engine.has_commits", return_value=True),
        ):
            result = validator.validate(ValidationContext(no_banner=True))
        assert result == ValidationResult.SKIP

    @pytest.mark.benchmark
    def test_commit_type_validator_merge_commits(self):
        """Test CommitTypeValidator with merge commits."""
        rule = ValidationRule(check="allow_merge_commits", value=True)
        validator = CommitTypeValidator(rule)
        context = ValidationContext(stdin_text="Merge branch 'feature' into main")

        result = validator.validate(context)
        assert result == ValidationResult.PASS

    @pytest.mark.benchmark
    def test_ignore_authors_records_resolved_author(self):
        """ignore_authors records the checked author identity, not the message."""
        rule = ValidationRule(check="ignore_authors", value=["ignored"])
        validator = CommitTypeValidator(rule)
        validator._collect_value = True
        context = ValidationContext(config={"commit": {"ignore_authors": ["ignored"]}})

        with (
            patch("commit_check.engine.get_commit_info", return_value=""),
            patch(GIT_CONFIG_VALUE, return_value="Jane Doe"),
            patch("commit_check.engine.has_commits", return_value=True),
        ):
            result = validator.validate(context)

        assert result == ValidationResult.PASS
        assert validator._checked_value == "Jane Doe"

    @pytest.mark.benchmark
    def test_ignore_authors_skipped_keeps_value_empty(self):
        """An ignored author skips the rule and leaves the value empty."""
        rule = ValidationRule(check="ignore_authors", value=["Jane Doe"])
        validator = CommitTypeValidator(rule)
        validator._collect_value = True
        context = ValidationContext(config={"commit": {"ignore_authors": ["Jane Doe"]}})

        with (
            patch("commit_check.engine.get_commit_info", return_value="Jane Doe"),
            patch("commit_check.engine.has_commits", return_value=True),
        ):
            result = validator.validate(context)

        assert result == ValidationResult.SKIP
        assert validator._checked_value == ""

    def test_ignore_authors_judges_an_author_not_on_the_list(self):
        """An author the list does not name is judged, and the rule passes.

        ignore_authors is not a commit type, so the type dispatch has no
        branch for it and allows the message as it is.
        """
        rule = ValidationRule(check="ignore_authors", ignored=["dependabot[bot]"])
        validator = CommitTypeValidator(rule)
        context = ValidationContext(
            stdin_text="feat: add caching",
            config={"commit": {"ignore_authors": ["dependabot[bot]"]}},
        )

        with patch(GIT_CONFIG_VALUE, return_value="Ada Lovelace"):
            result = validator.validate(context)

        assert result == ValidationResult.PASS
        assert validator._checked_value == "feat: add caching"

    @pytest.mark.benchmark
    def test_commit_type_validator_revert_commits(self):
        """Test CommitTypeValidator with revert commits."""
        rule = ValidationRule(check="allow_revert_commits", value=True)
        validator = CommitTypeValidator(rule)
        context = ValidationContext(stdin_text='Revert "feat: add feature"')

        result = validator.validate(context)
        assert result == ValidationResult.PASS

    @pytest.mark.benchmark
    def test_validate_merge_commit_allowed(self):
        """Test merge commit validation when allowed."""
        rule = ValidationRule(check="allow_merge_commits", value=True)
        validator = CommitTypeValidator(rule)
        context = ValidationContext()

        with patch("commit_check.engine.get_commit_info") as mock_get_info:
            mock_get_info.side_effect = lambda x: {
                "s": "Merge branch 'feature'",
                "b": "",
                "an": "test-author",
            }[x]

            result = validator.validate(context)
            assert result == ValidationResult.PASS

    @pytest.mark.benchmark
    def test_validate_merge_commit_not_allowed(self):
        """Test merge commit validation when not allowed."""
        rule = ValidationRule(check="allow_merge_commits", value=False)
        validator = CommitTypeValidator(rule)
        context = ValidationContext()

        with patch("commit_check.engine.get_commit_info") as mock_get_info:
            mock_get_info.side_effect = lambda x: {
                "s": "Merge branch 'feature'",
                "b": "",
                "an": "test-author",
            }[x]

            with patch("commit_check.engine._print_failure"):
                result = validator.validate(context)
                assert result == ValidationResult.FAIL

    @pytest.mark.parametrize(
        "message, allowed",
        [
            ("Merge branch 'feature'", False),
            ("Merge pull request #12 from org/feature", False),
            ("Merge ../remote", False),
            ("Merge /srv/git/remote", False),
            ("Merge lowercase parser tables", True),
            ("Merge sort helper into utils", True),
        ],
    )
    def test_merge_commits_not_allowed(self, message, allowed):
        """Only the subjects merge tools write are merge commits; a subject
        the author typed that starts with the word is not."""
        rule = ValidationRule(check="allow_merge_commits", value=False)
        validator = CommitTypeValidator(rule)
        validator._suppress_output = True
        result = validator.validate(ValidationContext(stdin_text=message))
        expected = ValidationResult.PASS if allowed else ValidationResult.FAIL
        assert result == expected

    def test_a_reworded_merge_is_still_a_merge(self, tmp_path, monkeypatch):
        """A merge's message can be reworded; its parents cannot. The commit
        at HEAD, or named with --rev, is judged by its parents too."""
        git = _diverged_topic_repo(tmp_path)
        git("merge", "-q", "--no-ff", "-m", "feat: bring in topic", "topic")
        monkeypatch.chdir(tmp_path)

        assert _merge_verdict(False) == ValidationResult.FAIL
        assert _merge_verdict(False, rev="HEAD") == ValidationResult.FAIL
        assert _merge_verdict(False, rev="HEAD^1") == ValidationResult.PASS
        assert _merge_verdict(True) == ValidationResult.PASS
        # Piped text names no commit: only its subject can say.
        piped = _merge_verdict(False, stdin_text="feat: bring in topic")
        assert piped == ValidationResult.PASS

    def test_a_merge_under_way_is_judged_in_the_commit_msg_hook(
        self, tmp_path, monkeypatch
    ):
        """Before the merge commit exists, git's own message file and
        MERGE_HEAD say that it is one."""
        git = _diverged_topic_repo(tmp_path)
        git("merge", "-q", "--no-ff", "--no-commit", "topic")
        (tmp_path / ".git" / "MERGE_MSG").write_text("feat: bring in topic\n")
        other = tmp_path / "message.txt"
        other.write_text("feat: bring in topic\n")
        monkeypatch.chdir(tmp_path)

        hook = _merge_verdict(False, commit_file=".git/MERGE_MSG")
        assert hook == ValidationResult.FAIL
        assert _merge_verdict(False, commit_file=str(other)) == ValidationResult.PASS

    @pytest.mark.benchmark
    def test_validate_revert_commit_allowed(self):
        """Test revert commit validation when allowed."""
        rule = ValidationRule(check="allow_revert_commits", value=True)
        validator = CommitTypeValidator(rule)
        context = ValidationContext()

        with patch("commit_check.engine.get_commit_info") as mock_get_info:
            mock_get_info.side_effect = lambda x: {
                "s": "Revert 'bad commit'",
                "b": "",
                "an": "test-author",
            }[x]

            result = validator.validate(context)
            assert result == ValidationResult.PASS

    @pytest.mark.parametrize(
        "message, allowed",
        [
            ('Revert "feat: add feature"', False),
            ('Reapply "feat: add feature"', False),
            ("revert: drop the cache", True),
            ("Reapply the parser change", True),
            ("Revert the parser change", True),
            ("revert to the old logo", True),
        ],
    )
    def test_revert_commits_not_allowed(self, message, allowed):
        """With reverts disallowed, git's "Reapply" (the revert of a revert)
        is rejected too, while a "revert:" type and prose are not git's."""
        rule = ValidationRule(check="allow_revert_commits", value=False)
        validator = CommitTypeValidator(rule)
        validator._suppress_output = True
        result = validator.validate(ValidationContext(stdin_text=message))
        expected = ValidationResult.PASS if allowed else ValidationResult.FAIL
        assert result == expected

    @pytest.mark.benchmark
    def test_validate_fixup_commit_not_allowed(self):
        """Test fixup commit validation when not allowed."""
        rule = ValidationRule(check="allow_fixup_commits", value=False)
        validator = CommitTypeValidator(rule)
        context = ValidationContext()

        with patch("commit_check.engine.get_commit_info") as mock_get_info:
            mock_get_info.side_effect = lambda x: {
                "s": "fixup! fix bug",
                "b": "",
                "an": "test-author",
            }[x]

            with patch("commit_check.engine._print_failure"):
                result = validator.validate(context)
                assert result == ValidationResult.FAIL

    @pytest.mark.benchmark
    @pytest.mark.parametrize(
        "message",
        [
            "fixup! feat: x",
            "squash! feat: x",
            "amend! feat: x",
            # The target's subject was empty: git leaves the bare marker.
            "fixup!",
            "amend!\n\nnew message",
        ],
    )
    def test_every_autosquash_prefix_is_a_fixup_commit(self, message):
        """git --autosquash folds fixup!, squash! and amend! alike; CC009
        has to reject all three, not only fixup!."""
        rule = ValidationRule(check="allow_fixup_commits", value=False)
        context = ValidationContext(stdin_text=message)
        with patch("commit_check.engine._print_failure"):
            assert CommitTypeValidator(rule).validate(context) == ValidationResult.FAIL
        allowed = ValidationRule(check="allow_fixup_commits", value=True)
        assert CommitTypeValidator(allowed).validate(context) == ValidationResult.PASS

    @pytest.mark.benchmark
    @pytest.mark.parametrize(
        "message", ["squashed: feat x", "amended the docs", "fixup!x"]
    )
    def test_words_like_squash_are_not_fixup_commits(self, message):
        """Only git's own "<prefix>!" marker counts, not the word in prose."""
        rule = ValidationRule(check="allow_fixup_commits", value=False)
        context = ValidationContext(stdin_text=message)
        assert CommitTypeValidator(rule).validate(context) == ValidationResult.PASS

    @pytest.mark.benchmark
    def test_validate_wip_commit_allowed(self):
        """Test WIP commit validation when allowed."""
        rule = ValidationRule(check="allow_wip_commits", value=True)
        validator = CommitTypeValidator(rule)
        context = ValidationContext()

        with patch("commit_check.engine.get_commit_info") as mock_get_info:
            mock_get_info.side_effect = lambda x: {
                "s": "WIP: work in progress",
                "b": "",
                "an": "test-author",
            }[x]

            result = validator.validate(context)
            assert result == ValidationResult.PASS

    @pytest.mark.benchmark
    @pytest.mark.parametrize(
        "message",
        [
            "WIP",
            "WIP\n\nhalf done",
            "WIP\tstuff",
            "WIP- stuff",
            "WIP: stuff",
            "wip stuff",
            "[WIP] stuff",
            "[wip]stuff",
        ],
    )
    def test_wip_marker_rejected_whatever_follows_it(self, message):
        """A WIP marker counts however the subject goes on after it: a
        newline, a tab or a dash as much as a colon or a space."""
        rule = ValidationRule(check="allow_wip_commits", value=False)
        context = ValidationContext(stdin_text=message)
        with patch("commit_check.engine._print_failure"):
            assert CommitTypeValidator(rule).validate(context) == ValidationResult.FAIL

    @pytest.mark.benchmark
    @pytest.mark.parametrize(
        "message",
        [
            "wipe the cache",
            "Wiping stale entries",
            "feat: add x\n\nWIP until the API lands",
        ],
    )
    def test_words_and_body_mentions_are_not_wip(self, message):
        """Only the marker on the subject line counts: not a word that starts
        with "wip", and not WIP written further down the message."""
        rule = ValidationRule(check="allow_wip_commits", value=False)
        context = ValidationContext(stdin_text=message)
        assert CommitTypeValidator(rule).validate(context) == ValidationResult.PASS


class TestSubjectLengthValidator:
    @pytest.mark.benchmark
    def test_subject_length_validator_max_valid(self):
        """Test SubjectLengthValidator with valid max length."""
        rule = ValidationRule(check="subject_max_length", value=50)
        validator = SubjectLengthValidator(rule)
        context = ValidationContext(stdin_text="feat: short message")

        result = validator.validate(context)
        assert result == ValidationResult.PASS

    @pytest.mark.benchmark
    def test_subject_length_validator_max_too_long(self):
        """Test SubjectLengthValidator with message too long."""
        rule = ValidationRule(check="subject_max_length", value=20)
        validator = SubjectLengthValidator(rule)
        context = ValidationContext(
            stdin_text="feat: this is a very long commit message that exceeds the limit"
        )

        result = validator.validate(context)
        assert result == ValidationResult.FAIL

    @pytest.mark.benchmark
    def test_subject_length_validator_min_valid(self):
        """Test SubjectLengthValidator with valid min length."""
        rule = ValidationRule(check="subject_min_length", value=10)
        validator = SubjectLengthValidator(rule)
        context = ValidationContext(stdin_text="feat: add feature")

        result = validator.validate(context)
        assert result == ValidationResult.PASS

    @pytest.mark.benchmark
    def test_subject_length_validator_min_too_short(self):
        """Test SubjectLengthValidator with message too short."""
        rule = ValidationRule(check="subject_min_length", value=20)
        validator = SubjectLengthValidator(rule)
        context = ValidationContext(stdin_text="feat: fix")

        result = validator.validate(context)
        assert result == ValidationResult.FAIL

    @staticmethod
    def _failure(check, limit, subject):
        rule = ValidationRule(
            check=check,
            value=limit,
            error="static catalog error",
            suggest="static catalog suggest",
        )
        validator = SubjectLengthValidator(rule)
        validator._suppress_output = True
        assert validator.validate(ValidationContext(stdin_text=subject)) == (
            ValidationResult.FAIL
        )
        return validator._last_failure

    def test_max_length_failure_reports_the_measured_length(self):
        """ "At most 20" is the rule; "62 characters" is how far off it is."""
        subject = "feat: this subject is definitely longer than twenty characters"
        assert len(subject) == 62
        failure = self._failure("subject_max_length", 20, subject)
        assert failure["error"] == (
            "Subject is 62 characters; it must be at most 20 characters"
        )
        assert (
            failure["suggest"] == "Shorten the subject by 42 characters, to 20 or fewer"
        )

    def test_min_length_failure_reports_the_measured_length(self):
        failure = self._failure("subject_min_length", 30, "fix: typo")
        assert failure["error"] == (
            "Subject is 9 characters; it must be at least 30 characters"
        )
        assert (
            failure["suggest"] == "Write a subject of at least 30 characters (21 more)"
        )

    def test_length_failure_counts_one_character_in_the_singular(self):
        failure = self._failure("subject_max_length", 5, "abcdef")
        assert failure["suggest"] == "Shorten the subject by 1 character, to 5 or fewer"
        failure = self._failure("subject_min_length", 30, "x")
        assert failure["error"] == (
            "Subject is 1 character; it must be at least 30 characters"
        )

    def test_length_failure_prints_the_measured_text(self, capsys):
        """The dynamic wording reaches the terminal, not only the JSON."""
        rule = ValidationRule(check="subject_max_length", value=20)
        validator = SubjectLengthValidator(rule)
        subject = "feat: this subject is definitely longer than twenty characters"
        validator.validate(ValidationContext(stdin_text=subject, no_banner=True))
        out = capsys.readouterr().out
        assert "Subject is 62 characters; it must be at most 20 characters" in out
        assert "Suggest: Shorten the subject by 42 characters, to 20 or fewer" in out

    LONG_UPDATE = (
        "chore(deps): Bump org.zalando:logbook-spring-boot-webflux-autoconfigure"
        " from 4.0.3 to 4.0.4"
    )

    @pytest.mark.parametrize("bot", ["dependabot[bot]", "renovate[bot]"])
    def test_dependency_bot_subject_length_is_skipped(self, bot, monkeypatch):
        """The bot writes the subject from the package path and versions."""
        monkeypatch.setenv("GIT_AUTHOR_NAME", bot)
        rule = ValidationRule(check="subject_max_length", value=80)
        validator = SubjectLengthValidator(rule)
        assert len(self.LONG_UPDATE) > 80
        result = validator.validate(ValidationContext(stdin_text=self.LONG_UPDATE))
        assert result == ValidationResult.SKIP
        assert validator._skip_reason == (
            f"{bot} writes the subject from the package name and versions"
        )

    def test_a_person_with_the_same_subject_still_fails(self, monkeypatch):
        monkeypatch.setenv("GIT_AUTHOR_NAME", "Jane Doe")
        rule = ValidationRule(check="subject_max_length", value=80)
        validator = SubjectLengthValidator(rule)
        validator._suppress_output = True
        result = validator.validate(ValidationContext(stdin_text=self.LONG_UPDATE))
        assert result == ValidationResult.FAIL
        assert validator._skip_reason == ""

    @pytest.mark.parametrize(
        "author", ["dependabot", "Dependabot[bot]", "dependabot[bot] fork"]
    )
    def test_only_the_exact_bot_names_are_skipped(self, author, monkeypatch):
        monkeypatch.setenv("GIT_AUTHOR_NAME", author)
        rule = ValidationRule(check="subject_max_length", value=80)
        validator = SubjectLengthValidator(rule)
        validator._suppress_output = True
        result = validator.validate(ValidationContext(stdin_text=self.LONG_UPDATE))
        assert result == ValidationResult.FAIL

    def test_a_subject_within_bounds_looks_up_no_author(self, mocker):
        """The author is asked only once a subject is out of bounds."""
        info = mocker.patch(
            "commit_check.engine.get_commit_info",
            return_value="chore(deps): bump x from 1 to 2",
        )
        rule = ValidationRule(check="subject_max_length", value=80)
        validator = SubjectLengthValidator(rule)
        assert validator.validate(ValidationContext(rev="abc123")) == (
            ValidationResult.PASS
        )
        assert [c.args[0] for c in info.call_args_list] == ["s"]

    def test_a_piped_message_does_not_ask_git_config(self, mocker, monkeypatch):
        """A local hook's author is a person: only GIT_AUTHOR_NAME can name
        a bot for a message that is not committed yet."""
        monkeypatch.delenv("GIT_AUTHOR_NAME", raising=False)
        config = mocker.patch(
            "commit_check.engine.get_git_config_value", return_value="dependabot[bot]"
        )
        info = mocker.patch("commit_check.engine.get_commit_info")
        rule = ValidationRule(check="subject_max_length", value=80)
        validator = SubjectLengthValidator(rule)
        validator._suppress_output = True
        result = validator.validate(ValidationContext(stdin_text=self.LONG_UPDATE))
        assert result == ValidationResult.FAIL
        config.assert_not_called()
        info.assert_not_called()

    def test_dependency_bot_head_commit_is_skipped(self, mocker):
        """With nothing piped in, HEAD is the commit, and its author decides."""
        mocker.patch(
            "commit_check.engine.get_commit_info",
            side_effect=lambda fmt, rev=None: {
                "s": self.LONG_UPDATE,
                "an": "renovate[bot]",
            }[fmt],
        )
        mocker.patch("commit_check.engine.has_commits", return_value=True)
        rule = ValidationRule(check="subject_max_length", value=80)
        validator = SubjectLengthValidator(rule)
        assert validator.validate(ValidationContext()) == ValidationResult.SKIP

    def test_dependency_bot_commit_by_rev_is_skipped(self, mocker):
        """An existing commit is judged by its own author."""
        mocker.patch(
            "commit_check.engine.get_commit_info",
            side_effect=lambda fmt, rev=None: {
                "s": self.LONG_UPDATE,
                "an": "dependabot[bot]",
            }[fmt],
        )
        rule = ValidationRule(check="subject_max_length", value=80)
        validator = SubjectLengthValidator(rule)
        assert validator.validate(ValidationContext(rev="abc123")) == (
            ValidationResult.SKIP
        )

    def test_other_rules_still_judge_dependency_bot_commits(self, monkeypatch):
        """Only the length rules step aside; the format rule still applies."""
        monkeypatch.setenv("GIT_AUTHOR_NAME", "dependabot[bot]")
        rules = RuleBuilder(get_default_config()).build_all_rules()
        engine = ValidationEngine(rules)
        context = ValidationContext(
            stdin_text="Bump org.zalando:logbook-spring-boot-webflux-autoconfigure"
            " from 4.0.3 to 4.0.4 in /server",
            no_banner=True,
        )
        results = {r.check: r.status for r in engine.validate_all_detailed(context)}
        assert results["subject_max_length"] == "skip"
        assert results["message"] == "fail"

    @pytest.mark.parametrize(
        "subject",
        [
            # 79 characters of title; GitHub's squash merge adds " (#1698)".
            "fix: return 404 if no member left after pick and omit when retrieving an entity (#1698)",
            "feat: x" + "y" * 73 + " (#7)",
        ],
    )
    def test_squash_pr_number_is_not_counted(self, subject):
        """A title that fit the limit on the pull request still fits once the
        squash merge lands it with the pull request's number on the end."""
        rule = ValidationRule(check="subject_max_length", value=80)
        validator = SubjectLengthValidator(rule)
        assert len(subject) > 80
        assert validator.validate(ValidationContext(stdin_text=subject)) == (
            ValidationResult.PASS
        )

    def test_a_title_ending_in_a_number_measures_the_same_after_the_merge(self):
        """A backport titled "... (#12)" gets " (#34)" too; both are left out,
        so the title that passed on the pull request still passes."""
        title = "feat: " + "x" * 74 + " (#12)"
        rule = ValidationRule(check="subject_max_length", value=80)
        for subject in (title, title + " (#34)"):
            validator = SubjectLengthValidator(rule)
            assert validator.validate(ValidationContext(stdin_text=subject)) == (
                ValidationResult.PASS
            )
        failure = self._failure("subject_max_length", 70, title + " (#34)")
        assert failure["error"] == (
            'Subject is 80 characters, not counting "(#12) (#34)"; '
            "it must be at most 70 characters"
        )

    @pytest.mark.parametrize(
        "subject",
        [
            'Revert "feat: ' + "y" * 74 + '"',
            'Reapply "feat: ' + "y" * 74 + '"',
            'Revert "fix: ' + "y" * 70 + ' (#141)" (#142)',
        ],
    )
    def test_git_revert_subject_is_not_measured(self, subject):
        """A subject that fit the limit still fits once git wraps it in
        'Revert "..."': the nine extra characters are git's."""
        rule = ValidationRule(check="subject_max_length", value=80)
        validator = SubjectLengthValidator(rule)
        assert len(subject) > 80
        assert validator.validate(ValidationContext(stdin_text=subject)) == (
            ValidationResult.SKIP
        )

    @pytest.mark.parametrize(
        "subject",
        [
            "fixup! feat(parser): accept trailing commas in the argument list of a call",
            "squash! feat(parser): accept trailing commas in the argument list of a call",
            "amend! feat(parser): accept trailing commas in the argument list of a call",
            "fixup! fixup! feat(parser): accept trailing commas in the argument list of a call",
        ],
    )
    def test_git_fixup_subject_is_not_measured(self, subject):
        """A subject that fit the limit still fits once git puts "fixup! "
        in front of it: the prefix is git's, and --autosquash folds it away."""
        rule = ValidationRule(check="subject_max_length", value=72)
        validator = SubjectLengthValidator(rule)
        assert len(subject) > 72
        assert validator.validate(ValidationContext(stdin_text=subject)) == (
            ValidationResult.SKIP
        )

    @pytest.mark.parametrize(
        "subject",
        [
            "fixup!! feat(parser): accept trailing commas in the argument list of a call",
            "Fixup! feat(parser): accept trailing commas in the argument list of a call",
        ],
    )
    def test_author_fixup_lookalike_is_measured(self, subject):
        rule = ValidationRule(check="subject_max_length", value=72)
        validator = SubjectLengthValidator(rule)
        validator._suppress_output = True
        assert validator.validate(ValidationContext(stdin_text=subject)) == (
            ValidationResult.FAIL
        )

    def test_author_revert_prose_is_measured(self):
        rule = ValidationRule(check="subject_max_length", value=80)
        validator = SubjectLengthValidator(rule)
        validator._suppress_output = True
        subject = "Revert the parser change " + "y" * 60
        assert validator.validate(ValidationContext(stdin_text=subject)) == (
            ValidationResult.FAIL
        )

    def test_squash_pr_number_is_not_counted_toward_the_minimum(self):
        rule = ValidationRule(check="subject_min_length", value=5)
        validator = SubjectLengthValidator(rule)
        validator._suppress_output = True
        context = ValidationContext(stdin_text="fix (#12)")
        assert validator.validate(context) == ValidationResult.FAIL

    @pytest.mark.parametrize(
        "subject",
        [
            "feat: " + "y" * 70 + " (#12) more",  # not at the end
            "feat: " + "y" * 70 + "(#12)",  # no space before it
            "feat: " + "y" * 70 + " (#12a)",  # not a number
            "feat: " + "y" * 70 + " (GH-12)",  # another forge's wording
        ],
    )
    def test_other_parentheses_are_counted(self, subject):
        rule = ValidationRule(check="subject_max_length", value=80)
        validator = SubjectLengthValidator(rule)
        validator._suppress_output = True
        assert len(subject) > 80
        assert validator.validate(ValidationContext(stdin_text=subject)) == (
            ValidationResult.FAIL
        )

    def test_failure_names_the_suffix_it_did_not_count(self):
        subject = "feat: " + "y" * 80 + " (#1698)"
        failure = self._failure("subject_max_length", 80, subject)
        assert failure["error"] == (
            'Subject is 86 characters, not counting "(#1698)"; '
            "it must be at most 80 characters"
        )
        assert (
            failure["suggest"] == "Shorten the subject by 6 characters, to 80 or fewer"
        )
        failure = self._failure("subject_min_length", 30, "fix: typo (#3)")
        assert failure["error"] == (
            'Subject is 9 characters, not counting "(#3)"; '
            "it must be at least 30 characters"
        )


class TestSignoffValidator:
    @staticmethod
    def _default_signoff_rule():
        """Build the require_signed_off_by rule from the default catalog regex.

        Unlike the tests that pass an inline regex, this exercises the actual
        default pattern shipped in rules_catalog, so a regression in that
        pattern is caught here.
        """
        builder = RuleBuilder({"commit": {"require_signed_off_by": True}})
        rules = builder.build_all_rules()
        return next(r for r in rules if r.check == "require_signed_off_by")

    @pytest.mark.benchmark
    def test_signoff_validator_valid(self):
        """Test SignoffValidator with valid signoff."""
        rule = ValidationRule(
            check="require_signed_off_by", regex=r"Signed-off-by: .+ <.+@.+\..+>"
        )
        validator = SignoffValidator(rule)
        context = ValidationContext(
            stdin_text="feat: add feature\n\nSigned-off-by: John Doe <john@example.com>"
        )

        result = validator.validate(context)
        assert result == ValidationResult.PASS

    @pytest.mark.benchmark
    def test_default_signoff_accepts_bot_name(self):
        """Default regex accepts a bracketed bot name such as dependabot[bot]."""
        validator = SignoffValidator(self._default_signoff_rule())
        context = ValidationContext(
            stdin_text=(
                "chore: bump dep\n\nSigned-off-by: dependabot[bot] <support@github.com>"
            )
        )

        result = validator.validate(context)
        assert result == ValidationResult.PASS

    @pytest.mark.benchmark
    def test_default_signoff_accepts_regular_name(self):
        """Default regex accepts a regular name and email signoff."""
        validator = SignoffValidator(self._default_signoff_rule())
        context = ValidationContext(
            stdin_text="feat: add feature\n\nSigned-off-by: John Doe <john@example.com>"
        )

        result = validator.validate(context)
        assert result == ValidationResult.PASS

    @pytest.mark.benchmark
    def test_default_signoff_rejects_missing_signoff(self):
        """Default regex rejects a message without any signoff trailer."""
        validator = SignoffValidator(self._default_signoff_rule())
        context = ValidationContext(stdin_text="feat: add feature")

        with patch("commit_check.engine._print_failure"):
            result = validator.validate(context)
        assert result == ValidationResult.FAIL

    @pytest.mark.parametrize(
        "message, expected",
        [
            # Named in the subject or mid-sentence, it is not a trailer.
            (
                "feat: document the Signed-off-by: A <a@b.c> trailer",
                ValidationResult.FAIL,
            ),
            (
                "feat: x\n\nAdd a Signed-off-by: A <a@b.c> line.",
                ValidationResult.FAIL,
            ),
            # A trailer needs a name and an address.
            ("feat: x\n\nSigned-off-by:  <a@b.c>", ValidationResult.FAIL),
            ("feat: x\n\nSigned-off-by: A <ab.c>", ValidationResult.FAIL),
            # git reads the key without regard to case.
            ("feat: x\n\nsigned-off-by: A <a@b.c>", ValidationResult.PASS),
            (
                "feat: x\n\nSigned-off-by: A <a@b.c>\r\nReviewed-by: B <b@c.d>",
                ValidationResult.PASS,
            ),
        ],
    )
    def test_default_signoff_needs_a_trailer_line(self, message, expected):
        validator = SignoffValidator(self._default_signoff_rule())
        validator._suppress_output = True
        assert validator.validate(ValidationContext(stdin_text=message)) == expected

    def test_default_signoff_regex_is_linear(self):
        """Overlapping ``.+`` runs made a 6 KB line take seconds."""
        validator = SignoffValidator(self._default_signoff_rule())
        validator._suppress_output = True
        message = "feat: x\n\nSigned-off-by: " + "a <@" * 12500
        start = time.monotonic()
        result = validator.validate(ValidationContext(stdin_text=message))
        assert result == ValidationResult.FAIL
        assert time.monotonic() - start < 1

    @patch(GIT_CONFIG_VALUE)
    @patch("commit_check.engine.get_commit_info")
    @pytest.mark.benchmark
    def test_default_signoff_skips_ignored_author(
        self, mock_get_commit_info, mock_get_git_config_value
    ):
        """Signoff check is skipped when the author is in ignore_authors.

        A commit with no signoff would normally fail, but an ignored author
        (e.g. a bot) should bypass the signoff check just like every other
        commit check.
        """
        mock_get_commit_info.return_value = "dependabot[bot]"
        # Mock git config so author resolution falls back to the commit author
        # instead of the developer's real local user.name.
        mock_get_git_config_value.return_value = ""
        validator = SignoffValidator(self._default_signoff_rule())
        config = {"commit": {"ignore_authors": ["dependabot[bot]"]}}
        context = ValidationContext(stdin_text="chore: bump dep", config=config)

        result = validator.validate(context)
        assert result == ValidationResult.SKIP

    @pytest.mark.benchmark
    def test_signoff_validator_missing_signoff(self):
        """Test SignoffValidator with missing signoff."""
        rule = ValidationRule(check="require_signed_off_by")
        validator = SignoffValidator(rule)
        context = ValidationContext(stdin_text="feat: add feature")

        result = validator.validate(context)
        assert result == ValidationResult.FAIL

    @staticmethod
    def _signoff_error(context):
        validator = SignoffValidator(
            ValidationRule(
                check="require_signed_off_by",
                regex=RULES_BY_CHECK["require_signed_off_by"].regex,
                error="static catalog error",
            )
        )
        validator._suppress_output = True
        with (
            patch(
                "commit_check.engine.get_git_user_identity",
                return_value=("Jane Doe", "jane@example.com"),
            ),
            patch(
                "commit_check.engine.get_commit_author_identity",
                return_value=("Jane Doe", "jane@example.com"),
            ),
        ):
            assert validator.validate(context) == ValidationResult.FAIL
        return validator._last_failure["error"]

    def test_missing_signoff_in_a_pending_message_names_the_message(self, tmp_path):
        """In a commit-msg hook "the latest commit" is the previous one, which
        does carry a sign-off, so the error must speak of the message instead."""
        assert self._signoff_error(ValidationContext(stdin_text="feat: add x")) == (
            "Signed-off-by trailer not found in the commit message"
        )
        msg_file = tmp_path / "COMMIT_EDITMSG"
        msg_file.write_text("feat: add x\n")
        assert self._signoff_error(ValidationContext(commit_file=str(msg_file))) == (
            "Signed-off-by trailer not found in the commit message"
        )

    def test_missing_signoff_in_an_existing_commit_names_the_commit(self):
        info = lambda fmt, rev=None: {"s": "feat: add x", "b": ""}[fmt]
        with (
            patch("commit_check.engine.get_commit_info", side_effect=info),
            patch("commit_check.engine.has_commits", return_value=True),
        ):
            assert self._signoff_error(ValidationContext()) == (
                "Signed-off-by trailer not found in the latest commit"
            )
            assert self._signoff_error(ValidationContext(rev="abc123")) == (
                "Signed-off-by trailer not found in the latest commit"
            )

    @pytest.mark.benchmark
    def test_validate_with_signoff_in_stdin(self):
        """Test signoff validation with stdin message containing signoff."""
        rule = ValidationRule(check="require_signed_off_by", regex=r".*Signed-off-by.*")
        validator = SignoffValidator(rule)
        context = ValidationContext(
            stdin_text="feat: add feature\n\nSigned-off-by: John Doe <john@example.com>"
        )

        result = validator.validate(context)
        assert result == ValidationResult.PASS

    @pytest.mark.benchmark
    def test_validate_without_signoff(self):
        """Test signoff validation without signoff."""
        rule = ValidationRule(check="require_signed_off_by")
        validator = SignoffValidator(rule)
        context = ValidationContext(stdin_text="feat: add feature")

        with patch("commit_check.engine._print_failure"):
            result = validator.validate(context)
            assert result == ValidationResult.FAIL

    @pytest.mark.benchmark
    def test_get_commit_message_from_context_file(self):
        """Test _get_commit_message with commit_file."""
        rule = ValidationRule(check="require_signed_off_by")
        validator = SignoffValidator(rule)
        context = ValidationContext(commit_file="dummy")

        with patch("commit_check.engine.get_commit_info") as mock_get_info:
            mock_get_info.side_effect = lambda x: {"s": "test message", "b": ""}[x]
            message = validator._get_commit_message(context)
            assert message == "test message"

    def test_an_empty_message_has_no_trailer_to_look_for(self):
        """An empty message is allow_empty_commits' to judge, not this rule's."""
        validator = SignoffValidator(self._default_signoff_rule())

        with patch("commit_check.engine.get_commit_info") as mock_get_info:
            result = validator.validate(ValidationContext(stdin_text=""))

        assert result == ValidationResult.PASS
        mock_get_info.assert_not_called()


class TestSubjectCapitalizationValidator:
    @pytest.mark.benchmark
    def test_subject_capitalization_validator_valid(self):
        """Test SubjectCapitalizationValidator with capitalized subject."""
        rule = ValidationRule(check="subject_capitalized")
        validator = SubjectCapitalizationValidator(rule)
        context = ValidationContext(stdin_text="feat: Add new feature")

        result = validator.validate(context)
        assert result == ValidationResult.PASS

    @pytest.mark.benchmark
    def test_subject_capitalization_validator_not_capitalized(self):
        """Test SubjectCapitalizationValidator with non-capitalized subject."""
        rule = ValidationRule(check="subject_capitalized")
        validator = SubjectCapitalizationValidator(rule)
        context = ValidationContext(stdin_text="feat: add new feature")

        result = validator.validate(context)
        assert result == ValidationResult.FAIL

    @pytest.mark.parametrize(
        "subject", ["feat: 添加登录", "ログインを追加", "fix: إصلاح الخطأ"]
    )
    def test_a_script_without_case_passes(self, subject):
        """Chinese, Japanese and Arabic have no capital letters to ask for."""
        rule = ValidationRule(check="subject_capitalized")
        validator = SubjectCapitalizationValidator(rule)
        assert validator.validate(ValidationContext(stdin_text=subject)) == (
            ValidationResult.PASS
        )

    @pytest.mark.parametrize(
        "subject",
        ["fixup! feat: add x", "squash! add x", "amend! fix: add x"],
    )
    def test_git_fixup_subject_is_not_judged(self, subject):
        """git writes the lower-case prefix; capitalizing it would stop
        --autosquash from finding the commit."""
        rule = ValidationRule(check="subject_capitalized")
        validator = SubjectCapitalizationValidator(rule)
        assert validator.validate(ValidationContext(stdin_text=subject)) == (
            ValidationResult.SKIP
        )

    def test_author_fixup_lookalike_is_judged(self):
        rule = ValidationRule(check="subject_capitalized")
        validator = SubjectCapitalizationValidator(rule)
        validator._suppress_output = True
        assert validator.validate(ValidationContext(stdin_text="fixup!! add x")) == (
            ValidationResult.FAIL
        )


class TestBodyValidator:
    @pytest.mark.parametrize(
        "message",
        [
            "feat: x\n\nSigned-off-by: T <t@e.com>",
            "feat: x\n\nSigned-off-by: T <t@e.com>\nCo-authored-by: U <u@e.com>",
            "feat: x\n\nFixes: #12\nChange-Id: I1234",
            "feat: x\nSigned-off-by: T <t@e.com>",
        ],
    )
    def test_trailers_alone_are_not_a_body(self, message):
        """``git commit -s`` adds a sign-off; that is not a reason for the change."""
        validator = BodyValidator(ValidationRule(check="require_body"))
        result = validator.validate(ValidationContext(stdin_text=message))
        assert result == ValidationResult.FAIL

    @pytest.mark.parametrize(
        "message",
        [
            "feat: x\n\nExplain why.\n\nSigned-off-by: T <t@e.com>",
            "feat: x\n\nNote: this keeps the old format.",
            "feat: x\nExplain why, right under the subject.",
            "feat: x\n\nSigned-off-by: T <t@e.com>\nand a sentence",
        ],
    )
    def test_a_body_with_or_without_trailers_passes(self, message):
        validator = BodyValidator(ValidationRule(check="require_body"))
        result = validator.validate(ValidationContext(stdin_text=message))
        assert result == ValidationResult.PASS

    @pytest.mark.benchmark
    def test_body_validator_with_body(self):
        """Test BodyValidator with commit body."""
        rule = ValidationRule(check="require_body")
        validator = BodyValidator(rule)
        context = ValidationContext(
            stdin_text="feat: add feature\n\nThis is the commit body"
        )

        result = validator.validate(context)
        assert result == ValidationResult.PASS

    @pytest.mark.benchmark
    def test_body_validator_no_body(self):
        """Test BodyValidator without commit body."""
        rule = ValidationRule(check="require_body")
        validator = BodyValidator(rule)
        context = ValidationContext(stdin_text="feat: add feature")

        result = validator.validate(context)
        assert result == ValidationResult.FAIL

    @pytest.mark.benchmark
    def test_validate_with_body_present(self):
        """Test body validation with body present."""
        rule = ValidationRule(check="require_body")
        validator = BodyValidator(rule)
        context = ValidationContext(stdin_text="feat: add feature\n\nThis is the body")

        result = validator.validate(context)
        assert result == ValidationResult.PASS

    @pytest.mark.benchmark
    def test_validate_with_empty_lines_and_body(self):
        """Test body validation with empty lines before body."""
        rule = ValidationRule(check="require_body")
        validator = BodyValidator(rule)
        context = ValidationContext(
            stdin_text="feat: add feature\n\n\nThis is the body"
        )

        result = validator.validate(context)
        assert result == ValidationResult.PASS

    @pytest.mark.benchmark
    def test_validate_without_body(self):
        """Test body validation without body."""
        rule = ValidationRule(check="require_body")
        validator = BodyValidator(rule)
        context = ValidationContext(stdin_text="feat: add feature")

        with patch("commit_check.engine._print_failure"):
            result = validator.validate(context)
            assert result == ValidationResult.FAIL

    @pytest.mark.benchmark
    def test_validate_with_leading_blank_lines_and_body(self):
        """Test body validation with leading blank lines before body content.

        _get_commit_message() strips input before BodyValidator sees it, so
        leading blank lines are removed and this collapses to a single line
        with no separate subject/body it should FAIL.
        """
        rule = ValidationRule(check="require_body")
        validator = BodyValidator(rule)
        context = ValidationContext(stdin_text="\n\nbody content")

        with patch("commit_check.engine._print_failure"):
            result = validator.validate(context)
            assert result == ValidationResult.FAIL

    @pytest.mark.benchmark
    def test_validate_with_leading_blank_lines_no_body(self):
        """Test body validation with only leading blank lines and no content.

        After stripping, this becomes an empty message, which is treated as
        having no commit message at all — it should PASS.
        """
        rule = ValidationRule(check="require_body")
        validator = BodyValidator(rule)
        context = ValidationContext(stdin_text="\n\n")

        result = validator.validate(context)
        assert result == ValidationResult.PASS

    @pytest.mark.benchmark
    def test_validate_with_whitespace_only_message(self):
        """Test body validation with a whitespace-only message.

        After stripping, this becomes an empty message, same as the
        leading-blank-lines-only case — it should PASS.
        """
        rule = ValidationRule(check="require_body")
        validator = BodyValidator(rule)
        context = ValidationContext(stdin_text=" \n ")

        result = validator.validate(context)
        assert result == ValidationResult.PASS


class TestMessageFileComments:
    """git runs the commit-msg hook before it strips the editor's comments.

    The file then still holds git's comment block and, under ``git commit
    -v``, the scissors line and the diff; none of it is part of the message.
    """

    TEMPLATE = (
        "\n"
        "# Please enter the commit message for your changes. Lines starting\n"
        "# with '#' will be ignored, and an empty message aborts the commit.\n"
        "#\n"
        "# On branch main\n"
        "# Changes to be committed:\n"
        "#\tnew file:   thing.py\n"
        "#\n"
    )
    SCISSORS = (
        "# ------------------------ >8 ------------------------\n"
        "# Do not modify or remove the line above.\n"
        "# Everything below it will be ignored.\n"
        "diff --git a/thing.py b/thing.py\n"
        "+# Signed-off-by: Bob <bob@example.com>\n"
        "+Signed-off-by: Bob <bob@example.com>\n"
    )

    @staticmethod
    def _validate(validator, tmp_path, text):
        path = tmp_path / "COMMIT_EDITMSG"
        path.write_text(text)
        validator._suppress_output = True
        context = ValidationContext(commit_file=str(path))
        with (
            patch("commit_check.util.get_git_config_value", return_value=""),
            patch("commit_check.util.cmd_output", return_value=""),
            patch(
                "commit_check.engine.get_git_user_identity",
                return_value=("Bob", "bob@example.com"),
            ),
        ):
            return validator.validate(context)

    def _signoff(self, tmp_path, text):
        rule = TestSignoffValidator._default_signoff_rule()
        return self._validate(SignoffValidator(rule), tmp_path, text)

    def test_comment_lines_are_not_a_body(self, tmp_path):
        text = "feat: add thing\n" + self.TEMPLATE
        validator = BodyValidator(ValidationRule(check="require_body"))
        result = self._validate(validator, tmp_path, text)
        assert result == ValidationResult.FAIL

    def test_a_body_above_the_comments_still_counts(self, tmp_path):
        text = "feat: add thing\n\nWhy it is needed.\n" + self.TEMPLATE
        validator = BodyValidator(ValidationRule(check="require_body"))
        result = self._validate(validator, tmp_path, text)
        assert result == ValidationResult.PASS

    def test_a_sign_off_in_the_verbose_diff_is_not_a_sign_off(self, tmp_path):
        text = "feat: add thing\n" + self.TEMPLATE + self.SCISSORS
        assert self._signoff(tmp_path, text) == ValidationResult.FAIL

    def test_a_sign_off_above_the_scissors_still_counts(self, tmp_path):
        text = (
            "feat: add thing\n\nSigned-off-by: Bob <bob@example.com>\n"
            + self.TEMPLATE
            + self.SCISSORS
        )
        assert self._signoff(tmp_path, text) == ValidationResult.PASS

    def test_a_comment_line_is_not_the_subject(self, tmp_path):
        text = "# a leading comment\nfeat: add thing\n" + self.TEMPLATE
        validator = SubjectLengthValidator(
            ValidationRule(check="subject_max_length", value=15)
        )
        assert self._validate(validator, tmp_path, text) == ValidationResult.PASS
        assert validator._checked_value == "feat: add thing"


class TestMergeBaseValidator:
    @patch("commit_check.engine.git_merge_base")
    @pytest.mark.benchmark
    def test_merge_base_validator_valid(self, mock_git_merge_base):
        """Test MergeBaseValidator with valid merge base.

        Patched on commit_check.engine, not commit_check.util: the engine
        imported the name directly, so patching the util module rebound
        nothing and these tests were running real git against the checkout
        they happened to be executed in.
        """
        mock_git_merge_base.return_value = 0

        # With no regex, validate() returns PASS at the "no target configured"
        # exit without ever calling git_merge_base — the assertion below would
        # hold no matter what the mock returned. Give it a target so the
        # merge-base path actually runs.
        rule = ValidationRule(check="merge_base", regex=r"^main$")
        validator = MergeBaseValidator(rule)
        context = ValidationContext()

        with (
            patch.object(validator, "_find_target_branch", return_value="origin/main"),
            patch("commit_check.engine.get_branch_name", return_value="feature/test"),
            patch("commit_check.engine.has_commits", return_value=True),
        ):
            result = validator.validate(context)
        assert result == ValidationResult.PASS
        mock_git_merge_base.assert_called_once_with("origin/main", "feature/test")

    @patch("commit_check.engine.has_commits")
    @patch("commit_check.engine.get_branch_name")
    @patch("commit_check.engine.git_merge_base")
    @pytest.mark.benchmark
    def test_merge_base_validator_invalid(
        self, mock_git_merge_base, mock_get_branch_name, mock_has_commits
    ):
        """Test MergeBaseValidator with invalid merge base."""
        mock_has_commits.return_value = True
        mock_get_branch_name.return_value = "feature/test"
        mock_git_merge_base.return_value = 1

        rule = ValidationRule(check="merge_base", regex=r"^main$")
        validator = MergeBaseValidator(rule)
        context = ValidationContext()

        # Mock _find_target_branch to return a target branch
        with patch.object(validator, "_find_target_branch", return_value="main"):
            result = validator.validate(context)
        assert result == ValidationResult.FAIL

    @pytest.mark.benchmark
    def test_validate_with_merge_base_ahead(self):
        """Test merge base validation when branch is ahead."""
        rule = ValidationRule(check="merge_base")
        validator = MergeBaseValidator(rule)
        context = ValidationContext()

        with patch("commit_check.engine.git_merge_base", return_value=0):
            result = validator.validate(context)
            assert result == ValidationResult.PASS

    @pytest.mark.benchmark
    def test_validate_with_merge_base_skip_conditions(self):
        """Test merge base validation skip conditions."""
        rule = ValidationRule(check="merge_base")
        validator = MergeBaseValidator(rule)
        context = ValidationContext()  # No stdin, should skip if no commits

        with patch("commit_check.engine.has_commits", return_value=False):
            result = validator.validate(context)
            assert result == ValidationResult.SKIP  # the rule never ran

    # ------------------------------------------------------------------ #
    #  _find_target_branch —— unit tests for the new impl
    # ------------------------------------------------------------------ #

    @patch("subprocess.run")
    def test_find_target_branch_local_found(self, mock_run):
        """Local branch exists: returns the stripped branch name."""
        mock_run.return_value = subprocess.CompletedProcess(args=[], returncode=0)
        validator = MergeBaseValidator(ValidationRule(check="merge_base"))
        result = validator._find_target_branch("^main$")
        assert result == "main"
        # First call: local branch verification
        assert mock_run.call_args_list[0][0][0][:4] == [
            "git",
            "rev-parse",
            "--verify",
            "refs/heads/main",
        ]

    @patch("subprocess.run")
    def test_find_target_branch_local_missing_remote_found(self, mock_run):
        """Local missing, remote tracking exists: returns the remote-qualified name.

        Qualified, not bare: the caller feeds this straight to ``git merge-base
        --is-ancestor``, and a checkout holding only ``origin/develop`` cannot
        resolve ``develop``. Git exits 128 there, which the validator reports as
        "not rebased onto target branch" — a clean branch failing for a name it
        could not look up.
        """
        mock_run.side_effect = [
            subprocess.CalledProcessError(1, []),  # local fails
            subprocess.CompletedProcess(args=[], returncode=0),  # remote succeeds
        ]
        validator = MergeBaseValidator(ValidationRule(check="merge_base"))
        result = validator._find_target_branch("develop")
        assert result == "origin/develop"
        assert mock_run.call_args_list[1][0][0][:5] == [
            "git",
            "rev-parse",
            "--verify",
            "refs/remotes/origin/develop",
        ]

    @patch("subprocess.run")
    def test_find_target_branch_not_found(self, mock_run):
        """Neither local nor remote exists: returns None."""
        mock_run.side_effect = [
            subprocess.CalledProcessError(1, []),
            subprocess.CalledProcessError(1, []),
        ]
        validator = MergeBaseValidator(ValidationRule(check="merge_base"))
        result = validator._find_target_branch("nonexistent-branch")
        assert result is None

    def test_a_target_that_resolves_to_no_ref_is_not_compared(self):
        """With neither the target nor origin/<target> on disk, nothing is compared.

        A shallow checkout can lack both refs. The rule then skips, with the
        missing target as the reason, without asking git merge-base anything.
        It must not pass: the branch was never compared with anything.
        """
        validator = MergeBaseValidator(
            ValidationRule(check="merge_base", regex=r"^main$")
        )

        with (
            patch.object(validator, "_find_target_branch", return_value=None),
            patch("commit_check.engine.get_branch_name", return_value="feature/x"),
            patch("commit_check.engine.has_commits", return_value=True),
            patch("commit_check.engine.git_merge_base") as mock_merge_base,
        ):
            result = validator.validate(ValidationContext())

        assert result == ValidationResult.SKIP
        assert validator._skip_reason == "rebase target 'main' not found"
        mock_merge_base.assert_not_called()

    def test_merge_base_against_a_real_pull_request_shaped_checkout(self, tmp_path):
        """A branch based on origin/main passes when no local main exists.

        Mocked subprocess is what let this through: every call was asserted
        against the arguments the code happened to pass, so a target name git
        could not resolve looked correct. This drives real git instead.
        """
        from commit_check.util import git_merge_base

        clone, git = _pull_request_shaped_clone(tmp_path)
        git("branch", "-q", "-D", "main", cwd=clone)

        cwd = os.getcwd()
        try:
            os.chdir(clone)
            validator = MergeBaseValidator(ValidationRule(check="merge_base"))
            target = validator._find_target_branch("main")
            assert target == "origin/main"
            # The point of the qualification: this is what the caller runs.
            assert git_merge_base(target, "feat/work") == 0
        finally:
            os.chdir(cwd)

    def test_merge_base_on_a_detached_checkout_with_no_local_branch(self, tmp_path):
        """A detached checkout passes when the branch name resolves to nothing.

        The other half of the same mistake: get_branch_name() falls back to
        GITHUB_HEAD_REF, so on a CI checkout of a pull request it reports a
        branch that was never created locally. git exits 128 on the name, and
        128 was read as "not an ancestor" rather than "could not look that up".
        """
        clone, git = _pull_request_shaped_clone(tmp_path)
        git("checkout", "-q", "--detach", "HEAD", cwd=clone)
        git("branch", "-q", "-D", "main", cwd=clone)
        git("branch", "-q", "-D", "feat/work", cwd=clone)

        cwd = os.getcwd()
        try:
            os.chdir(clone)
            with patch.dict(os.environ, {"GITHUB_HEAD_REF": "feat/never-created"}):
                validator = MergeBaseValidator(
                    ValidationRule(check="merge_base", regex="main")
                )
                result = validator.validate(ValidationContext())
        finally:
            os.chdir(cwd)
        assert result == ValidationResult.PASS

    def test_merge_base_fails_a_diverged_branch_on_a_merge_ref_checkout(self, tmp_path):
        """A branch that is NOT rebased must fail, even on a merge-ref checkout.

        On a pull_request event the runner checks out GitHub's synthetic merge
        commit, whose first parent IS the target tip — so answering the
        ancestry question from HEAD passes every branch, rebased or not. The
        branch must be resolved through its remote-tracking ref instead; this
        test pins that, and fails if the HEAD fallback is consulted first.
        """
        clone, _ = _diverged_merge_ref_clone(tmp_path)
        assert _validate_merge_base(clone) == ValidationResult.FAIL

    def test_merge_base_fails_a_diverged_branch_with_no_remote_ref(self, tmp_path):
        """The same diverged branch must still fail when even the remote ref is
        gone, which is where the fallback chain runs out of names.

        Measured in this shape: origin/main vs feat/work is 128, vs
        origin/feat/work is 128, and vs HEAD is 0 -- so falling through to HEAD
        would pass a branch that is genuinely behind. HEAD's *second* parent is
        the pull request head and answers 1, the truth.
        """
        clone, git = _diverged_merge_ref_clone(tmp_path)
        # Leave the branch unresolvable under every name.
        git("update-ref", "-d", "refs/remotes/origin/feat/work", cwd=clone)
        assert _validate_merge_base(clone) == ValidationResult.FAIL

    @patch("subprocess.run")
    def test_find_target_branch_empty_pattern(self, mock_run):
        """Empty or anchor-only pattern: returns None without calling subprocess."""
        validator = MergeBaseValidator(ValidationRule(check="merge_base"))
        result = validator._find_target_branch("")
        assert result is None
        mock_run.assert_not_called()

    @patch("subprocess.run")
    def test_find_target_branch_plain_name(self, mock_run):
        """Plain branch name (no regex anchors) works correctly."""
        mock_run.return_value = subprocess.CompletedProcess(args=[], returncode=0)
        validator = MergeBaseValidator(ValidationRule(check="merge_base"))
        result = validator._find_target_branch("main")
        assert result == "main"
        assert mock_run.call_args_list[0][0][0][3] == "refs/heads/main"


class TestValidationEngine:
    @pytest.mark.benchmark
    def test_validation_engine_creation(self):
        """Test ValidationEngine creation."""
        rules = [
            ValidationRule(check="message", regex=r"^feat:"),
            ValidationRule(check="branch", regex=r"^feature/"),
        ]
        engine = ValidationEngine(rules)

        assert len(engine.rules) == 2
        assert engine.rules == rules

    @pytest.mark.benchmark
    def test_validation_engine_validate_all_pass(self):
        """Test ValidationEngine with all validations passing."""
        rules = [ValidationRule(check="message", regex=r"^feat:")]
        engine = ValidationEngine(rules)
        context = ValidationContext(stdin_text="feat: add feature")

        result = engine.validate_all(context)
        assert result == ValidationResult.PASS

    @pytest.mark.benchmark
    def test_validate_all_detailed_reports_value_on_pass(self):
        """Passed checks still report the concrete value that was checked."""
        rules = [
            ValidationRule(check="message", regex=r"^feat:"),
            ValidationRule(check="subject_imperative", regex=r""),
        ]
        engine = ValidationEngine(rules)
        context = ValidationContext(stdin_text="feat: add feature")

        outcomes = engine.validate_all_detailed(context)
        assert len(outcomes) == 2
        assert all(o.status == "pass" for o in outcomes)
        by_check = {o.check: o for o in outcomes}
        assert by_check["message"].value == "feat: add feature"
        assert by_check["subject_imperative"].value == "feat: add feature"

    @pytest.mark.benchmark
    def test_validate_all_detailed_author_reports_author_name(self):
        """Author check reports the checked identity even when it passes."""
        rules = [ValidationRule(check="author_name", regex=r"^Jane")]
        engine = ValidationEngine(rules)

        with patch(GIT_CONFIG_VALUE, return_value="Jane Doe"):
            outcomes = engine.validate_all_detailed(ValidationContext())

        assert outcomes[0].status == "pass"
        assert outcomes[0].value == "Jane Doe"

    @pytest.mark.benchmark
    def test_validate_all_detailed_branch_reports_branch_name(self):
        """Branch check reports the branch name even when it passes."""
        rules = [ValidationRule(check="branch", regex=r"^feature/")]
        engine = ValidationEngine(rules)
        context = ValidationContext(stdin_text="feature/add-login")

        outcomes = engine.validate_all_detailed(context)
        assert outcomes[0].status == "pass"
        assert outcomes[0].value == "feature/add-login"
        assert outcomes[0].reason == ""

    @pytest.mark.benchmark
    def test_validate_all_detailed_skip_reports_ignored_author(self):
        """A check skipped for an ignored author says so, not just "skip"."""
        rules = [ValidationRule(check="message", regex=r"^feat:")]
        engine = ValidationEngine(rules)
        context = ValidationContext(
            rev="HEAD",
            config={"commit": {"ignore_authors": ["dependabot[bot]"]}},
        )

        with patch(
            "commit_check.engine.get_commit_info", return_value="dependabot[bot]"
        ):
            outcomes = engine.validate_all_detailed(context)

        assert outcomes[0].status == "skip"
        assert outcomes[0].value == ""
        assert outcomes[0].reason == (
            "author dependabot[bot] is in [commit].ignore_authors"
        )
        assert outcomes[0].to_dict()["reason"] == outcomes[0].reason

    @pytest.mark.benchmark
    def test_validation_engine_validate_all_fail(self):
        """Test ValidationEngine with some validations failing."""
        rules = [
            ValidationRule(check="message", regex=r"^feat:"),
            ValidationRule(check="message", regex=r"^fix:"),  # This will fail
        ]
        engine = ValidationEngine(rules)
        context = ValidationContext(stdin_text="feat: add feature")

        result = engine.validate_all(context)
        assert result == ValidationResult.FAIL

    @pytest.mark.benchmark
    def test_validation_engine_empty_rules(self):
        """Test ValidationEngine with no rules."""
        engine = ValidationEngine([])
        context = ValidationContext()

        result = engine.validate_all(context)
        assert result == ValidationResult.PASS

    def test_rev_resolves_the_author_from_that_commit(self):
        """With a rev, the ignore-list identity is the commit's author."""
        with patch(
            "commit_check.engine.get_commit_info", return_value="Rev Author"
        ) as info:
            author = BaseValidator._resolve_current_author(
                ValidationContext(rev="abc123")
            )
        assert author == "Rev Author"
        info.assert_called_once_with("an", "abc123")

    def test_rev_reads_the_body_from_that_commit(self):
        """The body fallback follows the named revision, not HEAD."""
        rule = ValidationRule(check="require_body", value=True)
        validator = BodyValidator(rule)

        def fake_info(fmt, sha="HEAD"):
            assert sha == "abc123"
            return "a body line" if fmt == "b" else "feat: subject"

        with (
            patch("commit_check.engine.get_commit_info", side_effect=fake_info),
            patch("commit_check.engine.has_commits", return_value=True),
        ):
            result = validator.validate(ValidationContext(rev="abc123"))
        assert result == ValidationResult.PASS

    def test_rev_scans_that_commits_body_for_ai_attribution(self):
        """The attribution scan follows the named revision, not HEAD."""
        rule = ValidationRule(check="ai_attribution", value="forbid")
        validator = AiAttributionValidator(rule)
        validator._suppress_output = True

        def fake_info(fmt, sha="HEAD"):
            assert sha == "abc123"
            return "feat: subject\n\nCo-Authored-By: Claude <noreply@anthropic.com>"

        with (
            patch("commit_check.engine.get_commit_info", side_effect=fake_info),
            patch("commit_check.engine.has_commits", return_value=True),
        ):
            result = validator.validate(ValidationContext(rev="abc123"))
        assert result == ValidationResult.FAIL

    def test_capitalization_declines_to_judge_a_merge_subject(self):
        rule = ValidationRule(check="subject_capitalized")
        validator = SubjectCapitalizationValidator(rule)
        context = ValidationContext(stdin_text="Merge branch 'x' into y")
        assert validator.validate(context) == ValidationResult.SKIP

    @pytest.mark.parametrize(
        "subject, expected",
        [
            ("Add feature", ValidationResult.PASS),
            ("Update", ValidationResult.PASS),
            ("add Feature", ValidationResult.FAIL),
            ("feat(api)!: Drop legacy", ValidationResult.PASS),
            ("feat(api)!: drop legacy", ValidationResult.FAIL),
        ],
    )
    def test_capitalization_reads_a_plain_subject_from_its_first_word(
        self, subject, expected
    ):
        """Without a colon there is no type: the first word is the description.

        Treating any first word as a type judged "Add feature" on the "f" of
        "feature" and let "add Feature" through."""
        rule = ValidationRule(check="subject_capitalized")
        validator = SubjectCapitalizationValidator(rule)
        validator._suppress_output = True
        context = ValidationContext(stdin_text=subject)
        assert validator.validate(context) == expected

    def test_capitalization_judges_a_subject_that_merely_mentions_merge(self):
        """Only git's exact "Merge " prefix is machine-written; a subject
        that happens to start with the word in lowercase is author prose."""
        rule = ValidationRule(check="subject_capitalized")
        validator = SubjectCapitalizationValidator(rule)
        context = ValidationContext(stdin_text="merge the parser tables")
        assert validator.validate(context) == ValidationResult.FAIL

    def test_skipped_checks_are_named_on_stderr(self, capsys):
        """A silent skip reads as a pass; the notice is what tells them apart.

        This is the CI trap in miniature: HEAD is a merge commit, the
        subject rules decline to judge it, and before the notice existed the
        run reported success having validated nothing it was asked about.
        """
        rules = [
            ValidationRule(check="subject_imperative"),
            ValidationRule(check="subject_max_length", value=80),
        ]
        engine = ValidationEngine(rules)
        context = ValidationContext(
            stdin_text="Merge branch 'main' into topic", no_banner=True
        )

        assert engine.validate_all(context) == ValidationResult.PASS
        err = capsys.readouterr().err
        assert "skipped" in err
        assert "subject-imperative" in err
        assert "subject-max-length" in err

    def test_no_notice_when_nothing_skipped(self, capsys):
        rules = [ValidationRule(check="subject_max_length", value=80)]
        engine = ValidationEngine(rules)
        context = ValidationContext(stdin_text="feat: add a thing", no_banner=True)

        assert engine.validate_all(context) == ValidationResult.PASS
        assert "skipped" not in capsys.readouterr().err

    @pytest.mark.benchmark
    def test_validation_engine_unknown_validator_type(self):
        """Test ValidationEngine with unknown validator type."""
        rules = [ValidationRule(check="unknown_check", regex=r".*")]
        engine = ValidationEngine(rules)
        context = ValidationContext()

        # Should not raise an error, just skip unknown validators
        result = engine.validate_all(context)
        assert result == ValidationResult.PASS  # No validation performed = PASS

    @pytest.mark.benchmark
    def test_validate_all_with_unknown_validator(self):
        """Test validation engine with unknown validator type."""
        rules = [
            ValidationRule(check="unknown_check_type", regex=r".*"),
            ValidationRule(check="message", regex=r"^feat:"),
        ]
        engine = ValidationEngine(rules)
        context = ValidationContext(stdin_text="feat: add feature")

        result = engine.validate_all(context)
        assert (
            result == ValidationResult.PASS
        )  # Unknown validator skipped, remaining passes

    def test_validate_all_detailed_reports_nothing_for_an_unknown_check(self):
        """A rule no validator handles gets no outcome, not a pass."""
        rules = [
            ValidationRule(check="unknown_check_type", regex=r".*"),
            ValidationRule(check="message", regex=r"^feat:"),
        ]
        engine = ValidationEngine(rules)

        outcomes = engine.validate_all_detailed(
            ValidationContext(stdin_text="feat: add feature")
        )

        assert [(o.check, o.status) for o in outcomes] == [("message", "pass")]

    @pytest.mark.benchmark
    def test_validate_all_mixed_results(self):
        """Test validation engine with mixed pass/fail results."""
        rules = [
            ValidationRule(check="message", regex=r"^feat:"),  # Will pass
            ValidationRule(check="subject_max_length", value=5),  # Will fail
        ]
        engine = ValidationEngine(rules)
        context = ValidationContext(stdin_text="feat: add new feature")

        with patch("commit_check.engine._print_failure"):
            result = engine.validate_all(context)
            assert result == ValidationResult.FAIL  # Any failure = overall failure

    @pytest.mark.benchmark
    def test_validation_engine_validator_map(self):
        """Test ValidationEngine VALIDATOR_MAP contains expected mappings."""
        engine = ValidationEngine([])

        expected_mappings = {
            "message": CommitMessageValidator,
            "subject_capitalized": SubjectCapitalizationValidator,
            "subject_imperative": SubjectImperativeValidator,
            "subject_max_length": SubjectLengthValidator,
            "subject_min_length": SubjectLengthValidator,
            "author_name": AuthorValidator,
            "author_email": AuthorValidator,
            "branch": BranchValidator,
            "merge_base": MergeBaseValidator,
            "require_signed_off_by": SignoffValidator,
            "require_body": BodyValidator,
            "allow_merge_commits": CommitTypeValidator,
            "allow_revert_commits": CommitTypeValidator,
            "allow_empty_commits": CommitTypeValidator,
            "allow_fixup_commits": CommitTypeValidator,
            "allow_wip_commits": CommitTypeValidator,
            "ignore_authors": CommitTypeValidator,
            "ai_attribution": AiAttributionValidator,
            "ai_disclosure": AiAttributionValidator,
            "ai_co_author": AiAttributionValidator,
            "ai_signoff": AiAttributionValidator,
        }

        for check, validator_class in expected_mappings.items():
            assert engine.VALIDATOR_MAP[check] == validator_class


class TestSubjectValidator:
    """Test SubjectValidator base class."""

    @pytest.mark.benchmark
    def test_get_subject_with_context_stdin(self):
        """Test _get_subject with stdin_text."""
        rule = ValidationRule(check="subject_capitalized")
        validator = SubjectCapitalizationValidator(rule)
        context = ValidationContext(stdin_text="feat: add new feature")

        subject = validator._get_subject(context)
        assert subject == "feat: add new feature"

    @pytest.mark.benchmark
    def test_get_subject_with_context_file(self):
        """Test _get_subject with commit_file."""
        rule = ValidationRule(check="subject_capitalized")
        validator = SubjectCapitalizationValidator(rule)
        context = ValidationContext(commit_file="dummy")

        with patch(
            "builtins.open", mock_open(read_data="fix: resolve bug\n\nBody text")
        ):
            subject = validator._get_subject(context)
            assert subject == "fix: resolve bug"

    @pytest.mark.benchmark
    def test_get_subject_fallback_to_git(self):
        """Test _get_subject fallback to git."""
        rule = ValidationRule(check="subject_capitalized")
        validator = SubjectCapitalizationValidator(rule)
        context = ValidationContext()

        with patch(
            "commit_check.engine.get_commit_info", return_value="chore: update deps"
        ):
            subject = validator._get_subject(context)
            assert subject == "chore: update deps"

    @pytest.mark.benchmark
    def test_get_subject_with_file_not_found(self):
        """Test _get_subject when commit file not found."""
        rule = ValidationRule(check="subject_capitalized")
        validator = SubjectCapitalizationValidator(rule)
        context = ValidationContext(commit_file="/nonexistent/file")

        with patch(
            "commit_check.engine.get_commit_info", return_value="fallback message"
        ):
            subject = validator._get_subject(context)
            assert subject == "fallback message"

    @patch("commit_check.engine.has_commits")
    @patch("commit_check.engine.get_commit_info")
    @pytest.mark.benchmark
    def test_validate_empty_subject_passes(
        self, mock_get_commit_info, mock_has_commits
    ):
        """SubjectValidator returns PASS when subject is empty."""
        mock_has_commits.return_value = True
        mock_get_commit_info.side_effect = lambda fmt: {
            "s": "",
            "b": "",
            "an": "author",
        }.get(fmt, "")

        rule = ValidationRule(check="subject_capitalized")
        validator = SubjectCapitalizationValidator(rule)
        context = ValidationContext()

        result = validator.validate(context)
        assert result == ValidationResult.PASS

    def test_the_base_subject_rule_judges_nothing(self):
        """The base class reads the subject; each subclass supplies the verdict."""
        validator = SubjectValidator(ValidationRule(check="subject_imperative"))

        result = validator.validate(
            ValidationContext(stdin_text="added things\n\nBody")
        )

        assert result == ValidationResult.PASS
        assert validator._checked_value == "added things"


class TestSubjectImperativeValidator:
    """Test SubjectImperativeValidator edge cases."""

    @pytest.mark.benchmark
    @pytest.mark.parametrize(
        "subject",
        [
            "fix: backport the patch",
            "chore: comment out the entry",
            "docs: embed the example",
            "build: polyfill the API",
            "docs: revamp the profile",
            "chore: vendor the dependency",
        ],
    )
    def test_validate_with_common_imperative_subjects(self, subject):
        """Common imperative verbs pass subject validation."""
        rule = ValidationRule(check="subject_imperative")
        validator = SubjectImperativeValidator(rule)
        context = ValidationContext(stdin_text=subject)

        result = validator.validate(context)

        assert result == ValidationResult.PASS

    @pytest.mark.parametrize(
        "subject",
        [
            # Rejected before the list was extended, every one of them written
            # in correct imperative mood.
            "feat: settle the report format",
            "fix: avoid a second lookup",
            "docs: clarify the default value",
            "refactor: factor out the helper",
            "chore: teach the parser about tabs",
            "fix: free the buffer on the error path",
            "refactor: inline the wrapper",
            "fix: restore the previous behaviour",
            "chore: retire the legacy flag",
            # British spelling is not a mistake. The last pair is the case the
            # file used to get wrong most often: the -ize form was listed and
            # the -ise one was not, so only half of a spelling pair worked.
            "refactor: normalise the path separators",
            "chore: prioritise the queue",
            "feat: customise the template",
            "feat: customize the template",
        ],
    )
    def test_correct_imperative_subjects_are_not_rejected(self, subject):
        """Words a contributor would have had to reword around must pass.

        A whitelist can only approximate "is this an imperative verb", and the
        cost of a gap falls on someone who wrote the subject correctly.
        """
        rule = ValidationRule(check="subject_imperative")
        validator = SubjectImperativeValidator(rule)
        context = ValidationContext(stdin_text=subject)

        assert validator.validate(context) == ValidationResult.PASS

    @pytest.mark.parametrize(
        "subject",
        [
            "fix: updated the parser",
            "feat: adding a new flag",
            "fix: fixes the crash",
            "chore: removed the dead code",
        ],
    )
    def test_wrong_verb_forms_still_fail(self, subject):
        """Extending the list must not weaken what the rule is there to catch."""
        rule = ValidationRule(check="subject_imperative")
        validator = SubjectImperativeValidator(rule)
        context = ValidationContext(stdin_text=subject)

        assert validator.validate(context) == ValidationResult.FAIL

    @pytest.mark.benchmark
    def test_validate_with_imperative_subject(self):
        """Test validation with proper imperative subject."""
        rule = ValidationRule(check="subject_imperative")
        validator = SubjectImperativeValidator(rule)
        context = ValidationContext(stdin_text="fix: resolve the issue")

        result = validator.validate(context)
        assert result == ValidationResult.PASS

    @pytest.mark.benchmark
    def test_validate_with_non_imperative_subject(self):
        """Test validation with non-imperative subject."""
        rule = ValidationRule(check="subject_imperative")
        validator = SubjectImperativeValidator(rule)
        context = ValidationContext(stdin_text="fix: resolved the issue")

        # Mock the print function to avoid output during tests
        with patch("commit_check.engine._print_failure"):
            result = validator.validate(context)
            assert result == ValidationResult.FAIL

    @pytest.mark.benchmark
    def test_validate_short_subject(self):
        """Test validation with very short subject (edge case)."""
        rule = ValidationRule(check="subject_imperative")
        validator = SubjectImperativeValidator(rule)
        context = ValidationContext(stdin_text="feat: add")

        # "add" is a valid imperative word with conventional prefix
        result = validator.validate(context)
        assert result == ValidationResult.PASS

    @pytest.mark.benchmark
    def test_validate_with_breaking_change(self):
        """Test validation with breaking change notation."""
        rule = ValidationRule(check="subject_imperative")
        validator = SubjectImperativeValidator(rule)
        context = ValidationContext(stdin_text="feat!: update authentication system")

        # "update" is a valid imperative word with breaking change notation
        result = validator.validate(context)
        assert result == ValidationResult.PASS

    @pytest.mark.benchmark
    def test_validate_with_scoped_breaking_change(self):
        """Test validation with scoped breaking change notation."""
        rule = ValidationRule(check="subject_imperative")
        validator = SubjectImperativeValidator(rule)
        context = ValidationContext(stdin_text="fix(auth)!: resolve login bug")

        # "resolve" is a valid imperative word with scope and breaking change notation
        result = validator.validate(context)
        assert result == ValidationResult.PASS

    @pytest.mark.parametrize(
        "subject", ["- tidy the changelog", "🎉 first release", "[docs] spelling"]
    )
    def test_a_subject_without_a_leading_word_is_not_judged(self, subject):
        """With no first word there is no verb form to reject."""
        validator = SubjectImperativeValidator(
            ValidationRule(check="subject_imperative")
        )
        result = validator.validate(ValidationContext(stdin_text=subject))
        assert result == ValidationResult.PASS


class TestCoAuthorSkip:
    """Tests for co-author bypass logic in _should_skip_commit_validation."""

    @pytest.mark.benchmark
    def test_co_author_in_ignore_list_skips_validation(self):
        """Test that a commit with a co-author in ignore_authors is skipped."""
        rule = ValidationRule(
            check="message",
            regex=CONVENTIONAL_COMMIT_REGEX,
            error=BAD_COMMIT_MSG,
            suggest=USE_CONVENTIONAL_FORMAT,
        )
        validator = CommitMessageValidator(rule)

        message = "Update README\n\nCo-authored-by: coderabbitai[bot] <bot@example.com>"
        config = {"commit": {"ignore_authors": ["coderabbitai[bot]"]}}
        context = ValidationContext(stdin_text=message, config=config)

        with patch("commit_check.engine.get_commit_info", return_value="other-author"):
            result = validator.validate(context)
        assert result == ValidationResult.SKIP
        assert validator._skip_reason == (
            "co-author coderabbitai[bot] is in [commit].ignore_authors"
        )

    @pytest.mark.parametrize(
        "key", ["Co-authored-by", "Co-Authored-By", "co-authored-by"]
    )
    def test_co_author_trailer_key_is_case_insensitive(self, key):
        """git reads trailer keys in any case, and tools write them
        differently: Claude Code writes "Co-Authored-By:"."""
        rule = ValidationRule(check="message", regex=CONVENTIONAL_COMMIT_REGEX)
        validator = CommitMessageValidator(rule)
        message = f"Update README\n\n{key}: Release Bot <bot@example.com>"
        config = {"commit": {"ignore_authors": ["Release Bot"]}}
        context = ValidationContext(stdin_text=message, config=config)

        with patch("commit_check.engine.get_commit_info", return_value="other-author"):
            assert validator.validate(context) == ValidationResult.SKIP

    @pytest.mark.parametrize(
        ("section", "settings", "check", "body"),
        [
            (
                "commit",
                {"ai_attribution": "forbid"},
                "ai_attribution",
                "Co-authored-by: Claude <noreply@anthropic.com>\n",
            ),
            (
                "commit",
                {"ai_attribution": "disclose"},
                "ai_disclosure",
                "Co-authored-by: Claude <noreply@anthropic.com>\n",
            ),
            (
                "commit",
                {"ai_attribution": "disclose"},
                "ai_co_author",
                "Co-authored-by: Claude <noreply@anthropic.com>\n",
            ),
            (
                "commit",
                {"ai_attribution": "disclose"},
                "ai_signoff",
                "Signed-off-by: Claude <noreply@anthropic.com>\n",
            ),
            ("commit", {"ai_attribution": "require"}, "ai_disclosure", ""),
            (
                "pull_request",
                {"ai_declaration_checkboxes": ["AI was used", "No AI was used"]},
                "ai_declaration",
                "",
            ),
            (
                "pull_request",
                {"require_issue_reference": True},
                "issue_reference",
                "",
            ),
            (
                "pull_request",
                {"description_min_length": 500},
                "description_min_length",
                "",
            ),
        ],
    )
    def test_an_ignored_co_author_does_not_switch_off_the_ai_and_description_rules(
        self, section, settings, check, body
    ):
        """Whoever writes the message writes its co-author lines, so one line
        naming an ignored bot must not wave the rest of the message through."""
        config = get_default_config()
        config["commit"]["ignore_authors"] = ["dependabot[bot]"]
        config.setdefault(section, {}).update(settings)
        (rule,) = [r for r in RuleBuilder(config).build_all_rules() if r.check == check]
        message = (
            f"fix: handle empty input\n\n{body}"
            "Co-authored-by: dependabot[bot] <support@github.com>"
        )

        def validate(author):
            validator = ValidationEngine.VALIDATOR_MAP[check](rule)
            context = ValidationContext(stdin_text=message, config=config)
            with (
                patch.dict(os.environ, {"GIT_AUTHOR_NAME": author}),
                patch("commit_check.engine._print_failure"),
            ):
                return validator.validate(context)

        assert validate("Dev Person") == ValidationResult.FAIL
        # The author is not the message's to write, so an ignored one skips.
        assert validate("dependabot[bot]") == ValidationResult.SKIP

    def test_an_ignored_co_author_does_not_switch_off_the_ai_author_rule(self):
        config = {"commit": {"ignore_authors": ["dependabot[bot]"]}}
        validator = AiAuthorValidator(
            ValidationRule(check="ai_author", value="disclose")
        )
        context = ValidationContext(
            stdin_text="fix: x\n\nCo-authored-by: dependabot[bot] <support@github.com>",
            config=config,
        )
        identity = {
            "GIT_AUTHOR_NAME": "Claude",
            "GIT_AUTHOR_EMAIL": "noreply@anthropic.com",
        }
        with (
            patch.dict(os.environ, identity),
            patch("commit_check.engine._print_failure"),
        ):
            assert validator.validate(context) == ValidationResult.FAIL

    @pytest.mark.benchmark
    def test_co_author_not_in_ignore_list_does_not_skip(self):
        """Test that co-author not in ignore list does not bypass validation."""
        rule = ValidationRule(
            check="message",
            regex=CONVENTIONAL_COMMIT_REGEX,
            error=BAD_COMMIT_MSG,
            suggest=USE_CONVENTIONAL_FORMAT,
        )
        validator = CommitMessageValidator(rule)

        message = "Update README\n\nCo-authored-by: someuser <user@example.com>"
        config = {"commit": {"ignore_authors": ["coderabbitai[bot]"]}}
        context = ValidationContext(stdin_text=message, config=config)

        with (
            patch("commit_check.engine.get_commit_info", return_value="other-author"),
            patch("commit_check.engine._print_failure"),
        ):
            result = validator.validate(context)
        assert result == ValidationResult.FAIL

    @pytest.mark.benchmark
    def test_co_author_in_ignore_list_from_commit_file(self):
        """Test co-author skip logic when message comes from a commit file."""
        import os
        import tempfile

        rule = ValidationRule(
            check="message",
            regex=CONVENTIONAL_COMMIT_REGEX,
            error=BAD_COMMIT_MSG,
            suggest=USE_CONVENTIONAL_FORMAT,
        )
        validator = CommitMessageValidator(rule)

        message = "Update docs\n\nCo-authored-by: dependabot[bot] <bot@github.com>"
        config = {"commit": {"ignore_authors": ["dependabot[bot]"]}}

        with tempfile.NamedTemporaryFile(mode="w", delete=False) as f:
            f.write(message)
            commit_file = f.name

        try:
            context = ValidationContext(commit_file=commit_file, config=config)
            with patch(
                "commit_check.engine.get_commit_info", return_value="main-author"
            ):
                result = validator.validate(context)
            assert result == ValidationResult.SKIP
        finally:
            os.unlink(commit_file)

    @pytest.mark.benchmark
    def test_author_in_ignore_list_uses_git_config_when_stdin(self):
        """
        Bug-fix guard: when stdin is piped, the last commit's author
        (e.g. a bot in the ignore list) must NOT suppress validation.
        The check should use the local git config user.name instead.
        """
        rule = ValidationRule(
            check="message",
            regex=CONVENTIONAL_COMMIT_REGEX,
            error=BAD_COMMIT_MSG,
            suggest=USE_CONVENTIONAL_FORMAT,
        )
        validator = CommitMessageValidator(rule)

        # HEAD author is "pre-commit-ci[bot]" (in ignore list)
        # but local git config user.name is a human (not ignored)
        # stdin is a proper conventional commit — validation should run.
        message = "fix: resolve edge case in parser"
        config = {"commit": {"ignore_authors": ["pre-commit-ci[bot]"]}}
        context = ValidationContext(stdin_text=message, config=config)

        with (
            patch(
                "commit_check.engine.get_commit_info", return_value="pre-commit-ci[bot]"
            ),
            patch(
                "commit_check.engine.get_git_config_value",
                return_value="Alice Developer",
            ),
        ):
            result = validator.validate(context)
        # Not skipped — Alice is not in ignore_authors, so validation runs
        assert result == ValidationResult.PASS  # message is valid

    @pytest.mark.parametrize(
        ("env_name", "expected"),
        [
            ("Renovate Bot", ValidationResult.SKIP),
            ("Alice Developer", ValidationResult.PASS),
            ("", ValidationResult.PASS),
        ],
    )
    def test_author_in_ignore_list_uses_the_pending_author(
        self, monkeypatch, env_name, expected
    ):
        """A piped message is judged by the author git would record.

        ``GIT_AUTHOR_NAME`` outranks ``user.name`` there, which is how the
        Action hands over the author of a pull request commit it pipes in.
        """
        validator = CommitMessageValidator(
            ValidationRule(
                check="message",
                regex=CONVENTIONAL_COMMIT_REGEX,
                error=BAD_COMMIT_MSG,
                suggest=USE_CONVENTIONAL_FORMAT,
            )
        )
        context = ValidationContext(
            stdin_text="fix: resolve edge case in parser",
            config={"commit": {"ignore_authors": ["Renovate Bot"]}},
        )
        monkeypatch.setenv("GIT_AUTHOR_NAME", env_name)
        with patch(
            "commit_check.engine.get_git_config_value",
            return_value="Alice Developer",
        ):
            assert validator.validate(context) == expected

    def test_pending_author_ignore_check_prefers_author_name_config(self, monkeypatch):
        """author.name outranks user.name, as it does for the author checks."""
        monkeypatch.delenv("GIT_AUTHOR_NAME", raising=False)
        config = {"author.name": "Renovate Bot", "user.name": "Alice Developer"}
        validator = CommitMessageValidator(
            ValidationRule(
                check="message",
                regex=CONVENTIONAL_COMMIT_REGEX,
                error=BAD_COMMIT_MSG,
                suggest=USE_CONVENTIONAL_FORMAT,
            )
        )
        context = ValidationContext(
            stdin_text="not conventional",
            config={"commit": {"ignore_authors": ["Renovate Bot"]}},
        )
        with patch(
            "commit_check.engine.get_git_config_value",
            side_effect=lambda key: config.get(key, ""),
        ):
            assert validator.validate(context) == ValidationResult.SKIP

    def test_pending_author_ignore_check_reads_git_environment(self, monkeypatch):
        """End to end: GIT_AUTHOR_NAME reaches the ignore list unmocked."""
        monkeypatch.setenv("GIT_AUTHOR_NAME", "Renovate Bot")
        monkeypatch.setenv("GIT_AUTHOR_EMAIL", "bot@renovateapp.com")
        validator = CommitMessageValidator(
            ValidationRule(
                check="message",
                regex=CONVENTIONAL_COMMIT_REGEX,
                error=BAD_COMMIT_MSG,
                suggest=USE_CONVENTIONAL_FORMAT,
            )
        )
        context = ValidationContext(
            stdin_text="not conventional at all",
            config={"commit": {"ignore_authors": ["Renovate Bot"]}},
        )
        assert validator.validate(context) == ValidationResult.SKIP

    @pytest.mark.benchmark
    def test_author_in_ignore_list_uses_commit_author_when_no_stdin(self):
        """
        Regression guard: when validating an existing commit (no stdin),
        the check must use the commit's own author, not the local git config.
        A bot commit should still be skipped when its author is ignore_authors,
        even if user.name is a human.
        """
        rule = ValidationRule(
            check="message",
            regex=CONVENTIONAL_COMMIT_REGEX,
            error=BAD_COMMIT_MSG,
            suggest=USE_CONVENTIONAL_FORMAT,
        )
        validator = CommitMessageValidator(rule)

        # HEAD author is "dependabot[bot]" (in ignore list)
        # local git config user.name is a human (not ignored)
        # no stdin — validating the last commit as-is.
        config = {"commit": {"ignore_authors": ["dependabot[bot]"]}}
        context = ValidationContext(config=config)

        with (
            patch("commit_check.engine.has_commits", return_value=True),
            patch(
                "commit_check.engine.get_commit_info", return_value="dependabot[bot]"
            ),
            patch(
                "commit_check.engine.get_git_config_value",
                return_value="Alice Developer",
            ),
        ):
            result = validator.validate(context)
        # Skipped — the commit's author (dependabot[bot]) is in ignore_authors
        assert result == ValidationResult.SKIP

    @pytest.mark.benchmark
    def test_author_in_ignore_list_falls_back_to_git_config_when_commit_info_empty(
        self,
    ):
        """
        Coverage guard: when no stdin/commit_file and get_commit_info("an")
        returns empty, _resolve_current_author must fall back to
        get_git_config_value("user.name").
        """
        rule = ValidationRule(
            check="message",
            regex=CONVENTIONAL_COMMIT_REGEX,
            error=BAD_COMMIT_MSG,
            suggest=USE_CONVENTIONAL_FORMAT,
        )
        validator = CommitMessageValidator(rule)

        config = {"commit": {"ignore_authors": ["Developer Bot"]}}
        context = ValidationContext(config=config)

        with (
            patch("commit_check.engine.has_commits", return_value=True),
            patch("commit_check.engine.get_commit_info", return_value=""),
            patch(
                "commit_check.engine.get_git_config_value",
                return_value="Developer Bot",
            ),
        ):
            result = validator.validate(context)
        # Skipped — fallback author (Developer Bot) is in ignore_authors
        assert result == ValidationResult.SKIP

    def test_rev_reads_co_authors_from_that_commit(self):
        """With a revision, the co-authors come from that commit's body."""
        validator = BodyValidator(ValidationRule(check="require_body"))
        context = ValidationContext(
            rev="abc123", config={"commit": {"ignore_authors": ["Release Bot"]}}
        )
        commit = {"an": "Ada Lovelace", "b": "Co-authored-by: Release Bot <bot@x.org>"}

        with patch(
            "commit_check.engine.get_commit_info",
            side_effect=lambda fmt, sha="HEAD": commit[fmt],
        ) as mock_info:
            result = validator.validate(context)

        assert result == ValidationResult.SKIP
        mock_info.assert_any_call("b", "abc123")


class TestGetGitConfigValue:
    """Tests for the AuthorValidator using git config (Issue #298)."""

    @pytest.mark.benchmark
    def test_author_name_uses_git_config_when_available(self):
        """Author name validation uses git config user.name when set."""
        rule = ValidationRule(
            check="author_name",
            regex=r"^[A-Za-z ]+$",
            error="Invalid author name",
            suggest="Set a valid name",
        )
        validator = AuthorValidator(rule)
        context = ValidationContext()

        with (
            patch("commit_check.engine.get_commit_info", return_value="some-author"),
            patch(
                GIT_CONFIG_VALUE,
                return_value="01 Invalid Name",
            ),
            patch("commit_check.engine._print_failure"),
        ):
            result = validator.validate(context)
        assert result == ValidationResult.FAIL

    @pytest.mark.benchmark
    def test_author_name_falls_back_to_git_log_when_config_empty(self):
        """Author name validation falls back to git log when git config is empty."""
        rule = ValidationRule(
            check="author_name",
            regex=r"^[A-Za-z ]+$",
            error="Invalid author name",
            suggest="Set a valid name",
        )
        validator = AuthorValidator(rule)
        context = ValidationContext()

        with (
            patch(GIT_CONFIG_VALUE, return_value=""),
            patch("commit_check.engine.get_commit_info", return_value="Valid Name"),
        ):
            result = validator.validate(context)
        assert result == ValidationResult.PASS

    @pytest.mark.benchmark
    def test_author_email_uses_git_config_when_available(self):
        """Author email validation uses git config user.email when set."""
        rule = ValidationRule(
            check="author_email",
            regex=r"^.+@.+$",
            error="Invalid email",
            suggest="Set a valid email",
        )
        validator = AuthorValidator(rule)
        context = ValidationContext()

        with (
            patch("commit_check.engine.get_commit_info", return_value="some-author"),
            patch(
                GIT_CONFIG_VALUE,
                return_value="user@example.com",
            ),
        ):
            result = validator.validate(context)
        assert result == ValidationResult.PASS


class TestForcePushValidator:
    """Tests for the ForcePushValidator class."""

    ZERO_SHA = "0000000000000000000000000000000000000000"

    def _make_rule(self):
        return ValidationRule(
            check="no_force_push",
            error="Force push is not allowed",
            suggest="Use a normal push instead of --force or --force-with-lease",
            value=False,
        )

    @pytest.mark.benchmark
    def test_no_stdin_skips_validation(self):
        """With no push refs there is nothing to compare, so the check skips."""
        rule = self._make_rule()
        validator = ForcePushValidator(rule)
        context = ValidationContext()  # stdin_text=None

        result = validator.validate(context)
        assert result == ValidationResult.SKIP

    @pytest.mark.benchmark
    def test_multiple_push_refs_accumulate_checked_value(self):
        """Every validated ref pair is preserved, not overwritten."""
        rule = self._make_rule()
        validator = ForcePushValidator(rule)
        stdin = (
            "refs/heads/main deadbeef refs/heads/main abc123\n"
            "refs/heads/feature/x deadbeef refs/heads/feature/x "
            f"{self.ZERO_SHA}\n"
        )
        context = ValidationContext(stdin_text=stdin)

        with patch("commit_check.engine.git_merge_base", return_value=0):
            result = validator.validate(context)

        assert result == ValidationResult.PASS
        assert validator._checked_value == (
            "refs/heads/main -> refs/heads/main\n"
            "refs/heads/feature/x -> refs/heads/feature/x"
        )

    @pytest.mark.benchmark
    def test_no_stdin_with_upstream_fallback_skips_without_upstream(self):
        """Standalone mode skips when the current branch has no upstream."""
        rule = self._make_rule()
        validator = ForcePushValidator(rule)
        context = ValidationContext(push_upstream_fallback=True)

        with patch("commit_check.engine.get_upstream_branch", return_value=""):
            result = validator.validate(context)

        assert result == ValidationResult.SKIP

    @pytest.mark.benchmark
    def test_no_stdin_with_upstream_fallback_passes_fast_forward(self):
        """Standalone mode passes when upstream is an ancestor of HEAD."""
        rule = self._make_rule()
        validator = ForcePushValidator(rule)
        context = ValidationContext(push_upstream_fallback=True)

        with (
            patch(
                "commit_check.engine.get_upstream_branch", return_value="origin/main"
            ),
            patch("commit_check.engine.get_upstream_remote_sha", return_value="abc123"),
            patch("commit_check.engine.git_merge_base", return_value=0),
        ):
            result = validator.validate(context)

        assert result == ValidationResult.PASS

    @pytest.mark.benchmark
    def test_upstream_fallback_text_mode_skips_branch_lookup(self):
        """Text mode does not pay for the extra branch-name lookup."""
        rule = self._make_rule()
        validator = ForcePushValidator(rule)
        context = ValidationContext(push_upstream_fallback=True)

        with (
            patch(
                "commit_check.engine.get_upstream_branch", return_value="origin/main"
            ),
            patch("commit_check.engine.get_upstream_remote_sha", return_value="abc123"),
            patch("commit_check.engine.git_merge_base", return_value=0),
            patch("commit_check.engine.get_branch_name") as mock_branch,
        ):
            result = validator.validate(context)

        assert result == ValidationResult.PASS
        mock_branch.assert_not_called()

    @pytest.mark.benchmark
    def test_upstream_fallback_structured_mode_records_value(self):
        """Structured mode records branch -> upstream as the checked value."""
        rule = self._make_rule()
        validator = ForcePushValidator(rule)
        validator._collect_value = True
        context = ValidationContext(push_upstream_fallback=True)

        with (
            patch(
                "commit_check.engine.get_upstream_branch", return_value="origin/main"
            ),
            patch("commit_check.engine.get_upstream_remote_sha", return_value="abc123"),
            patch("commit_check.engine.git_merge_base", return_value=0),
            patch("commit_check.engine.get_branch_name", return_value="main"),
        ):
            result = validator.validate(context)

        assert result == ValidationResult.PASS
        assert validator._checked_value == "main -> origin/main"

    @pytest.mark.benchmark
    def test_no_stdin_with_upstream_fallback_uses_tracking_ref_when_remote_sha_missing(
        self,
    ):
        """Standalone mode uses local tracking ref if ls-remote lookup fails."""
        rule = self._make_rule()
        validator = ForcePushValidator(rule)
        context = ValidationContext(push_upstream_fallback=True)

        with (
            patch(
                "commit_check.engine.get_upstream_branch", return_value="origin/main"
            ),
            patch("commit_check.engine.get_upstream_remote_sha", return_value=""),
            patch("commit_check.engine.git_merge_base", return_value=0) as mock_merge,
        ):
            result = validator.validate(context)

        mock_merge.assert_called_once_with("origin/main", "HEAD")
        assert result == ValidationResult.PASS

    @pytest.mark.benchmark
    def test_no_stdin_with_upstream_fallback_blocks_force_push(self):
        """Standalone mode fails when pushing HEAD to upstream requires force."""
        rule = self._make_rule()
        validator = ForcePushValidator(rule)
        context = ValidationContext(push_upstream_fallback=True)

        with (
            patch(
                "commit_check.engine.get_upstream_branch", return_value="origin/main"
            ),
            patch(
                "commit_check.engine.get_upstream_remote_sha", return_value="deadbeef"
            ),
            patch("commit_check.engine.get_branch_name", return_value="main"),
            patch("commit_check.engine.git_merge_base", return_value=1) as mock_merge,
            patch("commit_check.engine._print_failure"),
        ):
            result = validator.validate(context)

        mock_merge.assert_called_once_with("deadbeef", "HEAD")
        assert result == ValidationResult.FAIL

    @pytest.mark.benchmark
    def test_no_stdin_with_upstream_fallback_fetches_remote_commit_when_needed(self):
        """Standalone mode fetches the upstream commit if not local yet."""
        rule = self._make_rule()
        validator = ForcePushValidator(rule)
        context = ValidationContext(push_upstream_fallback=True)

        with (
            patch(
                "commit_check.engine.get_upstream_branch", return_value="origin/main"
            ),
            patch(
                "commit_check.engine.get_upstream_remote_sha", return_value="deadbeef"
            ),
            patch("commit_check.engine.get_branch_name", return_value="main"),
            patch(
                "commit_check.engine.git_merge_base", side_effect=[128, 1]
            ) as mock_merge,
            patch(
                "commit_check.engine.fetch_upstream_ref", return_value=True
            ) as mock_fetch,
            patch("commit_check.engine._print_failure"),
        ):
            result = validator.validate(context)

        mock_fetch.assert_called_once_with("origin/main")
        assert mock_merge.call_count == 2
        assert result == ValidationResult.FAIL

    @pytest.mark.benchmark
    def test_new_branch_push_is_allowed(self):
        """A push to a new (non-existent) remote branch is not a force push."""
        rule = self._make_rule()
        validator = ForcePushValidator(rule)
        push_info = (
            f"refs/heads/feature/new abc123 refs/heads/feature/new {self.ZERO_SHA}"
        )
        context = ValidationContext(stdin_text=push_info)

        result = validator.validate(context)
        assert result == ValidationResult.PASS

    def test_new_branch_push_in_a_sha256_repository_asks_git_nothing(self):
        """A SHA-256 repository names a new branch with 64 zeroes, not 40."""
        validator = ForcePushValidator(self._make_rule())
        push_info = f"refs/heads/feature/new abc123 refs/heads/feature/new {'0' * 64}"

        with (
            patch("commit_check.engine.git_merge_base") as mock_merge_base,
            patch("commit_check.engine.fetch_remote_ref") as mock_fetch,
        ):
            result = validator.validate(ValidationContext(stdin_text=push_info))

        assert result == ValidationResult.PASS
        mock_merge_base.assert_not_called()
        mock_fetch.assert_not_called()

    # No benchmark mark: real-git test, CodSpeed would rerun it on the same
    # tmp_path.
    def test_pushes_in_a_sha256_repository_are_judged_like_any_other(
        self, tmp_path, monkeypatch
    ):
        """New, fast-forward and forced pushes get the same verdicts under SHA-256."""

        def git(*args):
            result = subprocess.run(
                ["git", "-c", "commit.gpgsign=false", *args],
                cwd=tmp_path,
                capture_output=True,
                check=False,
                encoding="utf-8",
            )
            assert result.returncode == 0, result.stderr
            return result.stdout.strip()

        git("init", "-q", "--object-format=sha256", "-b", "main")
        git("config", "user.name", "T")
        git("config", "user.email", "t@example.com")
        git("commit", "-q", "--allow-empty", "-m", "feat: first")
        first = git("rev-parse", "HEAD")
        git("commit", "-q", "--allow-empty", "-m", "feat: second")
        second = git("rev-parse", "HEAD")
        git("reset", "-q", "--hard", first)
        git("commit", "-q", "--allow-empty", "-m", "feat: rewritten")
        rewritten = git("rev-parse", "HEAD")
        assert len(first) == 64
        monkeypatch.chdir(tmp_path)

        def verdict(local_sha, remote_sha):
            line = f"refs/heads/main {local_sha} refs/heads/main {remote_sha}"
            validator = ForcePushValidator(self._make_rule())
            with patch("commit_check.engine._print_failure"):
                return validator.validate(ValidationContext(stdin_text=line))

        assert verdict(first, "0" * 64) == ValidationResult.PASS
        assert verdict(second, first) == ValidationResult.PASS
        assert verdict(rewritten, second) == ValidationResult.FAIL

    @pytest.mark.benchmark
    def test_fast_forward_push_is_allowed(self):
        """A normal fast-forward push (remote is ancestor of local) is allowed."""
        rule = self._make_rule()
        validator = ForcePushValidator(rule)
        push_info = "refs/heads/main abc123 refs/heads/main def456"
        context = ValidationContext(stdin_text=push_info)

        with patch("commit_check.engine.git_merge_base", return_value=0):
            result = validator.validate(context)

        assert result == ValidationResult.PASS

    @pytest.mark.benchmark
    def test_force_push_is_blocked(self):
        """A force push (remote is NOT ancestor of local) is blocked."""
        rule = self._make_rule()
        validator = ForcePushValidator(rule)
        push_info = "refs/heads/main abc123 refs/heads/main def456"
        context = ValidationContext(stdin_text=push_info)

        with (
            patch("commit_check.engine.git_merge_base", return_value=1),
            patch("commit_check.engine._print_failure"),
        ):
            result = validator.validate(context)

        assert result == ValidationResult.FAIL

    @pytest.mark.benchmark
    def test_git_error_allows_push(self):
        """When git cannot determine ancestry after fetch failure, push is allowed."""
        rule = self._make_rule()
        validator = ForcePushValidator(rule)
        push_info = "refs/heads/main abc123 refs/heads/main def456"
        context = ValidationContext(stdin_text=push_info)

        with (
            patch("commit_check.engine.git_merge_base", return_value=128),
            patch(FETCH_REMOTE_REF, return_value=False) as mock_fetch,
            patch(GET_GIT_REMOTES, return_value=["origin"]),
            patch("commit_check.engine.get_upstream_branch", return_value=""),
        ):
            result = validator.validate(context)

        mock_fetch.assert_called_once_with("origin", REFS_HEADS_MAIN)
        assert result == ValidationResult.PASS

    @pytest.mark.benchmark
    def test_missing_remote_sha_is_fetched_then_force_push_is_blocked(self):
        """A missing remote SHA is fetched before deciding the push is safe."""
        rule = self._make_rule()
        validator = ForcePushValidator(rule)
        push_info = "refs/heads/main abc123 refs/heads/main def456"
        context = ValidationContext(stdin_text=push_info)

        with (
            patch(
                "commit_check.engine.git_merge_base", side_effect=[128, 1]
            ) as mock_merge,
            patch("commit_check.engine.get_upstream_branch", return_value=""),
            patch(GET_GIT_REMOTES, return_value=["origin"]),
            patch(FETCH_REMOTE_REF, return_value=True) as mock_fetch,
            patch("commit_check.engine._print_failure"),
        ):
            result = validator.validate(context)

        assert mock_merge.call_count == 2
        mock_fetch.assert_called_once_with("origin", REFS_HEADS_MAIN)
        assert result == ValidationResult.FAIL

    @pytest.mark.benchmark
    def test_missing_remote_sha_fetch_prefers_matching_upstream_remote(self):
        """The matching upstream remote is fetched before other remotes."""
        rule = self._make_rule()
        validator = ForcePushValidator(rule)
        push_info = "refs/heads/main abc123 refs/heads/main def456"
        context = ValidationContext(stdin_text=push_info)

        with (
            patch("commit_check.engine.git_merge_base", side_effect=[128, 0]),
            patch(
                "commit_check.engine.get_upstream_branch", return_value="upstream/main"
            ),
            patch(
                GET_GIT_REMOTES,
                return_value=["origin", "upstream"],
            ),
            patch(FETCH_REMOTE_REF, return_value=True) as mock_fetch,
        ):
            result = validator.validate(context)

        mock_fetch.assert_called_once_with("upstream", REFS_HEADS_MAIN)
        assert result == ValidationResult.PASS

    @pytest.mark.benchmark
    def test_missing_remote_sha_tries_next_remote_until_resolved(self):
        """Fetching one remote is not enough if it did not contain the SHA."""
        rule = self._make_rule()
        validator = ForcePushValidator(rule)
        push_info = "refs/heads/main abc123 refs/heads/main def456"
        context = ValidationContext(stdin_text=push_info)

        with (
            patch(
                "commit_check.engine.git_merge_base", side_effect=[128, 128, 1]
            ) as mock_merge,
            patch("commit_check.engine.get_upstream_branch", return_value=""),
            patch(
                GET_GIT_REMOTES,
                return_value=["origin", "upstream"],
            ),
            patch(FETCH_REMOTE_REF, return_value=True) as mock_fetch,
            patch("commit_check.engine._print_failure"),
        ):
            result = validator.validate(context)

        assert mock_merge.call_count == 3
        assert [call.args for call in mock_fetch.call_args_list] == [
            ("origin", REFS_HEADS_MAIN),
            ("upstream", REFS_HEADS_MAIN),
        ]
        assert result == ValidationResult.FAIL

    @pytest.mark.benchmark
    def test_empty_lines_in_stdin_are_skipped(self):
        """Empty lines in push info do not cause errors."""
        rule = self._make_rule()
        validator = ForcePushValidator(rule)
        push_info = "\n\nrefs/heads/main abc123 refs/heads/main def456\n\n"
        context = ValidationContext(stdin_text=push_info)

        with patch("commit_check.engine.git_merge_base", return_value=0):
            result = validator.validate(context)

        assert result == ValidationResult.PASS

    @pytest.mark.benchmark
    def test_malformed_push_line_is_skipped(self):
        """A lone line without 4 fields names no ref, so the check skips."""
        rule = self._make_rule()
        validator = ForcePushValidator(rule)
        push_info = "only two fields"
        context = ValidationContext(stdin_text=push_info)

        result = validator.validate(context)
        assert result == ValidationResult.SKIP

    @pytest.mark.benchmark
    def test_blank_lines_only_are_skipped(self):
        """Stdin holding nothing but blank lines has no ref to judge."""
        rule = self._make_rule()
        validator = ForcePushValidator(rule)
        context = ValidationContext(stdin_text="\n  \n\n")

        result = validator.validate(context)
        assert result == ValidationResult.SKIP

    @pytest.mark.benchmark
    def test_malformed_line_beside_a_real_ref_still_judges_the_ref(self):
        """A malformed line is ignored; a real ref next to it is still checked."""
        rule = self._make_rule()
        validator = ForcePushValidator(rule)
        push_info = "only two fields\nrefs/heads/main abc1 refs/heads/main def2"
        context = ValidationContext(stdin_text=push_info)

        with patch("commit_check.engine.git_merge_base", return_value=1):
            assert validator.validate(context) == ValidationResult.FAIL
        with patch("commit_check.engine.git_merge_base", return_value=0):
            assert validator.validate(context) == ValidationResult.PASS

    @pytest.mark.benchmark
    def test_multiple_refs_one_force_push_blocks(self):
        """If any pushed ref is a force push, the whole check fails."""
        rule = self._make_rule()
        validator = ForcePushValidator(rule)
        push_info = (
            f"refs/heads/feature/ok abc1 refs/heads/feature/ok {self.ZERO_SHA}\n"
            "refs/heads/main abc2 refs/heads/main def2"
        )
        context = ValidationContext(stdin_text=push_info)

        # Allow new branch, but force push on second line
        def side_effect(remote_sha, local_sha):
            if remote_sha == self.ZERO_SHA:
                return 0
            return 1

        with (
            patch("commit_check.engine.git_merge_base", side_effect=side_effect),
            patch("commit_check.engine._print_failure"),
        ):
            result = validator.validate(context)

        assert result == ValidationResult.FAIL

    @pytest.mark.parametrize("line", ["", "refs/heads/main abc1 refs/heads/main"])
    def test_a_line_naming_no_ref_pair_asks_git_nothing(self, line):
        """A line without all four fields is not a push to compare."""
        validator = ForcePushValidator(self._make_rule())

        with patch("commit_check.engine.git_merge_base") as mock_merge_base:
            result = validator._check_push_line(line)

        assert result == ValidationResult.PASS
        mock_merge_base.assert_not_called()

    def test_an_unknown_remote_sha_on_a_tag_is_not_fetched(self):
        """Only a branch ref names something to fetch when the remote SHA is unknown.

        With nothing fetched, git still cannot place the remote SHA, and the
        line passes as an unresolvable one does.
        """
        validator = ForcePushValidator(self._make_rule())
        push_info = "refs/tags/v1.0.0 abc1 refs/tags/v1.0.0 def2"

        with (
            patch(
                "commit_check.engine.git_merge_base", return_value=128
            ) as mock_merge_base,
            patch(FETCH_REMOTE_REF) as mock_fetch,
            patch(GET_GIT_REMOTES) as mock_remotes,
            patch("commit_check.engine.get_upstream_branch") as mock_upstream,
        ):
            result = validator.validate(ValidationContext(stdin_text=push_info))

        assert result == ValidationResult.PASS
        mock_merge_base.assert_called_once_with("def2", "abc1")
        mock_fetch.assert_not_called()
        mock_remotes.assert_not_called()
        mock_upstream.assert_not_called()

    @pytest.mark.benchmark
    def test_validation_engine_includes_force_push_validator(self):
        """ValidationEngine maps 'no_force_push' to ForcePushValidator."""
        assert "no_force_push" in ValidationEngine.VALIDATOR_MAP
        assert ValidationEngine.VALIDATOR_MAP["no_force_push"] is ForcePushValidator

    @pytest.mark.benchmark
    def test_validation_context_push_upstream_fallback(self):
        """ValidationContext supports push_upstream_fallback field."""
        ctx = ValidationContext(push_upstream_fallback=True)
        assert ctx.push_upstream_fallback is True
        ctx2 = ValidationContext()
        assert ctx2.push_upstream_fallback is False


class TestAiAttributionValidator:
    """Tests for AiAttributionValidator."""

    @pytest.mark.benchmark
    def test_ignore_policy_always_passes(self):
        """ignore policy skips all validation."""
        rule = ValidationRule(
            check="ai_attribution",
            value="ignore",
        )
        validator = AiAttributionValidator(rule)
        message = "feat: add feature\n\nCo-authored-by: Claude <noreply@anthropic.com>"
        context = ValidationContext(stdin_text=message)
        result = validator.validate(context)
        assert result == ValidationResult.PASS

    @pytest.mark.benchmark
    def test_forbid_policy_rejects_ai_commit(self):
        """forbid policy rejects commits with AI signatures."""
        rule = ValidationRule(
            check="ai_attribution",
            value="forbid",
        )
        validator = AiAttributionValidator(rule)
        message = "feat: add feature\n\nCo-authored-by: Claude <noreply@anthropic.com>"
        context = ValidationContext(stdin_text=message)
        result = validator.validate(context)
        assert result == ValidationResult.FAIL

    @pytest.mark.parametrize(
        "trailer",
        [
            "Co-authored-by : Claude <noreply@anthropic.com>",
            "Co-authored-by: Cursor Agent <cursoragent@cursor.com>",
        ],
    )
    def test_forbid_policy_rejects_trailers_git_reads(self, trailer):
        """A blank before the colon, and Cursor's own co-author line, are
        trailers git reads as attribution, so forbid rejects them too."""
        rule = ValidationRule(check="ai_attribution", value="forbid")
        validator = AiAttributionValidator(rule)
        validator._suppress_output = True
        context = ValidationContext(stdin_text=f"feat: add feature\n\n{trailer}")
        assert validator.validate(context) == ValidationResult.FAIL

    @pytest.mark.parametrize(
        "message",
        [
            # A commit the agent makes on its pull request branch.
            (
                "feat: add flag\n\n"
                "Agent-Logs-Url: https://github.com/o/r/sessions/1\n\n"
                "Co-authored-by: Jane Dev <12345+jane@users.noreply.github.com>"
            ),
            # The squash merge of that pull request.
            (
                "feat: add flag (#1)\n\n"
                "Co-authored-by: copilot-swe-agent[bot] "
                "<198982749+Copilot@users.noreply.github.com>\n"
                "Co-authored-by: Jane Dev <12345+jane@users.noreply.github.com>"
            ),
        ],
    )
    def test_forbid_policy_rejects_copilot_coding_agent_commits(self, message):
        """Copilot's coding agent leaves a log link on its own commits and
        its bot account on the squash merge; forbid rejects both."""
        rule = ValidationRule(check="ai_attribution", value="forbid")
        validator = AiAttributionValidator(rule)
        validator._suppress_output = True
        context = ValidationContext(stdin_text=message)
        assert validator.validate(context) == ValidationResult.FAIL

    def test_forbid_policy_rejects_devin_default_co_author(self):
        """Devin credits itself as "Devin AI" with its app's address."""
        rule = ValidationRule(check="ai_attribution", value="forbid")
        validator = AiAttributionValidator(rule)
        validator._suppress_output = True
        context = ValidationContext(
            stdin_text=(
                "feat: add flag\n\nCo-Authored-By: Devin AI "
                "<158243242+devin-ai-integration[bot]@users.noreply.github.com>"
            )
        )
        assert validator.validate(context) == ValidationResult.FAIL

    def test_forbid_policy_rejects_made_with_cursor(self):
        """Cursor marks the commits it writes with a Made-with trailer."""
        rule = ValidationRule(check="ai_attribution", value="forbid")
        validator = AiAttributionValidator(rule)
        validator._suppress_output = True
        context = ValidationContext(stdin_text="feat: add flag\n\nMade-with: Cursor")
        assert validator.validate(context) == ValidationResult.FAIL

    def test_forbid_policy_rejects_aider_default_trailer(self):
        """aider credits itself and the model it ran as a co-author."""
        rule = ValidationRule(check="ai_attribution", value="forbid")
        validator = AiAttributionValidator(rule)
        validator._suppress_output = True
        context = ValidationContext(
            stdin_text=(
                "feat: add flag\n\nCo-authored-by: aider (gpt-4o) <aider@aider.chat>"
            )
        )
        assert validator.validate(context) == ValidationResult.FAIL

    @pytest.mark.benchmark
    def test_forbid_policy_allows_clean_commit(self):
        """forbid policy allows commits without AI signatures."""
        rule = ValidationRule(
            check="ai_attribution",
            value="forbid",
        )
        validator = AiAttributionValidator(rule)
        context = ValidationContext(stdin_text="feat: add feature by hand")
        result = validator.validate(context)
        assert result == ValidationResult.PASS

    @pytest.mark.benchmark
    def test_forbid_policy_clean_commit_records_message(self):
        """forbid policy records the scanned message when no signature is found."""
        rule = ValidationRule(
            check="ai_attribution",
            value="forbid",
        )
        validator = AiAttributionValidator(rule)
        context = ValidationContext(stdin_text="feat: add feature by hand")
        result = validator.validate(context)
        assert result == ValidationResult.PASS
        assert validator._checked_value == "feat: add feature by hand"

    @pytest.mark.benchmark
    def test_ignore_policy_records_no_value(self):
        """ignore policy is a no-op and records no checked value."""
        rule = ValidationRule(
            check="ai_attribution",
            value="ignore",
        )
        validator = AiAttributionValidator(rule)
        context = ValidationContext(stdin_text="feat: add feature")
        result = validator.validate(context)
        assert result == ValidationResult.PASS
        assert validator._checked_value == ""

    @pytest.mark.benchmark
    def test_forbid_policy_multiple_tools(self):
        """forbid rejects commits with multiple AI tools."""
        rule = ValidationRule(
            check="ai_attribution",
            value="forbid",
        )
        validator = AiAttributionValidator(rule)
        message = (
            "feat: implement feature\n\n"
            "Co-authored-by: Claude <noreply@anthropic.com>\n"
            "Co-authored-by: Copilot <noreply@github.com>"
        )
        context = ValidationContext(stdin_text=message)
        result = validator.validate(context)
        assert result == ValidationResult.FAIL

    @pytest.mark.benchmark
    def test_skip_when_author_ignored(self):
        """Validation is skipped when author is in ignore list."""
        rule = ValidationRule(
            check="ai_attribution",
            value="forbid",
        )
        validator = AiAttributionValidator(rule)
        message = "feat: add feature\n\nCo-authored-by: Claude"
        config = {"commit": {"ignore_authors": ["bot-user"]}}
        context = ValidationContext(stdin_text=message, config=config)

        with (
            patch("commit_check.engine.get_commit_info", return_value="bot-user"),
            patch("commit_check.engine.get_git_config_value", return_value=""),
        ):
            result = validator.validate(context)
        assert result == ValidationResult.SKIP  # the rule never ran

    @pytest.mark.benchmark
    def test_empty_message_passes(self):
        """Empty message passes validation."""
        rule = ValidationRule(
            check="ai_attribution",
            value="forbid",
        )
        validator = AiAttributionValidator(rule)
        context = ValidationContext(stdin_text="")
        result = validator.validate(context)
        assert result == ValidationResult.PASS

        result = validator.validate(context)
        assert result == ValidationResult.PASS

    @pytest.mark.parametrize(
        "trailer",
        [
            # The Linux kernel's disclosure, as written since August 2026
            "Assisted-by: LLM coccinelle sparse",
            # Fedora's
            "Assisted-by: ChatGPTv5",
            # The Apache Software Foundation's
            "Generated-by: GitHub Copilot",
            # A tool certifying the DCO
            "Signed-off-by: Claude <noreply@anthropic.com>",
            "Co-developed-by: Claude <noreply@anthropic.com>",
        ],
    )
    def test_forbid_rejects_every_way_a_tool_shows(self, trailer):
        """A disclosure written the way a policy asks for it is still AI attribution.

        The scanner once knew only the kernel's first ``AGENT:MODEL`` format,
        so a commit disclosing a tool the way the kernel, Fedora or the ASF
        now write it passed a ``forbid`` policy untouched.
        """
        rule = ValidationRule(check="ai_attribution", value="forbid")
        validator = AiAttributionValidator(rule)
        validator._suppress_output = True
        context = ValidationContext(stdin_text=f"feat: add feature\n\n{trailer}")
        assert validator.validate(context) == ValidationResult.FAIL
        assert validator._last_failure is not None
        assert validator._last_failure["fix"] == "feat: add feature"

    def test_forbid_names_what_it_found(self):
        rule = ValidationRule(check="ai_attribution", value="forbid")
        validator = AiAttributionValidator(rule)
        validator._suppress_output = True
        context = ValidationContext(
            stdin_text="feat: add feature\n\nCo-authored-by: Claude <noreply@anthropic.com>"
        )
        assert validator.validate(context) == ValidationResult.FAIL
        assert validator._last_failure == {
            "check": "ai_attribution",
            "value": "Claude Code",
            "error": "AI attribution is forbidden in this project — detected: Claude Code",
            "suggest": (
                "This project does not accept AI attribution in commit messages. "
                "Remove the AI trailer lines and re-commit."
            ),
            "fix": "feat: add feature",
        }

    def test_forbid_points_a_disclosure_elsewhere(self):
        """Removing an Assisted-by line must not read as hiding AI use."""
        rule = ValidationRule(check="ai_attribution", value="forbid")
        validator = AiAttributionValidator(rule)
        validator._suppress_output = True
        context = ValidationContext(
            stdin_text="feat: add feature\n\nAssisted-by: Claude Code"
        )
        assert validator.validate(context) == ValidationResult.FAIL
        assert validator._last_failure is not None
        assert validator._last_failure["suggest"] == (
            "Remove the AI lines and re-commit; disclose AI use where the "
            "contributing guide says, e.g. the PR description."
        )
        assert validator._last_failure["fix"] == "feat: add feature"

    def test_forbid_on_a_description_keeps_the_short_advice(self):
        """A pull request description is where the guide would send them."""
        rule = ValidationRule(check="ai_attribution", value="forbid")
        validator = AiAttributionValidator(rule)
        validator._suppress_output = True
        context = ValidationContext(
            stdin_text="Adds a feature.\n\nAssisted-by: Claude Code", not_a_commit=True
        )
        assert validator.validate(context) == ValidationResult.FAIL
        assert validator._last_failure is not None
        assert validator._last_failure["suggest"] == (
            "This project does not accept AI attribution. Remove the AI lines."
        )

    def test_a_fix_for_a_revision_is_a_whole_message(self):
        """The scan reads the whole commit, so the fix keeps its subject.

        Reading only the body made the fix a message with no subject line —
        nothing anyone could commit as it stood.
        """
        rule = ValidationRule(check="ai_attribution", value="forbid")
        validator = AiAttributionValidator(rule)
        validator._suppress_output = True

        def fake_info(fmt, sha="HEAD"):
            assert sha == "abc123"
            return {"s": "feat: subject", "b": "Co-authored-by: Copilot"}.get(fmt, "")

        with (
            patch("commit_check.engine.get_commit_info", side_effect=fake_info),
            patch("commit_check.engine.has_commits", return_value=True),
        ):
            result = validator.validate(ValidationContext(rev="abc123"))
        assert result == ValidationResult.FAIL
        assert validator._last_failure is not None
        assert validator._last_failure["fix"] == "feat: subject"

    def test_empty_message_is_not_read_from_git(self):
        """An empty stdin_text must not fall through to the HEAD commit.

        The assertion above only holds while the checkout's own HEAD carries no
        AI trailers, so it passed on pull request runs — where HEAD is GitHub's
        synthetic merge commit with an empty body — and went red on main the
        moment a commit with a Co-authored-by trailer landed. This pins the
        behaviour itself, independent of whatever the repository last
        committed.
        """
        with patch("commit_check.engine.get_commit_info") as mock_commit_info:
            mock_commit_info.return_value = "Co-authored-by: Claude <n@example.com>"
            body = AiAttributionValidator._get_commit_body(
                ValidationContext(stdin_text="")
            )
        assert body == ""
        mock_commit_info.assert_not_called()


class TestAiAuthorValidator:
    """CC017: a commit whose author is an AI tool fails, read from the commit."""

    JULES = (
        "google-labs-jules[bot]",
        "161369871+google-labs-jules[bot]@users.noreply.github.com",
    )

    def _run(self, identity, policy="forbid", context=None, allowed=None):
        rule = ValidationRule(check="ai_author", value=policy, allowed=allowed)
        validator = AiAuthorValidator(rule)
        validator._suppress_output = True
        with (
            patch(
                "commit_check.engine.get_commit_author_identity",
                return_value=identity,
            ) as read_author,
            patch("commit_check.engine.has_commits", return_value=True),
        ):
            result = validator.validate(context or ValidationContext(rev="abc123"))
        return result, validator, read_author

    @pytest.mark.parametrize(
        "identity, tool",
        [
            (JULES, "Jules"),
            (("openhands", "openhands@all-hands.dev"), "OpenHands"),
            (("Jane Dev (aider)", "jane@example.com"), "Aider"),
            (
                ("claude[bot]", "209825114+claude[bot]@users.noreply.github.com"),
                "Claude Code",
            ),
            (
                ("Copilot", "198982749+Copilot@users.noreply.github.com"),
                "GitHub Copilot",
            ),
            (
                (
                    "devin-ai-integration[bot]",
                    "158243242+devin-ai-integration[bot]@users.noreply.github.com",
                ),
                "Devin",
            ),
        ],
    )
    @pytest.mark.parametrize("policy", ["forbid", "disclose"])
    def test_an_ai_author_fails(self, identity, tool, policy):
        result, validator, read_author = self._run(identity, policy)
        assert result == ValidationResult.FAIL
        read_author.assert_called_once_with("abc123")
        failure = validator._last_failure
        assert failure["check"] == "ai_author"
        assert failure["value"] == f"{identity[0]} <{identity[1]}>"
        assert failure["error"] == f"An AI tool is the commit author: {tool}"

    @pytest.mark.parametrize(
        "identity",
        [
            ("Jane Dev", "jane@example.com"),
            ("Claude Monet", "claude@monet.fr"),
            ("Jules Verne", "jules@example.com"),
            ("dependabot[bot]", "49699333+dependabot[bot]@users.noreply.github.com"),
            ("renovate[bot]", "29139614+renovate[bot]@users.noreply.github.com"),
            ("", ""),
        ],
    )
    def test_a_person_or_a_maintenance_bot_passes(self, identity):
        result, _validator, _read_author = self._run(identity)
        assert result == ValidationResult.PASS

    def test_forbid_asks_for_a_human_author(self):
        _result, validator, _ = self._run(self.JULES)
        assert validator._last_failure["suggest"] == (
            "Author the commit yourself: git commit --amend --reset-author"
        )

    def test_disclose_also_asks_for_the_disclosure_trailer(self):
        _result, validator, _ = self._run(
            self.JULES, policy="disclose", allowed=["Generated-by"]
        )
        assert validator._last_failure["suggest"] == (
            "Author the commit yourself: git commit --amend --reset-author, "
            'and disclose the tool with "Generated-by: Jules"'
        )

    @pytest.mark.parametrize(
        "context",
        [
            ValidationContext(stdin_text="feat: add flag"),
            ValidationContext(commit_file=".git/COMMIT_EDITMSG"),
        ],
    )
    def test_a_message_not_yet_committed_is_not_told_to_amend(self, context):
        """Before the commit exists, --amend would rewrite the previous one."""
        with patch(
            "commit_check.engine.get_pending_author_identity",
            return_value=self.JULES,
        ):
            _result, validator, _ = self._run(self.JULES, context=context)
        assert validator._last_failure["suggest"] == (
            "Commit as yourself: set user.name and user.email, unset "
            "author.* and GIT_AUTHOR_*; an existing commit needs "
            "git commit --amend --reset-author"
        )

    def test_head_is_read_when_no_revision_is_named(self):
        result, _validator, read_author = self._run(
            self.JULES, context=ValidationContext()
        )
        assert result == ValidationResult.FAIL
        read_author.assert_called_once_with("HEAD")

    @pytest.mark.parametrize(
        "context",
        [
            ValidationContext(stdin_text="feat: add flag"),
            ValidationContext(commit_file=".git/COMMIT_EDITMSG"),
        ],
    )
    @pytest.mark.parametrize(
        "pending, expected",
        [
            (("Jane Dev (aider)", "jane@example.com"), ValidationResult.FAIL),
            (("Jane Dev", "jane@example.com"), ValidationResult.PASS),
            (("", ""), ValidationResult.PASS),
        ],
    )
    def test_a_message_not_yet_committed_is_judged_by_the_pending_author(
        self, context, pending, expected
    ):
        """No commit to read, so the author is the one git would record."""
        with patch(
            "commit_check.engine.get_pending_author_identity", return_value=pending
        ):
            result, _validator, read_author = self._run(self.JULES, context=context)
        assert result == expected
        read_author.assert_not_called()

    def test_an_ignored_author_is_skipped(self):
        context = ValidationContext(
            rev="abc123",
            config={"commit": {"ignore_authors": ["google-labs-jules[bot]"]}},
        )
        with patch(
            "commit_check.engine.get_commit_info", return_value="google-labs-jules[bot]"
        ):
            result, _validator, _ = self._run(self.JULES, context=context)
        assert result == ValidationResult.SKIP


class TestAiSessionLinks:
    """``allow_ai_session_links = false``: no link to an AI session (CC019)."""

    LINK = "Claude-Session: https://claude.ai/code/session_01ABC"
    MESSAGE = f"fix: x\n\nBody.\n\nAssisted-by: Claude Code\n{LINK}"
    CLEAN = "fix: x\n\nBody.\n\nAssisted-by: Claude Code"

    def _outcomes(self, message, author="Dev Person", context=None, **commit):
        config = get_default_config()
        config["commit"].update(commit)
        engine = ValidationEngine(RuleBuilder(config).build_all_rules())
        engine.rules = [r for r in engine.rules if r.check in MESSAGE_CHECKS]
        identity = {"GIT_AUTHOR_NAME": author, "GIT_AUTHOR_EMAIL": "dev@example.com"}
        with patch.dict(os.environ, identity):
            outcomes = engine.validate_all_detailed(
                ValidationContext(stdin_text=message, config=config, **(context or {}))
            )
        return {o.rule_id: o for o in outcomes}

    def test_allowed_by_default(self):
        assert "CC019" not in self._outcomes(self.MESSAGE)

    @pytest.mark.parametrize("policy", ["ignore", "disclose", "require"])
    def test_a_disclosure_does_not_excuse_the_link(self, policy):
        outcomes = self._outcomes(
            self.MESSAGE, allow_ai_session_links=False, ai_attribution=policy
        )
        assert [i for i, o in outcomes.items() if o.status == "fail"] == ["CC019"]
        failure = outcomes["CC019"]
        assert failure.fix == self.CLEAN
        assert failure.suggest == "Remove the AI session link and re-commit"

    def test_the_report_does_not_repeat_the_link(self):
        failure = self._outcomes(self.MESSAGE, allow_ai_session_links=False)["CC019"]
        assert failure.value == "Claude Code"
        assert "session_01ABC" not in f"{failure.error}{failure.suggest}{failure.fix}"

    @pytest.mark.parametrize("message", [CLEAN, ""])
    def test_a_message_without_a_link_passes(self, message):
        outcome = self._outcomes(message, allow_ai_session_links=False)["CC019"]
        assert outcome.status == "pass"

    @pytest.mark.parametrize(
        "message",
        [
            "fix: x\n\nSee https://claude.ai/code/session_01ABC for why.",
            "fix: x\n\nRead the steps at https://claude.ai/code/session_01ABC",
            "fix: x\n\nThis reverts the login change: https://claude.ai/code/session_01ABC",
            "fix: x\n\n[Codex\nTask](https://chatgpt.com/codex/cloud/tasks/task_e_1)",
            "https://claude.ai/code/session_01ABC\n\nBody.",
            f"fix: x\n\n{LINK}\nAs https://claude.ai/code/session_01ABC says.",
        ],
    )
    def test_a_sentence_or_subject_is_left_to_the_author(self, message):
        failure = self._outcomes(message, allow_ai_session_links=False)["CC019"]
        assert (failure.status, failure.fix) == ("fail", "")

    @pytest.mark.parametrize("bullet", ["", "- "])
    def test_the_fix_keeps_a_sentence_that_quotes_the_trailer(self, bullet):
        prose = "fix: x\n\nKeep Claude-Session: 01ABC in the example."
        failure = self._outcomes(
            f"{prose}\n\n{bullet}Claude-Session: 01ABC\n", allow_ai_session_links=False
        )["CC019"]
        assert failure.fix == prose

    def test_a_description_is_not_told_to_recommit(self):
        failure = self._outcomes(
            self.MESSAGE, allow_ai_session_links=False, context={"not_a_commit": True}
        )["CC019"]
        assert failure.suggest == "Remove the AI session link"

    def test_an_ignored_author_is_skipped(self):
        outcome = self._outcomes(
            self.MESSAGE,
            author="ci-bot",
            allow_ai_session_links=False,
            ignore_authors=["ci-bot"],
        )["CC019"]
        assert outcome.status == "skip"

    def test_an_ignored_co_author_does_not_turn_it_off(self):
        outcome = self._outcomes(
            f"{self.MESSAGE}\nCo-authored-by: ci-bot <ci@example.com>",
            allow_ai_session_links=False,
            ignore_authors=["ci-bot"],
        )["CC019"]
        assert outcome.status == "fail"


class TestAllowedAiAuthors:
    """``allow_ai_authors``: a tool may be the author, and is still checked."""

    AGENT = (
        "copilot-swe-agent[bot]",
        "198982749+Copilot@users.noreply.github.com",
    )
    SQUASH = ("Copilot", "198982749+Copilot@users.noreply.github.com")
    PERSON = ("Dev Person", "dev@example.com")

    def _failed(
        self, message, identity, policy, allowed=("Copilot",), pattern="", **context
    ):
        config = get_default_config()
        config["commit"].update(
            ai_attribution=policy,
            allow_ai_authors=list(allowed),
            ai_disclosure_pattern=pattern,
            require_body=False,
        )
        engine = ValidationEngine(
            [
                rule
                for rule in RuleBuilder(config).build_all_rules()
                if rule.check == "message" or rule.check.startswith("ai_")
            ]
        )
        with patch.dict(
            os.environ,
            {"GIT_AUTHOR_NAME": identity[0], "GIT_AUTHOR_EMAIL": identity[1]},
        ):
            outcomes = engine.validate_all_detailed(
                ValidationContext(stdin_text=message, config=config, **context)
            )
        return {o.rule_id for o in outcomes if o.status == "fail"}

    @pytest.mark.parametrize("policy", ["disclose", "require"])
    @pytest.mark.parametrize(
        "identity, message",
        [
            (AGENT, "fix: x"),
            (AGENT, "fix: x\n\nAgent-Logs-Url: https://github.com/copilot/tasks/1"),
            (
                SQUASH,
                (
                    "fix: x (#1)\n\nCo-authored-by: copilot-swe-agent[bot] "
                    "<198982749+Copilot@users.noreply.github.com>"
                ),
            ),
        ],
    )
    def test_an_allowed_tool_passes_as_the_author(self, policy, identity, message):
        assert self._failed(message, identity, policy) == set()
        assert "CC017" in self._failed(message, identity, policy, allowed=())

    def test_its_format_is_still_checked(self):
        assert self._failed("Update files", self.AGENT, "disclose") == {"CC001"}

    def test_another_tool_is_still_rejected(self):
        jules = TestAiAuthorValidator.JULES
        assert self._failed("fix: x", jules, "disclose") == {"CC017"}
        claude = "fix: x\n\nCo-authored-by: Claude <noreply@anthropic.com>"
        assert self._failed(claude, self.AGENT, "disclose") == {"CC014", "CC015"}

    def test_a_person_still_discloses_the_same_tool(self):
        message = "fix: x\n\nCo-authored-by: Copilot <198982749+Copilot@users.noreply.github.com>"
        assert self._failed(message, self.PERSON, "disclose") == {"CC014", "CC015"}

    def test_no_tool_may_sign_off(self):
        message = "fix: x\n\nSigned-off-by: Copilot <198982749+Copilot@users.noreply.github.com>"
        assert self._failed(message, self.AGENT, "disclose") == {"CC016"}

    @pytest.mark.parametrize("policy", ["disclose", "require"])
    @pytest.mark.parametrize(
        "trailers, expected",
        [
            ("Assisted-by: github/copilot", set()),
            ("Assisted-by: Copilot", {"CC014"}),
            ("Assisted-by:", {"CC014"}),
            ("Assisted-by: none\nGenerated-by: github/copilot", {"CC014"}),
            ("Assisted-by: none\nAgent-Logs-Url: https://x.y/1", {"CC014"}),
        ],
    )
    def test_a_disclosure_it_writes_is_still_checked(self, policy, trailers, expected):
        message = f"fix: x\n\n{trailers}"
        assert (
            self._failed(message, self.AGENT, policy, pattern=r"^\S+/\S+$") == expected
        )

    def test_a_description_has_no_author_to_disclose_the_tool(self):
        message = "fix: x\n\nCo-authored-by: Copilot"
        assert self._failed(message, self.AGENT, "disclose") == set()
        assert self._failed(message, self.AGENT, "disclose", not_a_commit=True) == {
            "CC014",
            "CC015",
        }

    def test_forbid_does_not_read_it(self):
        assert self._failed("fix: x", self.AGENT, "forbid") == {"CC017"}


class TestCopilotOpeningCommit:
    """Copilot's agent opens a pull request with an "Initial plan" commit."""

    @pytest.mark.parametrize("check", ["message", "require_body"])
    @pytest.mark.parametrize(
        "name, message, expected",
        [
            ("copilot-swe-agent[bot]", "Initial plan", ValidationResult.SKIP),
            ("copilot-swe-agent[bot]", "Initial plans", ValidationResult.FAIL),
            ("Dev Person", "Initial plan", ValidationResult.FAIL),
            ("claude[bot]", "Initial plan", ValidationResult.FAIL),
        ],
    )
    def test_only_that_message_by_copilot_is_skipped(
        self, check, name, message, expected
    ):
        rule = ValidationRule(check=check, regex=CONVENTIONAL_COMMIT_REGEX)
        validator = ValidationEngine.VALIDATOR_MAP[check](rule)
        validator._suppress_output = True
        email = (
            "198982749+Copilot@users.noreply.github.com"
            if name == "copilot-swe-agent[bot]"
            else "dev@example.com"
        )
        with patch.dict(
            os.environ, {"GIT_AUTHOR_NAME": name, "GIT_AUTHOR_EMAIL": email}
        ):
            result = validator.validate(ValidationContext(stdin_text=message))
        assert result == expected
        if expected == ValidationResult.SKIP:
            assert validator._skip_reason == (
                'GitHub Copilot writes "Initial plan" to open a pull request'
            )
        # A pull request's title is no commit, so nothing excuses it.
        title = ValidationContext(stdin_text=message, not_a_commit=True)
        with patch.dict(
            os.environ, {"GIT_AUTHOR_NAME": name, "GIT_AUTHOR_EMAIL": email}
        ):
            assert validator.validate(title) == ValidationResult.FAIL


class TestSkipCoverage:
    """The remaining skip guards, pinned so they cannot regress to PASS.

    Every validator routes its bypass through the same two helpers, but each
    call site returns independently, so each needs its own guard.
    """

    IGNORED: ClassVar[dict] = {"commit": {"ignore_authors": ["dependabot[bot]"]}}

    def _as_ignored_author(self):
        return (
            patch(
                "commit_check.engine.get_git_config_value",
                return_value="dependabot[bot]",
            ),
            patch(
                "commit_check.engine.get_commit_info", return_value="dependabot[bot]"
            ),
        )

    @pytest.mark.benchmark
    def test_body_validator_skips_ignored_author(self):
        """BodyValidator declines to run rather than reporting a pass."""
        validator = BodyValidator(ValidationRule(check="require_body"))
        context = ValidationContext(stdin_text="feat: add feature", config=self.IGNORED)
        cfg, info = self._as_ignored_author()
        with cfg, info:
            assert validator.validate(context) == ValidationResult.SKIP

    @pytest.mark.benchmark
    def test_body_validator_still_runs_for_other_authors(self):
        """Control: only the author differs, and the rule reaches a verdict."""
        validator = BodyValidator(ValidationRule(check="require_body"))
        context = ValidationContext(stdin_text="feat: add feature", config=self.IGNORED)
        with (
            patch(
                "commit_check.engine.get_git_config_value", return_value="Ada Lovelace"
            ),
            patch("commit_check.engine.get_commit_info", return_value="Ada Lovelace"),
        ):
            assert validator.validate(context) != ValidationResult.SKIP

    @pytest.mark.benchmark
    def test_commit_type_rule_skips_ignored_author(self):
        """CommitTypeValidator's non-ignore_authors branch skips too.

        ``ignore_authors`` itself takes a separate path in this validator, so
        a rule such as ``allow_wip_commits`` exercises the other one.
        """
        rule = ValidationRule(check="allow_wip_commits", value=False)
        validator = CommitTypeValidator(rule)
        context = ValidationContext(stdin_text="wip: not done", config=self.IGNORED)
        cfg, info = self._as_ignored_author()
        with cfg, info:
            assert validator.validate(context) == ValidationResult.SKIP

    @pytest.mark.benchmark
    def test_commit_type_rule_still_fails_for_other_authors(self):
        """Control: the same WIP message from a human is still rejected."""
        rule = ValidationRule(check="allow_wip_commits", value=False)
        validator = CommitTypeValidator(rule)
        context = ValidationContext(stdin_text="wip: not done", config=self.IGNORED)
        with (
            patch(
                "commit_check.engine.get_git_config_value", return_value="Ada Lovelace"
            ),
            patch("commit_check.engine.get_commit_info", return_value="Ada Lovelace"),
        ):
            assert validator.validate(context) == ValidationResult.FAIL


class TestImperativeMorphology:
    """The rule decides on form, not on vocabulary. See #526.

    A word list can only approximate "is this an English imperative", and the
    cost of every gap falls on someone who wrote the subject correctly. These
    pin the three things that replace it: inflected first words are rejected,
    everything else is not, and the few words whose spelling trips the test
    are named rather than guessed at.
    """

    def _verdict(self, subject):
        validator = SubjectImperativeValidator(
            ValidationRule(check="subject_imperative")
        )
        return validator.validate(ValidationContext(stdin_text=subject))

    @pytest.mark.benchmark
    @pytest.mark.parametrize(
        "subject",
        [
            "fix: fixed the parser",  # past tense
            "fix: updated the docs",
            "fix: removed the flag",
            "feat: adding a retry",  # gerund
            "feat: implementing the cache",
            "fix: fixes the parser",  # third person
            "fix: removes the flag",
            "docs: documents the API",
            "fix: tries the fallback",  # -ies, so the stem is "try"
            "fix: applies the patch",
        ],
    )
    def test_inflected_first_words_are_rejected(self, subject):
        """The failure the rule exists for, and now the only one it reports."""
        assert self._verdict(subject) == ValidationResult.FAIL

    @pytest.mark.benchmark
    @pytest.mark.parametrize(
        "subject",
        [
            # Correct imperatives that no list contained, or ever would.
            "feat: reword the report format",
            "refactor: dedupe the helper",
            "chore: decommission the legacy path",
            "fix: loosen the guard",
            "fix: backfill an absent value",
            # Adverb-led subjects, which a list of *verbs* cannot represent
            # without becoming a list of not-verbs.
            "feat: optionally skip the hook",
            "fix: explicitly close the handle",
            # British spelling, which is not a mistake.
            "refactor: normalise the path separators",
        ],
    )
    def test_uninflected_first_words_pass_without_being_listed(self, subject):
        assert self._verdict(subject) == ValidationResult.PASS

    @pytest.mark.benchmark
    @pytest.mark.parametrize(
        "subject",
        [
            "fix: embed the token",  # -ed, not a past tense
            "fix: need a newer pip",
            "fix: proceed without the cache",
            "chore: spread the load",
            "feat: bring back the flag",  # -ing, not a gerund
            "fix: string the parts together",
            "fix: ping the endpoint",
            "chore: weed out the dead code",
            "fix: heed the configured timeout",
            "feat: sling the payload over the wire",
        ],
    )
    def test_lookalikes_are_not_mistaken_for_inflection(self, subject):
        """The words a suffix rule gets wrong, enumerated rather than guessed."""
        assert self._verdict(subject) == ValidationResult.PASS

    @pytest.mark.benchmark
    @pytest.mark.parametrize(
        "subject",
        [
            "fix: address the warning",  # -ss, never third person
            "fix: process the queue",
            "fix: guess the encoding",
            "fix: focus the search",  # -s, but the stem is not a verb
            "fix: status report is empty",  # noun-led
            "chore: deps bump",
            # Stems that are not verbs at all, so their plurals are nouns.
            "fix: partials are rendered twice",
            "chore: setups differ between CI and local",
            "fix: always quote the path",  # adverb-led
            "fix: sometimes the cache is stale",
        ],
    )
    def test_single_s_words_are_not_assumed_third_person(self, subject):
        """A trailing -s only counts when the stem is a verb we know."""
        assert self._verdict(subject) == ValidationResult.PASS

    @pytest.mark.benchmark
    def test_a_noun_led_subject_now_passes(self):
        """Documents the deliberate loosening, so a change to it is a choice.

        The old list rejected this by accident of vocabulary, not because it
        detected the mood. Naming it here means anyone tightening it later
        does so on purpose.
        """
        assert self._verdict("fix: parser improvements") == ValidationResult.PASS

    @pytest.mark.benchmark
    def test_merge_and_fixup_subjects_still_bypass_the_rule(self):
        """Bypassed, and reported as bypassed: a machine-written subject is
        not judged, and SKIP keeps that distinct from having passed."""
        assert self._verdict("Merge branch 'main' into topic") == ValidationResult.SKIP
        assert self._verdict("fixup! fixed the parser") == ValidationResult.SKIP

    @pytest.mark.parametrize("prefix", ["squash! ", "amend! "])
    def test_squash_and_amend_subjects_bypass_the_rule(self, prefix):
        """git writes these the way it writes "fixup! ", so they bypass too."""
        assert self._verdict(prefix + "fixed the parser") == ValidationResult.SKIP

    @pytest.mark.benchmark
    def test_author_subject_starting_with_merge_is_judged(self):
        """Only a merge tool's own subject bypasses the rule; an author's
        "Merge ..." prose is judged like any other subject, and "Merge" is
        an imperative, so it passes rather than skips."""
        assert self._verdict("Merge the parser tables") == ValidationResult.PASS


_DC_MERGE_BODY = """Merge in PROJ/demo from feature/x to main

* commit '1234567890123456789012345678901234567890':
  Drop the old trigger"""
_DC_SQUASH_BODY = """Merge in PROJ/demo from feature/x to main

Squashed commit of the following:

commit 1234567890123456789012345678901234567890
Author: Dev <dev@corp.io>

    Drop the old trigger"""


def _failed_codes(message=None):
    """The checks *message*, or the commit at HEAD without one, fails under
    the default rules with the optional subject and body rules turned on."""
    config = get_default_config()
    config["commit"].update(
        subject_capitalized=True, subject_imperative=True, body_max_line_length=40
    )
    rules = [
        rule
        for rule in RuleBuilder(config).build_all_rules()
        if rule.check in ("message", "body_max_line_length")
        or rule.check.startswith("subject_")
    ]
    assert len(rules) == 6
    failed = []
    for rule in rules:
        validator = ValidationEngine.VALIDATOR_MAP[rule.check](rule)
        validator._suppress_output = True
        if (
            validator.validate(ValidationContext(stdin_text=message))
            == ValidationResult.FAIL
        ):
            failed.append(rule.check)
    return failed


class TestHostPullRequestSubjects:
    """The subjects Bitbucket and Azure DevOps write when they merge a pull
    request are not the author's, and no format rule judges them."""

    LONG_TITLE = "removed " + "x" * 90

    @pytest.mark.parametrize(
        "message",
        [
            f"Pull request #12: {LONG_TITLE}\n\n{_DC_MERGE_BODY}",
            f"Pull request #12: {LONG_TITLE}",
            f"Merged in feature/{'x' * 90} (pull request #12)\n\nremoved it",
            f"Merged PR 12: {LONG_TITLE}",
        ],
    )
    def test_merge_is_not_judged(self, message):
        assert _failed_codes(message) == []

    def test_data_center_squash_is_judged_by_its_title(self):
        """The prefix is the host's, so it neither fails a good title nor
        counts towards its length; the title behind it is the author's."""
        title = "fix: Drop " + "x" * 70
        assert len(title) == 80
        assert _failed_codes(f"Pull request #12: {title}\n\n{_DC_SQUASH_BODY}") == []
        assert _failed_codes(f"Pull request #12: {title}x\n\n{_DC_SQUASH_BODY}") == [
            "subject_max_length"
        ]
        assert _failed_codes(
            f"Pull request #12: removed the trigger\n\n{_DC_SQUASH_BODY}"
        ) == ["message", "subject_capitalized", "subject_imperative"]

    @pytest.mark.parametrize(
        "suffix, left_out",
        [("", '"Pull request #12:"'), (" (#3)", '"Pull request #12:" and "(#3)"')],
    )
    def test_the_length_names_what_it_leaves_out(self, suffix, left_out):
        """The report quotes the whole subject, so it says why the count is
        lower than that line's length."""
        validator = SubjectLengthValidator(
            ValidationRule(check="subject_max_length", value=10)
        )
        validator._suppress_output = True
        subject = f"Pull request #12: Drop the cache{suffix}"
        validator.validate(
            ValidationContext(stdin_text=f"{subject}\n\n{_DC_SQUASH_BODY}")
        )
        assert validator._last_failure["value"] == subject
        assert validator._last_failure["error"] == (
            f"Subject is 14 characters, not counting {left_out}; "
            "it must be at most 10 characters"
        )

    def test_data_center_squash_of_a_revert_passes(self):
        message = f'Pull request #12: Revert "feat: x"\n\n{_DC_SQUASH_BODY}'
        assert "message" not in _failed_codes(message)

    @pytest.mark.parametrize(
        "message",
        [
            "Merged in the parser rewrite",
            "Merged in feature/x",
            "Merged PR twelve: the parser",
            "Pull request 12: the parser",
            "Pull request #12 adds the parser",
            "pull request #12: the parser",
        ],
    )
    def test_author_prose_is_still_judged(self, message):
        assert "message" in _failed_codes(message)

    def test_a_real_merge_and_squash(self, tmp_path, monkeypatch):
        git = _diverged_topic_repo(tmp_path)
        monkeypatch.chdir(tmp_path)
        subject = "Pull request #12: removed the trigger"

        git("merge", "-q", "--no-ff", "-m", subject, "-m", _DC_MERGE_BODY, "topic")
        assert _failed_codes() == []
        assert _merge_verdict(False) == ValidationResult.FAIL

        git("commit", "-q", "--allow-empty", "-m", subject, "-m", _DC_SQUASH_BODY)
        assert "message" in _failed_codes()

    def test_a_sync_with_the_target_is_exempt_only_as_a_merge(
        self, tmp_path, monkeypatch
    ):
        """An author can write "Merged x into y" too, so the parents decide."""
        git = _diverged_topic_repo(tmp_path)
        monkeypatch.chdir(tmp_path)
        subject = f"Merged main into feature/{'x' * 90}"
        body = "a conflict " * 5
        judged = [
            "body_max_line_length",
            "message",
            "subject_imperative",
            "subject_max_length",
        ]

        git("merge", "-q", "--no-ff", "-m", subject, "-m", body, "topic")
        assert _failed_codes() == []
        assert _merge_verdict(False) == ValidationResult.FAIL
        # Piped text names no commit, so nothing says it is a merge.
        assert sorted(_failed_codes(f"{subject}\n\n{body}")) == judged

        git("commit", "-q", "--allow-empty", "-m", subject, "-m", body)
        assert sorted(_failed_codes()) == judged

    @pytest.mark.parametrize(
        "subject",
        [
            "Merged main into feature/x",
            "Merged in feature/x (pull request #12)",
            "Merged PR 12: Drop the trigger",
            "Pull request #12: Drop the trigger",
        ],
    )
    def test_a_host_merge_owes_no_ai_disclosure(self, tmp_path, monkeypatch, subject):
        """``ai_attribution = "require"`` asks no merge a host made, but an
        ordinary commit or a squash with the same subject still owes one."""
        git = _diverged_topic_repo(tmp_path)
        monkeypatch.chdir(tmp_path)
        config = get_default_config()
        config["commit"]["ai_attribution"] = "require"
        rules = RuleBuilder(config).build_all_rules()
        rule = next(rule for rule in rules if rule.check == "ai_disclosure")

        def verdict():
            validator = AiAttributionValidator(rule)
            validator._suppress_output = True
            return validator.validate(ValidationContext())

        git("merge", "-q", "--no-ff", "-m", subject, "topic")
        assert verdict() == ValidationResult.PASS
        git("commit", "-q", "--allow-empty", "-m", subject)
        assert verdict() == ValidationResult.FAIL

    def test_a_custom_pattern_still_judges_a_sync_merge(self, tmp_path, monkeypatch):
        git = _diverged_topic_repo(tmp_path)
        monkeypatch.chdir(tmp_path)
        git("merge", "-q", "--no-ff", "-m", "Merged main into feature/x", "topic")
        config = get_default_config()
        config["commit"]["message_pattern"] = r"^PROJ-\d+: "
        rules = RuleBuilder(config).build_all_rules()
        validator = CommitMessageValidator(
            next(rule for rule in rules if rule.check == "message")
        )
        validator._suppress_output = True
        assert validator.validate(ValidationContext()) == ValidationResult.FAIL

    @pytest.mark.parametrize(
        "subject",
        [
            "Pull request #12: Drop the trigger",
            "Merged in feature/x (pull request #12)",
            "Merged PR 12: Drop the trigger",
        ],
    )
    def test_a_squash_is_not_called_a_merge(self, tmp_path, monkeypatch, subject):
        """The hosts write one subject for both, so for CC006 it proves
        nothing: only the parents do."""
        git = _diverged_topic_repo(tmp_path)
        monkeypatch.chdir(tmp_path)
        git("commit", "-q", "--allow-empty", "-m", subject)
        assert _merge_verdict(False) == ValidationResult.PASS


class TestIsMergeSubject:
    """Only the subjects merge tools write count as merge subjects."""

    @pytest.mark.parametrize(
        "subject",
        [
            "Merge branch 'feature'",
            "Merge branch 'feature' into main",
            "Merge branch 'main' of https://github.com/org/repo",
            "Merge branches 'a' and 'b'",
            "Merge remote-tracking branch 'origin/main'",
            "Merge remote-tracking branches 'origin/a' and 'origin/b'",
            "Merge tag 'v1.2.3'",
            "Merge tags 'v1' and 'v2'",
            "Merge commit 'abc1234'",
            "Merge commits 'abc1234' and 'def5678'",
            "Merge pull request #12 from org/feature",
            "Merge branch 'feature' into 'main'",
            "Merge 1a2b3c4d into 5e6f7a8b",
            "Merge git://git.kernel.org/pub/scm/linux/kernel/git/davem/net",
            "Merge https://github.com/org/repo",
            "Merge git@github.com:org/repo",
        ],
    )
    def test_tool_written_subject(self, subject):
        assert is_merge_subject(subject)

    @pytest.mark.parametrize(
        "subject",
        [
            "Merge lowercase added stuff that is far too long for any limit",
            "Merge the parser tables",
            "Merge branch feature",
            "Merge pull request from org/feature",
            "Merge abc into def",
            "Merged branch 'feature'",
            "merge branch 'feature'",
            "feat: Merge branch 'x'",
        ],
    )
    def test_author_prose(self, subject):
        assert not is_merge_subject(subject)

    @pytest.mark.parametrize(
        "subject, expected",
        [
            ("fixup! feat: x", True),
            ("squash! feat: x", True),
            ("amend! feat: x", True),
            ("fixup! fixup! feat: x", True),
            ("fixup!feat: x", False),
            ("fixup!! feat: x", False),
            ("Fixup! feat: x", False),
            ("feat: fixup! x", False),
        ],
    )
    def test_autosquash_subject(self, subject, expected):
        assert is_autosquash_subject(subject) is expected

    @pytest.mark.parametrize(
        "subject, expected",
        [
            ('Revert "feat: x"', True),
            ('Reapply "feat: x"', True),
            ('Revert "Reapply "feat: x""', True),
            ("Revert the parser change", False),
            ("Reapply the fix", False),
            ('revert "feat: x"', False),
            ("revert: drop the cache", False),
        ],
    )
    def test_revert_subject(self, subject, expected):
        assert is_revert_subject(subject) is expected

    @pytest.mark.parametrize(
        "check, value, expected",
        [
            ("subject_capitalized", None, ValidationResult.PASS),
            ("subject_imperative", None, ValidationResult.PASS),
            ("subject_max_length", 20, ValidationResult.FAIL),
            ("subject_min_length", 80, ValidationResult.FAIL),
        ],
    )
    def test_author_merge_prose_is_held_to_subject_rules(self, check, value, expected):
        """The reported case: an author subject starting "Merge " used to
        skip every subject rule. It is judged now, while a merge tool's own
        subject still skips."""
        rule = ValidationRule(check=check, value=value)
        validators = ValidationEngine.VALIDATOR_MAP
        validator = validators[check](rule)
        prose = ValidationContext(stdin_text="Merge lowercase added stuff")
        with patch("commit_check.engine._print_failure"):
            assert validator.validate(prose) == expected
        merge = ValidationContext(stdin_text="Merge branch 'a-long-name' into main")
        assert validator.validate(merge) == ValidationResult.SKIP


class TestTypePrefixOnlyUnderConventionalCommits:
    """CC002 and CC003 look past a "type:" prefix only when it is one: an
    allowed type with Conventional Commits on. Otherwise "Added: x" is the
    subject itself and is judged from its first word."""

    @staticmethod
    def _verdict(check, subject, **commit_config):
        commit_config[check] = True
        rules = RuleBuilder({"commit": commit_config}).build_all_rules()
        rule = next(r for r in rules if r.check == check)
        validator = ValidationEngine.VALIDATOR_MAP[check](rule)
        validator._suppress_output = True
        return validator.validate(ValidationContext(stdin_text=subject))

    @pytest.mark.parametrize(
        "check, subject",
        [
            ("subject_imperative", "Added: support for X"),
            ("subject_capitalized", "oops: Lowercase subject"),
        ],
    )
    def test_word_colon_is_the_subject_without_conventional_commits(
        self, check, subject
    ):
        verdict = self._verdict(check, subject, conventional_commits=False)
        assert verdict == ValidationResult.FAIL

    @pytest.mark.parametrize(
        "check, subject",
        [
            ("subject_imperative", "Added: support for X"),
            ("subject_capitalized", "oops: Lowercase subject"),
        ],
    )
    def test_word_that_is_not_an_allowed_type_is_not_stripped(self, check, subject):
        assert self._verdict(check, subject) == ValidationResult.FAIL

    @pytest.mark.parametrize(
        "check, subject, expected",
        [
            ("subject_imperative", "feat: add support", ValidationResult.PASS),
            ("subject_imperative", "feat(api)!: added support", ValidationResult.FAIL),
            ("subject_capitalized", "fix: Handle nulls", ValidationResult.PASS),
            ("subject_capitalized", "fix: handle nulls", ValidationResult.FAIL),
        ],
    )
    def test_allowed_type_is_stripped_by_default(self, check, subject, expected):
        """The defaults are unchanged: an allowed type is looked past."""
        assert self._verdict(check, subject) == expected

    def test_custom_allowed_types_are_the_ones_stripped(self):
        verdict = self._verdict(
            "subject_capitalized", "task: Do it", allow_commit_types=["task"]
        )
        assert verdict == ValidationResult.PASS

    def test_hand_built_rule_keeps_reading_any_word_as_a_type(self):
        """A rule built without ``allowed`` (API callers) behaves as before."""
        validator = SubjectCapitalizationValidator(
            ValidationRule(check="subject_capitalized")
        )
        context = ValidationContext(stdin_text="anything: Capitalised")
        assert validator.validate(context) == ValidationResult.PASS


class TestTagValidator:
    @patch("commit_check.engine.get_tags_at")
    @pytest.mark.benchmark
    def test_tag_validator_valid_tag(self, mock_get_tags_at):
        """A tag matching the pattern passes."""
        mock_get_tags_at.return_value = ["v1.2.3"]
        rule = ValidationRule(check="tag", regex=r"^v\d+\.\d+\.\d+$")
        validator = TagValidator(rule)
        result = validator.validate(ValidationContext())
        assert result == ValidationResult.PASS
        assert validator._checked_value == "v1.2.3"

    @patch("commit_check.engine.get_tags_at")
    @pytest.mark.benchmark
    def test_tag_validator_invalid_tag(self, mock_get_tags_at):
        """A tag violating the pattern fails."""
        mock_get_tags_at.return_value = ["release-candidate"]
        rule = ValidationRule(check="tag", regex=r"^v\d+\.\d+\.\d+$")
        validator = TagValidator(rule)
        validator._suppress_output = True
        result = validator.validate(ValidationContext())
        assert result == ValidationResult.FAIL
        assert validator._checked_value == "release-candidate"

    @patch("commit_check.engine.get_tags_at")
    @pytest.mark.benchmark
    def test_tag_validator_no_tags_skips(self, mock_get_tags_at):
        """A commit with no tag is a skip, not a failure."""
        mock_get_tags_at.return_value = []
        rule = ValidationRule(check="tag", regex=r"^v\d+\.\d+\.\d+$")
        validator = TagValidator(rule)
        result = validator.validate(ValidationContext())
        assert result == ValidationResult.SKIP

    @patch("commit_check.engine.get_tags_at")
    @pytest.mark.benchmark
    def test_tag_validator_multiple_tags_one_bad_fails(self, mock_get_tags_at):
        """Every tag pointing at the commit is validated."""
        mock_get_tags_at.return_value = ["v1.2.3", "bad_tag"]
        rule = ValidationRule(check="tag", regex=r"^v\d+\.\d+\.\d+$")
        validator = TagValidator(rule)
        validator._suppress_output = True
        result = validator.validate(ValidationContext())
        assert result == ValidationResult.FAIL
        assert validator._checked_value == "bad_tag"

    @patch("commit_check.engine.get_tags_at")
    @pytest.mark.benchmark
    def test_tag_validator_uses_rev(self, mock_get_tags_at):
        """--rev names the revision whose tags are read."""
        mock_get_tags_at.return_value = ["v1.2.3"]
        rule = ValidationRule(check="tag", regex=r"^v\d+\.\d+\.\d+$")
        validator = TagValidator(rule)
        validator.validate(ValidationContext(rev="abc123"))
        mock_get_tags_at.assert_called_once_with("abc123")

    @pytest.mark.benchmark
    def test_tag_validator_stdin_bypasses_git(self):
        """Piped input names the tags directly, without consulting git."""
        rule = ValidationRule(check="tag", regex=r"^v\d+\.\d+\.\d+$")
        validator = TagValidator(rule)
        result = validator.validate(ValidationContext(stdin_text="v9.9.9"))
        assert result == ValidationResult.PASS

    @pytest.mark.benchmark
    def test_tag_validator_stdin_multiline(self):
        """Multiple piped tags are validated one per line."""
        rule = ValidationRule(check="tag", regex=r"^v\d+\.\d+\.\d+$")
        validator = TagValidator(rule)
        validator._suppress_output = True
        result = validator.validate(ValidationContext(stdin_text="v1.0.0\nnope\n"))
        assert result == ValidationResult.FAIL

    @patch("commit_check.engine.get_tags_at")
    @pytest.mark.benchmark
    def test_tag_validator_no_regex_passes(self, mock_get_tags_at):
        """An empty pattern deliberately disables the match."""
        mock_get_tags_at.return_value = ["anything_goes"]
        rule = ValidationRule(check="tag", regex=None)
        validator = TagValidator(rule)
        result = validator.validate(ValidationContext())
        assert result == ValidationResult.PASS

    @pytest.mark.benchmark
    def test_tag_validator_pre_push_lines_extract_tag_refs(self):
        """Pre-push stdin lines name the pushed tags, not literal tag names."""
        rule = ValidationRule(check="tag", regex=r"^v\d+\.\d+\.\d+$")
        validator = TagValidator(rule)
        stdin = "refs/tags/v1.2.3 abc123 refs/tags/v1.2.3 def456\n"
        result = validator.validate(ValidationContext(stdin_text=stdin))
        assert result == ValidationResult.PASS
        assert validator._checked_value == "v1.2.3"

    @pytest.mark.benchmark
    def test_tag_validator_pre_push_bad_tag_fails(self):
        rule = ValidationRule(check="tag", regex=r"^v\d+\.\d+\.\d+$")
        validator = TagValidator(rule)
        validator._suppress_output = True
        stdin = "refs/tags/bad_tag abc123 refs/tags/bad_tag def456\n"
        result = validator.validate(ValidationContext(stdin_text=stdin))
        assert result == ValidationResult.FAIL

    @pytest.mark.benchmark
    def test_tag_validator_pre_push_checks_the_remote_tag_name(self):
        """``git push origin v1.0.0:refs/tags/bad-name`` creates ``bad-name``
        on the remote, so that is the name checked, not the local one."""
        rule = ValidationRule(check="tag", regex=r"^v\d+\.\d+\.\d+$")
        validator = TagValidator(rule)
        validator._suppress_output = True
        stdin = "refs/tags/v1.0.0 abc123 refs/tags/bad-name def456\n"
        result = validator.validate(ValidationContext(stdin_text=stdin))
        assert result == ValidationResult.FAIL
        assert validator._checked_value == "bad-name"

    @pytest.mark.benchmark
    def test_tag_validator_pre_push_local_tag_to_non_tag_ref(self):
        """When the remote side is not a tag, the local tag name stands in."""
        rule = ValidationRule(check="tag", regex=r"^v\d+\.\d+\.\d+$")
        validator = TagValidator(rule)
        stdin = "refs/tags/bad_tag abc123 refs/heads/release def456\n"
        validator._suppress_output = True
        result = validator.validate(ValidationContext(stdin_text=stdin))
        assert result == ValidationResult.FAIL
        assert validator._checked_value == "bad_tag"

    @pytest.mark.benchmark
    def test_tag_validator_pre_push_branch_only_skips(self):
        """A push carrying no tag refs has nothing to validate."""
        rule = ValidationRule(check="tag", regex=r"^v\d+\.\d+\.\d+$")
        validator = TagValidator(rule)
        stdin = "refs/heads/main abc123 refs/heads/main def456\n"
        result = validator.validate(ValidationContext(stdin_text=stdin))
        assert result == ValidationResult.SKIP

    @patch("commit_check.engine.get_push_commits")
    @patch("commit_check.engine.get_tags_at")
    @pytest.mark.benchmark
    def test_tag_validator_pre_commit_branch_push_reads_the_pushed_commits(
        self, mock_get_tags_at, mock_range
    ):
        """pre-commit names only the branch of a ``--follow-tags`` push, so
        the tags on the commits it pushes stand in for the tag it leaves out
        -- including one on a commit before the tip."""
        mock_range.return_value = ["tip", "earlier"]
        mock_get_tags_at.side_effect = lambda rev: {
            "tip": [],
            "earlier": ["bad_tag"],
        }[rev]
        rule = ValidationRule(check="tag", regex=r"^v\d+\.\d+\.\d+$")
        validator = TagValidator(rule)
        validator._suppress_output = True
        context = ValidationContext(
            stdin_text="refs/heads/main abc123 refs/heads/main def456",
            push_from_pre_commit=True,
        )
        assert validator.validate(context) == ValidationResult.FAIL
        assert validator._checked_value == "bad_tag"
        mock_range.assert_called_once_with("abc123", "def456")

    @patch("commit_check.engine.get_tags_at")
    @pytest.mark.benchmark
    def test_tag_validator_pre_commit_tag_push_reads_the_line(self, mock_get_tags_at):
        """A tag pre-commit names is the one checked; git is not asked."""
        rule = ValidationRule(check="tag", regex=r"^v\d+\.\d+\.\d+$")
        validator = TagValidator(rule)
        context = ValidationContext(
            stdin_text="refs/tags/v1.2.3 abc123 refs/tags/v1.2.3 def456",
            push_from_pre_commit=True,
        )
        assert validator.validate(context) == ValidationResult.PASS
        assert validator._checked_value == "v1.2.3"
        mock_get_tags_at.assert_not_called()

    @patch("commit_check.engine.get_push_commits")
    @patch("commit_check.engine.get_tags_at")
    @pytest.mark.benchmark
    def test_tag_validator_pre_commit_branch_deletion_adds_no_commits(
        self, mock_get_tags_at, mock_range
    ):
        """A deleted branch pushes no commits, so it brings no tags along;
        only the branch pushed beside it is read."""
        mock_range.return_value = ["tip"]
        mock_get_tags_at.return_value = ["bad_tag"]
        rule = ValidationRule(check="tag", regex=r"^v\d+\.\d+\.\d+$")
        validator = TagValidator(rule)
        validator._suppress_output = True
        zero = "0" * 40
        context = ValidationContext(
            stdin_text=(
                f"(delete) {zero} refs/heads/old abc123\n"
                "refs/heads/main def456 refs/heads/main 789abc\n"
            ),
            push_from_pre_commit=True,
        )
        assert validator.validate(context) == ValidationResult.FAIL
        mock_range.assert_called_once_with("def456", "789abc")

    @pytest.mark.benchmark
    def test_tag_validator_pre_push_tag_deletion_skips(self):
        """Deleting a tag removes a name rather than creating one."""
        rule = ValidationRule(check="tag", regex=r"^v\d+\.\d+\.\d+$")
        validator = TagValidator(rule)
        zero = "0" * 40
        stdin = f"(delete) {zero} refs/tags/bad_tag def456\n"
        result = validator.validate(ValidationContext(stdin_text=stdin))
        assert result == ValidationResult.SKIP


def _pushed_tip_alone(local_sha, remote_sha):
    """A pushed range that holds the tip and nothing before it.

    Stands in for git, so that the made-up shas of a test are never looked up.
    """
    return [local_sha]


class TestFilesValidator:
    @patch("commit_check.engine.get_push_commits")
    @patch("commit_check.engine.get_commit_files")
    @pytest.mark.benchmark
    def test_pre_push_checks_the_whole_pushed_range(self, mock_files, mock_range):
        """Every commit in the push is checked, not just the ref's tip.

        A file added by an earlier commit of a multi-commit push would
        otherwise sail through, which is most of what the hook is for.
        """
        mock_range.return_value = ["tip", "earlier"]
        mock_files.side_effect = lambda rev: {
            "tip": [("small.txt", 3)],
            "earlier": [("leaked.pem", 10)],
        }[rev]
        rule = ValidationRule(check="file_pattern", value=["*.pem"])
        validator = FilesValidator(rule)
        validator._suppress_output = True
        context = ValidationContext(
            stdin_text="refs/heads/main aaa refs/heads/main bbb"
        )
        assert validator.validate(context) == ValidationResult.FAIL
        assert validator._checked_value == "leaked.pem (pattern *.pem)"
        mock_range.assert_called_once_with("aaa", "bbb")

    @patch("commit_check.engine.get_push_commits")
    @patch("commit_check.engine.get_commit_files")
    @pytest.mark.benchmark
    def test_tag_on_pushed_history_adds_nothing(self, mock_files, mock_range):
        """A tag over commits the remote has resolves to an empty range."""
        mock_range.return_value = []
        rule = ValidationRule(check="file_pattern", value=["*.pem"])
        validator = FilesValidator(rule)
        context = ValidationContext(
            stdin_text="refs/tags/v1.0.0 aaa refs/tags/v1.0.0 bbb"
        )
        assert validator.validate(context) == ValidationResult.SKIP
        mock_files.assert_not_called()

    @patch("commit_check.engine.get_push_commits")
    @patch("commit_check.engine.get_commit_files")
    @pytest.mark.benchmark
    def test_tag_carrying_a_new_commit_is_checked(self, mock_files, mock_range):
        """A tag can be the only thing carrying a commit to the remote.

        Skipping tag refs outright let a prohibited file reach the remote
        whenever no pushed branch contained its commit.
        """
        mock_range.return_value = ["tagged"]
        mock_files.return_value = [("leaked.pem", 12)]
        rule = ValidationRule(check="file_pattern", value=["*.pem"])
        validator = FilesValidator(rule)
        validator._suppress_output = True
        context = ValidationContext(
            stdin_text="refs/tags/v1.0.0 aaa refs/tags/v1.0.0 bbb"
        )
        assert validator.validate(context) == ValidationResult.FAIL
        assert validator._checked_value == "leaked.pem (pattern *.pem)"

    @patch("commit_check.engine.get_commit_files")
    @pytest.mark.benchmark
    def test_files_are_read_once_per_revision(self, mock_files):
        """The three file rules share one lookup instead of tripling it."""
        mock_files.return_value = [("a.txt", 10)]
        context = ValidationContext()
        for check, value in (
            ("file_size", 1024),
            ("file_pattern", ["*.pem"]),
            ("path_length", 250),
        ):
            FilesValidator(ValidationRule(check=check, value=value)).validate(context)
        assert mock_files.call_count == 1

    @patch("commit_check.engine.get_push_commits")
    @patch("commit_check.engine.get_commit_files")
    @pytest.mark.benchmark
    def test_a_file_touched_twice_is_one_offender(self, mock_files, mock_range):
        mock_range.return_value = ["tip", "earlier"]
        mock_files.return_value = [("big.bin", 5 * 1024**2)]
        rule = ValidationRule(check="file_size", value=1024)
        validator = FilesValidator(rule)
        validator._suppress_output = True
        context = ValidationContext(
            stdin_text="refs/heads/main aaa refs/heads/main bbb"
        )
        assert validator.validate(context) == ValidationResult.FAIL
        assert validator._checked_value == "big.bin (5 MB)"

    @patch("commit_check.engine.get_commit_files")
    @pytest.mark.benchmark
    def test_pattern_matching_is_case_sensitive_everywhere(self, mock_files):
        """One config must not mean two policies across platforms.

        fnmatch() folds case via os.path.normcase, so the same rule would
        catch KEY.PEM on Windows and miss it on Linux.
        """
        mock_files.return_value = [("secrets/KEY.PEM", 10)]
        rule = ValidationRule(check="file_pattern", value=["*.pem"])
        validator = FilesValidator(rule)
        validator._suppress_output = True
        assert validator.validate(ValidationContext()) == ValidationResult.PASS

    @patch("commit_check.engine.get_commit_files")
    @pytest.mark.benchmark
    def test_file_size_within_limit_passes(self, mock_files):
        mock_files.return_value = [("a.txt", 100), ("b.bin", 900)]
        rule = ValidationRule(check="file_size", value=1024)
        validator = FilesValidator(rule)
        assert validator.validate(ValidationContext()) == ValidationResult.PASS

    @patch("commit_check.engine.get_commit_files")
    @pytest.mark.benchmark
    def test_file_size_over_limit_fails_naming_the_file(self, mock_files):
        mock_files.return_value = [("a.txt", 100), ("big.bin", 5 * 1024**2)]
        rule = ValidationRule(check="file_size", value=1024)
        validator = FilesValidator(rule)
        validator._suppress_output = True
        assert validator.validate(ValidationContext()) == ValidationResult.FAIL
        assert validator._checked_value == "big.bin (5 MB)"

    @patch("commit_check.engine.get_commit_files")
    @pytest.mark.benchmark
    def test_file_size_counts_extra_offenders(self, mock_files):
        mock_files.return_value = [("a.bin", 2048), ("b.bin", 4096), ("c.bin", 8192)]
        rule = ValidationRule(check="file_size", value=1024)
        validator = FilesValidator(rule)
        validator._suppress_output = True
        assert validator.validate(ValidationContext()) == ValidationResult.FAIL
        assert validator._checked_value == "a.bin (2 KB) (+2 more)"

    @patch("commit_check.engine.get_commit_files")
    @pytest.mark.benchmark
    def test_file_pattern_matches_basename_at_any_depth(self, mock_files):
        mock_files.return_value = [("secrets/server.pem", 10)]
        rule = ValidationRule(check="file_pattern", value=["*.pem"])
        validator = FilesValidator(rule)
        validator._suppress_output = True
        assert validator.validate(ValidationContext()) == ValidationResult.FAIL
        assert validator._checked_value == "secrets/server.pem (pattern *.pem)"

    @patch("commit_check.engine.get_commit_files")
    @pytest.mark.benchmark
    def test_file_pattern_matches_full_path(self, mock_files):
        mock_files.return_value = [("secrets/token.txt", 10)]
        rule = ValidationRule(check="file_pattern", value=["secrets/*"])
        validator = FilesValidator(rule)
        validator._suppress_output = True
        assert validator.validate(ValidationContext()) == ValidationResult.FAIL

    @patch("commit_check.engine.get_commit_files")
    @pytest.mark.benchmark
    def test_file_pattern_clean_commit_passes(self, mock_files):
        mock_files.return_value = [("src/app.py", 10), ("README.md", 5)]
        rule = ValidationRule(check="file_pattern", value=["*.pem", ".env"])
        validator = FilesValidator(rule)
        assert validator.validate(ValidationContext()) == ValidationResult.PASS

    @patch("commit_check.engine.get_commit_files")
    @pytest.mark.benchmark
    def test_path_length_over_limit_fails(self, mock_files):
        long_path = "a/" * 30 + "file.txt"
        mock_files.return_value = [(long_path, 10)]
        rule = ValidationRule(check="path_length", value=40)
        validator = FilesValidator(rule)
        validator._suppress_output = True
        assert validator.validate(ValidationContext()) == ValidationResult.FAIL
        assert f"({len(long_path)} characters)" in validator._checked_value

    @patch("commit_check.engine.get_commit_files")
    @pytest.mark.benchmark
    def test_no_touched_files_skips(self, mock_files):
        """A deletion-only commit or unresolvable revision has nothing to police."""
        mock_files.return_value = []
        rule = ValidationRule(check="file_size", value=1024)
        validator = FilesValidator(rule)
        assert validator.validate(ValidationContext()) == ValidationResult.SKIP

    @patch("commit_check.engine.get_commit_files")
    @pytest.mark.benchmark
    def test_rev_is_forwarded(self, mock_files):
        mock_files.return_value = [("a.txt", 1)]
        rule = ValidationRule(check="file_size", value=1024)
        validator = FilesValidator(rule)
        validator.validate(ValidationContext(rev="abc123"))
        mock_files.assert_called_once_with("abc123")

    @patch("commit_check.engine.get_commit_files")
    @pytest.mark.benchmark
    def test_path_length_within_limit_passes(self, mock_files):
        mock_files.return_value = [("short/path.txt", 10)]
        rule = ValidationRule(check="path_length", value=40)
        validator = FilesValidator(rule)
        assert validator.validate(ValidationContext()) == ValidationResult.PASS

    @patch("commit_check.engine.get_commit_files")
    @pytest.mark.benchmark
    def test_unknown_check_name_passes_defensively(self, mock_files):
        """A rule this validator does not know cannot fail a commit."""
        mock_files.return_value = [("a.txt", 10)]
        rule = ValidationRule(check="not_a_files_check", value=1)
        validator = FilesValidator(rule)
        assert validator.validate(ValidationContext()) == ValidationResult.PASS

    @patch("commit_check.engine.get_push_commits", new=_pushed_tip_alone)
    @patch("commit_check.engine.get_commit_files")
    @pytest.mark.benchmark
    def test_pre_push_stdin_validates_the_pushed_sha(self, mock_files):
        """Pushing another local ref checks that ref's tip, not HEAD."""
        mock_files.return_value = [("a.txt", 10)]
        rule = ValidationRule(check="file_size", value=1024)
        validator = FilesValidator(rule)
        stdin = "refs/heads/topic abc123 refs/heads/topic def456\n"
        result = validator.validate(ValidationContext(stdin_text=stdin))
        assert result == ValidationResult.PASS
        mock_files.assert_called_once_with("abc123")

    @patch("commit_check.engine.get_push_commits", new=_pushed_tip_alone)
    @patch("commit_check.engine.get_commit_files")
    @pytest.mark.benchmark
    def test_pre_push_stdin_validates_every_pushed_ref(self, mock_files):
        """A push of several refs checks each pushed tip."""
        mock_files.return_value = [("a.txt", 10)]
        rule = ValidationRule(check="file_size", value=1024)
        validator = FilesValidator(rule)
        stdin = (
            "refs/heads/one aaa111 refs/heads/one bbb222\n"
            "refs/heads/two ccc333 refs/heads/two ddd444\n"
        )
        validator.validate(ValidationContext(stdin_text=stdin))
        assert [c.args[0] for c in mock_files.call_args_list] == ["aaa111", "ccc333"]

    @patch("commit_check.engine.get_commit_files")
    @pytest.mark.benchmark
    def test_pre_push_deletion_only_skips(self, mock_files):
        """Deleting a ref removes content rather than adding it."""
        rule = ValidationRule(check="file_size", value=1024)
        validator = FilesValidator(rule)
        zero = "0" * 40
        stdin = f"(delete) {zero} refs/heads/gone abc123\n"
        result = validator.validate(ValidationContext(stdin_text=stdin))
        assert result == ValidationResult.SKIP
        mock_files.assert_not_called()

    @patch("commit_check.engine.get_commit_files")
    @pytest.mark.benchmark
    def test_non_push_stdin_falls_back_to_rev(self, mock_files):
        """Stdin meant for another check does not redirect the files check."""
        mock_files.return_value = [("a.txt", 10)]
        rule = ValidationRule(check="file_size", value=1024)
        validator = FilesValidator(rule)
        validator.validate(ValidationContext(stdin_text="feature/branch-name"))
        mock_files.assert_called_once_with("HEAD")


class TestValidateAllBanner:
    """The text-mode header names what the failing checks rejected."""

    @staticmethod
    def _run(rules, capsys, **context):
        from commit_check.util import print_error_header

        print_error_header.has_been_called = False
        result = ValidationEngine(rules).validate_all(
            ValidationContext(stdin_text="my_bad_branch", **context)
        )
        return result, capsys.readouterr().out

    def test_branch_failure_gets_a_branch_banner_said_once(self, capsys):
        result, out = self._run([ValidationRule(check="branch", regex=r"^ok$")], capsys)
        assert result == ValidationResult.FAIL
        assert out.startswith("✖ Branch rejected by Commit Check · 1 check failed\n\n")
        assert out.count("rejected") == 1
        assert "✖ CC201 branch failed: my_bad_branch" in out

    def test_commit_failure_gets_a_commit_banner(self, capsys):
        rules = [
            ValidationRule(check="message", regex=r"^feat: "),
            ValidationRule(check="subject_max_length", value=3),
        ]
        result, out = self._run(rules, capsys)
        assert result == ValidationResult.FAIL
        assert out.startswith("✖ Commit rejected by Commit Check · 2 checks failed")
        assert out.count("rejected") == 1
        # Both blocks follow, in rule order.
        assert out.index("message failed") < out.index("subject-max-length failed")

    def test_failures_across_families_get_the_neutral_banner(self, capsys):
        rules = [
            ValidationRule(check="message", regex=r"^feat: "),
            ValidationRule(check="branch", regex=r"^ok$"),
        ]
        _, out = self._run(rules, capsys)
        assert out.startswith("✖ Rejected by Commit Check · 2 checks failed")
        assert out.count("Rejected") == 1

    def test_only_the_failing_family_is_named(self, capsys):
        """A run that checks the message and the branch, where only the branch
        fails, is a branch rejection."""
        rules = [
            ValidationRule(check="message", regex=r"^my_bad"),
            ValidationRule(check="branch", regex=r"^ok$"),
        ]
        _, out = self._run(rules, capsys)
        assert out.startswith("✖ Branch rejected by Commit Check")

    def test_a_warning_alone_earns_no_banner(self, capsys):
        rules = [ValidationRule(check="branch", regex=r"^ok$", severity="warn")]
        result, out = self._run(rules, capsys)
        assert result == ValidationResult.PASS
        assert "rejected" not in out
        assert "branch warning: my_bad_branch" in out

    def test_no_banner_and_compact_keep_the_banner_off(self, capsys):
        rules = [ValidationRule(check="branch", regex=r"^ok$")]
        _, out = self._run(rules, capsys, no_banner=True)
        assert "rejected" not in out
        assert "branch failed: my_bad_branch" in out
        _, out = self._run(rules, capsys, compact=True)
        assert out == "[FAIL] CC201 branch: my_bad_branch\n"

    def test_dynamic_error_reaches_both_the_terminal_and_the_record(self, capsys):
        """One mechanism serves both surfaces, so they cannot drift apart."""
        rule = ValidationRule(check="subject_min_length", value=30)
        validator = SubjectLengthValidator(rule)
        validator.validate(ValidationContext(stdin_text="fix: typo", no_banner=True))
        out = capsys.readouterr().out
        assert validator._last_failure["error"] == (
            "Subject is 9 characters; it must be at least 30 characters"
        )
        assert validator._last_failure["error"] in out
        assert (
            validator._failure_blocks[0][0]["error"]
            == (validator._last_failure["error"])
        )


DJANGO_OPTIONS = ["No AI tools were used", "If AI tools were used"]


def _declaration_rule(options=None):
    builder = RuleBuilder(
        {"pull_request": {"ai_declaration_checkboxes": options or DJANGO_OPTIONS}}
    )
    return next(r for r in builder.build_all_rules() if r.check == "ai_declaration")


def _declare(text, options=None):
    validator = AiDeclarationValidator(_declaration_rule(options))
    validator._suppress_output = True
    result = validator.validate(ValidationContext(stdin_text=text))
    return result, validator


class TestAiDeclarationValidator:
    """CC501: a pull request description ticks exactly one declaration box."""

    # Django's template, as it stands.
    TEMPLATE = (
        "#### AI Assistance Disclosure (REQUIRED)\n"
        "<!-- Select exactly ONE of the following: -->\n"
        "- [{no}] **No AI tools were used** in preparing this PR.\n"
        "- [{used}] **If AI tools were used**, I have disclosed which ones, "
        "and fully reviewed and verified their output.\n"
    )

    @pytest.mark.parametrize("no, used", [("x", " "), (" ", "x"), ("X", " ")])
    def test_one_box_ticked_passes(self, no, used):
        result, validator = _declare(self.TEMPLATE.format(no=no, used=used))
        assert result == ValidationResult.PASS
        assert validator._last_failure is None

    def test_no_box_ticked_fails(self):
        result, validator = _declare(self.TEMPLATE.format(no=" ", used=" "))
        assert result == ValidationResult.FAIL
        assert validator._last_failure["error"] == "No AI declaration box is ticked"
        assert validator._last_failure["suggest"] == (
            'Tick the box that applies: "No AI tools were used" or '
            '"If AI tools were used"'
        )

    def test_both_boxes_ticked_fails(self):
        result, validator = _declare(self.TEMPLATE.format(no="x", used="x"))
        assert result == ValidationResult.FAIL
        assert validator._last_failure["error"] == (
            "More than one AI declaration box is ticked: "
            '"No AI tools were used" and "If AI tools were used"'
        )

    @pytest.mark.parametrize("text", ["", "Adds a parser.", "- [x] Tests added"])
    def test_a_description_without_the_boxes_fails(self, text):
        """A template replaced by the author's own words declares nothing."""
        result, validator = _declare(text)
        assert result == ValidationResult.FAIL
        assert validator._last_failure["error"] == (
            "The pull request description has no AI declaration"
        )
        assert '"- [ ] No AI tools were used"' in validator._last_failure["suggest"]

    def test_a_box_in_a_comment_or_code_block_does_not_count(self):
        """What GitHub does not show as a ticked box is not one."""
        text = (
            "<!--\n- [x] No AI tools were used\n-->\n"
            "```\n- [x] No AI tools were used\n```\n"
            "- [ ] No AI tools were used\n"
            "- [ ] If AI tools were used\n"
        )
        result, validator = _declare(text)
        assert result == ValidationResult.FAIL
        assert validator._last_failure["error"] == "No AI declaration box is ticked"

    def test_a_shorter_fence_does_not_close_a_longer_one(self):
        """Inside a four-backtick block, a three-backtick line is code too."""
        text = "````\n```\n- [x] No AI tools were used\n````\n"
        result, _ = _declare(text)
        assert result == ValidationResult.FAIL

    def test_a_fence_with_text_after_it_does_not_close(self):
        text = "```\n``` not a fence\n- [x] No AI tools were used\n```\n"
        result, _ = _declare(text)
        assert result == ValidationResult.FAIL

    def test_a_comment_mark_in_a_code_block_is_code(self):
        """``<!--`` in a code block opens no comment, so the box after counts."""
        text = "~~~\n<!--\n~~~\n- [x] No AI tools were used\n"
        result, _ = _declare(text)
        assert result == ValidationResult.PASS

    def test_text_around_a_comment_on_one_line_is_read(self):
        text = "<!-- pick one -->- [x] No AI tools were used <!-- thanks\n-->\n"
        result, _ = _declare(text)
        assert result == ValidationResult.PASS

    def test_an_unclosed_comment_hides_the_rest(self):
        text = "- [ ] If AI tools were used\n<!-- note\n- [x] No AI tools were used\n"
        result, _ = _declare(text)
        assert result == ValidationResult.FAIL

    def test_a_long_run_of_spaces_is_read_in_linear_time(self):
        """A description is anyone's text: a box line padded with 60,000 spaces
        before more text once took the old pattern seconds to read."""
        text = "- [x] No AI tools were used" + " " * 60_000 + "here\n"
        result, _ = _declare(text)
        assert result == ValidationResult.PASS

    def test_the_longer_option_wins_when_one_starts_another(self):
        """statsmodels: "AI tools were used" must not read as "No AI tools ..."."""
        options = ["No AI tools were used", "AI tools were used"]
        text = (
            "- [x] No AI tools were used to develop this pull request.\n"
            "- [ ] AI tools were used.\n"
        )
        assert declaration_boxes(text, options) == [
            (
                "No AI tools were used",
                True,
                "- [x] No AI tools were used to develop this pull request.",
            ),
            ("AI tools were used", False, "- [ ] AI tools were used."),
        ]
        result, _ = _declare(text, options)
        assert result == ValidationResult.PASS

    def test_an_option_matches_whole_words_only(self):
        """ "AI tools were used" is not the start of "AI tools were useless"."""
        assert (
            declaration_boxes("- [x] AI tools were useless", ["AI tools were used"])
            == []
        )

    @pytest.mark.parametrize(
        "line",
        [
            "* [x] NO AI TOOLS WERE USED",
            "1. [x] `No AI tools` were used",
            "+ [x]  No  AI tools were used.",
            "- [x] __No AI tools were used__ in preparing this PR",
        ],
    )
    def test_list_marks_case_and_emphasis_are_read_through(self, line):
        result, _ = _declare(line + "\n- [ ] If AI tools were used\n")
        assert result == ValidationResult.PASS

    def test_one_box_ticked_twice_counts_once(self):
        result, _ = _declare(
            "- [x] No AI tools were used\n- [x] No AI tools were used, really\n"
        )
        assert result == ValidationResult.PASS

    def test_a_single_required_box(self):
        """One option is a box the author must tick, such as a policy read."""
        options = ["I have read the AI policy"]
        assert _declare("- [x] I have read the AI policy.", options)[0] == (
            ValidationResult.PASS
        )
        assert _declare("- [ ] I have read the AI policy.", options)[0] == (
            ValidationResult.FAIL
        )

    def test_the_checked_value_is_the_declaration_lines(self):
        text = "Adds a parser.\n\n- [x] No AI tools were used\n- [ ] If AI tools were used\n"
        _, validator = _declare(text)
        assert validator._checked_value == (
            "- [x] No AI tools were used\n- [ ] If AI tools were used"
        )

    def test_an_ignored_author_skips_it(self, monkeypatch):
        """Dependency bots on ignore_authors open pull requests with no template."""
        monkeypatch.setenv("GIT_AUTHOR_NAME", "dependabot[bot]")
        validator = AiDeclarationValidator(_declaration_rule())
        context = ValidationContext(
            stdin_text="Bumps lodash.",
            config={"commit": {"ignore_authors": ["dependabot[bot]"]}},
        )
        assert validator.validate(context) == ValidationResult.SKIP


def _reference(text, pattern=None):
    section = {"require_issue_reference": True}
    if pattern:
        section["issue_reference_pattern"] = pattern
    rule = next(
        r
        for r in RuleBuilder({"pull_request": section}).build_all_rules()
        if r.check == "issue_reference"
    )
    validator = IssueReferenceValidator(rule)
    validator._suppress_output = True
    result = validator.validate(ValidationContext(stdin_text=text))
    return result, validator


class TestIssueReferenceValidator:
    """CC502: a pull request description names an issue."""

    @pytest.mark.parametrize(
        "text, found",
        [
            ("Fixes #123", "#123"),
            ("(#7) tidy up", "#7"),
            ("Part of GH-42.", "GH-42"),
            ("Closes octo-org/octo-repo#9", "octo-org/octo-repo#9"),
            ("See group/sub.group/project#15", "group/sub.group/project#15"),
            (
                "https://github.com/commit-check/commit-check/issues/733",
                "https://github.com/commit-check/commit-check/issues/733",
            ),
            (
                "Closes https://gitlab.com/g/p/-/issues/4",
                "https://gitlab.com/g/p/-/issues/4",
            ),
            (
                "https://gitlab.com/g/p/-/work_items/5",
                "https://gitlab.com/g/p/-/work_items/5",
            ),
            (
                "https://bitbucket.org/ws/repo/issues/12/login-fails",
                "https://bitbucket.org/ws/repo/issues/12",
            ),
            (
                "https://acme.atlassian.net/browse/PROJ-88",
                "https://acme.atlassian.net/browse/PROJ-88",
            ),
        ],
    )
    def test_a_reference_passes(self, text, found):
        result, validator = _reference(f"Adds the login form.\n\n{text}\n")
        assert result == ValidationResult.PASS
        assert validator._checked_value == found

    @pytest.mark.parametrize(
        "text",
        [
            "",
            "Adds the login form.",
            # Look like a key or a number, but name no issue.
            "Reads UTF-8 and checks SHA-256, see ISO-8601.",
            "Escapes &#123; in the output.",
            "Jumps to https://example.com/#12 and docs/#3.",
            "Opened as https://github.com/o/r/pull/12.",
            # A template's own example is not the author's reference.
            "<!-- Write Fixes #123 to close an issue -->\nAdds the form.",
            "Use `Fixes #123` to close an issue.",
            "```\nFixes #123\n```\nAdds the form.",
        ],
    )
    def test_no_reference_fails(self, text):
        result, validator = _reference(text)
        assert result == ValidationResult.FAIL
        assert validator._last_failure["error"] == (
            "The pull request description does not reference an issue"
        )
        assert validator._last_failure["suggest"] == (
            'Name the issue this change is for, e.g. "Fixes #123"'
        )

    def test_a_reference_after_a_closed_comment_counts(self):
        result, _ = _reference("<!-- describe the change -->\nFixes #5")
        assert result == ValidationResult.PASS

    @pytest.mark.parametrize(
        "line, shown",
        [
            ("Use `Fixes #123` here", "Use   here"),
            ("a ``x`y`` b", "a   b"),
            ("`` a ` b", "`` a ` b"),
            ("`a` and `b`", "  and  "),
            ("x `` y ``` z ``", "x  "),
        ],
    )
    def test_code_spans_pair_runs_of_the_same_length(self, line, shown):
        assert visible_text(line) == shown

    @pytest.mark.parametrize(
        "line",
        [
            "x".join("`" * i for i in range(1, 600)),
            "https://x" * 8000,
            "https://a/browse/" * 4000,
            "`x` " * 20000 + "<!-- note -->",
        ],
    )
    def test_a_long_line_is_read_in_one_pass(self, line):
        """Each of these took seconds to minutes with a backtracking regex."""
        assert _reference(line)[0] == ValidationResult.FAIL

    @pytest.mark.parametrize(
        "text",
        [
            "Fixes \\`#123\\`.",
            "Use `<!--` literally. Fixes #12",
            "- Step one\n\n    Fixes #123",
            "Adds the form.\n    Fixes #123",
            "- `x\n- Fixes #5 `y`",
            "`a\\`b` #4",
            "<!-- a ` --> Fixes `x` #3",
            "a ` b <!-- c --> Fixes #7",
            "# Example `\nFixes #123`",
        ],
    )
    def test_text_as_markdown_shows_it_counts(self, text):
        """An escaped backtick, a comment mark in code, list text: all shown."""
        assert _reference(text)[0] == ValidationResult.PASS

    @pytest.mark.parametrize(
        "text",
        [
            "Use `Fixes\n#123` as an example.",
            "Example:\n\n    Fixes #123\n\nAdds the form.",
            "- Step\n\nText.\n\n    Fixes #123",
            "> Use `Fixes\n> #123` as an example.",
        ],
    )
    def test_code_as_markdown_shows_it_does_not_count(self, text):
        """A code span over two lines, an indented code block."""
        assert _reference(text)[0] == ValidationResult.FAIL

    def test_an_ignored_author_is_skipped(self, mocker):
        """A Dependabot pull request names no issue; ignore_authors lets it by."""
        mocker.patch.object(
            IssueReferenceValidator,
            "_resolve_current_author",
            return_value="dependabot[bot]",
        )
        rule = next(
            r
            for r in RuleBuilder(
                {"pull_request": {"require_issue_reference": True}}
            ).build_all_rules()
            if r.check == "issue_reference"
        )
        context = ValidationContext(
            stdin_text="Bumps the go group.",
            config={"commit": {"ignore_authors": ["dependabot[bot]"]}},
        )
        assert IssueReferenceValidator(rule).validate(context) == ValidationResult.SKIP

    def test_its_own_pattern_replaces_the_default(self):
        """A Jira project names the key itself; #123 then does not count."""
        pattern = r"\b(?:PROJ|OPS)-\d+\b"
        assert _reference("PROJ-12: add the form", pattern)[0] == ValidationResult.PASS
        result, validator = _reference("Fixes #123", pattern)
        assert result == ValidationResult.FAIL
        assert validator._last_failure["suggest"] == (
            "Name the issue this change is for, in a form that matches " + pattern
        )


def _length_rule(**section):
    rules = RuleBuilder({"pull_request": section}).build_all_rules()
    (rule,) = [r for r in rules if r.check == "description_min_length"]
    return rule


def _description(text, **section):
    validator = DescriptionLengthValidator(_length_rule(**section))
    validator._suppress_output = True
    result = validator.validate(ValidationContext(stdin_text=text))
    return result, validator


TEMPLATE = """## Summary
<!-- What does this change, and why? -->

## How was this tested
<!-- Commands you ran, or N/A -->

## Checklist
- [ ] Tests added
- [ ] Docs updated
"""


class TestDescriptionLength:
    """CC503: the author's own words reach [pull_request] description_min_length."""

    def test_an_untouched_template_has_no_words_of_its_own(self):
        assert own_words(TEMPLATE) == ""
        result, validator = _description(TEMPLATE, description_min_length=20)
        assert result == ValidationResult.FAIL
        assert validator._last_failure["error"] == (
            "The pull request description is too short: 0 of at least 20 characters"
        )
        assert validator._last_failure["value"] == "(none)"

    def test_words_written_into_the_template_count(self):
        text = TEMPLATE.replace(
            "<!-- What does this change, and why? -->",
            "Adds the login form so people can sign in.",
        )
        assert own_words(text) == "Adds the login form so people can sign in."
        assert _description(text, description_min_length=40)[0] == ValidationResult.PASS
        assert _description(text, description_min_length=50)[0] == ValidationResult.FAIL

    def test_pasted_code_counts_but_not_its_fences(self):
        text = "Run it:\n\n```sh\nmake test\n```\n"
        assert own_words(text) == "Run it: make test"

    def test_white_space_counts_once(self):
        assert own_words("a   b\n\n\nc\t d") == "a b c d"

    def test_a_first_line_indented_as_code_stays_code(self):
        """The description is read as given, not stripped first."""
        assert _description("    # explanation", description_min_length=1)[0] == (
            ValidationResult.PASS
        )
        assert _description("# explanation", description_min_length=1)[0] == (
            ValidationResult.FAIL
        )

    def test_a_description_in_a_file_is_read(self, tmp_path):
        path = tmp_path / "description.md"
        # Read as a commit message file, whose "#" lines are comments.
        path.write_text("Summary\n=======\nAdds the form.\n")
        validator = DescriptionLengthValidator(_length_rule(description_min_length=14))
        validator._suppress_output = True
        context = ValidationContext(commit_file=str(path))
        assert validator.validate(context) == ValidationResult.PASS
        assert validator._checked_value == "Adds the form."

    def test_an_empty_description_fails(self):
        result, validator = _description("", description_min_length=1)
        assert result == ValidationResult.FAIL
        assert validator._last_failure["error"].endswith("0 of at least 1 characters")


def _size_repo(tmp_path, monkeypatch):
    """main has a to d; the branch changes a, deletes b, renames c and adds
    e, and adds t in one commit and removes it in the next: 4 files."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.chdir(tmp_path)

    def git(*args, author="Dev <dev@example.com>"):
        name, email = author[:-1].split(" <")
        subprocess.run(
            ["git", "-c", f"user.name={name}", "-c", f"user.email={email}", *args],
            check=True,
            capture_output=True,
        )

    git("init", "-q", "-b", "main")
    for name in "abcd":
        (tmp_path / name).write_text(f"the text of {name}, long enough to rename\n")
    git("add", ".")
    git("commit", "-q", "-m", "feat: base")
    git("checkout", "-q", "-b", "feat/work")
    (tmp_path / "a").write_text("changed\n")
    (tmp_path / "e").write_text("new\n")
    (tmp_path / "t").write_text("for now\n")
    git("rm", "-q", "b")
    git("mv", "c", "c2")
    git("add", ".")
    git("commit", "-q", "-m", "feat: work")
    git("rm", "-q", "t")
    git("commit", "-q", "-m", "fix: drop t")
    return git


class TestChangedFiles:
    """CC504: the files a pull request changes, against the caps that apply."""

    @pytest.fixture
    def repo(self, tmp_path, monkeypatch):
        return _size_repo(tmp_path, monkeypatch)

    @staticmethod
    def _validate(section, pr_range="main...HEAD", config=None):
        rules = RuleBuilder({"pull_request": section}).build_all_rules()
        (rule,) = [r for r in rules if r.check == "max_changed_files"]
        validator = ChangedFilesValidator(rule)
        validator._suppress_output = True
        context = ValidationContext(config=config or {}, pr_range=pr_range)
        return validator.validate(context), validator

    def test_counts_the_net_change(self, repo):
        result, validator = self._validate({"max_changed_files": 4})
        assert result == ValidationResult.PASS
        assert validator._checked_value == "4 files"

        result, validator = self._validate({"max_changed_files": 3})
        assert result == ValidationResult.FAIL
        assert validator._last_failure == {
            "check": "max_changed_files",
            "value": "4 files",
            "error": "The pull request changes more than 3 files",
            "suggest": "Split it into smaller pull requests, or raise "
            "max_changed_files in the [pull_request] config",
            "fix": "",
        }

    def test_one_file(self, repo):
        assert (
            self._validate({"max_changed_files": 1}, "HEAD~1...HEAD")[1]._checked_value
            == "1 file"
        )

    @pytest.mark.parametrize(
        ("message", "author"),
        [
            ("chore: tidy\n\nCo-authored-by: Claude <noreply@anthropic.com>", None),
            ("chore: tidy", "openhands <openhands@all-hands.dev>"),
        ],
    )
    def test_the_ai_cap_applies_once_a_commit_is_ai_attributed(
        self, repo, message, author
    ):
        section = {"max_changed_files": 10, "ai_max_changed_files": 2}
        assert self._validate(section)[0] == ValidationResult.PASS
        repo(
            "commit",
            "-q",
            "--allow-empty",
            "-m",
            message,
            author=author or "Dev <dev@example.com>",
        )
        result, validator = self._validate(section)
        assert result == ValidationResult.FAIL
        assert validator._last_failure["error"] == (
            "AI-assisted pull requests may change at most 2 files"
        )
        assert "raise ai_max_changed_files" in validator._last_failure["suggest"]

    def test_the_ai_cap_alone_passes_a_pull_request_without_ai(self, repo):
        assert self._validate({"ai_max_changed_files": 1})[0] == ValidationResult.PASS

    @pytest.mark.parametrize("value", ["none", "None"])
    def test_assisted_by_none_is_not_ai_assisted(self, repo, value):
        # ai_attribution = "require" asks every commit to answer, and
        # "Assisted-by: none" is the answer that no tool helped.
        repo(
            "commit",
            "-q",
            "--allow-empty",
            "-m",
            f"chore: tidy\n\nAssisted-by: {value}",
        )
        section = {"max_changed_files": 10, "ai_max_changed_files": 2}
        assert self._validate(section)[0] == ValidationResult.PASS

    def test_no_merge_base_skips_with_the_reason(self, repo):
        repo("checkout", "-q", "--orphan", "other")
        repo("commit", "-q", "-m", "feat: unrelated")
        result, validator = self._validate({"max_changed_files": 1}, "main...other")
        assert result == ValidationResult.SKIP
        assert validator._skip_reason == (
            "main and other have no merge base in this clone; fetch its full history"
        )

    def test_an_ignored_author_skips(self, repo, monkeypatch):
        monkeypatch.setenv("GIT_AUTHOR_NAME", "Bot")
        result, _ = self._validate(
            {"max_changed_files": 1}, config={"commit": {"ignore_authors": ["Bot"]}}
        )
        assert result == ValidationResult.SKIP

    def test_a_co_author_of_head_does_not_skip_it(self, repo, monkeypatch):
        """Only the pull request's author is read: HEAD is not the pull request."""
        monkeypatch.delenv("GIT_AUTHOR_NAME", raising=False)
        bot = "dependabot[bot]"
        repo(
            "commit",
            "-q",
            "--allow-empty",
            "-m",
            f"chore: x\n\nCo-authored-by: {bot} <bot@example.com>",
        )
        result, _ = self._validate(
            {"max_changed_files": 1}, config={"commit": {"ignore_authors": [bot]}}
        )
        assert result == ValidationResult.FAIL

    def test_diff_settings_leave_no_file_out(self, repo, tmp_path, monkeypatch):
        """From a subdirectory under diff.relative, and a changed submodule
        under diff.ignoreSubmodules = all, every file still counts."""
        repo("config", "diff.relative", "true")
        repo("config", "diff.ignoreSubmodules", "all")
        sha = "1" * 40
        repo("update-index", "--add", "--cacheinfo", f"160000,{sha},module")
        repo("commit", "-q", "-m", "feat: add a submodule")
        (tmp_path / "sub").mkdir()
        monkeypatch.chdir(tmp_path / "sub")
        assert self._validate({"max_changed_files": 5})[1]._checked_value == "5 files"


class TestChangedLines:
    """CC505: the lines a pull request adds and removes, lock files aside."""

    @pytest.fixture
    def repo(self, tmp_path, monkeypatch):
        """The CC504 branch: a changed (2 lines), b deleted (1), c renamed (0),
        e added (1), t added and removed (0): 4 lines."""
        return _size_repo(tmp_path, monkeypatch)

    @staticmethod
    def _validate(section, pr_range="main...HEAD", config=None):
        rules = RuleBuilder({"pull_request": section}).build_all_rules()
        (rule,) = [r for r in rules if r.check == "max_changed_lines"]
        validator = ChangedLinesValidator(rule)
        validator._suppress_output = True
        context = ValidationContext(config=config or {}, pr_range=pr_range)
        return validator.validate(context), validator

    def test_counts_the_net_change(self, repo):
        result, validator = self._validate({"max_changed_lines": 4})
        assert result == ValidationResult.PASS
        assert validator._checked_value == "4 lines"

        result, validator = self._validate({"max_changed_lines": 3})
        assert result == ValidationResult.FAIL
        assert validator._last_failure == {
            "check": "max_changed_lines",
            "value": "4 lines",
            "error": "The pull request changes more than 3 lines",
            "suggest": "Split it into smaller pull requests, or raise "
            "max_changed_lines in the [pull_request] config",
            "fix": "",
        }

    def test_lock_files_and_binary_files_add_no_lines(self, repo, tmp_path):
        (tmp_path / "web").mkdir()
        (tmp_path / "web" / "package-lock.json").write_text("{}\n" * 500)
        (tmp_path / "uv.lock").write_text("x\n" * 500)
        (tmp_path / "logo.png").write_bytes(b"\x89PNG\0\0" * 100)
        repo("add", ".")
        repo("commit", "-q", "-m", "chore: lock")
        assert self._validate({"max_changed_lines": 4})[0] == ValidationResult.PASS

    def test_one_line(self, repo):
        assert (
            self._validate({"max_changed_lines": 1}, "HEAD~1...HEAD")[1]._checked_value
            == "1 line"
        )

    def test_the_ai_cap_applies_once_a_commit_is_ai_attributed(self, repo):
        section = {"max_changed_lines": 100, "ai_max_changed_lines": 2}
        assert self._validate(section)[0] == ValidationResult.PASS
        repo(
            "commit",
            "-q",
            "--allow-empty",
            "-m",
            "chore: tidy\n\nCo-authored-by: Claude <noreply@anthropic.com>",
        )
        result, validator = self._validate(section)
        assert result == ValidationResult.FAIL
        assert validator._last_failure["error"] == (
            "AI-assisted pull requests may change at most 2 lines"
        )
        assert "raise ai_max_changed_lines" in validator._last_failure["suggest"]

    def test_no_merge_base_skips_with_the_reason(self, repo):
        repo("checkout", "-q", "--orphan", "other")
        repo("commit", "-q", "-m", "feat: unrelated")
        result, validator = self._validate({"max_changed_lines": 1}, "main...other")
        assert result == ValidationResult.SKIP
        assert "have no merge base" in validator._skip_reason


class TestOwnWords:
    """What CC503 counts: the author's words, not the template's layout."""

    def test_a_nested_box_is_a_box(self):
        assert own_words("## Checklist\n- [ ] Parent\n    - [ ] Child") == ""

    def test_a_box_in_an_indented_code_block_is_code(self):
        assert own_words("## Example\n\n    - [ ] pasted") == "- [ ] pasted"

    def test_a_heading_in_code_or_a_comment_is_not_one(self):
        text = "```\n## Summary\n- [ ] x\n```\n<!-- ## Testing -->"
        assert own_words(text) == "## Summary - [ ] x"

    def test_an_ignored_author_is_skipped(self, mocker):
        """Dependabot fills no template; ignore_authors lets it by."""
        mocker.patch.object(
            DescriptionLengthValidator,
            "_resolve_current_author",
            return_value="dependabot[bot]",
        )
        context = ValidationContext(
            stdin_text="Bumps the go group.",
            config={"commit": {"ignore_authors": ["dependabot[bot]"]}},
        )
        validator = DescriptionLengthValidator(_length_rule(description_min_length=80))
        assert validator.validate(context) == ValidationResult.SKIP

    def test_an_underlined_heading_is_one(self):
        text = "Summary\n=======\nAdds the form.\n\nTesting\n---\n"
        assert own_words(text) == "Adds the form."

    def test_an_underlined_heading_may_take_two_lines(self):
        assert own_words("How was this\ntested\n---\nN/A") == "N/A"

    def test_a_fence_of_the_other_kind_is_code(self):
        """``` inside a ~~~ block is code, not the block's end."""
        assert own_words("## Example\n~~~~\n```example\n~~~~") == "```example"

    @pytest.mark.parametrize("rule", ["----", "***", "_ _ _"])
    def test_an_underlined_heading_starts_after_a_rule(self, rule):
        assert own_words(f"{rule}\nSummary\n---\nN/A") == "N/A"

    @pytest.mark.parametrize("rule", ["---", "***", "___", "- - -"])
    def test_a_rule_between_sections_is_no_word(self, rule):
        """Templates put ``---`` between their sections."""
        text = f"## Summary\n<!-- What and why -->\n\n{rule}\n\n## Testing\n"
        assert own_words(text) == ""

    @pytest.mark.parametrize("bullet", ["-", "- ", "*", "+ ", "1.", "2)"])
    def test_an_empty_bullet_is_no_word(self, bullet):
        text = f"## Changes\n{bullet}\n{bullet}\n\n## Testing\nRan the suite."
        assert own_words(text) == "Ran the suite."

    def test_a_rule_in_code_is_code(self):
        assert own_words("## Example\n```\n---\n```") == "---"

    def test_a_rule_under_a_list_item_or_a_blank_line_is_no_heading(self):
        assert own_words("- item\n---\n\n---\nx") == "- item x"


class TestBodyLineLength:
    """CC018: no body line longer than [commit] body_max_line_length."""

    LONG = "This sentence runs on well past the seventy-two columns that git log shows."

    @staticmethod
    def _validate(message, limit=72, **context):
        validator = BodyLineLengthValidator(
            ValidationRule(check="body_max_line_length", value=limit)
        )
        validator._suppress_output = True
        result = validator.validate(ValidationContext(stdin_text=message, **context))
        return result, validator

    def test_a_wrapped_body_passes(self):
        message = "feat: x\n\nA short line.\nAnother short line."
        assert self._validate(message)[0] == ValidationResult.PASS

    def test_a_line_over_the_limit_fails_with_its_length(self):
        assert len(self.LONG) == 75
        result, validator = self._validate(f"feat: x\n\n{self.LONG}")
        assert result == ValidationResult.FAIL
        failure = validator._last_failure
        assert failure["error"] == (
            "Line 3 is 75 characters; body lines must be at most 72 characters"
        )
        assert failure["suggest"] == "Wrap the body at 72 characters"

    def test_several_long_lines_are_counted(self):
        longer = self.LONG + " And more."
        message = f"feat: x\n\n{self.LONG}\nshort\n{longer}"
        result, validator = self._validate(message)
        assert result == ValidationResult.FAIL
        assert validator._last_failure["error"] == (
            "Lines 3 and 5 are longer than 72 characters, the longest 85 characters"
        )

    def test_many_long_lines_name_the_first_three(self):
        message = "feat: x\n\n" + "\n".join([self.LONG] * 5)
        result, validator = self._validate(message)
        assert result == ValidationResult.FAIL
        assert validator._last_failure["error"] == (
            "Lines 3, 4, 5 and 2 more are longer than 72 characters, "
            "the longest 75 characters"
        )

    def test_the_line_number_counts_lines_right_under_the_subject(self):
        result, validator = self._validate(f"feat: x\n{self.LONG}")
        assert result == ValidationResult.FAIL
        assert validator._last_failure["error"].startswith("Line 2 is ")

    @pytest.mark.parametrize(
        "line",
        [
            "修复上传在令牌过期时永久失败的问题，现在会自动刷新令牌并重试一次，这样用户就不需要从头开始重新上传整个文件了，也不会丢失已经上传的部分数据，体验更好",
            "トークンの有効期限が切れたときにアップロードが失敗し続ける問題を修正しました。現在はトークンを自動的に更新して一度だけ再試行するので最初からやり直す必要はありません",
            "토큰이만료되면업로드가영구적으로실패하던문제를수정했습니다이제는토큰을자동으로새로고침하고한번다시시도하므로처음부터다시업로드할필요가없습니다그리고이미올린데이터도잃지않습니다",
            "ｆｕｌｌｗｉｄｔｈ" * 9,
        ],
        ids=["chinese", "japanese", "korean", "fullwidth"],
    )
    def test_prose_without_spaces_is_counted(self, line):
        """Chinese, Japanese and Korean put no spaces between words."""
        assert " " not in line
        assert len(line) > 72
        assert self._validate(f"feat: x\n\n{line}")[0] == ValidationResult.FAIL

    def test_a_short_line_of_wide_characters_passes(self):
        """The limit counts characters, as subject_max_length does."""
        assert self._validate("feat: x\n\n" + "修" * 72)[0] == ValidationResult.PASS

    def test_a_line_at_the_limit_passes(self):
        line = ("word " * 15)[:72]
        assert len(line) == 72
        assert self._validate(f"feat: x\n\n{line}")[0] == ValidationResult.PASS

    def test_the_subject_is_not_counted(self):
        """The subject's length is CC004's to judge."""
        assert self._validate(f"feat: {self.LONG}")[0] == ValidationResult.PASS

    @pytest.mark.parametrize(
        "line",
        [
            "See https://example.com/a/path/long/enough/to/push/the/line/past/the/limit for it",
            "Logs: http://ci.example.com/job/12345/console and the rest of this long line",
            "src/commit_check/a/deeply/nested/module/path/that/is/longer/than/the/limit.py",
            "    " + "x" * 90,
            "See HTTPS://EXAMPLE.COM/a/path/long/enough/to/push/the/line/past/the/limit for it",
            "See Https://example.com/a/path/long/enough/to/push/the/line/past/the/limit for it",
            "Mirror at ftp://ftp.example.com/pub/a/path/long/enough/to/pass/the/limit too",
            "参见https://example.com/issues/1234/a-link-long-enough-to-go-past-the-limit",
        ],
        ids=[
            "https",
            "http",
            "path",
            "no-space-indented",
            "upper-case",
            "mixed-case",
            "ftp",
            "after-cjk",
        ],
    )
    def test_lines_that_cannot_be_wrapped_are_not_counted(self, line):
        assert len(line) > 72
        assert self._validate(f"feat: x\n\n{line}")[0] == ValidationResult.PASS

    def test_the_trailer_block_is_not_counted(self):
        trailer = "Co-authored-by: Someone With A Long Name <someone.with.a.long.name@example.com>"
        assert len(trailer) > 72
        message = f"feat: x\n\nWhy.\n\nSigned-off-by: T <t@e.com>\n{trailer}\n"
        assert self._validate(message)[0] == ValidationResult.PASS

    def test_a_folded_trailer_value_stays_in_the_trailer_block(self):
        """git lets a trailer value continue on an indented line."""
        long = "Co-authored-by: Someone With A Long Name <someone.with.a.long.name@example.com>"
        message = f"feat: x\n\nWhy.\n\nFixes: #12\n  and the follow-up in #13\n{long}"
        assert self._validate(message)[0] == ValidationResult.PASS

    def test_an_indented_paragraph_is_not_a_trailer_block(self):
        message = f"feat: x\n\nWhy.\n\n  {self.LONG}\n  and more"
        assert self._validate(message)[0] == ValidationResult.FAIL

    @pytest.mark.parametrize("rev", [None, "abc123"])
    def test_an_existing_commit_is_read_with_its_line_breaks(self, mocker, rev):
        """%s would join a line right under the subject into the subject."""
        info = mocker.patch(
            "commit_check.engine.get_commit_info",
            side_effect=lambda fmt, sha="HEAD": {
                "B": f"feat: x\n{self.LONG}\n",
                "an": "Jane Doe",
            }[fmt],
        )
        mocker.patch("commit_check.engine.has_commits", return_value=True)
        validator = BodyLineLengthValidator(
            ValidationRule(check="body_max_line_length", value=72)
        )
        validator._suppress_output = True
        assert validator.validate(ValidationContext(rev=rev)) == ValidationResult.FAIL
        assert info.call_args_list[0].args[0] == "B"

    def test_a_long_line_in_a_paragraph_that_is_not_all_trailers_counts(self):
        message = f"feat: x\n\nFixes: #12\n{self.LONG}"
        assert self._validate(message)[0] == ValidationResult.FAIL

    def test_trailers_right_under_the_subject_are_body_text(self):
        """With no blank line, git reads no trailer block, and neither does this."""
        trailer = "Co-authored-by: Someone With A Long Name <someone.with.a.long.name@example.com>"
        assert self._validate(f"feat: x\n{trailer}")[0] == ValidationResult.FAIL

    def test_merge_commits_are_skipped(self):
        message = f"Merge branch 'main' into feature\n\n{self.LONG}"
        assert self._validate(message)[0] == ValidationResult.SKIP

    def test_an_empty_message_passes(self):
        assert self._validate("")[0] == ValidationResult.PASS

    @pytest.mark.parametrize("bot", ["dependabot[bot]", "renovate[bot]"])
    def test_dependency_bots_are_skipped(self, bot, monkeypatch):
        """The bot copies the release notes into the body."""
        monkeypatch.setenv("GIT_AUTHOR_NAME", bot)
        result, validator = self._validate(f"chore(deps): bump x\n\n{self.LONG}")
        assert result == ValidationResult.SKIP
        assert validator._skip_reason == f"{bot} writes the body from the release notes"

    def test_a_person_is_not_skipped(self, monkeypatch):
        monkeypatch.setenv("GIT_AUTHOR_NAME", "Jane Doe")
        result, _ = self._validate(f"chore(deps): bump x\n\n{self.LONG}")
        assert result == ValidationResult.FAIL

    def test_ignored_authors_skip_it(self):
        result, _ = self._validate(
            f"feat: x\n\n{self.LONG}\n\nCo-authored-by: Bot <bot@example.com>",
            config={"commit": {"ignore_authors": ["Bot"]}},
        )
        assert result == ValidationResult.SKIP

    def test_long_body_lines_numbers_point_into_the_message(self):
        message = f"feat: x\n\nshort\n{self.LONG}\n\nhttps://example.com/{'x' * 80}"
        assert long_body_lines(message, 72) == [3]

    def test_the_rule_is_off_by_default(self):
        rules = RuleBuilder(get_default_config()).build_all_rules()
        assert "body_max_line_length" not in {rule.check for rule in rules}

    def test_the_engine_quotes_the_message_and_marks_the_long_line(self, capsys):
        config = get_default_config()
        config["commit"]["body_max_line_length"] = 72
        rules = RuleBuilder(config).build_all_rules()
        message = f"feat: add login\n\nshort\n{self.LONG}"
        result = ValidationEngine(rules).validate_all(
            ValidationContext(stdin_text=message, no_banner=True)
        )
        assert result == ValidationResult.FAIL
        out = capsys.readouterr().out
        assert f"\u2502 {self.LONG}" in out or f"| {self.LONG}" in out
        assert "CC018" in out
        # The quote shows the whole message, so the block does not repeat it.
        assert out.count(self.LONG) == 1

    def test_a_subject_rule_and_this_one_share_one_quote(self, capsys):
        config = get_default_config()
        config["commit"]["body_max_line_length"] = 72
        rules = RuleBuilder(config).build_all_rules()
        message = f"bad subject\n\n{self.LONG}"
        ValidationEngine(rules).validate_all(
            ValidationContext(stdin_text=message, no_banner=True)
        )
        out = capsys.readouterr().out
        assert "CC001" in out
        assert "CC018" in out
        assert out.count(self.LONG) == 1


class TestRequireAiDisclosure:
    """``ai_attribution = "require"``: every commit says whether a tool helped."""

    @staticmethod
    def _validate(message, *, required=True, **context):
        rule = ValidationRule(
            check="ai_disclosure",
            value="require" if required else "disclose",
            allowed=["Assisted-by", "Generated-by"],
            required=required,
        )
        validator = AiAttributionValidator(rule)
        validator._suppress_output = True
        result = validator.validate(ValidationContext(stdin_text=message, **context))
        return result, validator

    def test_a_silent_commit_fails(self):
        result, validator = self._validate("feat: add flag")
        assert result == ValidationResult.FAIL
        assert validator._last_failure["error"] == (
            "No AI disclosure: every commit must say whether an AI tool "
            "helped, with Assisted-by or Generated-by"
        )
        assert validator._last_failure["suggest"] == (
            'Add "Assisted-by: <tool>", or "Assisted-by: none" when no AI tool '
            'helped (set by ai_attribution = "require" in the [commit] config)'
        )

    def test_an_empty_message_still_owes_a_disclosure(self):
        result, _ = self._validate("   ")
        assert result == ValidationResult.FAIL

    def test_an_empty_message_passes_when_not_required(self):
        result, _ = self._validate("", required=False)
        assert result == ValidationResult.PASS

    def test_a_lookalike_fixup_subject_is_still_asked(self):
        result, _ = self._validate("fixup!! feat: add flag")
        assert result == ValidationResult.FAIL

    def test_the_advice_names_a_trailer_that_can_say_none(self):
        rule = ValidationRule(
            check="ai_disclosure",
            value="disclose",
            allowed=["Co-authored-by", "Assisted-by"],
            required=True,
        )
        validator = AiAttributionValidator(rule)
        validator._suppress_output = True
        result = validator.validate(ValidationContext(stdin_text="feat: add flag"))
        assert result == ValidationResult.FAIL
        assert '"Assisted-by: none"' in validator._last_failure["suggest"]

    def test_a_silent_commit_passes_when_not_required(self):
        result, _ = self._validate("feat: add flag", required=False)
        assert result == ValidationResult.PASS

    @pytest.mark.parametrize(
        "trailer",
        ["Assisted-by: none", "Assisted-by: None", "Generated-by: Rovo Dev"],
    )
    def test_a_declared_commit_passes(self, trailer):
        result, _ = self._validate(f"feat: add flag\n\n{trailer}")
        assert result == ValidationResult.PASS

    @pytest.mark.parametrize(
        "message",
        [
            "Merge branch 'main' into feat/flag",
            'Revert "feat: add flag"\n\nThis reverts commit abc1234.',
            "fixup! feat: add flag",
        ],
    )
    def test_a_commit_git_wrote_is_not_asked(self, message):
        result, _ = self._validate(message)
        assert result == ValidationResult.PASS

    def test_a_pull_request_title_is_not_asked(self):
        result, _ = self._validate("feat: add flag", not_a_commit=True)
        assert result == ValidationResult.PASS

    def test_none_beside_a_tool_fails_and_drops_none(self):
        result, validator = self._validate(
            "feat: add flag\n\nAssisted-by: none\n"
            "Co-authored-by: Claude <noreply@anthropic.com>"
        )
        assert result == ValidationResult.FAIL
        assert validator._last_failure["error"] == (
            "Assisted-by: none, but the commit shows AI assistance "
            "— detected: Claude Code"
        )
        assert validator._last_failure["fix"] == "feat: add flag\n\nAssisted-by: Claude"

    def test_none_beside_a_named_tool_fails(self):
        result, validator = self._validate(
            "feat: add flag\n\nAssisted-by: none\nGenerated-by: Claude Code"
        )
        assert result == ValidationResult.FAIL
        assert validator._last_failure["error"] == (
            "The commit says no AI tool helped and also names one: "
            "Generated-by: Claude Code"
        )
        assert validator._last_failure["suggest"] == (
            "Keep the tool's line and remove Assisted-by: none"
        )
