"""Defaults shared across commit-check: commit and branch types, tag and
subject patterns, AI attribution policies, the ANSI colors, and
``__version__``, looked up on first use.
"""

import os
import sys
from functools import lru_cache
from typing import TYPE_CHECKING


def supports_color() -> bool:
    """Whether the terminal renders ANSI color.

    A piped or redirected stream is read as plain text (a CI log, a file, an
    agent harness), where the escape sequences are noise, so this errs towards
    saying no when ``stdout`` is not a terminal.

    ``FORCE_COLOR`` overrides everything else, in both directions: ``0`` turns
    color off even on a terminal, any other value turns it on even when piped.
    ``NO_COLOR`` set to any non-empty value turns color off, per the
    convention at https://no-color.org — it is what users export globally, so
    it outranks detection but yields to an explicit force.

    An empty ``TERM`` is the same "no terminal type" signal as ``dumb``: the
    user has deliberately said there are no terminfo capabilities, so emit
    plain text. An *unset* ``TERM`` is different — it just means nobody set
    it, and a real terminal is still likely color-capable.
    """
    forced = os.environ.get("FORCE_COLOR")
    if forced:
        return forced != "0"
    if os.environ.get("NO_COLOR"):
        return False
    if not sys.stdout.isatty():
        return False
    return os.environ.get("TERM") not in ("", "dumb")


# ANSI color codes used for CLI output, empty when stdout cannot render color.
_colored = supports_color()
RED = "\033[91m" if _colored else ""
GREEN = "\033[92m" if _colored else ""
YELLOW = "\033[93m" if _colored else ""
RESET_COLOR = "\033[0m" if _colored else ""
BOLD = "\033[1m" if _colored else ""
DIM = "\033[2m" if _colored else ""

# Follow conventional commits
DEFAULT_COMMIT_TYPES = [
    "feat",
    "fix",
    "docs",
    "style",
    "refactor",
    "test",
    "chore",
    "perf",
    "build",
    "ci",
    # The type the Conventional Commits FAQ recommends for a revert written
    # by hand ("revert: ..."), also in commitlint's config-conventional.
    # v1 accepted it; git's own 'Revert "..."' subjects are a separate case.
    "revert",
]
# Follow conventional branch (https://conventionalbranch.org/)
# Includes AI agent prefixes (spec v1.1.0) and bot prefixes
DEFAULT_BRANCH_TYPES = [
    "feature",
    "bugfix",
    "hotfix",
    "release",
    "chore",
    "feat",
    "fix",
    "build",
    "ci",
    "docs",
    "perf",
    "refactor",
    "test",
    "style",
    # AI agent prefixes (conventional branch spec v1.1.0)
    "ai",
    "claude",
    "codex",
    "copilot",
    "cursor",
    # VS Code's Agents window hard-codes this prefix and users cannot change
    # it. Proposed as an alias of "ai" in the spec, not adopted yet
    # (https://github.com/conventional-branch/conventional-branch/issues/196).
    "agents",
    # Automation/bot prefixes
    "dependabot",
    "renovate",
]
#: Bots that write a commit subject from a package's name and versions, so
#: its length is theirs, not a person's to shorten. The subject length rules
#: (CC004, CC005) skip their commits; every other rule still applies.
DEPENDENCY_UPDATE_BOTS = ("dependabot[bot]", "renovate[bot]")

# Additional allowed branch names (e.g., staging, production)
DEFAULT_BRANCH_NAMES: list[str] = []

# Tag naming default: SemVer, with an optional leading "v" (v1.2.3 or 1.2.3),
# allowing pre-release and build-metadata suffixes (v1.2.3-rc.1+build.5).
# The body is the official semver.org pattern, which also rejects leading
# zeroes in version-core numbers and numeric pre-release identifiers.
DEFAULT_TAG_REGEX = (
    r"^v?(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)"
    r"(?:-(?:0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*)"
    r"(?:\.(?:0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*))*)?"
    r"(?:\+[0-9a-zA-Z-]+(?:\.[0-9a-zA-Z-]+)*)?$"
)

# Author email default: something on each side of an ``@``, at a domain that
# can exist. RFC 2606 and RFC 6761 reserve these names, so an address there
# is a placeholder a tool or a copied command left behind
# (codex@example.com, root@localhost), never a person's mailbox. The address
# git makes up from a machine's name (jane@MacBook.local) is still accepted.
DEFAULT_AUTHOR_EMAIL_PATTERN = (
    r"(?i)^(?!.*[@.](?:example(?:\.(?:com|net|org))?|invalid|localhost|test)$).+@.+$"
)

# The subjects merge tools write themselves, which no subject rule judges and
# CC006 alone decides on. git's fmt-merge-msg writes "Merge branch 'x'" (and
# "branches", "remote-tracking branch", "tag", "commit", each possibly
# plural), or "Merge <url>" (a local path too: "Merge ../repo", "Merge
# /srv/repo") when pulling a remote's HEAD; GitLab writes
# "Merge branch 'x' into 'y'", GitHub and older Bitbucket Server "Merge pull
# request #N ...", and the merge refs CI checks out read "Merge <sha> into
# <sha>".
# Anything else starting "Merge " is author prose and is held to the rules
# like any other subject. Unanchored, so it can be embedded in a larger
# pattern; match it with re.match.
GIT_MERGE_SUBJECT_PATTERN = (
    r"Merge (?:(?:remote-tracking )?branch(?:es)? '|tags? '|commits? '"
    r"|pull request #|[0-9a-f]{7,64} into [0-9a-f]{7,64}\b"
    r"|[a-z][a-z0-9+.-]*://|[\w.-]+@[\w.-]+:|\.{0,2}/)"
)

# What Bitbucket Data Center puts in front of the pull request's title, both
# when it merges and when it squashes: "Pull request #N: <title>". Only the
# body tells the two apart: a squash lists its commits under
# "Squashed commit of the following:". Unanchored, like the patterns here.
BITBUCKET_PR_PREFIX_PATTERN = r"Pull request #[0-9]+: "
BITBUCKET_SQUASH_BODY_PATTERN = r"\n[ \t]*\r?\nSquashed commit of the following:"

# The subjects a host writes for a merge and for a squash alike: Bitbucket
# Cloud "Merged in <branch> (pull request #N)", Azure DevOps "Merged PR N:
# <title>", and Bitbucket Data Center's above. The format rules do not judge
# them, but they are kept apart from GIT_MERGE_SUBJECT_PATTERN because CC006
# reads that one as proof of a merge, which these are not. Match it against
# the whole message: a Data Center squash is left out, as its title is the
# author's to get right.
HOST_PR_SUBJECT_PATTERN = (
    r"(?:Merged in \S+ \(pull request #[0-9]+\)|Merged PR [0-9]+: "
    rf"|{BITBUCKET_PR_PREFIX_PATTERN}(?![\s\S]*{BITBUCKET_SQUASH_BODY_PATTERN}))"
)

# Bitbucket Cloud's subject when it syncs a pull request with its target:
# "Merged main into feature/x". An author may well write "Merged stuff into
# main", so the text alone exempts nothing: the commit has to be a merge too.
# Unanchored, like the patterns here.
HOST_SYNC_SUBJECT_PATTERN = r"Merged \S+ into \S"

# The subjects ``git commit --fixup``, ``--squash`` and ``--fixup=amend:``
# write: the marker, a space and the target's subject, or the bare marker
# when the target's subject is empty. "fixup!x" or "Fixup! x" is the
# author's. Unanchored, like GIT_MERGE_SUBJECT_PATTERN.
GIT_AUTOSQUASH_SUBJECT_PATTERN = r"(?:fixup|squash|amend)!(?: |\n|$)"

# The subjects `git revert` writes: 'Revert "<subject>"', and since git 2.43
# 'Reapply "<subject>"' when the commit reverted is itself a revert. GitHub's
# and GitLab's revert buttons write the same 'Revert "' subject. Their length
# and format are git's doing, not the author's; CC007 alone decides whether
# they are allowed. Unanchored, like GIT_MERGE_SUBJECT_PATTERN.
GIT_REVERT_SUBJECT_PATTERN = r'(?:Revert|Reapply) "'

# Push-related defaults
DEFAULT_PUSH_RULES = {
    "allow_force_push": True,
}

# Handle different default values for different rules
DEFAULT_BOOLEAN_RULES = {
    "subject_capitalized": False,
    "subject_imperative": False,
    "allow_merge_commits": True,
    "allow_revert_commits": True,
    "allow_empty_commits": True,
    "allow_fixup_commits": True,
    "allow_wip_commits": True,
    "allow_ai_session_links": True,
    "require_body": False,
    "require_signed_off_by": False,
}

# AI attribution defaults
#: The policies ``ai_attribution`` accepts. ``ignore`` checks nothing;
#: ``forbid`` rejects every known AI signature; ``disclose`` accepts AI
#: assistance that is disclosed with an accepted trailer and rejects the tool
#: as a co-author or a sign-off; ``require`` is ``disclose`` with a
#: disclosure on every commit, ``Assisted-by: none`` when no tool helped, so
#: a missing trailer is not read as "no AI".
AI_ATTRIBUTION_POLICIES = ("ignore", "forbid", "disclose", "require")
DEFAULT_AI_ATTRIBUTION = "ignore"
# The trailers that disclose AI assistance under "disclose" and "require":
# Assisted-by is the Linux kernel's, Fedora's and FluxCD's; Generated-by is
# the Apache Software Foundation's.
DEFAULT_AI_DISCLOSURE_TRAILERS = ["Assisted-by", "Generated-by"]
# A regex the disclosure's value must match; empty accepts any non-empty value.
DEFAULT_AI_DISCLOSURE_PATTERN = ""
#: The whole message of the commit GitHub Copilot's cloud agent opens a
#: pull request with. No setting changes it, and nobody can reword it without
#: rewriting the agent's branch.
COPILOT_OPENING_MESSAGE = "Initial plan"
#: The value of a disclosure trailer that says no AI tool helped.
AI_DISCLOSURE_NONE = "none"

# Pull request rules
#: What counts as naming an issue in a pull request description when
#: ``[pull_request] issue_reference_pattern`` is not set (CC502): ``#123``,
#: ``GH-123``, ``owner/repo#123`` (or a GitLab ``group/sub/project#123``),
#: and a link to an issue on GitHub, GitLab or Bitbucket Cloud, or to a Jira
#: ticket. A bare Jira key is left out: ``[A-Z]+-\d+`` also matches
#: ``UTF-8``, ``SHA-256`` and ``ISO-8601``.
DEFAULT_ISSUE_REFERENCE_PATTERN = (
    r"(?<![\w/&#])#\d+\b"
    r"|\b[Gg][Hh]-\d+\b"
    r"|(?<![\w/.-])[\w.-]+(?:/[\w.-]+)+#\d+\b"
    # The path of a link: its start is not needed to tell, and matching from
    # "https://" would rescan the rest of a long line from every scheme.
    r"|/(?:issues|work_items)/\d+\b"
    r"|/browse/[A-Z][A-Z0-9_]*-\d+\b"
)


if TYPE_CHECKING:
    __version__: str


@lru_cache(maxsize=1)
def _version() -> str:
    """The installed package's version, read from its metadata."""
    # Imported here, not at the top: importlib.metadata and the lookup cost
    # more than the rest of startup, and only ``--version`` asks.
    from importlib.metadata import PackageNotFoundError, version

    try:
        return version("commit-check")
    except PackageNotFoundError:
        return "0.0.0.dev"


def __getattr__(name: str) -> str:
    """``__version__``, looked up on first access rather than at import."""
    if name == "__version__":
        return _version()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
