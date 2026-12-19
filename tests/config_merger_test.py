"""Tests for config_merger module."""

import argparse
import os

import pytest

from commit_check import DEFAULT_TEST_PATTERNS
from commit_check.config import ConfigError
from commit_check.config_merger import (
    ConfigMerger,
    deep_merge,
    get_default_config,
    parse_bool,
    parse_int,
    parse_list,
    unknown_setting_warnings,
)


class TestParseBool:
    """Tests for parse_bool function."""

    def test_parse_bool_from_bool(self):
        assert parse_bool(True) is True
        assert parse_bool(False) is False

    def test_parse_bool_from_int(self):
        assert parse_bool(1) is True
        assert parse_bool(0) is False

    def test_parse_bool_from_string_true_variants(self):
        for value in ["true", "True", "TRUE", "yes", "YES", "y", "Y", "t", "T", "1"]:
            assert parse_bool(value) is True, f"Failed for '{value}'"

    def test_parse_bool_from_string_false_variants(self):
        for value in ["false", "False", "FALSE", "no", "NO", "n", "N", "f", "F", "0"]:
            assert parse_bool(value) is False, f"Failed for '{value}'"

    def test_parse_bool_invalid_string(self):
        with pytest.raises(ValueError, match="Cannot parse"):
            parse_bool("invalid")

    def test_parse_bool_invalid_type(self):
        with pytest.raises(TypeError, match="Cannot convert"):
            parse_bool([])


class TestParseList:
    """Tests for parse_list function."""

    def test_parse_list_from_list(self):
        assert parse_list(["a", "b", "c"]) == ["a", "b", "c"]

    def test_parse_list_from_comma_separated(self):
        assert parse_list("a,b,c") == ["a", "b", "c"]

    def test_parse_list_from_comma_separated_with_spaces(self):
        assert parse_list("a, b , c") == ["a", "b", "c"]

    def test_parse_list_empty_string(self):
        assert parse_list("") == []

    def test_parse_list_single_item(self):
        assert parse_list("single") == ["single"]

    def test_parse_list_invalid_type(self):
        with pytest.raises(TypeError, match="Cannot convert"):
            parse_list(123)


class TestParseInt:
    """Tests for parse_int function."""

    def test_parse_int_from_int(self):
        assert parse_int(42) == 42

    def test_parse_int_from_string(self):
        assert parse_int("42") == 42
        assert parse_int(" 42 ") == 42

    def test_parse_int_invalid_string(self):
        with pytest.raises(ValueError, match="Cannot parse"):
            parse_int("invalid")

    def test_parse_int_invalid_type(self):
        with pytest.raises(TypeError, match="Cannot convert"):
            parse_int([])


class TestGetDefaultConfig:
    """Tests for get_default_config function."""

    def test_returns_dict(self):
        config = get_default_config()
        assert isinstance(config, dict)

    def test_has_commit_section(self):
        config = get_default_config()
        assert "commit" in config
        assert isinstance(config["commit"], dict)

    def test_has_branch_section(self):
        config = get_default_config()
        assert "branch" in config
        assert isinstance(config["branch"], dict)

    def test_commit_defaults(self):
        config = get_default_config()
        commit = config["commit"]
        assert commit["conventional_commits"] is True
        assert commit["subject_max_length"] == 80
        assert commit["subject_min_length"] == 5
        assert isinstance(commit["allow_commit_types"], list)
        assert "feat" in commit["allow_commit_types"]

    def test_branch_defaults(self):
        config = get_default_config()
        branch = config["branch"]
        assert branch["conventional_branch"] is True
        assert branch["require_description_grammar"] is False
        assert isinstance(branch["allow_branch_types"], list)
        assert "feature" in branch["allow_branch_types"]


class TestDeepMerge:
    """Tests for deep_merge function."""

    def test_merge_simple_keys(self):
        base = {"a": 1, "b": 2}
        override = {"b": 3, "c": 4}
        deep_merge(base, override)
        assert base == {"a": 1, "b": 3, "c": 4}

    def test_merge_nested_dicts(self):
        base = {"section": {"key1": "value1", "key2": "value2"}}
        override = {"section": {"key2": "new_value2", "key3": "value3"}}
        deep_merge(base, override)
        assert base == {
            "section": {"key1": "value1", "key2": "new_value2", "key3": "value3"}
        }

    def test_override_with_non_dict(self):
        base = {"section": {"key": "value"}}
        override = {"section": "not_a_dict"}
        deep_merge(base, override)
        assert base == {"section": "not_a_dict"}

    def test_reexported_from_config(self):
        """config_merger keeps the historical import path working."""
        from commit_check import config

        assert deep_merge is config.deep_merge


class TestConfigMergerParseEnvVars:
    """Tests for ConfigMerger.parse_env_vars method."""

    def test_parse_boolean_env_var(self, monkeypatch):
        monkeypatch.setenv("CCHK_SUBJECT_IMPERATIVE", "true")
        config = ConfigMerger.parse_env_vars()
        assert config["commit"]["subject_imperative"] is True

    def test_parse_integer_env_var(self, monkeypatch):
        monkeypatch.setenv("CCHK_SUBJECT_MAX_LENGTH", "100")
        config = ConfigMerger.parse_env_vars()
        assert config["commit"]["subject_max_length"] == 100

    def test_parse_body_line_length_env_var(self, monkeypatch):
        monkeypatch.setenv("CCHK_BODY_MAX_LINE_LENGTH", "72")
        config = ConfigMerger.parse_env_vars()
        assert config["commit"]["body_max_line_length"] == 72

    def test_parse_list_env_var(self, monkeypatch):
        monkeypatch.setenv("CCHK_ALLOW_COMMIT_TYPES", "feat,fix,docs")
        config = ConfigMerger.parse_env_vars()
        assert config["commit"]["allow_commit_types"] == ["feat", "fix", "docs"]

    def test_parse_multiple_env_vars(self, monkeypatch):
        monkeypatch.setenv("CCHK_SUBJECT_IMPERATIVE", "false")
        monkeypatch.setenv("CCHK_SUBJECT_MAX_LENGTH", "72")
        monkeypatch.setenv("CCHK_ALLOW_MERGE_COMMITS", "false")
        config = ConfigMerger.parse_env_vars()
        assert config["commit"]["subject_imperative"] is False
        assert config["commit"]["subject_max_length"] == 72
        assert config["commit"]["allow_merge_commits"] is False

    def test_parse_branch_env_vars(self, monkeypatch):
        monkeypatch.setenv("CCHK_CONVENTIONAL_BRANCH", "false")
        monkeypatch.setenv("CCHK_REQUIRE_DESCRIPTION_GRAMMAR", "true")
        monkeypatch.setenv("CCHK_ALLOW_BRANCH_TYPES", "feature,bugfix")
        config = ConfigMerger.parse_env_vars()
        assert config["branch"]["conventional_branch"] is False
        assert config["branch"]["require_description_grammar"] is True
        assert config["branch"]["allow_branch_types"] == ["feature", "bugfix"]

    def test_parse_author_pattern_env_vars(self, monkeypatch):
        monkeypatch.setenv("CCHK_AUTHOR_NAME_PATTERN", r"^[A-Z][a-z]+ [A-Z][a-z]+$")
        monkeypatch.setenv("CCHK_AUTHOR_EMAIL_PATTERN", r"^.+@company\.com$")
        config = ConfigMerger.parse_env_vars()
        assert config["commit"]["author_name_pattern"] == r"^[A-Z][a-z]+ [A-Z][a-z]+$"
        assert config["commit"]["author_email_pattern"] == r"^.+@company\.com$"

    def test_invalid_env_var_is_a_config_error(self, monkeypatch):
        """The same value in the TOML file exits 2; skipping it here left the
        rule at its default without anyone noticing."""
        monkeypatch.setenv("CCHK_SUBJECT_MAX_LENGTH", "invalid")
        with pytest.raises(ConfigError) as excinfo:
            ConfigMerger.parse_env_vars()
        assert excinfo.value.setting == "CCHK_SUBJECT_MAX_LENGTH"
        assert str(excinfo.value) == (
            "CCHK_SUBJECT_MAX_LENGTH: Cannot parse 'invalid' as integer"
        )

    @pytest.mark.parametrize(
        "env_var", ["CCHK_SUBJECT_MAX_LENGTH", "CCHK_ALLOW_MERGE_COMMITS"]
    )
    def test_empty_number_or_boolean_counts_as_unset(self, monkeypatch, env_var):
        """A CI template that leaves a variable blank sets nothing."""
        monkeypatch.setenv(env_var, " ")
        assert ConfigMerger.parse_env_vars() == {}

    def test_unknown_env_var_is_reported(self, monkeypatch, capsys):
        """A misspelt variable names no setting, so its rule stays at the
        default: say so, as an unknown key in the TOML file is."""
        monkeypatch.setenv("CCHK_SUBJECT_MAX_LENGHT", "10")
        notices: list[dict[str, str]] = []
        assert ConfigMerger.parse_env_vars(notices) == {}
        message = (
            "unknown setting CCHK_SUBJECT_MAX_LENGHT is ignored; "
            "did you mean CCHK_SUBJECT_MAX_LENGTH?"
        )
        assert notices == [{"setting": "CCHK_SUBJECT_MAX_LENGHT", "message": message}]
        captured = capsys.readouterr()
        assert captured.err == f"⚠ {message}\n"
        assert captured.out == ""

    def test_no_env_vars_returns_empty_sections(self, monkeypatch):
        # Clear all CCHK_ environment variables
        for key in list(os.environ.keys()):
            if key.startswith("CCHK_"):
                monkeypatch.delenv(key, raising=False)

        config = ConfigMerger.parse_env_vars()
        # Should return empty dict or dict with empty sections
        assert not config or all(not v for v in config.values())

    def test_parse_message_pattern_env_var(self, monkeypatch):
        monkeypatch.setenv("CCHK_MESSAGE_PATTERN", r"^PROJ-\d+: .+")
        config = ConfigMerger.parse_env_vars()
        assert config["commit"]["message_pattern"] == r"^PROJ-\d+: .+"


class TestConfigMergerParseCliArgs:
    """Tests for ConfigMerger.parse_cli_args method."""

    def test_parse_boolean_cli_arg(self):
        args = argparse.Namespace(subject_imperative=True)
        config = ConfigMerger.parse_cli_args(args)
        assert config["commit"]["subject_imperative"] is True

    def test_parse_integer_cli_arg(self):
        args = argparse.Namespace(subject_max_length=100)
        config = ConfigMerger.parse_cli_args(args)
        assert config["commit"]["subject_max_length"] == 100

    def test_parse_body_line_length_cli_arg(self):
        args = argparse.Namespace(body_max_line_length=72)
        config = ConfigMerger.parse_cli_args(args)
        assert config["commit"]["body_max_line_length"] == 72

    def test_parse_list_cli_arg(self):
        args = argparse.Namespace(allow_commit_types=["feat", "fix", "docs"])
        config = ConfigMerger.parse_cli_args(args)
        assert config["commit"]["allow_commit_types"] == ["feat", "fix", "docs"]

    def test_parse_multiple_cli_args(self):
        args = argparse.Namespace(
            subject_imperative=False,
            subject_max_length=72,
            allow_merge_commits=False,
        )
        config = ConfigMerger.parse_cli_args(args)
        assert config["commit"]["subject_imperative"] is False
        assert config["commit"]["subject_max_length"] == 72
        assert config["commit"]["allow_merge_commits"] is False

    def test_none_values_are_not_included(self):
        args = argparse.Namespace(subject_imperative=None, subject_max_length=100)
        config = ConfigMerger.parse_cli_args(args)
        assert "subject_imperative" not in config.get("commit", {})
        assert config["commit"]["subject_max_length"] == 100

    def test_missing_attributes_are_ignored(self):
        args = argparse.Namespace()
        config = ConfigMerger.parse_cli_args(args)
        # Should not crash, should return empty sections
        assert not config or all(not v for v in config.values())

    def test_branch_cli_args(self):
        args = argparse.Namespace(
            conventional_branch=False,
            require_description_grammar=True,
            allow_branch_types=["feature", "bugfix"],
            require_rebase_target="main",
        )
        config = ConfigMerger.parse_cli_args(args)
        assert config["branch"]["conventional_branch"] is False
        assert config["branch"]["require_description_grammar"] is True
        assert config["branch"]["allow_branch_types"] == ["feature", "bugfix"]
        assert config["branch"]["require_rebase_target"] == "main"


class TestConfigMergerFromAllSources:
    """Tests for ConfigMerger.from_all_sources method."""

    def test_default_config_only(self, tmp_path):
        # No TOML file, no env vars, no CLI args
        args = argparse.Namespace()
        config = ConfigMerger.from_all_sources(args)

        # Should have default values
        assert config["commit"]["conventional_commits"] is True
        assert config["commit"]["subject_max_length"] == 80

    def test_toml_overrides_defaults(self, tmp_path, monkeypatch):
        # Create a TOML config file
        toml_file = tmp_path / "cchk.toml"
        toml_file.write_text("""
[commit]
subject_max_length = 100
subject_imperative = true
""")

        # Change to temp directory
        monkeypatch.chdir(tmp_path)

        args = argparse.Namespace()
        config = ConfigMerger.from_all_sources(args)

        assert config["commit"]["subject_max_length"] == 100
        assert config["commit"]["subject_imperative"] is True
        # Defaults should still be present for other keys
        assert config["commit"]["conventional_commits"] is True

    def test_env_overrides_toml(self, tmp_path, monkeypatch):
        # Create a TOML config file
        toml_file = tmp_path / "cchk.toml"
        toml_file.write_text("""
[commit]
subject_max_length = 100
""")

        # Set env var
        monkeypatch.setenv("CCHK_SUBJECT_MAX_LENGTH", "120")
        monkeypatch.chdir(tmp_path)

        args = argparse.Namespace()
        config = ConfigMerger.from_all_sources(args)

        # Env var should override TOML
        assert config["commit"]["subject_max_length"] == 120

    def test_cli_overrides_env(self, tmp_path, monkeypatch):
        # Create a TOML config file
        toml_file = tmp_path / "cchk.toml"
        toml_file.write_text("""
[commit]
subject_max_length = 100
""")

        # Set env var
        monkeypatch.setenv("CCHK_SUBJECT_MAX_LENGTH", "120")
        monkeypatch.chdir(tmp_path)

        # Set CLI arg
        args = argparse.Namespace(subject_max_length=150)
        config = ConfigMerger.from_all_sources(args)

        # CLI should override both env and TOML
        assert config["commit"]["subject_max_length"] == 150

    def test_priority_chain_full(self, tmp_path, monkeypatch):
        """Test full priority chain: CLI > Env > TOML > Defaults"""
        # Create TOML config
        toml_file = tmp_path / "cchk.toml"
        toml_file.write_text("""
[commit]
subject_max_length = 100
subject_min_length = 10
subject_imperative = true
allow_merge_commits = false
""")

        # Set env vars (override some TOML values)
        monkeypatch.setenv("CCHK_SUBJECT_MAX_LENGTH", "120")
        monkeypatch.setenv("CCHK_SUBJECT_IMPERATIVE", "false")
        monkeypatch.chdir(tmp_path)

        # Set CLI args (override some env values)
        args = argparse.Namespace(
            subject_max_length=150,
            allow_merge_commits=True,
        )
        config = ConfigMerger.from_all_sources(args)

        # Verify priorities:
        assert config["commit"]["subject_max_length"] == 150  # CLI wins
        assert config["commit"]["subject_imperative"] is False  # Env wins (no CLI)
        assert config["commit"]["subject_min_length"] == 10  # TOML wins (no CLI or env)
        assert config["commit"]["allow_merge_commits"] is True  # CLI wins
        assert config["commit"]["conventional_commits"] is True  # Default wins

    def test_specific_config_path(self, tmp_path):
        # Create a custom config file
        custom_config = tmp_path / "custom.toml"
        custom_config.write_text("""
[commit]
subject_max_length = 200
""")

        args = argparse.Namespace()
        config = ConfigMerger.from_all_sources(args, str(custom_config))

        assert config["commit"]["subject_max_length"] == 200

    def test_missing_specific_config_raises_error(self, tmp_path):
        args = argparse.Namespace()
        with pytest.raises(FileNotFoundError):
            ConfigMerger.from_all_sources(args, str(tmp_path / "nonexistent.toml"))

    def test_a_found_config_that_vanishes_before_it_is_read_is_skipped(
        self, mocker, monkeypatch
    ):
        """Only a file the user named is an error when it cannot be opened."""
        for env_var in ConfigMerger.ENV_VAR_MAPPING:
            monkeypatch.delenv(env_var, raising=False)
        mocker.patch(
            "commit_check.config_merger.load_toml_config",
            side_effect=FileNotFoundError("cchk.toml"),
        )

        config = ConfigMerger.from_all_sources(argparse.Namespace())

        assert config == get_default_config()


class TestUnknownSettings:
    """A setting nothing reads is named, not ignored in silence."""

    def test_names_misspelt_keys_and_sections(self):
        config = {
            "commit": {"subject_max_lenght": 10, "require_body": True},
            "branches": {"conventional_branch": True},
            "pull_requset": {"check": "squash"},
            "warn": ["CC003"],
            "jira": {"required": True},
            "pull_request": {"check": "squash"},
        }
        assert unknown_setting_warnings(config) == [
            (
                "⚠ unknown setting [commit] subject_max_lenght is ignored; "
                "did you mean subject_max_length?"
            ),
            "⚠ unknown setting [branches] is ignored; did you mean branch?",
            "⚠ unknown setting [pull_requset] is ignored; did you mean pull_request?",
        ]

    def test_a_key_the_github_app_reads_is_not_unknown(self):
        assert unknown_setting_warnings({"commit": {"require_verified": True}}) == []
        assert unknown_setting_warnings({"branch": {"require_verified": True}}) == [
            "⚠ unknown setting [branch] require_verified is ignored"
        ]

    def test_a_known_section_that_is_not_a_table_names_no_keys(self):
        """There are no keys to read in a scalar section, so none is reported."""
        assert unknown_setting_warnings({"commit": "feat", "files": False}) == []
        assert unknown_setting_warnings({"pull_request": "squash"}) == []

    def test_the_pull_request_keys_something_reads_are_known(self):
        """The CLI reads ai_declaration_checkboxes and the description rules'
        keys; the App the other three."""
        section = {
            "check": "squash",
            "ai_label": "ai",
            "body_ai_attribution": "forbid",
            "ai_declaration_checkboxes": ["No AI tools were used"],
            "require_issue_reference": True,
            "issue_reference_pattern": r"PROJ-\d+",
            "description_min_length": 80,
            "max_changed_files": 100,
            "ai_max_changed_files": 30,
            "max_changed_lines": 800,
            "ai_max_changed_lines": 400,
        }
        assert unknown_setting_warnings({"pull_request": section}) == []

    def test_any_other_pull_request_key_is_unknown(self):
        """The singular form used to leave CC501 off without a word."""
        config = {
            "pull_request": {"ai_declaration_checkbox": ["No AI tools were used"]}
        }
        assert unknown_setting_warnings(config) == [
            (
                "⚠ unknown setting [pull_request] ai_declaration_checkbox is ignored; "
                "did you mean ai_declaration_checkboxes?"
            )
        ]

    def test_jira_and_warn_are_still_not_checked(self):
        assert unknown_setting_warnings({"jira": {"anything": 1}, "warn": []}) == []

    def test_the_run_collects_each_notice(self, tmp_path, monkeypatch, capsys):
        """from_all_sources prints each notice and, given a list, adds it there."""
        for env_var in ConfigMerger.ENV_VAR_MAPPING:
            monkeypatch.delenv(env_var, raising=False)
        monkeypatch.setenv("CCHK_ALLOW_MERGE_COMMIT", "false")
        (tmp_path / "cchk.toml").write_text(
            'inherit_from = "missing.toml"\n[commit]\nsubject_max_lenght = 10\n'
        )
        monkeypatch.chdir(tmp_path)
        notices: list[dict[str, str]] = []

        ConfigMerger.from_all_sources(argparse.Namespace(), notices=notices)

        assert [n["setting"] for n in notices] == [
            "inherit_from",
            "[commit] subject_max_lenght",
            "CCHK_ALLOW_MERGE_COMMIT",
        ]
        assert notices[2]["message"] == (
            "unknown setting CCHK_ALLOW_MERGE_COMMIT is ignored; "
            "did you mean CCHK_ALLOW_MERGE_COMMITS?"
        )
        err = capsys.readouterr().err.splitlines()
        assert err == [
            f"⊘ {notices[0]['message']}",
            f"⚠ {notices[1]['message']}",
            f"⚠ {notices[2]['message']}",
        ]

    def test_without_a_list_the_notices_are_printed_only(
        self, tmp_path, monkeypatch, capsys
    ):
        """The callers that pass no list see what they saw before."""
        (tmp_path / "cchk.toml").write_text("[commit]\nsubject_max_lenght = 10\n")
        monkeypatch.chdir(tmp_path)
        ConfigMerger.from_all_sources(argparse.Namespace())
        assert (
            "⚠ unknown setting [commit] subject_max_lenght" in capsys.readouterr().err
        )

    def test_the_run_warns_and_carries_on(self, tmp_path, monkeypatch, capsys):
        (tmp_path / "cchk.toml").write_text("[commit]\nsubject_max_lenght = 10\n")
        monkeypatch.chdir(tmp_path)
        config = ConfigMerger.from_all_sources(argparse.Namespace())
        assert config["commit"]["subject_max_length"] == 80
        assert "[commit] subject_max_lenght is ignored" in capsys.readouterr().err


class TestTagConfig:
    """Tests for the [tag] section across config sources."""

    @pytest.mark.benchmark
    def test_default_config_has_tag_regex(self):
        from commit_check import DEFAULT_TAG_REGEX
        from commit_check.config_merger import get_default_config

        config = get_default_config()
        assert config["tag"]["regex"] == DEFAULT_TAG_REGEX

    @pytest.mark.benchmark
    def test_env_var_tag_regex(self, monkeypatch):
        from commit_check.config_merger import ConfigMerger

        monkeypatch.setenv("CCHK_TAG_REGEX", r"^rel-\d+$")
        config = ConfigMerger.parse_env_vars()
        assert config["tag"]["regex"] == r"^rel-\d+$"


class TestFilesConfig:
    """Tests for the [files] section across config sources."""

    @pytest.mark.benchmark
    def test_default_config_has_files_section_off(self):
        from commit_check.config_merger import get_default_config

        config = get_default_config()
        assert config["files"] == {
            "max_size": "",
            "prohibited_patterns": [],
            "max_path_length": 0,
            "allow_test_deletion": True,
            "ai_allow_test_deletion": True,
            "test_patterns": DEFAULT_TEST_PATTERNS,
            "allow_continue_on_error": True,
            "ai_allow_continue_on_error": True,
        }

    @pytest.mark.benchmark
    def test_env_vars_reach_files_section(self, monkeypatch):
        from commit_check.config_merger import ConfigMerger

        monkeypatch.setenv("CCHK_FILES_MAX_SIZE", "5MB")
        monkeypatch.setenv("CCHK_FILES_PROHIBITED_PATTERNS", "*.pem,.env")
        monkeypatch.setenv("CCHK_FILES_MAX_PATH_LENGTH", "200")
        monkeypatch.setenv("CCHK_FILES_ALLOW_TEST_DELETION", "false")
        monkeypatch.setenv("CCHK_FILES_AI_ALLOW_TEST_DELETION", "false")
        monkeypatch.setenv("CCHK_FILES_TEST_PATTERNS", "e2e/*,*.cy.ts")
        monkeypatch.setenv("CCHK_FILES_ALLOW_CONTINUE_ON_ERROR", "true")
        monkeypatch.setenv("CCHK_FILES_AI_ALLOW_CONTINUE_ON_ERROR", "false")
        config = ConfigMerger.parse_env_vars()
        assert config["files"] == {
            "max_size": "5MB",
            "prohibited_patterns": ["*.pem", ".env"],
            "max_path_length": 200,
            "allow_test_deletion": False,
            "ai_allow_test_deletion": False,
            "test_patterns": ["e2e/*", "*.cy.ts"],
            "allow_continue_on_error": True,
            "ai_allow_continue_on_error": False,
        }
