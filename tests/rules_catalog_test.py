"""Tests for stable rule IDs in the rules catalog.

The checks that compared these rules against the documentation now live in
the commit-check.com repository, next to the pages they read.
"""

import re

import pytest

from commit_check.rule_builder import RuleBuilder
from commit_check.rules_catalog import (
    AGENT_CONFIG_RULES,
    AI_TEXT_CHECKS,
    ALL_RULES,
    BRANCH_CHECKS,
    BRANCH_RULES,
    COMMIT_RULES,
    FILES_CHECKS,
    FILES_RULES,
    MESSAGE_CHECKS,
    PR_BODY_CHECKS,
    PR_FILES_CHECKS,
    PULL_REQUEST_RULES,
    PUSH_RULES,
    RULES_BY_CHECK,
    RULES_DOCS_URL,
    RuleCatalogEntry,
)

ALL_ENTRIES = [*COMMIT_RULES, *BRANCH_RULES, *PUSH_RULES, *PULL_REQUEST_RULES]


class TestRuleIds:
    """The rule ID contract: stable, unique, well-formed."""

    @pytest.mark.benchmark
    def test_rule_ids_are_unique(self):
        """No two rules may share an ID."""
        ids = [e.rule_id for e in ALL_ENTRIES if e.rule_id]
        assert len(ids) == len(set(ids)), "duplicate rule IDs found"

    @pytest.mark.benchmark
    def test_identified_checks_are_unique(self):
        """Check names of identified rules must be unique.

        Rule identity is looked up by check name, so a duplicate would
        silently shadow one of the rules.
        """
        checks = [e.check for e in ALL_RULES]
        assert len(checks) == len(set(checks))
        assert len(RULES_BY_CHECK) == len(ALL_RULES)

    @pytest.mark.benchmark
    def test_rule_ids_are_well_formed(self):
        """Rule IDs look like CC001."""
        for entry in ALL_ENTRIES:
            if entry.rule_id:
                assert re.fullmatch(r"CC\d{3}", entry.rule_id), entry.rule_id

    @pytest.mark.benchmark
    def test_diagnostic_rules_all_have_ids(self):
        """Any rule that can report a failure must have an ID.

        Entries without an error message are internal bookkeeping (e.g.
        ``ignore_authors``) and intentionally carry no ID.
        """
        for entry in ALL_ENTRIES:
            if entry.error:
                assert entry.rule_id, f"{entry.check} can fail but has no rule ID"

    @pytest.mark.benchmark
    def test_docs_url_derives_from_id(self):
        """The docs URL is derived from the rule ID, not stored separately."""
        entry = RuleCatalogEntry(check="subject_imperative", rule_id="CC003")
        assert entry.docs_url == f"{RULES_DOCS_URL}#cc003"

    @pytest.mark.benchmark
    def test_docs_url_points_at_the_published_site(self):
        """The base URL is pinned, not just derived.

        Every failure the tool reports carries this URL, and released versions
        keep printing whatever they shipped with, so a wrong value cannot be
        corrected after the fact. The other tests build their expectations from
        ``RULES_DOCS_URL`` and would follow it anywhere, including back to a
        host that no longer serves the documentation.
        """
        assert RULES_DOCS_URL == "https://commit-check.com/rules/"

    @pytest.mark.benchmark
    def test_no_docs_url_without_id(self):
        """An entry without a rule ID has no docs URL to link to."""
        assert RuleCatalogEntry(check="ignore_authors").docs_url is None

    @pytest.mark.benchmark
    def test_name_is_kebab_case(self):
        """The display name is the kebab-case form of the config key."""
        assert RuleCatalogEntry(check="subject_imperative").name == "subject-imperative"

    @pytest.mark.benchmark
    def test_spec_fields_match_the_error_text(self):
        """The error text must carry the spec exactly as the fields say.

        Hyperlink rendering rewrites the error by string replacement: it strips
        the trailing ``. See {spec_url}`` and wraps ``spec_name`` in a link. If
        either drifts out of the text, the rewrite silently does nothing.
        """
        for entry in ALL_ENTRIES:
            if entry.spec_url or entry.spec_name:
                assert entry.spec_name and entry.spec_url, entry.check
                assert entry.error, entry.check
                assert entry.spec_name in entry.error, entry.check
                assert entry.error.endswith(f". See {entry.spec_url}"), entry.check


class TestRuleIdPropagation:
    """Built rules carry their catalog identity through to output."""

    @pytest.mark.benchmark
    def test_built_rule_has_id_and_docs_url(self):
        """A rule built from the catalog carries its ID and docs URL."""
        rules = RuleBuilder({"commit": {"subject_imperative": True}}).build_all_rules()
        rule = next(r for r in rules if r.check == "subject_imperative")
        assert rule.rule_id == "CC003"
        assert rule.docs_url == f"{RULES_DOCS_URL}#cc003"

    @pytest.mark.benchmark
    def test_to_dict_includes_id_and_docs_url(self):
        """Serialised rules expose the ID and docs URL to consumers."""
        rules = RuleBuilder({"commit": {"subject_imperative": True}}).build_all_rules()
        rule = next(r for r in rules if r.check == "subject_imperative")
        as_dict = rule.to_dict()
        assert as_dict["rule_id"] == "CC003"
        assert as_dict["docs_url"].endswith("#cc003")

    @pytest.mark.benchmark
    def test_internal_entries_have_no_id(self):
        """ignore_authors is bookkeeping - it must not leak a rule ID."""
        entry = next(e for e in ALL_ENTRIES if e.check == "ignore_authors")
        assert entry.rule_id is None

        rules = RuleBuilder({"commit": {"ignore_authors": ["bot"]}}).build_all_rules()
        rule = next(r for r in rules if r.check == "ignore_authors")
        assert rule.rule_id is None
        assert rule.docs_url is None


class TestCheckGroups:
    """The check groups the CLI flags and API functions request."""

    def test_message_checks_are_commit_rules(self):
        """Every message check is a catalog entry, so none can be a typo."""
        assert MESSAGE_CHECKS <= {entry.check for entry in COMMIT_RULES}

    def test_message_checks_cover_every_commit_rule_but_author_ones(self):
        """A new commit rule joins --message automatically."""
        left_out = {entry.check for entry in COMMIT_RULES} - MESSAGE_CHECKS
        assert left_out == {"author_name", "author_email", "ignore_authors"}

    def test_branch_checks_are_branch_rules(self):
        assert BRANCH_CHECKS <= {entry.check for entry in BRANCH_RULES}
        assert "ignore_authors" not in BRANCH_CHECKS

    def test_pull_request_rules_run_on_descriptions_only(self):
        """CC501 to CC503 read a description, which a commit message is not;
        CC504 and CC505 count files and lines, under --pr-files."""
        checks = {entry.check for entry in PULL_REQUEST_RULES}
        assert checks - PR_FILES_CHECKS <= PR_BODY_CHECKS
        assert PR_FILES_CHECKS == {"max_changed_files", "max_changed_lines"} <= checks
        assert PR_FILES_CHECKS.isdisjoint(PR_BODY_CHECKS)
        assert checks.isdisjoint(MESSAGE_CHECKS)

    def test_pr_body_runs_the_ai_rules_and_the_description_rules(self):
        assert AI_TEXT_CHECKS < PR_BODY_CHECKS
        assert "ai_declaration" in AI_TEXT_CHECKS
        assert PR_BODY_CHECKS - AI_TEXT_CHECKS == {
            "issue_reference",
            "description_min_length",
        }

    def test_files_checks_are_every_files_rule(self):
        assert FILES_CHECKS == {
            entry.check for entry in (*FILES_RULES, *AGENT_CONFIG_RULES)
        }
