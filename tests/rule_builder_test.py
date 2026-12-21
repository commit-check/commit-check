"""Tests for commit_check.rule_builder module."""

import re

import pytest

from commit_check import DEFAULT_ISSUE_REFERENCE_PATTERN
from commit_check.config import ConfigError
from commit_check.rule_builder import RuleBuilder, ValidationRule
from commit_check.rules_catalog import RuleCatalogEntry

# String constants used across tests
BAD_FORMAT_ERROR = "Bad format"


class TestValidationRule:
    @pytest.mark.benchmark
    def test_validation_rule_to_dict_with_ignored(self):
        """Test ValidationRule.to_dict() method with ignored field."""
        rule = ValidationRule(check="test_check", ignored=["ignored1", "ignored2"])

        result = rule.to_dict()
        assert result["ignored"] == ["ignored1", "ignored2"]


class TestRuleBuilder:
    @pytest.mark.benchmark
    def test_rule_builder_conventional_commits_disabled(self):
        """Test RuleBuilder when conventional_commits is disabled (line 115)."""
        config = {"commit": {"conventional_commits": False}}

        builder = RuleBuilder(config)
        catalog_entry = RuleCatalogEntry(
            check="message", regex="", error="", suggest=""
        )

        # This should return None when conventional_commits is False
        rule = builder._build_conventional_commit_rule(catalog_entry)
        assert rule is None

    @pytest.mark.benchmark
    def test_rule_builder_conventional_branch_disabled(self):
        """Test RuleBuilder when conventional_branch is disabled (line 133)."""
        config = {"branch": {"conventional_branch": False}}

        builder = RuleBuilder(config)
        catalog_entry = RuleCatalogEntry(check="branch", regex="", error="", suggest="")

        # This should return None when conventional_branch is False
        rule = builder._build_conventional_branch_rule(catalog_entry)
        assert rule is None

    @pytest.mark.benchmark
    def test_rule_builder_ignore_authors_list(self):
        """Test RuleBuilder with ignore_authors list."""
        config = {"commit": {"ignore_authors": ["spam@example.com", "bot@example.com"]}}

        builder = RuleBuilder(config)
        catalog_entry = RuleCatalogEntry(
            check="ignore_authors",
            regex="",
            error="Author ignored",
            suggest="Use different author",
        )

        # This should create a rule with ignored authors
        rule = builder._build_author_list_rule(catalog_entry, "ignore_authors")
        assert rule is not None
        assert rule.check == "ignore_authors"
        assert rule.ignored == ["spam@example.com", "bot@example.com"]

    @pytest.mark.benchmark
    def test_rule_builder_invalid_author_list_type(self):
        """An ignore_authors that is neither a list nor a string is refused."""
        for section in ("commit", "branch"):
            with pytest.raises(ConfigError, match=rf"\[{section}\] ignore_authors"):
                RuleBuilder({section: {"ignore_authors": 42}})

    def test_ignore_authors_string_is_split_on_commas(self):
        """A string used to be a substring match: "Test User 2" ignored "Test User"."""
        config = {
            "commit": {"ignore_authors": "renovate[bot], Test User 2"},
            "branch": {"ignore_authors": "dependabot[bot]"},
        }
        builder = RuleBuilder(config)
        assert config["commit"]["ignore_authors"] == ["renovate[bot]", "Test User 2"]
        assert config["branch"]["ignore_authors"] == ["dependabot[bot]"]
        catalog_entry = RuleCatalogEntry(
            check="ignore_authors", regex="", error="", suggest=""
        )
        rule = builder._build_author_list_rule(catalog_entry, "ignore_authors")
        assert rule.ignored == ["renovate[bot]", "Test User 2"]

    def test_author_list_rule_is_built_for_ignore_authors_only(self):
        """A list under any other key builds no author rule."""
        builder = RuleBuilder({"commit": {"allow_authors": ["Ada Lovelace"]}})
        catalog_entry = RuleCatalogEntry(check="allow_authors")

        assert builder._build_author_list_rule(catalog_entry, "allow_authors") is None

    @pytest.mark.benchmark
    def test_rule_builder_length_rule_with_format(self):
        """Test RuleBuilder length rule with formatted error message (lines 154-160)."""
        config = {"commit": {"max_length": 50}}

        builder = RuleBuilder(config)
        catalog_entry = RuleCatalogEntry(
            check="max_length",
            regex="",
            error="Message too long: max {max_len} characters",
            suggest="Keep message short",
        )

        # This should create a rule with formatted error
        rule = builder._build_length_rule(catalog_entry, "max_length")
        assert rule is not None
        assert rule.check == "max_length"
        assert rule.error == "Message too long: max 50 characters"
        assert rule.suggest == "Keep message short"
        assert rule.value == 50

    @pytest.mark.benchmark
    def test_rule_builder_merge_base_rule_valid_target(self):
        """Test RuleBuilder merge base rule with valid target (line 193)."""
        config = {"branch": {"require_rebase_target": "main"}}

        builder = RuleBuilder(config)
        catalog_entry = RuleCatalogEntry(
            check="require_rebase_target",
            regex="",
            error="Branch must be rebased on target",
            suggest="Rebase on target branch",
        )

        # This should create a rule with regex target
        rule = builder._build_merge_base_rule(catalog_entry)
        assert rule is not None
        assert rule.check == "require_rebase_target"
        assert rule.regex == "main"
        assert rule.error == "Branch must be rebased on target"
        assert rule.suggest == "Rebase on target branch"

    @pytest.mark.benchmark
    def test_rule_builder_boolean_rule_enabled(self):
        """Test RuleBuilder boolean rule when enabled (line 236)."""
        config = {"commit": {"require_signed_off_by": True}}

        builder = RuleBuilder(config)
        catalog_entry = RuleCatalogEntry(
            check="require_signed_off_by",
            regex="^Signed-off-by:",
            error="Missing signoff",
            suggest="Add Signed-off-by line",
        )

        # This should create a rule when boolean is True
        rule = builder._build_boolean_rule(catalog_entry, builder.commit_config)
        assert rule is not None
        assert rule.check == "require_signed_off_by"
        assert rule.regex == "^Signed-off-by:"
        assert rule.error == "Missing signoff"
        assert rule.suggest == "Add Signed-off-by line"
        assert rule.value is True

    @pytest.mark.benchmark
    def test_rule_builder_boolean_rule_subject_disabled(self):
        """Test RuleBuilder boolean rule for subject checks when disabled (line 232)."""
        config = {"commit": {"subject_capitalized": False}}

        builder = RuleBuilder(config)
        catalog_entry = RuleCatalogEntry(
            check="subject_capitalized",
            regex="^[A-Z]",
            error="Subject must be capitalized",
            suggest="Capitalize first letter",
        )

        # This should return None when subject_capitalized is False (line 232)
        rule = builder._build_boolean_rule(catalog_entry, builder.commit_config)
        assert rule is None

    @pytest.mark.benchmark
    def test_rule_builder_allow_branch_names_default(self):
        """Test RuleBuilder with default branch names (no allow_branch_names configured)."""
        config = {"branch": {"conventional_branch": True}}

        builder = RuleBuilder(config)
        catalog_entry = RuleCatalogEntry(check="branch", regex="", error="", suggest="")

        rule = builder._build_conventional_branch_rule(catalog_entry)
        assert rule is not None
        # Should include default branch names: master, main, develop, HEAD, PR-*,
        # and the merge queue's gh-readonly-queue/*.
        # (Whether they match is TestBranchRegexIsAnchored's job; this
        # benchmark measures the builder, not the regex engine.)
        assert (
            "^(?:master|main|develop|HEAD|PR-.+|gh-readonly-queue/.+|release-please--branches--.+|changeset-release/.+|pre-commit-ci-update-config|create-pull-request/.+)$"
            in rule.regex
        )

    @pytest.mark.benchmark
    def test_rule_builder_allow_branch_names_custom(self):
        """Test RuleBuilder with custom branch names (allow_branch_names configured)."""
        config = {
            "branch": {
                "conventional_branch": True,
                "allow_branch_names": ["staging", "production"],
            }
        }

        builder = RuleBuilder(config)
        catalog_entry = RuleCatalogEntry(check="branch", regex="", error="", suggest="")

        rule = builder._build_conventional_branch_rule(catalog_entry)
        assert rule is not None
        # Should include both default and custom branch names
        assert (
            "^(?:master|main|develop|HEAD|PR-.+|gh-readonly-queue/.+|release-please--branches--.+|changeset-release/.+|pre-commit-ci-update-config|create-pull-request/.+"
            "|staging|production)$" in rule.regex
        )

    @pytest.mark.benchmark
    def test_rule_builder_allow_branch_names_empty_list(self):
        """Test RuleBuilder with empty allow_branch_names list."""
        config = {"branch": {"conventional_branch": True, "allow_branch_names": []}}

        builder = RuleBuilder(config)
        catalog_entry = RuleCatalogEntry(check="branch", regex="", error="", suggest="")

        rule = builder._build_conventional_branch_rule(catalog_entry)
        assert rule is not None
        # Should only include default branch names
        assert (
            "^(?:master|main|develop|HEAD|PR-.+|gh-readonly-queue/.+|release-please--branches--.+|changeset-release/.+|pre-commit-ci-update-config|create-pull-request/.+)$"
            in rule.regex
        )
        assert "staging" not in rule.regex

    @pytest.mark.benchmark
    def test_ai_agent_and_bot_branch_types_in_default(self):
        """AI agent and bot prefixes are valid by default."""
        import re

        from commit_check import DEFAULT_BRANCH_TYPES

        assert "ai" in DEFAULT_BRANCH_TYPES
        assert "claude" in DEFAULT_BRANCH_TYPES
        assert "codex" in DEFAULT_BRANCH_TYPES
        assert "copilot" in DEFAULT_BRANCH_TYPES
        assert "cursor" in DEFAULT_BRANCH_TYPES
        assert "agents" in DEFAULT_BRANCH_TYPES
        assert "dependabot" in DEFAULT_BRANCH_TYPES
        assert "renovate" in DEFAULT_BRANCH_TYPES
        assert "build" in DEFAULT_BRANCH_TYPES
        assert "ci" in DEFAULT_BRANCH_TYPES
        assert "docs" in DEFAULT_BRANCH_TYPES
        assert "perf" in DEFAULT_BRANCH_TYPES
        assert "refactor" in DEFAULT_BRANCH_TYPES
        assert "style" in DEFAULT_BRANCH_TYPES
        assert "test" in DEFAULT_BRANCH_TYPES

        config = {"branch": {"conventional_branch": True}}
        builder = RuleBuilder(config)
        catalog_entry = RuleCatalogEntry(check="branch", regex="", error="", suggest="")
        rule = builder._build_conventional_branch_rule(catalog_entry)
        assert rule is not None

        valid_branches = [
            # Conventional branch types matching default commit types
            "build/update-ci-image",
            "ci/github-actions",
            "docs/update-readme",
            "perf/optimize-parser",
            "refactor/simplify-engine",
            "style/format-code",
            "test/add-api-tests",
            # AI agent branches
            "ai/refactor-auth-flow",
            "claude/stoic-hypatia-v65p1f",
            "claude/fix-login-bug",
            "codex/optimize-query",
            "copilot/add-login-page",
            "cursor/fix-header-bug",
            "agents/add-dark-mode-toggle",
            # Bot/automation branches
            "dependabot/go_modules/go-deps-c57c3fe1e0",
            "dependabot/npm_and_yarn/lodash-4.17.21",
            "dependabot/pip/certifi-2022.12.7",
            "renovate/lodash-5.x",
            "renovate/major-lodash-5.x",
        ]
        for branch in valid_branches:
            assert re.match(rule.regex, branch), f"Branch '{branch}' should be valid"

    @pytest.mark.benchmark
    def test_rule_builder_allow_branch_names_with_duplicates(self):
        """Test RuleBuilder with duplicate branch names in allow_branch_names."""
        config = {
            "branch": {
                "conventional_branch": True,
                "allow_branch_names": ["develop", "develop", "staging", "develop"],
            }
        }

        builder = RuleBuilder(config)
        allowed_names = builder._get_allowed_branch_names()
        # Should deduplicate while preserving order
        assert allowed_names == ["develop", "staging"]

    @pytest.mark.benchmark
    def test_message_pattern_takes_precedence(self):
        """When message_pattern is set, it replaces the auto-generated regex."""
        config = {
            "commit": {
                "conventional_commits": True,
                "message_pattern": r"^PROJ-\d+: .+",
            }
        }

        builder = RuleBuilder(config)
        catalog_entry = RuleCatalogEntry(
            check="message", regex="", error=BAD_FORMAT_ERROR, suggest="Use JIRA format"
        )

        rule = builder._build_conventional_commit_rule(catalog_entry)
        assert rule is not None
        assert rule.regex == r"^PROJ-\d+: .+"
        # The pattern is the one fact that fixes the message, so both lines
        # name it, and neither repeats the catalog's Conventional Commits text.
        assert rule.error == (
            r"The commit message does not match the required pattern: ^PROJ-\d+: .+"
        )
        assert rule.suggest == (
            r"Write the message so that it matches ^PROJ-\d+: .+ "
            "(set by message_pattern in the [commit] config)"
        )
        assert BAD_FORMAT_ERROR not in rule.error

    @pytest.mark.benchmark
    def test_message_pattern_rule_links_to_no_spec(self):
        """A custom pattern replaces Conventional Commits, so the failure must
        not hyperlink to conventionalcommits.org the way CC001 normally does."""
        custom = RuleBuilder(
            {"commit": {"message_pattern": r"^JIRA-\d+: .+"}}
        ).build_all_rules()
        rule = next(r for r in custom if r.check == "message")
        assert rule.rule_id == "CC001"
        assert rule.spec_name is None
        assert rule.spec_url is None
        assert "spec_name" not in rule.to_dict()
        assert "spec_url" not in rule.to_dict()

        conventional = RuleBuilder({}).build_all_rules()
        rule = next(r for r in conventional if r.check == "message")
        assert rule.to_dict()["spec_name"] == "Conventional Commits"
        assert rule.to_dict()["spec_url"] == "https://www.conventionalcommits.org"

    @pytest.mark.benchmark
    def test_message_pattern_overrides_conventional_commits(self):
        """message_pattern works even when conventional_commits is false."""
        config = {
            "commit": {
                "conventional_commits": False,
                "message_pattern": r"^\[ISSUE-\d+\] .+",
            }
        }

        builder = RuleBuilder(config)
        catalog_entry = RuleCatalogEntry(
            check="message",
            regex="",
            error=BAD_FORMAT_ERROR,
            suggest="Use correct format",
        )

        rule = builder._build_conventional_commit_rule(catalog_entry)
        assert rule is not None
        assert rule.regex == r"^\[ISSUE-\d+\] .+"

    @pytest.mark.benchmark
    def test_message_pattern_empty_falls_back(self):
        """When message_pattern is empty string, fall back to conventional commits."""
        config = {
            "commit": {
                "conventional_commits": True,
                "message_pattern": "",
                "allow_commit_types": ["feat", "fix"],
            }
        }

        builder = RuleBuilder(config)
        catalog_entry = RuleCatalogEntry(
            check="message", regex="", error=BAD_FORMAT_ERROR, suggest="..."
        )

        rule = builder._build_conventional_commit_rule(catalog_entry)
        assert rule is not None
        # Should use auto-generated regex, not empty string
        assert "feat" in rule.regex
        assert "fix" in rule.regex


class TestPushRuleBuilder:
    """Tests for push rule building."""

    @pytest.mark.benchmark
    def test_push_rule_not_built_when_force_push_allowed(self):
        """No rule is built when allow_force_push is True (default)."""
        config = {"push": {"allow_force_push": True}}
        builder = RuleBuilder(config)
        rules = builder.build_all_rules()
        push_rules = [r for r in rules if r.check == "no_force_push"]
        assert len(push_rules) == 0

    @pytest.mark.benchmark
    def test_push_rule_built_when_force_push_disabled(self):
        """A rule is built when allow_force_push is False."""
        config = {"push": {"allow_force_push": False}}
        builder = RuleBuilder(config)
        rules = builder.build_all_rules()
        push_rules = [r for r in rules if r.check == "no_force_push"]
        assert len(push_rules) == 1
        assert push_rules[0].error == "Force push is not allowed"
        assert push_rules[0].suggest is not None

    @pytest.mark.benchmark
    def test_push_rule_not_built_by_default(self):
        """No rule is built with empty config (default: allow force push)."""
        builder = RuleBuilder({})
        rules = builder.build_all_rules()
        push_rules = [r for r in rules if r.check == "no_force_push"]
        assert len(push_rules) == 0

    @pytest.mark.benchmark
    def test_push_rule_unknown_check_returns_none(self):
        """A push rule with an unrecognized check name returns None."""
        builder = RuleBuilder({})
        unknown_entry = RuleCatalogEntry(check="unknown_push_check")
        rule = builder._build_push_rule(unknown_entry)
        assert rule is None


class TestAiAttributionRuleBuilder:
    """Tests for AI attribution rule building."""

    @pytest.mark.benchmark
    def test_ai_attribution_ignore_returns_none(self):
        """ai_attribution='ignore' (default) returns None."""
        config = {"commit": {"ai_attribution": "ignore"}}
        builder = RuleBuilder(config)
        entry = RuleCatalogEntry(check="ai_attribution")
        rule = builder._build_ai_attribution_rule(entry)
        assert rule is None

    @pytest.mark.benchmark
    def test_ai_attribution_forbid_creates_rule(self):
        """ai_attribution='forbid' creates a validation rule."""
        config = {"commit": {"ai_attribution": "forbid"}}
        builder = RuleBuilder(config)
        entry = RuleCatalogEntry(check="ai_attribution")
        rule = builder._build_ai_attribution_rule(entry)
        assert rule is not None
        assert rule.check == "ai_attribution"
        assert rule.value == "forbid"

    @pytest.mark.benchmark
    def test_unknown_policy_is_a_config_error(self):
        """A policy that is none of the four is refused, not ignored.

        An unknown policy used to build no rule at all, so a config that read
        as enforcing enforced nothing.
        """
        config = {"commit": {"ai_attribution": "block"}}
        builder = RuleBuilder(config)
        entry = RuleCatalogEntry(check="ai_attribution")
        with pytest.raises(ConfigError) as excinfo:
            builder._build_ai_attribution_rule(entry)
        assert "must be one of ignore, forbid, disclose, require" in str(excinfo.value)
        assert "'block'" in str(excinfo.value)
        # The setting has a flag and an env var, so the error names it and
        # not a file it may not have come from.
        assert excinfo.value.setting == "[commit] ai_attribution"

    @pytest.mark.benchmark
    def test_build_all_rules_forbid_includes_attribution(self):
        """forbid mode builds ai_attribution and ai_author, no disclose rules."""
        config = {"commit": {"ai_attribution": "forbid"}}
        builder = RuleBuilder(config)
        rules = builder.build_all_rules()
        ai_rules = {r.check: r for r in rules if r.check.startswith("ai_")}
        assert set(ai_rules) == {"ai_attribution", "ai_author"}
        assert ai_rules["ai_author"].rule_id == "CC017"
        assert ai_rules["ai_author"].value == "forbid"

    @pytest.mark.benchmark
    def test_build_all_rules_no_ai_by_default(self):
        """build_all_rules does not include AI rules by default."""
        builder = RuleBuilder({})
        rules = builder.build_all_rules()
        ai_rules = [r for r in rules if r.check.startswith("ai_")]
        assert len(ai_rules) == 0


def _ai_rules(commit_config):
    rules = RuleBuilder({"commit": commit_config}).build_all_rules()
    return {r.check: r for r in rules if r.check.startswith("ai_")}


class TestDiscloseRuleBuilder:
    """``disclose`` is three rules, each able to judge a message on its own."""

    def test_disclose_builds_its_conditions_and_not_forbid(self):
        rules = _ai_rules({"ai_attribution": "disclose"})
        checks = ("ai_disclosure", "ai_co_author", "ai_signoff", "ai_author")
        assert set(rules) == set(checks)
        assert [rules[c].rule_id for c in checks] == [
            "CC014",
            "CC015",
            "CC016",
            "CC017",
        ]
        for rule in rules.values():
            assert rule.value == "disclose"
            assert rule.allowed == ["Assisted-by", "Generated-by"]
            assert rule.regex is None

    def test_the_catalog_text_names_the_first_accepted_trailer(self):
        rules = _ai_rules(
            {"ai_attribution": "disclose", "ai_disclosure_trailers": ["Generated-by"]}
        )
        assert rules["ai_disclosure"].suggest == (
            "Disclose the AI tool with a Generated-by: trailer"
        )
        assert "Generated-by:" in (rules["ai_co_author"].suggest or "")
        assert "{trailer}" not in (rules["ai_signoff"].suggest or "")

    def test_trailers_are_normalised_and_keep_their_first_spelling(self):
        rules = _ai_rules(
            {
                "ai_attribution": "disclose",
                "ai_disclosure_trailers": [
                    "Assisted-by:",
                    " assisted-by ",
                    "Co-authored-by",
                ],
            }
        )
        assert rules["ai_disclosure"].allowed == ["Assisted-by", "Co-authored-by"]
        # A comma-separated string, as a flag or a CCHK_* variable gives it.
        rules = _ai_rules(
            {
                "ai_attribution": "disclose",
                "ai_disclosure_trailers": "Assisted-by, Generated-by",
            }
        )
        assert rules["ai_disclosure"].allowed == ["Assisted-by", "Generated-by"]

    @pytest.mark.parametrize(
        "trailers, complaint",
        [
            ([], "at least one trailer"),
            ("", "at least one trailer"),
            ([1], "cannot use 1"),
            (123, "cannot use 123"),
            (True, "cannot use True"),
            ([False], "cannot use False"),
            (["Assisted by"], "cannot use 'Assisted by'"),
            (["Assisted-by: LLM"], "cannot use"),
            (["Signed-off-by"], "never Signed-off-by"),
            (["signed-off-by:"], "never Signed-off-by"),
        ],
    )
    def test_unusable_trailers_are_config_errors(self, trailers, complaint):
        with pytest.raises(ConfigError) as excinfo:
            _ai_rules(
                {"ai_attribution": "disclose", "ai_disclosure_trailers": trailers}
            )
        assert complaint in str(excinfo.value)
        assert excinfo.value.setting == "[commit] ai_disclosure_trailers"

    def test_the_pattern_is_carried_once_it_compiles(self):
        rules = _ai_rules(
            {"ai_attribution": "disclose", "ai_disclosure_pattern": r" ^\S+/\S+$ "}
        )
        assert rules["ai_disclosure"].regex == r"^\S+/\S+$"

    @pytest.mark.parametrize("pattern", [123, True, ["^x"], {"a": 1}])
    def test_a_non_string_pattern_is_refused_rather_than_ignored(self, pattern):
        """Reading it as "no pattern" would leave the rule unenforced."""
        with pytest.raises(ConfigError) as excinfo:
            _ai_rules({"ai_attribution": "disclose", "ai_disclosure_pattern": pattern})
        assert "[commit] ai_disclosure_pattern must be a regex string" in str(
            excinfo.value
        )
        assert excinfo.value.setting == "[commit] ai_disclosure_pattern"

    @pytest.mark.parametrize(
        "section, key, value",
        [
            ("branch", "allow_branch_names", ["release/["]),
            ("branch", "allow_branch_types", ["feature", "fix("]),
            ("commit", "allow_commit_types", ["feat", "fix("]),
        ],
    )
    def test_a_list_item_that_does_not_compile_names_its_setting(
        self, section, key, value
    ):
        """Each item goes into one combined regex; a broken one used to
        surface at the first match, unnamed and with exit code 1."""
        builder = RuleBuilder({section: {key: value}})
        with pytest.raises(ConfigError) as excinfo:
            builder.build_all_rules()
        assert excinfo.value.setting == f"[{section}] {key}"
        assert f"[{section}] {key} is not a valid regex" in str(excinfo.value)

    def test_a_pattern_that_does_not_compile_names_its_setting(self):
        with pytest.raises(ConfigError) as excinfo:
            _ai_rules(
                {"ai_attribution": "disclose", "ai_disclosure_pattern": "^(unclosed"}
            )
        assert "[commit] ai_disclosure_pattern is not a valid regex" in str(
            excinfo.value
        )
        assert excinfo.value.setting == "[commit] ai_disclosure_pattern"

    @pytest.mark.parametrize(
        "name, tool",
        [
            ("Copilot", "GitHub Copilot"),
            ("GitHub Copilot", "GitHub Copilot"),
            ("copilot[bot]", "GitHub Copilot"),
            ("copilot-swe-agent[bot]", "GitHub Copilot"),
            ("claude[bot]", "Claude Code"),
            ("devin-ai-integration[bot]", "Devin"),
            ("chatgpt-codex-connector[bot]", "OpenAI Codex"),
            # Known by its address alone, as its name is a common word.
            ("Warp", "Warp"),
            ("continue", "Continue"),
        ],
    )
    def test_an_allowed_ai_author_stands_for_its_tool(self, name, tool):
        rules = _ai_rules({"ai_attribution": "disclose", "allow_ai_authors": [name]})
        assert rules["ai_author"].ignored == [tool]

    @pytest.mark.parametrize(
        "name",
        ["dependabot", "not Copilot", "Claude Copilot", "Claude/Copilot", "gpt-5", ""],
    )
    def test_an_allowed_ai_author_nobody_knows_is_refused(self, name):
        with pytest.raises(ConfigError) as excinfo:
            _ai_rules({"ai_attribution": "require", "allow_ai_authors": [name]})
        assert excinfo.value.setting == "[commit] allow_ai_authors"
        assert f"{name!r} names no AI tool commit-check knows" in str(excinfo.value)
        assert "GitHub Copilot" in str(excinfo.value)

    def test_the_disclosure_settings_are_inert_under_the_other_policies(self):
        """A setting the policy never reads is not validated."""
        for policy in ("ignore", "forbid"):
            _ai_rules(
                {
                    "ai_attribution": policy,
                    "ai_disclosure_trailers": [],
                    "ai_disclosure_pattern": "^(unclosed",
                }
            )

    def test_warn_can_demote_one_condition(self):
        rules = RuleBuilder(
            {"warn": ["CC015"], "commit": {"ai_attribution": "disclose"}}
        ).build_all_rules()
        by_check = {r.check: r.severity for r in rules if r.check.startswith("ai_")}
        assert by_check == {
            "ai_disclosure": "error",
            "ai_co_author": "warn",
            "ai_signoff": "error",
            "ai_author": "error",
        }


class TestLengthRuleMessages:
    """The configured limit reaches both the error and the advice.

    The suggestion used to name no length at all — "Provide a meaningful
    subject (>= configured min)" sat directly under an error that had already
    said "at least 5 characters", so the advice was vaguer than the complaint
    above it.
    """

    @pytest.mark.benchmark
    def test_min_length_names_the_limit(self):
        rules = RuleBuilder({"commit": {"subject_min_length": 12}}).build_all_rules()
        rule = next(r for r in rules if r.check == "subject_min_length")
        assert rule.error == "Subject must be at least 12 characters"
        assert rule.suggest == "Write a subject of at least 12 characters"

    @pytest.mark.benchmark
    def test_max_length_names_the_limit(self):
        rules = RuleBuilder({"commit": {"subject_max_length": 72}}).build_all_rules()
        rule = next(r for r in rules if r.check == "subject_max_length")
        assert rule.error == "Subject must be at most 72 characters"
        assert rule.suggest == "Shorten the subject to 72 characters or fewer"

    @pytest.mark.benchmark
    @pytest.mark.parametrize("check", ["subject_min_length", "subject_max_length"])
    def test_no_placeholder_survives_into_output(self, check):
        """A missed substitution would print a literal brace to the user."""
        rules = RuleBuilder({"commit": {check: 40}}).build_all_rules()
        rule = next(r for r in rules if r.check == check)
        assert "{" not in (rule.error or "")
        assert "{" not in (rule.suggest or "")
        assert "40" in (rule.suggest or "")


class TestTagRules:
    @pytest.mark.benchmark
    def test_tag_rule_built_with_default_regex(self):
        """With no [tag] config the rule carries the SemVer default."""
        from commit_check import DEFAULT_TAG_REGEX

        builder = RuleBuilder({})
        rules = builder.build_all_rules()
        tag_rules = [r for r in rules if r.check == "tag"]
        assert len(tag_rules) == 1
        assert tag_rules[0].regex == DEFAULT_TAG_REGEX
        assert tag_rules[0].rule_id == "CC401"
        assert tag_rules[0].docs_url == "https://commit-check.com/rules/#cc401"

    @pytest.mark.benchmark
    def test_tag_rule_custom_regex(self):
        """A [tag] regex in config replaces the default."""
        builder = RuleBuilder({"tag": {"regex": r"^rel-\d+$"}})
        rules = builder.build_all_rules()
        tag_rule = next(r for r in rules if r.check == "tag")
        assert tag_rule.regex == r"^rel-\d+$"

    @pytest.mark.benchmark
    def test_tag_rule_empty_regex_disables_pattern(self):
        """An empty regex deliberately disables the pattern match."""
        builder = RuleBuilder({"tag": {"regex": ""}})
        rules = builder.build_all_rules()
        tag_rule = next(r for r in rules if r.check == "tag")
        assert tag_rule.regex is None

    @pytest.mark.benchmark
    def test_default_tag_regex_accepts_semver_forms(self):
        """The default accepts v-prefixed and bare SemVer, with suffixes."""
        import re

        from commit_check import DEFAULT_TAG_REGEX

        for good in [
            "v1.2.3",
            "1.2.3",
            "v0.1.0",
            "v1.2.3-rc.1",
            "v1.2.3-0",
            "v1.2.3+build.5",
            "v10.20.30-beta.2+exp.sha.5114f85",
        ]:
            assert re.match(DEFAULT_TAG_REGEX, good), good
        # Leading zeroes in version-core numbers and numeric pre-release
        # identifiers are forbidden by SemVer.
        for bad in [
            "release",
            "v1.2",
            "v1.2.3-",
            "v1.2.3+",
            "va.b.c",
            "v1.2.3 ",
            "v01.2.3",
            "v1.02.3",
            "v1.2.3-01",
        ]:
            assert not re.match(DEFAULT_TAG_REGEX, bad), bad

    @pytest.mark.benchmark
    def test_tag_rule_non_mapping_section_falls_back(self):
        """A malformed non-table [tag] value falls back to defaults."""
        from commit_check import DEFAULT_TAG_REGEX

        builder = RuleBuilder({"tag": "not-a-table"})
        tag_rule = next(r for r in builder.build_all_rules() if r.check == "tag")
        assert tag_rule.regex == DEFAULT_TAG_REGEX

    @pytest.mark.benchmark
    def test_tag_rule_non_string_regex_falls_back(self):
        """A non-string regex value falls back to the default pattern."""
        from commit_check import DEFAULT_TAG_REGEX

        builder = RuleBuilder({"tag": {"regex": 123}})
        tag_rule = next(r for r in builder.build_all_rules() if r.check == "tag")
        assert tag_rule.regex == DEFAULT_TAG_REGEX

    @pytest.mark.benchmark
    def test_only_the_tag_check_reads_the_tag_section(self, monkeypatch):
        """A tag catalog entry with another check gets no tag rule built.

        The [tag] regex belongs to the ``tag`` check alone; a second entry
        added to the catalog must not pick it up by accident.
        """
        from commit_check import rule_builder

        monkeypatch.setattr(
            rule_builder,
            "TAG_RULES",
            [
                *rule_builder.TAG_RULES,
                RuleCatalogEntry(check="tag_signed", error="", suggest=""),
            ],
        )
        builder = RuleBuilder({"tag": {"regex": r"^rel-\d+$"}})
        rules = builder._build_tag_rules()
        assert [(r.check, r.regex) for r in rules] == [("tag", r"^rel-\d+$")]


class TestFilesRules:
    @pytest.mark.benchmark
    def test_unusable_max_size_is_reported(self, capsys):
        """A rejected value must not disable its rule in silence.

        The "nothing configured" hint only fires when no file rule builds at
        all, so a bad max_size alongside a good pattern list would otherwise
        leave the size cap absent without a word.
        """
        builder = RuleBuilder(
            {"files": {"max_size": "5M", "prohibited_patterns": ["*.pem"]}}
        )
        rules = builder.build_all_rules()
        checks = [rule.check for rule in rules]
        assert "file_size" not in checks
        assert "file_pattern" in checks
        err = capsys.readouterr().err
        assert "max_size" in err
        assert "5M" in err
        assert "CC302" in err

    @pytest.mark.benchmark
    def test_non_table_files_section_is_reported(self, capsys):
        """A scalar [files] must not vanish into an empty section in silence."""
        rules = RuleBuilder({"files": "garbage"}).build_all_rules()
        assert not [
            r for r in rules if r.check in ("file_size", "file_pattern", "path_length")
        ]
        err = capsys.readouterr().err
        assert "must be a table" in err
        assert "garbage" in err

    def test_each_unusable_files_value_is_collected(self, capsys):
        """Given a list, each notice is added to it as well as printed."""
        notices: list[dict[str, str]] = []
        RuleBuilder(
            {"files": {"max_size": "5M", "max_path_length": -1}}, notices
        ).build_all_rules()
        assert notices == [
            {
                "setting": "[files] max_size",
                "message": "[files] max_size = '5M' is not usable; "
                "CC302 file-size is disabled",
            },
            {
                "setting": "[files] max_path_length",
                "message": "[files] max_path_length = -1 is not usable; "
                "CC304 path-length is disabled",
            },
        ]
        assert capsys.readouterr().err.splitlines() == [
            f"⊘ {n['message']}" for n in notices
        ]

    def test_a_non_table_files_section_is_collected(self, capsys):
        notices: list[dict[str, str]] = []
        RuleBuilder({"files": "garbage"}, notices).build_all_rules()
        assert notices == [
            {
                "setting": "[files]",
                "message": "[files] must be a table, got 'garbage'; "
                "the file rules are disabled",
            }
        ]

    def test_a_false_files_value_opts_out_quietly(self, capsys):
        """files = false reads as "no file rules", which needs no warning."""
        rules = RuleBuilder({"files": False}).build_all_rules()
        assert not [
            r for r in rules if r.check in ("file_size", "file_pattern", "path_length")
        ]
        assert capsys.readouterr().err == ""

    @pytest.mark.benchmark
    def test_unset_values_are_not_reported(self, capsys):
        """Silence is right for a section that simply does not opt in."""
        RuleBuilder({"files": {"max_size": "", "max_path_length": 0}}).build_all_rules()
        assert capsys.readouterr().err == ""

    @pytest.mark.benchmark
    def test_files_rules_off_by_default(self):
        """No [files] config, no file rules — all three are opt-in."""
        rules = RuleBuilder({}).build_all_rules()
        assert not [
            r for r in rules if r.check in ("file_size", "file_pattern", "path_length")
        ]

    @pytest.mark.benchmark
    def test_files_rules_built_from_config(self):
        builder = RuleBuilder(
            {
                "files": {
                    "max_size": "5MB",
                    "prohibited_patterns": ["*.pem", ".env"],
                    "max_path_length": 200,
                }
            }
        )
        rules = {r.check: r for r in builder.build_all_rules()}

        assert rules["file_size"].rule_id == "CC302"
        assert rules["file_size"].value == 5 * 1024**2
        assert "5 MB" in rules["file_size"].error
        assert rules["file_pattern"].rule_id == "CC303"
        assert rules["file_pattern"].value == ["*.pem", ".env"]
        assert rules["path_length"].rule_id == "CC304"
        assert rules["path_length"].value == 200
        assert "200" in rules["path_length"].error

    @pytest.mark.benchmark
    def test_files_rules_built_independently(self):
        """Each setting stands alone — configuring one enables only that one."""
        rules = RuleBuilder({"files": {"max_size": 1024}}).build_all_rules()
        checks = [
            r.check
            for r in rules
            if r.check in ("file_size", "file_pattern", "path_length")
        ]
        assert checks == ["file_size"]

    @pytest.mark.benchmark
    def test_files_rules_malformed_values_disable(self):
        """Unusable values disable a rule rather than failing every commit."""
        builder = RuleBuilder(
            {
                "files": {
                    "max_size": "not-a-size",
                    "prohibited_patterns": "not-a-list",
                    "max_path_length": True,
                }
            }
        )
        rules = builder.build_all_rules()
        assert not [
            r for r in rules if r.check in ("file_size", "file_pattern", "path_length")
        ]

    @pytest.mark.benchmark
    def test_files_non_mapping_section_disables(self):
        rules = RuleBuilder({"files": "garbage"}).build_all_rules()
        assert not [
            r for r in rules if r.check in ("file_size", "file_pattern", "path_length")
        ]


class TestWarnSeverity:
    """The top-level ``warn`` list demotes named rules to warnings."""

    def test_rules_are_errors_by_default(self):
        rules = RuleBuilder({"commit": {}, "branch": {}}).build_all_rules()
        assert rules
        assert all(r.severity == "error" for r in rules)

    def test_named_check_becomes_a_warning(self):
        rules = RuleBuilder({"warn": ["branch"], "branch": {}}).build_all_rules()
        by_check = {r.check: r for r in rules}
        assert by_check["branch"].severity == "warn"
        assert by_check["message"].severity == "error"

    def test_check_name_is_accepted_in_any_case(self):
        rules = RuleBuilder(
            {
                "warn": ["BRANCH", " Subject_Max_Length "],
                "commit": {"subject_max_length": 72},
            }
        ).build_all_rules()
        by_check = {r.check: r.severity for r in rules}
        assert by_check["branch"] == "warn"
        assert by_check["subject_max_length"] == "warn"

    def test_rule_id_is_accepted_in_any_case(self):
        rules = RuleBuilder(
            {"warn": ["cc201", "CC003"], "commit": {"subject_imperative": True}}
        ).build_all_rules()
        by_check = {r.check: r for r in rules}
        assert by_check["branch"].severity == "warn"
        assert by_check["subject_imperative"].severity == "warn"

    def test_none_means_no_warnings(self):
        # A config assembled in Python may carry an explicit None; TOML cannot.
        rules = RuleBuilder({"warn": None}).build_all_rules()
        assert rules
        assert all(r.severity == "error" for r in rules)

    def test_single_name_may_be_given_as_a_string(self):
        rules = RuleBuilder({"warn": "branch"}).build_all_rules()
        assert {r.check: r.severity for r in rules}["branch"] == "warn"

    def test_unknown_name_is_refused_with_the_known_rules(self):
        with pytest.raises(ValueError, match="unknown rule 'branchh'.*\\bbranch\\b"):
            RuleBuilder({"warn": ["branchh"]})

    def test_non_list_is_refused(self):
        with pytest.raises(ValueError, match="must be a list"):
            RuleBuilder({"warn": {"branch": True}})

    @pytest.mark.parametrize("value", [False, 0])
    def test_a_falsey_non_list_is_refused_not_taken_as_empty(self, value):
        """``warn = false`` reads like "switch warnings off" but is a type
        error; accepting it would hide the mistake."""
        with pytest.raises(ValueError, match="must be a list"):
            RuleBuilder({"warn": value})

    @pytest.mark.parametrize("value", [[], ""])
    def test_an_empty_list_or_string_means_no_warnings(self, value):
        rules = RuleBuilder({"warn": value}).build_all_rules()
        assert all(r.severity == "error" for r in rules)

    def test_to_dict_carries_severity(self):
        assert ValidationRule(check="branch").to_dict()["severity"] == "error"
        assert (
            ValidationRule(check="branch", severity="warn").to_dict()["severity"]
            == "warn"
        )


BRANCH_ENTRY = RuleCatalogEntry(check="branch", regex="", error="", suggest="")


def _branch_regex(**branch_config) -> str:
    builder = RuleBuilder({"branch": {"conventional_branch": True, **branch_config}})
    rule = builder._build_conventional_branch_rule(BRANCH_ENTRY)
    assert rule is not None and rule.regex is not None
    return rule.regex


class TestBranchRegexIsAnchored:
    """An allowed name must match the whole branch name, not just its start."""

    @pytest.mark.parametrize(
        "branch", ["main-backup", "master2", "HEADless", "developer"]
    )
    def test_prefix_of_a_default_name_is_rejected(self, branch):
        assert not re.match(_branch_regex(), branch)

    def test_prefix_of_a_custom_name_is_rejected(self):
        regex = _branch_regex(allow_branch_names=["staging"])
        assert re.match(regex, "staging")
        assert not re.match(regex, "staging-x")

    @pytest.mark.parametrize(
        "branch",
        ["main", "master", "develop", "HEAD", "PR-12", "feature/x", "chore/a/b"],
    )
    def test_default_names_and_typed_branches_still_pass(self, branch):
        assert re.match(_branch_regex(), branch)

    @pytest.mark.parametrize(
        "kwargs",
        [
            {},
            {"allow_branch_types": ["feature"]},
            {"allow_branch_names": ["staging"]},
        ],
    )
    def test_merge_queue_branch_passes_whatever_is_configured(self, kwargs):
        # GitHub's merge queue runs merge_group checks on a branch it names
        # itself, so a required check would otherwise fail every queue entry.
        regex = _branch_regex(**kwargs)
        assert re.match(regex, "gh-readonly-queue/main/pr-12-0123456789abcdef")
        assert not re.match(regex, "gh-readonly-queue")
        assert not re.match(regex, "x-gh-readonly-queue/main/pr-1-a")

    @pytest.mark.parametrize(
        "kwargs",
        [
            {},
            {"allow_branch_types": ["feature"]},
            {"allow_branch_names": ["staging"]},
        ],
    )
    @pytest.mark.parametrize(
        "branch",
        [
            "release-please--branches--main",
            "release-please--branches--main--components--core",
            "changeset-release/main",
            "pre-commit-ci-update-config",
            "create-pull-request/patch",
        ],
    )
    def test_release_bot_branches_pass_whatever_is_configured(self, kwargs, branch):
        # Release bots open their pull requests from branches they name
        # themselves, so their users had to allow each one by hand.
        assert re.match(_branch_regex(**kwargs), branch)

    @pytest.mark.parametrize(
        "branch",
        [
            "release-please--branches--",
            "x-release-please--branches--main",
            "changeset-release",
            "pre-commit-ci-update-config-2",
            "create-pull-request",
        ],
    )
    def test_release_bot_names_are_anchored(self, branch):
        assert not re.match(_branch_regex(), branch)

    def test_custom_names_still_pass(self):
        regex = _branch_regex(allow_branch_names=["staging", "production"])
        assert re.match(regex, "staging")
        assert re.match(regex, "production")

    def test_type_alone_without_a_description_is_rejected(self):
        assert not re.match(_branch_regex(), "feature")
        assert not re.match(_branch_regex(), "feature/")

    def test_a_configured_name_may_be_a_pattern(self):
        # An entry is a regex, like the built-in "PR-.+": the Action's own
        # config allows the branches peter-evans/create-pull-request opens
        # this way (commit-check-action#225).
        regex = _branch_regex(allow_branch_names=["create-pull-request/.+"])
        assert re.match(regex, "create-pull-request/update-deps")
        assert re.match(regex, "create-pull-request/patch")
        # Still anchored at the end, so the pattern has to cover the name.
        assert not re.match(regex, "wip-create-pull-request/patch")

    def test_a_configured_type_may_be_a_pattern(self):
        regex = _branch_regex(allow_branch_types=["renovate.*"])
        assert re.match(regex, "renovate-bot/pin-deps")
        assert not re.match(regex, "renovate-bot")


class TestBranchDescriptionGrammar:
    """Opt-in ``require_description_grammar`` holds the part after "/" to the spec."""

    @pytest.mark.parametrize(
        "branch",
        [
            "feature/add-login-page",
            "release/v1.2.0",
            "fix/issue-123",
            "renovate/lodash-5.x",
        ],
    )
    def test_conformant_descriptions_pass(self, branch):
        assert re.match(_branch_regex(require_description_grammar=True), branch)

    @pytest.mark.parametrize(
        "branch",
        [
            "feature/Add-Login",
            "fix/header_bug",
            "feature/new--login",
            "feature/-new-login",
            "feature/new-login-",
            "release/v1.-2.0",
            "dependabot/npm_and_yarn/lodash-4.17.21",
        ],
    )
    def test_non_conformant_descriptions_are_rejected(self, branch):
        assert not re.match(_branch_regex(require_description_grammar=True), branch)

    def test_off_by_default_the_regex_is_unchanged(self):
        assert _branch_regex(require_description_grammar=False) == _branch_regex()
        assert re.match(_branch_regex(), "dependabot/npm_and_yarn/lodash-4.17.21")

    def test_allow_branch_names_readmits_a_bot(self):
        regex = _branch_regex(
            require_description_grammar=True, allow_branch_names=[r"dependabot/.+"]
        )
        assert re.match(regex, "dependabot/npm_and_yarn/lodash-4.17.21")

    def test_the_suggestion_names_the_description_format(self):
        builder = RuleBuilder(
            {
                "branch": {
                    "conventional_branch": True,
                    "require_description_grammar": True,
                }
            }
        )
        rule = builder._build_conventional_branch_rule(BRANCH_ENTRY)
        assert rule is not None
        assert "hyphen-separated description" in (rule.suggest or "")


class TestConventionalCommitGitPrefixes:
    """CC001 exempts exactly the subjects git writes itself.

    Whether such commits are allowed at all is decided by CC006 (merge), CC007
    (revert) and CC009 (fixup); the format rule only declines to judge them.
    """

    @staticmethod
    def _regex() -> str:
        builder = RuleBuilder({"commit": {"conventional_commits": True}})
        entry = RuleCatalogEntry(
            check="message", regex="", error=BAD_FORMAT_ERROR, suggest=""
        )
        rule = builder._build_conventional_commit_rule(entry)
        assert rule is not None and rule.regex is not None
        return rule.regex

    @pytest.mark.parametrize(
        "message",
        [
            'Revert "feat: init"',
            'Reapply "feat: init"',
            'Revert "Reapply "feat: init""',
            "Merge branch 'feature' into main",
            "Merge pull request #1 from org/feature",
            "Merge remote-tracking branch 'origin/main'",
            "Merge tag 'v1.0.0'",
            "Merge commit 'abc1234'",
            "Merge 1a2b3c4d into 5e6f7a8b",
            "fixup! feat: x",
            "squash! feat: x",
            "amend! feat: x",
        ],
    )
    def test_git_written_subject_is_exempt(self, message):
        assert re.match(self._regex(), message)

    @pytest.mark.parametrize(
        "message",
        [
            "Merged stuff into main",
            "Mergeable widgets",
            "Merge the parser tables",
            "Merge lowercase added stuff",
            "fixup!! nonsense",
            "Reverted the thing",
            "Reapply the parser change",
            "Reapplied the thing",
            "fixup!feat: x",
        ],
    )
    def test_author_prose_resembling_a_prefix_is_not_exempt(self, message):
        assert not re.match(self._regex(), message)


class TestInvalidUserRegexNamesTheSetting:
    """A pattern that cannot compile is a broken policy, not a bad commit.

    Left to fail on first use it surfaced through main's catch-all as a bare
    re.error text under exit code 1 -- the code a rejected commit gets --
    with nothing to say which setting held it.
    """

    @pytest.mark.parametrize(
        ("section", "key", "pattern"),
        [
            ("commit", "message_pattern", "^(unclosed"),
            ("commit", "author_name_pattern", "["),
            ("commit", "author_email_pattern", "("),
            ("tag", "regex", "^(unclosed"),
        ],
    )
    def test_the_setting_and_the_pattern_are_both_named(self, section, key, pattern):
        setting = f"[{section}] {key}"
        with pytest.raises(ConfigError) as excinfo:
            RuleBuilder({section: {key: pattern}}).build_all_rules()
        message = str(excinfo.value)
        assert setting in message
        assert repr(pattern) in message
        # The reason from re itself, so the position is not lost.
        assert "position" in message
        assert excinfo.value.setting == setting

    @pytest.mark.parametrize(
        "config",
        [
            {"commit": {"message_pattern": r"^PROJ-\d+: .+"}},
            {"commit": {"author_name_pattern": r"^\w+ \w+$"}},
            {"commit": {"author_email_pattern": r"^.+@example\.com$"}},
            {"tag": {"regex": r"^v\d+\.\d+\.\d+$"}},
        ],
    )
    def test_a_usable_pattern_is_untouched(self, config):
        assert RuleBuilder(config).build_all_rules()

    def test_an_empty_tag_regex_still_disables_the_match(self):
        # "" means "do not pattern-match tags", not "compile an empty regex".
        rules = RuleBuilder({"tag": {"regex": ""}}).build_all_rules()
        tag_rule = next(r for r in rules if r.check == "tag")
        assert tag_rule.regex is None


class TestWrongTypeSettings:
    """A setting of the wrong type is a broken policy, not a bad commit.

    A number where a pattern belongs reached ``.strip()`` and crashed under
    exit code 1; ``true`` as a length became a limit of 1; and a string of
    commit types was iterated letter by letter.
    """

    @pytest.mark.parametrize(
        "key", ["message_pattern", "author_name_pattern", "author_email_pattern"]
    )
    @pytest.mark.parametrize("value", [5, True, ["^feat"]])
    def test_a_non_string_pattern_names_the_setting(self, key, value):
        setting = f"[commit] {key}"
        with pytest.raises(ConfigError, match="must be a string") as excinfo:
            RuleBuilder({"commit": {key: value}}).build_all_rules()
        assert setting in str(excinfo.value)
        assert excinfo.value.setting == setting

    @pytest.mark.parametrize(
        "key", ["subject_max_length", "subject_min_length", "body_max_line_length"]
    )
    @pytest.mark.parametrize("value", [True, False, "50", 5.5])
    def test_a_non_integer_length_names_the_setting(self, key, value):
        with pytest.raises(ConfigError, match="must be a whole number") as excinfo:
            RuleBuilder({"commit": {key: value}}).build_all_rules()
        assert excinfo.value.setting == f"[commit] {key}"

    @pytest.mark.parametrize(
        "section, key",
        [("commit", "conventional_commits"), ("branch", "conventional_branch")],
    )
    @pytest.mark.parametrize("value", ["false", 0, "yes"])
    def test_a_non_boolean_switch_names_the_setting(self, section, key, value):
        with pytest.raises(ConfigError, match="must be true or false") as excinfo:
            RuleBuilder({section: {key: value}}).build_all_rules()
        assert excinfo.value.setting == f"[{section}] {key}"

    @pytest.mark.parametrize("key", ["subject_max_length", "subject_min_length"])
    @pytest.mark.parametrize("value", [0, -1])
    def test_a_zero_length_builds_no_rule(self, key, value):
        """0 switches the length rule off rather than allowing 0 characters."""
        checks = {
            r.check for r in RuleBuilder({"commit": {key: value}}).build_all_rules()
        }
        assert key not in checks

    def test_an_unset_length_builds_no_rule(self):
        checks = {r.check for r in RuleBuilder({"commit": {}}).build_all_rules()}
        assert "subject_max_length" not in checks
        assert "subject_min_length" not in checks

    @pytest.mark.parametrize(
        ("section", "key", "check"),
        [
            ("commit", "allow_commit_types", "message"),
            ("branch", "allow_branch_types", "branch"),
            ("branch", "allow_branch_names", "branch"),
        ],
    )
    def test_a_comma_separated_string_is_split_like_the_flag(self, section, key, check):
        from_string = RuleBuilder({section: {key: "feat, fix"}}).build_all_rules()
        from_list = RuleBuilder({section: {key: ["feat", "fix"]}}).build_all_rules()
        rule = next(r for r in from_string if r.check == check)
        assert rule == next(r for r in from_list if r.check == check)

    def test_a_string_of_commit_types_no_longer_allows_single_letters(self):
        rules = RuleBuilder({"commit": {"allow_commit_types": "feat,fix"}})
        rule = next(r for r in rules.build_all_rules() if r.check == "message")
        assert rule.allowed == ["feat", "fix"]
        assert re.match(rule.regex, "feat: add x")
        assert not re.match(rule.regex, "f: add x")

    @pytest.mark.parametrize("value", [5, ["feat", 1], {"feat": True}])
    def test_a_list_setting_of_another_type_names_the_setting(self, value):
        with pytest.raises(ConfigError, match="must be a list of strings") as excinfo:
            RuleBuilder({"commit": {"allow_commit_types": value}}).build_all_rules()
        assert excinfo.value.setting == "[commit] allow_commit_types"


class TestAiDeclarationRule:
    """CC501 is built from [pull_request] ai_declaration_checkboxes."""

    @staticmethod
    def _rules(section):
        return [
            r
            for r in RuleBuilder({"pull_request": section}).build_all_rules()
            if r.check == "ai_declaration"
        ]

    def test_not_built_without_options(self):
        assert self._rules({}) == []
        assert self._rules({"body_ai_attribution": True, "ai_label": True}) == []
        assert [
            r for r in RuleBuilder({}).build_all_rules() if r.check == "ai_declaration"
        ] == []

    def test_built_with_the_options(self):
        (rule,) = self._rules(
            {
                "ai_declaration_checkboxes": [
                    "No AI tools were used",
                    "AI tools were used",
                ]
            }
        )
        assert rule.rule_id == "CC501"
        assert rule.allowed == ["No AI tools were used", "AI tools were used"]
        assert rule.suggest == (
            "Tick exactly one of the AI declaration boxes: "
            '"No AI tools were used", "AI tools were used"'
        )

    def test_a_string_is_one_box_and_commas_do_not_split_it(self):
        (rule,) = self._rules(
            {
                "ai_declaration_checkboxes": "If AI tools were used, I have disclosed them"
            }
        )
        assert rule.allowed == ["If AI tools were used, I have disclosed them"]

    def test_spaces_collapse_and_duplicates_drop(self):
        (rule,) = self._rules(
            {"ai_declaration_checkboxes": ["  No AI  tools ", "no ai tools", "AI used"]}
        )
        assert rule.allowed == ["No AI tools", "AI used"]

    @pytest.mark.parametrize("value", [True, 3, ["ok", 1], {"a": "b"}, ["ok", "  "]])
    def test_a_bad_value_is_a_config_error(self, value):
        with pytest.raises(ConfigError) as exc:
            self._rules({"ai_declaration_checkboxes": value})
        assert exc.value.setting == "[pull_request] ai_declaration_checkboxes"

    def test_a_non_table_pull_request_section_builds_nothing(self):
        assert [
            r
            for r in RuleBuilder({"pull_request": "squash"}).build_all_rules()
            if r.check == "ai_declaration"
        ] == []

    def test_warn_demotes_it(self):
        builder = RuleBuilder(
            {
                "warn": ["CC501"],
                "pull_request": {
                    "ai_declaration_checkboxes": ["No AI tools were used"]
                },
            }
        )
        (rule,) = [r for r in builder.build_all_rules() if r.check == "ai_declaration"]
        assert rule.severity == "warn"


class TestDescriptionRules:
    """CC503 is built from [pull_request] description_min_length."""

    @staticmethod
    def _rules(section, check):
        return [
            r
            for r in RuleBuilder({"pull_request": section}).build_all_rules()
            if r.check == check
        ]

    @pytest.mark.parametrize("section", [{}, {"description_min_length": 0}])
    def test_the_length_is_off_by_default_and_at_zero(self, section):
        assert self._rules(section, "description_min_length") == []

    def test_the_length_rule_names_its_minimum(self):
        (rule,) = self._rules({"description_min_length": 80}, "description_min_length")
        assert rule.rule_id == "CC503"
        assert rule.value == 80
        assert rule.error == (
            "The pull request description is shorter than 80 characters"
        )
        assert rule.suggest == "Say what the change does and why"

    @pytest.mark.parametrize("value", [True, "80", 8.5, [80]])
    def test_a_length_that_is_not_a_whole_number_is_a_config_error(self, value):
        with pytest.raises(ConfigError, match="must be a whole number") as exc:
            self._rules({"description_min_length": value}, "description_min_length")
        assert exc.value.setting == "[pull_request] description_min_length"


class TestMaxChangedFilesRule:
    """CC504 is built from [pull_request] max_changed_files and ai_max_changed_files."""

    @staticmethod
    def _rules(section):
        return [
            r
            for r in RuleBuilder({"pull_request": section}).build_all_rules()
            if r.check == "max_changed_files"
        ]

    @pytest.mark.parametrize(
        "section", [{}, {"max_changed_files": 0, "ai_max_changed_files": -1}]
    )
    def test_off_by_default_and_at_zero(self, section):
        assert self._rules(section) == []

    def test_either_cap_builds_it(self):
        (rule,) = self._rules({"ai_max_changed_files": 30})
        assert rule.rule_id == "CC504"
        assert rule.value == {"max_changed_files": 0, "ai_max_changed_files": 30}

    def test_a_cap_that_is_not_a_whole_number_is_a_config_error(self):
        with pytest.raises(ConfigError, match="must be a whole number") as exc:
            self._rules({"max_changed_files": "100"})
        assert exc.value.setting == "[pull_request] max_changed_files"


class TestMaxChangedLinesRule:
    """CC505 is built from [pull_request] max_changed_lines and ai_max_changed_lines."""

    @staticmethod
    def _rules(section):
        return [
            r
            for r in RuleBuilder({"pull_request": section}).build_all_rules()
            if r.check == "max_changed_lines"
        ]

    @pytest.mark.parametrize(
        "section", [{}, {"max_changed_lines": 0, "ai_max_changed_lines": -1}]
    )
    def test_off_by_default_and_at_zero(self, section):
        assert self._rules(section) == []

    def test_either_cap_builds_it(self):
        (rule,) = self._rules({"max_changed_lines": 800})
        assert rule.rule_id == "CC505"
        assert rule.value == {"max_changed_lines": 800, "ai_max_changed_lines": 0}

    def test_a_file_cap_does_not_build_it(self):
        assert self._rules({"max_changed_files": 30}) == []

    def test_a_cap_that_is_not_a_whole_number_is_a_config_error(self):
        with pytest.raises(ConfigError, match="must be a whole number") as exc:
            self._rules({"ai_max_changed_lines": True})
        assert exc.value.setting == "[pull_request] ai_max_changed_lines"


class TestIssueReferenceRule:
    """CC502 is built from [pull_request] require_issue_reference."""

    @staticmethod
    def _rules(section):
        return [
            r
            for r in RuleBuilder({"pull_request": section}).build_all_rules()
            if r.check == "issue_reference"
        ]

    @pytest.mark.parametrize("section", [{}, {"require_issue_reference": False}])
    def test_off_by_default(self, section):
        assert self._rules(section) == []

    def test_built_with_the_default_pattern(self):
        (rule,) = self._rules({"require_issue_reference": True})
        assert rule.rule_id == "CC502"
        assert rule.regex == DEFAULT_ISSUE_REFERENCE_PATTERN
        assert rule.error == "The pull request description does not reference an issue"
        assert rule.suggest == 'Name the issue this change is for, e.g. "Fixes #123"'

    def test_its_own_pattern_replaces_the_default(self):
        (rule,) = self._rules(
            {"require_issue_reference": True, "issue_reference_pattern": r"PROJ-\d+"}
        )
        assert rule.regex == r"PROJ-\d+"
        assert rule.suggest == (
            r"Name the issue this change is for, in a form that matches PROJ-\d+"
        )

    @pytest.mark.parametrize("value", ["true", 1, None, ["yes"]])
    def test_a_non_boolean_is_a_config_error(self, value):
        with pytest.raises(ConfigError, match="must be true or false") as exc:
            self._rules({"require_issue_reference": value})
        assert exc.value.setting == "[pull_request] require_issue_reference"

    @pytest.mark.parametrize("required", [True, False])
    def test_a_bad_pattern_is_a_config_error_even_when_off(self, required):
        """A typo surfaces now, not on the day the rule is turned on."""
        with pytest.raises(ConfigError, match="not a valid regex") as exc:
            self._rules(
                {"require_issue_reference": required, "issue_reference_pattern": "("}
            )
        assert exc.value.setting == "[pull_request] issue_reference_pattern"

    def test_a_non_string_pattern_is_a_config_error(self):
        with pytest.raises(ConfigError, match="must be a string"):
            self._rules({"require_issue_reference": True, "issue_reference_pattern": 5})

    def test_it_sits_beside_the_ai_declaration(self):
        rules = RuleBuilder(
            {
                "pull_request": {
                    "ai_declaration_checkboxes": ["No AI tools were used"],
                    "require_issue_reference": True,
                }
            }
        ).build_all_rules()
        assert [r.rule_id for r in rules if r.rule_id in {"CC501", "CC502"}] == [
            "CC501",
            "CC502",
        ]

    def test_warn_demotes_it(self):
        builder = RuleBuilder(
            {"warn": ["CC502"], "pull_request": {"require_issue_reference": True}}
        )
        (rule,) = [r for r in builder.build_all_rules() if r.check == "issue_reference"]
        assert rule.severity == "warn"


class TestBodyLineLengthRuleBuilder:
    """[commit] body_max_line_length builds CC018; 0 or unset builds nothing."""

    @staticmethod
    def _checks(commit):
        return {
            rule.check: rule
            for rule in RuleBuilder({"commit": commit}).build_all_rules()
        }

    @pytest.mark.parametrize("commit", [{}, {"body_max_line_length": 0}])
    def test_off_unless_set(self, commit):
        assert "body_max_line_length" not in self._checks(commit)

    def test_a_limit_builds_the_rule(self):
        rule = self._checks({"body_max_line_length": 72})["body_max_line_length"]
        assert rule.rule_id == "CC018"
        assert rule.value == 72
        assert rule.error == "Body lines must be at most 72 characters"
        assert rule.suggest == "Wrap the body at 72 characters"
        assert rule.docs_url == "https://commit-check.com/rules/#cc018"


class TestRequireAiDisclosure:
    """``ai_attribution = "require"``: disclose's rules, CC014 on every commit."""

    def test_it_builds_the_disclose_rules(self):
        assert set(_ai_rules({"ai_attribution": "require"})) == set(
            _ai_rules({"ai_attribution": "disclose"})
        )

    def test_it_marks_only_the_disclosure_rule(self):
        rules = _ai_rules({"ai_attribution": "require"})
        assert rules["ai_disclosure"].required
        assert rules["ai_disclosure"].value == "require"
        assert not rules["ai_co_author"].required

    def test_disclose_does_not_require(self):
        assert not _ai_rules({"ai_attribution": "disclose"})["ai_disclosure"].required

    def test_a_person_trailer_alone_cannot_say_none(self):
        with pytest.raises(ConfigError) as excinfo:
            _ai_rules(
                {
                    "ai_attribution": "require",
                    "ai_disclosure_trailers": ["Co-authored-by"],
                }
            )
        assert excinfo.value.setting == "[commit] ai_disclosure_trailers"
        assert str(excinfo.value) == (
            "[commit] ai_disclosure_trailers needs a trailer such as Assisted-by "
            'under ai_attribution = "require"'
        )

    def test_a_person_trailer_is_fine_beside_another(self):
        rules = _ai_rules(
            {
                "ai_attribution": "require",
                "ai_disclosure_trailers": ["Co-authored-by", "Assisted-by"],
            }
        )
        assert rules["ai_disclosure"].required
