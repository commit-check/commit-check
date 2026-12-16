"""Centralized catalog of all commit-check rules, regexes, and error messages.

Every user-facing rule has a **stable rule ID** (e.g. ``CC003``) that never
changes once released.  Rule IDs give users a durable handle to reference in
documentation, error output, and machine-readable results.

ID ranges
---------
=========  ==================================
``CC0xx``  Commit message rules
``CC1xx``  Author (name / email) rules
``CC2xx``  Branch rules
``CC3xx``  Push and file rules
``CC4xx``  Tag rules
``CC5xx``  Pull request rules
``CC6xx``  Agent config rules
=========  ==================================

Internal bookkeeping entries that never produce a diagnostic (such as
``ignore_authors``) intentionally have no rule ID.
"""

from __future__ import annotations

from dataclasses import dataclass

#: Base URL of the rules reference documentation.
RULES_DOCS_URL = "https://commit-check.com/rules/"


def display_name(check: str) -> str:
    """Human-readable form of a check name, e.g. ``subject-imperative``.

    Config files and the JSON output carry the snake_case key, because that is
    what a reader sets in ``cchk.toml`` and what a consumer maps back to an
    option. Text written for a person uses the kebab-case form instead: it is
    how the rules reference titles each rule, so a name printed to a terminal
    can be searched for there verbatim.

    Every text surface goes through here so the two forms cannot drift apart
    again — the compact output once printed the config key while the default
    output printed this one.
    """
    return check.replace("_", "-")


@dataclass(frozen=True)
class RuleCatalogEntry:
    check: str
    regex: str | None = None
    error: str | None = None
    suggest: str | None = None
    rule_id: str | None = None
    # The specification the rule enforces. ``error`` must mention ``spec_name``
    # and end with ``. See {spec_url}``: terminals with hyperlink support link
    # the name and drop the trailing address, everything else prints ``error``
    # verbatim so the URL still reaches CI logs and pipes.
    spec_name: str | None = None
    spec_url: str | None = None

    @property
    def name(self) -> str:
        """Human-readable rule name, e.g. ``subject-imperative``."""
        return display_name(self.check)

    @property
    def docs_url(self) -> str | None:
        """Link to this rule's section in the rules reference, if it has an ID."""
        if not self.rule_id:
            return None
        return f"{RULES_DOCS_URL}#{self.rule_id.lower()}"


# Commit message rules
COMMIT_RULES = [
    RuleCatalogEntry(
        rule_id="CC001",
        check="message",
        regex=None,  # Built dynamically from config
        error="The commit message should follow Conventional Commits. See https://www.conventionalcommits.org",
        suggest="Use <type>(<scope>): <description> with allowed types",
        spec_name="Conventional Commits",
        spec_url="https://www.conventionalcommits.org",
    ),
    RuleCatalogEntry(
        rule_id="CC002",
        check="subject_capitalized",
        regex=None,
        error="Subject must start with a capital letter",
        suggest="Capitalize the first word of the subject",
    ),
    RuleCatalogEntry(
        rule_id="CC003",
        check="subject_imperative",
        regex=None,
        error="Commit message should use imperative mood (e.g., 'fix bug' not 'fixed bug', 'add feature' not 'adding feature')",
        suggest="Change the first verb to imperative form, e.g., 'fix' instead of 'fixed'/'fixes'/'fixing'",
    ),
    RuleCatalogEntry(
        rule_id="CC004",
        check="subject_max_length",
        regex=None,
        error="Subject must be at most {max_len} characters",
        suggest="Shorten the subject to {max_len} characters or fewer",
    ),
    RuleCatalogEntry(
        rule_id="CC005",
        check="subject_min_length",
        regex=None,
        error="Subject must be at least {min_len} characters",
        suggest="Write a subject of at least {min_len} characters",
    ),
    RuleCatalogEntry(
        rule_id="CC006",
        check="allow_merge_commits",
        regex=None,
        error="Merge commits are not allowed",
        suggest="Rebase or squash your changes instead of merging",
    ),
    RuleCatalogEntry(
        rule_id="CC007",
        check="allow_revert_commits",
        regex=None,
        error="Revert commits are not allowed",
        suggest="Avoid using 'revert' commits; rewrite history if necessary",
    ),
    RuleCatalogEntry(
        rule_id="CC008",
        check="allow_empty_commits",
        regex=None,
        error="Empty commit messages are not allowed",
        suggest="Provide a non-empty subject",
    ),
    RuleCatalogEntry(
        rule_id="CC009",
        check="allow_fixup_commits",
        regex=None,
        error="Fixup commits are not allowed",
        suggest="Fold fixup!, squash! and amend! commits with git rebase -i --autosquash",
    ),
    RuleCatalogEntry(
        rule_id="CC010",
        check="allow_wip_commits",
        regex=None,
        error="WIP commits are not allowed",
        suggest="Complete the work before committing or remove 'WIP'",
    ),
    RuleCatalogEntry(
        rule_id="CC011",
        check="require_body",
        regex=None,
        error="Commit body is required",
        suggest="Add a body explaining the change",
    ),
    # Off until [commit] body_max_line_length is set. The validator words
    # the failure from the lines it measured.
    RuleCatalogEntry(
        rule_id="CC018",
        check="body_max_line_length",
        regex=None,
        error="Body lines must be at most {max_len} characters",
        suggest="Wrap the body at {max_len} characters",
    ),
    RuleCatalogEntry(
        rule_id="CC101",
        check="author_name",
        # A name starts with a letter of any script (``\w`` is Unicode-aware
        # in Python's ``re``) and continues with letters, digits, spaces and
        # the punctuation names carry. U+0300-036F are combining diacritics,
        # so a name typed in decomposed form (macOS does this) still counts
        # as letters. The alternative admits bracketed bot accounts.
        regex=r"^[^\W\d_][\w ,.'\-\u0300-\u036F]*$|.*(\[bot])",
        error="The committer name seems invalid",
        suggest="git config user.name 'Your Name'",
    ),
    RuleCatalogEntry(
        rule_id="CC102",
        check="author_email",
        regex=r"^.+@.+$",
        error="The committer's email seems invalid",
        suggest="git config user.email yourname@example.com",
    ),
    RuleCatalogEntry(
        # Internal bookkeeping entry - never produces a diagnostic.
        check="ignore_authors",
        regex=None,
        error=None,
        suggest=None,
    ),
    RuleCatalogEntry(
        rule_id="CC012",
        check="require_signed_off_by",
        # A whole line, so the words in a subject or a sentence of the body
        # are not a sign-off, and with the key's case ignored, as git does.
        # No two parts can match the same characters, which keeps matching
        # linear: overlapping ``.+`` runs took seconds on a 6 KB line.
        regex=r"(?mi)^Signed-off-by:[ \t]*[^<\s][^<\n]*<[^>@\n]+@[^>\n]+>[ \t\r]*$",
        error="Signed-off-by trailer not found in the latest commit",
        suggest="git commit --amend --signoff or use --signoff on commit",
    ),
    RuleCatalogEntry(
        rule_id="CC013",
        check="ai_attribution",
        regex=None,
        error="AI attribution policy violation",
        suggest="This project does not accept AI attribution in commit messages. Remove AI trailers and re-commit.",
    ),
    # The three conditions of ai_attribution = "disclose", one rule each so a
    # project can warn on one while enforcing the others. ``{trailer}`` is
    # the first accepted disclosure trailer, filled in by the rule builder.
    RuleCatalogEntry(
        rule_id="CC014",
        check="ai_disclosure",
        regex=None,
        error="AI assistance is not disclosed with an accepted trailer",
        suggest="Disclose the AI tool with a {trailer}: trailer",
    ),
    RuleCatalogEntry(
        rule_id="CC015",
        check="ai_co_author",
        regex=None,
        error="An AI tool is credited as a co-author",
        suggest="Disclose the tool with a {trailer}: trailer instead of crediting it as a co-author",
    ),
    RuleCatalogEntry(
        rule_id="CC016",
        check="ai_signoff",
        regex=None,
        error="An AI tool signed off the commit",
        suggest="Only a person can certify the Developer Certificate of Origin: remove the AI Signed-off-by line and sign off yourself (git commit --signoff)",
    ),
    # Under both forbid and disclose: a tool in the author's place is the
    # strongest attribution there is. Read from the commit, so it judges
    # existing commits (--rev, or HEAD) and passes a message not yet committed.
    RuleCatalogEntry(
        rule_id="CC017",
        check="ai_author",
        regex=None,
        error="An AI tool is the commit author",
        suggest="Author the commit yourself: git commit --amend --reset-author",
    ),
]

# Push rules
PUSH_RULES = [
    RuleCatalogEntry(
        rule_id="CC301",
        check="no_force_push",
        regex=None,
        error="Force push is not allowed",
        suggest="Use a normal push instead of --force or --force-with-lease",
    ),
]

# File rules: metadata about the files a commit touches (path, size), and
# for CC306 the lines a commit adds to or removes from CI config files —
# never the contents of source code.
FILES_RULES = [
    RuleCatalogEntry(
        rule_id="CC302",
        check="file_size",
        regex=None,
        error="File exceeds the maximum size of {max_size}",
        suggest="Keep files under {max_size}, use Git LFS for large assets, or raise max_size in the [files] config",
    ),
    RuleCatalogEntry(
        rule_id="CC303",
        check="file_pattern",
        regex=None,
        error="File path matches a prohibited pattern",
        suggest="Remove the file from the commit (rotate any committed secrets), or adjust prohibited_patterns in the [files] config",
    ),
    RuleCatalogEntry(
        rule_id="CC304",
        check="path_length",
        regex=None,
        error="File path exceeds {max_len} characters",
        suggest="Shorten the path to {max_len} characters or fewer",
    ),
    # CC305 and CC306 are off by default. When only the ai_ setting stops
    # the change, the rule builder swaps in the error that says the commit
    # is AI-assisted.
    RuleCatalogEntry(
        rule_id="CC305",
        check="test_deletion",
        regex=None,
        error="Test files may not be deleted",
        suggest="Keep the test, or have a person delete it in a commit of their own",
    ),
    RuleCatalogEntry(
        rule_id="CC306",
        check="continue_on_error",
        regex=None,
        error="A failing step may not pass",
        suggest="Remove it and fix what fails",
    ),
]

# Agent config rules: settings in the agent config files a commit changes
# that, once committed, hold for everyone who opens the repository. They run
# with the file rules, under --files, and read those files' contents. The
# settings each rule looks for are listed per agent in agent_configs.toml.
AGENT_CONFIG_RULES = [
    RuleCatalogEntry(
        rule_id="CC601",
        check="agent_mcp_auto_approve",
        regex=None,
        error="MCP servers are approved without asking",
        suggest="Remove it, or list trusted servers in allow_mcp_servers",
    ),
    RuleCatalogEntry(
        rule_id="CC602",
        check="agent_api_endpoint",
        regex=None,
        error="API requests are sent to another endpoint",
        suggest="Remove it, or list the endpoint in allow_api_endpoints",
    ),
    RuleCatalogEntry(
        rule_id="CC603",
        check="agent_full_access",
        regex=None,
        error="The agent runs without asking or without a sandbox",
        suggest="Remove it; set it in your user settings if you need it",
    ),
    RuleCatalogEntry(
        rule_id="CC604",
        check="agent_unrestricted_trigger",
        regex=None,
        error="Anyone can start the agent",
        suggest='List the allowed users or bots instead of "*"',
    ),
]

# Branch rules
BRANCH_RULES = [
    RuleCatalogEntry(
        rule_id="CC201",
        check="branch",
        regex=None,  # Built dynamically from config
        error="The branch should follow Conventional Branch. See https://conventionalbranch.org",
        suggest="Use <type>/<description> with an allowed type, or add the branch to allow_branch_names in config",
        spec_name="Conventional Branch",
        spec_url="https://conventionalbranch.org",
    ),
    RuleCatalogEntry(
        rule_id="CC202",
        check="merge_base",
        regex=None,  # Provided by config
        error="Current branch is not rebased onto target branch",
        suggest="Rebase or merge with the target branch",
    ),
    RuleCatalogEntry(
        # Internal bookkeeping entry - never produces a diagnostic.
        check="ignore_authors",
        regex=None,
        error=None,
        suggest=None,
    ),
]

# Pull request rules. They read text that is not a commit message, so
# they run under ``--pr-body`` (CC501 under ``--ai-attribution-only`` too)
# and never under ``--message``.
PULL_REQUEST_RULES = [
    # Built only when [pull_request] ai_declaration_checkboxes lists the boxes
    # the project's pull request template asks the author to tick.
    RuleCatalogEntry(
        rule_id="CC501",
        check="ai_declaration",
        regex=None,
        error="The pull request description does not say whether AI tools were used",
        suggest="Tick exactly one of the AI declaration boxes: {options}",
    ),
    # Built only when [pull_request] require_issue_reference is true.
    RuleCatalogEntry(
        rule_id="CC502",
        check="issue_reference",
        regex=None,  # [pull_request] issue_reference_pattern, or the default
        error="The pull request description does not reference an issue",
        suggest='Name the issue this change is for, e.g. "Fixes #123"',
    ),
    # Built only when [pull_request] description_min_length is above 0.
    RuleCatalogEntry(
        rule_id="CC503",
        check="description_min_length",
        regex=None,
        error="The pull request description is shorter than {min_len} characters",
        suggest="Say what the change does and why",
    ),
    # Built only when [pull_request] max_changed_files or
    # ai_max_changed_files is above 0. Run by --pr-files, not --pr-body.
    RuleCatalogEntry(
        rule_id="CC504",
        check="max_changed_files",
        regex=None,
        error="The pull request changes more than {max_files} files",
        suggest="Split it into smaller pull requests, or raise {setting} in the [pull_request] config",
    ),
    # Built only when [pull_request] max_changed_lines or
    # ai_max_changed_lines is above 0. Run by --pr-files, with CC504.
    RuleCatalogEntry(
        rule_id="CC505",
        check="max_changed_lines",
        regex=None,
        error="The pull request changes more than {max_lines} lines",
        suggest="Split it into smaller pull requests, or raise {setting} in the [pull_request] config",
    ),
]

# Tag rules
TAG_RULES = [
    RuleCatalogEntry(
        rule_id="CC401",
        check="tag",
        regex=None,  # Provided by config, defaulting to SemVer with optional v
        error="The tag name does not match the required pattern",
        suggest="Use a SemVer tag like v1.2.3, or set a custom pattern via regex in the [tag] config section",
    ),
]

#: All catalog entries that represent a user-facing, documented rule.
ALL_RULES = [
    entry
    for entry in (
        *COMMIT_RULES,
        *BRANCH_RULES,
        *PUSH_RULES,
        *FILES_RULES,
        *AGENT_CONFIG_RULES,
        *TAG_RULES,
        *PULL_REQUEST_RULES,
    )
    if entry.rule_id is not None
]

#: Lookup from check name to its catalog entry, for rules that have an ID.
#: Rule identity lives only here, so built rules can never carry a stale copy.
RULES_BY_CHECK = {entry.check: entry for entry in ALL_RULES}

#: The checks each CLI flag or API function requests. The catalog is the only
#: place that knows which checks exist, so the grouping lives beside it rather
#: than as a list copied into ``main.py`` and ``api.py`` that could drift.
#: ``--message`` runs every commit rule except the author ones (they have
#: their own flags) and the ``ignore_authors`` bookkeeping entry.
MESSAGE_CHECKS: frozenset[str] = frozenset(
    entry.check
    for entry in COMMIT_RULES
    if entry.check not in {"author_name", "author_email", "ignore_authors"}
)
#: What ``--ai-attribution-only`` runs: the AI attribution a text makes (CC013 to CC016),
#: for text that is not a commit, such as a pull request description, and the
#: AI declaration a description must make (CC501). CC017 is left out: it
#: judges a commit's author, which such text does not have.
AI_TEXT_CHECKS: frozenset[str] = frozenset(
    {"ai_attribution", "ai_disclosure", "ai_co_author", "ai_signoff", "ai_declaration"}
)
#: What ``--pr-body`` runs: every rule a pull or merge request description
#: can meet, the AI ones above and the other pull request rules (CC502).
#: CC504 and CC505 count files and lines, not words: ``--pr-files`` runs them.
PR_FILES_CHECKS: frozenset[str] = frozenset({"max_changed_files", "max_changed_lines"})
PR_BODY_CHECKS: frozenset[str] = AI_TEXT_CHECKS | frozenset(
    entry.check for entry in PULL_REQUEST_RULES if entry.check not in PR_FILES_CHECKS
)
#: What ``--pr-title`` runs: the ``--message`` rules a one-line pull or merge
#: request title can meet. A title has no body (CC011, CC018), no trailer to
#: carry a sign-off (CC012) and no author of its own (CC017); those stay with
#: commits.
PR_TITLE_CHECKS: frozenset[str] = MESSAGE_CHECKS - {
    "require_body",
    "body_max_line_length",
    "require_signed_off_by",
    "ai_author",
}
BRANCH_CHECKS: frozenset[str] = frozenset({"branch", "merge_base"})
#: What ``--files`` runs: the file rules and the agent config rules, which
#: read the same files.
FILES_CHECKS: frozenset[str] = frozenset(
    entry.check for entry in (*FILES_RULES, *AGENT_CONFIG_RULES)
)
AGENT_CONFIG_CHECKS: frozenset[str] = frozenset(
    entry.check for entry in AGENT_CONFIG_RULES
)
