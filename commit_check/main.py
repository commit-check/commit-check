"""The ``commit-check`` command: parses its options, works out what to
check and where the text comes from, and runs the engine."""

from __future__ import annotations

import argparse
import json
import os
import select
import sys
from dataclasses import replace

from commit_check.config import ConfigError, find_config_path, report_notice
from commit_check.config_merger import ConfigMerger, parse_bool, parse_int, parse_list
from commit_check.engine import (
    BaseValidator,
    CheckOutcome,
    ValidationContext,
    ValidationEngine,
    ValidationResult,
    ai_tools_in,
    count_warnings,
    overall_status,
)
from commit_check.rule_builder import RuleBuilder, ValidationRule
from commit_check.rules_catalog import (
    AI_TEXT_CHECKS,
    BRANCH_CHECKS,
    FILES_CHECKS,
    MESSAGE_CHECKS,
    PR_BODY_CHECKS,
    PR_FILES_CHECKS,
    PR_TITLE_CHECKS,
)
from commit_check.util import (
    commits_apart,
    commits_between,
    get_commit_info,
    get_remote_branch_sha,
    git_repository_error,
    git_rev_parse_verify,
    print_error_header,
    resolve_commit,
    shallow_ends,
    split_message_comments,
)

from . import AI_ATTRIBUTION_POLICIES, BOLD, DIM, RESET_COLOR

# Exit codes. ``1`` is a verdict on the commit; ``2`` means the run could not
# be set up at all -- the same code argparse uses for a bad command line -- so
# a wrapper can tell a rejected commit from a broken configuration.
EXIT_PASS = 0
EXIT_FAIL = 1
EXIT_CONFIG_ERROR = 2


class StdinReader:
    """Handles stdin reading with proper error handling."""

    @staticmethod
    def _has_pending_data(timeout: float) -> bool:
        """Whether reading stdin would return promptly rather than block.

        ``read()`` on a pipe that is open but has no writer about to close it
        blocks forever. That is what stdin looks like under some CI runners
        and process managers, so an unconditional read turns "nothing was
        piped" into a hang — the step neither fails nor finishes.

        ``select`` distinguishes the two: piped input is already in the pipe
        buffer by the time this process is exec'd (and EOF, as with
        ``< /dev/null``, counts as readable), while an idle pipe is not
        readable and never will be. The timeout is margin, not a wait.
        """
        if sys.platform == "win32":  # pragma: no cover
            # select() only works on sockets on Windows. Keep the historic
            # blocking read there; the hang has only been observed on POSIX
            # runners, and a wrong guess here would break piping instead.
            return True

        try:
            ready, _, _ = select.select([sys.stdin], [], [], timeout)
        except (OSError, ValueError):
            # No usable stdin descriptor at all: nothing to read.
            return False
        return bool(ready)

    @classmethod
    def read_piped_input(cls, *, strip: bool = True) -> str | None:
        """Read commit message content if piped, with proper error handling.

        With *strip* false the text comes as piped: a pull request
        description whose first line is indented code keeps its indent.
        """
        try:
            if not sys.stdin.isatty() and cls._has_pending_data(timeout=0.1):
                data = sys.stdin.read()
                if not data:
                    return None
                return data.strip() if strip else data
        except OSError:
            return None
        return None


def _reconfigure_io() -> None:
    """Reconfigure stdout/stderr to UTF-8 so output never crashes on
    terminals with legacy encodings (e.g. GBK on Chinese Windows)."""
    for stream in (sys.stdout, sys.stderr, sys.stdin):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


def _normalize_pre_commit_branch_ref(branch: str | None) -> str:
    """Return a full branch ref from a pre-commit branch environment value."""
    if not branch:
        return ""
    if branch.startswith("refs/"):
        return branch
    return f"refs/heads/{branch}"


def _build_pre_commit_push_input() -> str | None:
    """Build pre-push ref data from pre-commit's pre-push environment.

    pre-commit consumes git's native pre-push stdin and exposes the active push
    target through PRE_COMMIT_* variables. Convert that environment back into
    the same four-field format used by git's native pre-push hook.
    """
    remote_name = os.getenv("PRE_COMMIT_REMOTE_NAME") or os.getenv(
        "PRE_COMMIT_REMOTE_URL"
    )
    local_ref = _normalize_pre_commit_branch_ref(os.getenv("PRE_COMMIT_LOCAL_BRANCH"))
    remote_ref = _normalize_pre_commit_branch_ref(os.getenv("PRE_COMMIT_REMOTE_BRANCH"))
    local_sha = os.getenv("PRE_COMMIT_TO_REF") or ""
    remote_sha = ""

    if not (local_ref and remote_ref and local_sha):
        return None

    if remote_name:
        remote_branch = remote_ref.removeprefix("refs/heads/")
        remote_sha = get_remote_branch_sha(remote_name, remote_branch)

    remote_sha = remote_sha or os.getenv("PRE_COMMIT_FROM_REF") or ""

    if not remote_sha:
        return None

    return f"{local_ref} {local_sha} {remote_ref} {remote_sha}"


class _VersionAction(argparse.Action):
    """``--version``, with the version looked up only when it is asked for.

    Reading the package metadata costs more than the rest of startup, so the
    parser must not do it on every run just to have the string ready.
    """

    def __init__(self, option_strings: list[str], dest: str, **kwargs: object) -> None:
        super().__init__(
            option_strings,
            dest=argparse.SUPPRESS,
            default=argparse.SUPPRESS,
            nargs=0,
            help="show program's version number and exit",
        )

    def __call__(
        self,
        parser: argparse.ArgumentParser,
        namespace: argparse.Namespace,
        values: object,
        option_string: str | None = None,
    ) -> None:
        from . import __version__

        print(f"{parser.prog} {__version__}")
        parser.exit()


def _print_intro(config: str | None) -> None:
    """What a bare ``commit-check`` prints: one screen, not the full help.

    Someone who types the name to see what it is gets the version, the few
    commands that cover most uses, which config the run would read and where
    the docs are. ``--help`` still lists every option.
    """
    from . import __version__

    examples = (
        ("commit-check -m -b", "check the last commit message and the branch"),
        ("commit-check -m < msg.txt", "check a message before you commit it"),
        ("commit-check --help", "list every option"),
    )
    width = max(len(cmd) for cmd, _ in examples)
    title = f"{BOLD}Commit Check{RESET_COLOR} {__version__}"
    lines = [f"{title}{DIM} · commit policy as code{RESET_COLOR}", ""]
    lines += [
        f"  {cmd.ljust(width)}   {DIM}{what}{RESET_COLOR}" for cmd, what in examples
    ]
    lines.append("")
    found = find_config_path(config or "")
    if found:
        lines.append(f"  {DIM}Config{RESET_COLOR}  {os.path.relpath(found)}")
    else:
        lines.append(
            f"  {DIM}Config{RESET_COLOR}  none found, using the defaults: Conventional Commits,"
        )
        lines.append("          Conventional Branch, subjects up to 80 characters")
    lines.append(
        f"  {DIM}Docs{RESET_COLOR}    https://commit-check.com/getting-started/"
    )
    print("\n".join(lines))


def _get_parser() -> argparse.ArgumentParser:
    """Get parser to interpret CLI args."""
    parser = argparse.ArgumentParser(
        prog="commit-check",
        usage="%(prog)s [options] [commit_msg_file]",
        description="Check commit message, branch name, author name, email, and more.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "exit codes:\n"
            "  0  every enforced check passed, or --dry-run was given\n"
            "  1  a check failed\n"
            "  2  the run could not start: bad usage, a missing or invalid "
            "config file, a missing commit message file, or git cannot read "
            "the repository"
        ),
    )

    parser.add_argument(
        "-v",
        "--version",
        action=_VersionAction,
    )

    parser.add_argument(
        "-c",
        "--config",
        help="path to config file (cchk.toml or commit-check.toml). If not specified, searches for config in: cchk.toml, commit-check.toml, .github/cchk.toml, .github/commit-check.toml",
    )

    parser.add_argument(
        "--rev",
        metavar="REVISION",
        default=None,
        help="check the commit at this git revision (e.g. HEAD^2, a SHA) "
        "instead of HEAD or the working state. Message checks read that "
        "commit's message; author checks read that commit's author, not "
        "the local git config. A range (e.g. origin/main..HEAD) checks "
        "every commit the second revision adds to the first",
    )

    parser.add_argument(
        "commit_msg_file",
        nargs="?",
        default=None,
        help="path to commit message file (positional argument for pre-commit compatibility)",
    )

    # Main check type arguments
    check_group = parser.add_argument_group(
        "check types", "Specify which validation checks to run"
    )

    check_group.add_argument(
        "-m",
        "--message",
        action="store_true",
        help="validate commit message (file path can be provided as positional argument for pre-commit compatibility)",
    )

    check_group.add_argument(
        "--ai-attribution-only",
        action="store_true",
        help="check only the AI attribution of the message (CC013 to CC016) "
        "and its AI session links (CC019), for text that is not a commit "
        "message, such as a pull request description, and its AI declaration "
        "when [pull_request] ai_declaration_checkboxes is set (CC501); implies "
        "--message",
    )
    check_group.add_argument(
        "--pr-title",
        action="store_true",
        help="check a pull or merge request title piped on stdin against the "
        "message rules a one-line title can meet: every --message rule but a "
        "body (CC011), a sign-off (CC012) and an AI author (CC017); implies "
        "--message",
    )
    check_group.add_argument(
        "--pr-body",
        action="store_true",
        help="check a pull or merge request description piped on stdin against "
        "every rule a description can meet: its AI attribution (CC013 to "
        "CC016), its AI session links (CC019), its AI declaration (CC501), its "
        "issue reference (CC502) and its length (CC503), each when the config "
        "turns it on; with --ai-attribution ignore, the AI attribution rules "
        "and the declaration are left out; implies --message",
    )
    check_group.add_argument(
        "--pr-files",
        metavar="BASE...HEAD",
        help="check how many files and lines a pull or merge request changes, "
        "from the merge base of BASE and HEAD to HEAD, against [pull_request] "
        "max_changed_files and ai_max_changed_files (CC504) and "
        "max_changed_lines and ai_max_changed_lines (CC505), each when the "
        "config sets it, e.g. --pr-files origin/main...HEAD",
    )
    # The name it shipped with in 2.20.1, kept so existing scripts still work.
    check_group.add_argument(
        "--ai-only",
        dest="ai_attribution_only",
        action="store_true",
        help=argparse.SUPPRESS,
    )

    check_group.add_argument(
        "-b",
        "--branch",
        help="check current git branch name",
        action="store_true",
        required=False,
    )

    check_group.add_argument(
        "-t",
        "--tag",
        help="check the name of the tag(s) pointing at HEAD (or --rev); "
        "a commit with no tag is reported as skipped",
        action="store_true",
        required=False,
    )

    check_group.add_argument(
        "-f",
        "--files",
        help="check the files the commit at HEAD (or --rev) touches: size "
        "limit, prohibited path patterns, path length, and risky settings in "
        "agent config files (all off until configured in the [files] and "
        "[agent] config sections)",
        action="store_true",
        required=False,
    )

    check_group.add_argument(
        "-n",
        "--author-name",
        help="check git author name",
        action="store_true",
        required=False,
    )

    check_group.add_argument(
        "-e",
        "--author-email",
        help="check git author email",
        action="store_true",
        required=False,
    )

    check_group.add_argument(
        "--no-force-push",
        help="check that no force push is being performed (uses pre-push hook stdin when available, otherwise checks the current branch against its upstream)",
        action="store_true",
        required=False,
    )

    output_group = parser.add_argument_group(
        "output options", "How the findings are reported, and what a failure does"
    )

    output_group.add_argument(
        "-d",
        "--dry-run",
        help="run every check and print the findings, but exit 0 even when "
        "one fails; a configuration error still exits 2",
        action="store_true",
        required=False,
    )

    output_group.add_argument(
        "--fix",
        help="rewrite the commit message file when every failed message check "
        "has a mechanical fix, such as a type's case or a missing colon",
        action="store_true",
        required=False,
    )

    output_group.add_argument(
        "--format",
        choices=["text", "json"],
        default="text",
        dest="output_format",
        metavar="FORMAT",
        help="output format: 'text' (default) for human-readable output, "
        "'json' for machine-readable JSON (useful for AI agents and tooling)",
    )

    output_group.add_argument(
        "--no-banner",
        action="store_true",
        default=False,
        help="suppress the one-line rejection header on failure",
    )

    output_group.add_argument(
        "--compact",
        action="store_true",
        default=False,
        help="show compact one-line-per-failure output (implies --no-banner)",
    )

    output_group.add_argument(
        "--print-config",
        action="store_true",
        default=False,
        help="print the settings and rules in force as JSON, with the file, "
        "parent config, variable or flag that set each one, and exit without "
        "checking anything",
    )

    # Commit message configuration options
    commit_group = parser.add_argument_group(
        "commit message options", "Configuration options for --message validation"
    )

    commit_group.add_argument(
        "--conventional-commits",
        type=parse_bool,
        default=None,
        metavar="BOOL",
        help="enforce conventional commits format (true/false)",
    )

    commit_group.add_argument(
        "--subject-capitalized",
        type=parse_bool,
        default=None,
        metavar="BOOL",
        help="require subject to start with capital letter (true/false)",
    )

    commit_group.add_argument(
        "--subject-imperative",
        type=parse_bool,
        default=None,
        metavar="BOOL",
        help="require subject to use imperative mood (true/false)",
    )

    commit_group.add_argument(
        "--subject-max-length",
        type=parse_int,
        default=None,
        metavar="INT",
        help="maximum length of commit subject; 0 turns the check off",
    )

    commit_group.add_argument(
        "--subject-min-length",
        type=parse_int,
        default=None,
        metavar="INT",
        help="minimum length of commit subject; 0 turns the check off",
    )

    commit_group.add_argument(
        "--allow-commit-types",
        type=parse_list,
        default=None,
        metavar="LIST",
        help="comma-separated list of allowed commit types (e.g., feat,fix,docs)",
    )

    commit_group.add_argument(
        "--allow-merge-commits",
        type=parse_bool,
        default=None,
        metavar="BOOL",
        help="allow merge commits (true/false)",
    )

    commit_group.add_argument(
        "--allow-revert-commits",
        type=parse_bool,
        default=None,
        metavar="BOOL",
        help="allow revert commits (true/false)",
    )

    commit_group.add_argument(
        "--allow-empty-commits",
        type=parse_bool,
        default=None,
        metavar="BOOL",
        help="allow empty commit messages (true/false)",
    )

    commit_group.add_argument(
        "--allow-fixup-commits",
        type=parse_bool,
        default=None,
        metavar="BOOL",
        help="allow fixup!, squash! and amend! commits (true/false)",
    )

    commit_group.add_argument(
        "--allow-wip-commits",
        type=parse_bool,
        default=None,
        metavar="BOOL",
        help="allow WIP commits (true/false)",
    )

    commit_group.add_argument(
        "--require-body",
        type=parse_bool,
        default=None,
        metavar="BOOL",
        help="require commit body (true/false)",
    )

    commit_group.add_argument(
        "--body-max-line-length",
        type=parse_int,
        default=None,
        metavar="INT",
        help="maximum length of a commit body line; 0 (the default) turns the check off",
    )

    commit_group.add_argument(
        "--require-signed-off-by",
        type=parse_bool,
        default=None,
        metavar="BOOL",
        help="require 'Signed-off-by' trailer (true/false)",
    )

    commit_group.add_argument(
        "--ignore-authors",
        type=parse_list,
        default=None,
        metavar="LIST",
        help="comma-separated list of authors to ignore for commit checks",
    )

    commit_group.add_argument(
        "--ai-attribution",
        type=str,
        default=None,
        choices=list(AI_ATTRIBUTION_POLICIES),
        metavar="POLICY",
        help="AI attribution policy: ignore (default), forbid, disclose or "
        "require. 'forbid' rejects commits with known AI tool signatures; "
        "'disclose' accepts AI assistance disclosed with an accepted trailer "
        "and rejects the tool as a co-author or a sign-off; 'require' is "
        "disclose with a disclosure on every commit, 'Assisted-by: none' when "
        "no AI tool helped.",
    )

    commit_group.add_argument(
        "--ai-disclosure-trailers",
        type=parse_list,
        default=None,
        metavar="LIST",
        help="comma-separated trailers that disclose AI assistance under "
        "--ai-attribution=disclose or require (default: "
        "Assisted-by,Generated-by)",
    )

    commit_group.add_argument(
        "--ai-disclosure-pattern",
        type=str,
        default=None,
        metavar="REGEX",
        help="regex the value of an AI disclosure trailer must match "
        "(e.g. '^\\S+/\\S+' for agent/model); empty accepts any value",
    )

    commit_group.add_argument(
        "--allow-ai-authors",
        type=parse_list,
        default=None,
        metavar="LIST",
        help="comma-separated AI tools that may author commits under "
        "--ai-attribution=disclose or require, e.g. Copilot; every other "
        "rule still checks their commits",
    )

    commit_group.add_argument(
        "--allow-ai-session-links",
        type=parse_bool,
        default=None,
        metavar="BOOL",
        help="allow links to an AI tool's session, such as the Claude-Session "
        "trailer (true/false)",
    )

    commit_group.add_argument(
        "--author-email-pattern",
        type=str,
        default=None,
        metavar="REGEX",
        help="regex to check author email (requires --author-email)",
    )

    commit_group.add_argument(
        "--author-name-pattern",
        type=str,
        default=None,
        metavar="REGEX",
        help="regex to check author name (requires --author-name)",
    )

    # Branch configuration options
    branch_group = parser.add_argument_group(
        "branch options", "Configuration options for --branch validation"
    )

    branch_group.add_argument(
        "--conventional-branch",
        type=parse_bool,
        default=None,
        metavar="BOOL",
        help="enforce conventional branch naming (true/false)",
    )

    branch_group.add_argument(
        "--require-description-grammar",
        type=parse_bool,
        default=None,
        metavar="BOOL",
        help="hold the description after '/' to the Conventional Branch grammar "
        "(true/false)",
    )

    branch_group.add_argument(
        "--allow-branch-types",
        type=parse_list,
        default=None,
        metavar="LIST",
        help="comma-separated list of allowed branch types (e.g., feature,bugfix,hotfix)",
    )

    branch_group.add_argument(
        "--allow-branch-names",
        type=parse_list,
        default=None,
        metavar="LIST",
        help="comma-separated list of additional allowed branch names",
    )

    branch_group.add_argument(
        "--require-rebase-target",
        type=str,
        default=None,
        metavar="BRANCH",
        help="target branch for rebase validation",
    )

    branch_group.add_argument(
        "--branch-ignore-authors",
        type=parse_list,
        default=None,
        metavar="LIST",
        help="comma-separated list of authors to ignore for branch checks",
    )

    # Tag configuration options
    tag_group = parser.add_argument_group(
        "tag options", "Configuration options for --tag validation"
    )

    tag_group.add_argument(
        "--tag-regex",
        type=str,
        default=None,
        metavar="REGEX",
        help="pattern tag names must match (default: SemVer with an optional "
        "leading v, e.g. v1.2.3); an empty value disables the pattern match",
    )

    # Files configuration options
    files_group = parser.add_argument_group(
        "files options", "Configuration options for --files validation"
    )

    files_group.add_argument(
        "--files-max-size",
        type=str,
        default=None,
        metavar="SIZE",
        help="maximum size for a committed file, in bytes or with a unit "
        "suffix (e.g. 5MB, 500KB)",
    )

    files_group.add_argument(
        "--files-prohibited-patterns",
        type=parse_list,
        default=None,
        metavar="LIST",
        help="comma-separated fnmatch patterns committed paths must not "
        "match (e.g. *.pem,.env,id_rsa*); a bare pattern also matches "
        "the file name at any depth",
    )

    files_group.add_argument(
        "--files-max-path-length",
        type=int,
        default=None,
        metavar="INT",
        help="maximum number of characters in a committed file path",
    )

    # Agent config options
    agent_group = parser.add_argument_group(
        "agent options",
        "Configuration options for the agent config rules, run by --files",
    )

    agent_group.add_argument(
        "--agent-enabled",
        type=parse_bool,
        default=None,
        metavar="BOOL",
        help="report risky settings in the agent config files a commit "
        "touches, such as .claude/settings.json (true/false)",
    )

    agent_group.add_argument(
        "--agent-allow-mcp-servers",
        type=parse_list,
        default=None,
        metavar="LIST",
        help="comma-separated MCP server names the agent config may "
        "approve without asking",
    )

    agent_group.add_argument(
        "--agent-allow-api-endpoints",
        type=parse_list,
        default=None,
        metavar="LIST",
        help="comma-separated API endpoint URLs the agent config may send requests to",
    )

    return parser


def _corrected_message(
    message: str, engine: ValidationEngine, context: ValidationContext
) -> tuple[str, list[str]]:
    """*message* with every failure in it corrected, and the checks that took.

    A subject rule's fix is the corrected subject; every other rule's fix is
    the corrected message. Fixes go in one at a time, re-checking after
    each. A failure no fix can reach gives ``("", [])``: a message that would
    still be rejected is no correction.
    """
    fixed = []
    for _ in range(len(engine.rules) + 1):
        outcomes = engine.validate_all_detailed(
            replace(context, stdin_text=message, stdin_is_message=True)
        )
        failed = [o for o in outcomes if o.status == "fail"]
        fixable = [o for o in failed if o.fix]
        if not fixable:
            break
        first = fixable[0]
        subject = message.split("\n", 1)[0]
        if first.value == subject and first.check not in AI_TEXT_CHECKS:
            message = first.fix + message[len(subject) :]
        else:
            message = first.fix
        fixed.append(f"{first.rule_id} {first.check.replace('_', '-')}")
    # U+FFFD stands for bytes that were not UTF-8: text to not write back.
    if failed or not fixed or "\ufffd" in message:
        return "", []
    return message, fixed


def _fix_message_file(path: str, rules: list, config: dict) -> None:
    """Rewrite a commit message file when every failure in it has a fix."""
    with open(path, encoding="utf-8") as f:
        original = f.read()
    message, comments = split_message_comments(original)
    message, fixed = _corrected_message(
        message.strip(),
        ValidationEngine([r for r in rules if r.check in MESSAGE_CHECKS]),
        ValidationContext(config=config),
    )
    if not fixed:
        return
    # The comment block and a scissors line with the diff below it stay in
    # the file, after the message where git's own template puts them, so
    # git's cleanup after the hook still finds and removes them.
    if comments:
        rewritten = f"{message}\n\n{comments}"
    else:
        rewritten = original.replace(original.strip(), message, 1)
    with open(path, "w", encoding="utf-8") as f:
        f.write(rewritten)
    print(f"✎ fixed the commit message: {', '.join(fixed)}", file=sys.stderr)


def _fixed_message(
    engine: ValidationEngine,
    context: ValidationContext,
    outcomes: list[CheckOutcome],
) -> str:
    """The JSON result's ``fixed_message``: one text that passes every rule.

    Each check's ``fix`` answers its own rule only, so a message that breaks
    two of them has no ``fix`` to use as it stands. Empty when nothing failed
    or when a failure is left that needs a judgment.
    """
    checks = MESSAGE_CHECKS | PR_BODY_CHECKS | PR_TITLE_CHECKS
    failed = {o.check for o in outcomes if o.status == "fail" and o.check in checks}
    # One fix can answer for a failure that has none of its own: with "WIP: "
    # gone, the type is there to read. A merge is a merge whatever its message
    # says, and the text alone, as it is re-checked below, would not show it.
    if not failed or "allow_merge_commits" in failed:
        return ""
    if context.stdin_text is None and context.commit_file is None:
        # The text is about to be handed over as if piped in. Naming the
        # commit keeps its author the one a sign-off is written for.
        context = replace(context, rev=context.rev or "HEAD")
    message = BaseValidator._get_commit_message(context)
    if context.stdin_text is None and context.rev is not None:
        # git joins the lines above the first blank one into the subject. Where
        # there are several, that is not the text the author wrote.
        written = get_commit_info("B", context.rev).strip()
        if written.split("\n", 1)[0].rstrip() != message.split("\n", 1)[0]:
            return ""
    text_engine = ValidationEngine([r for r in engine.rules if r.check in checks])
    return _corrected_message(message, text_engine, context)[0]


def _resolve_commit_message_source(
    args: argparse.Namespace,
    stdin_reader: StdinReader,
) -> tuple[str | None, str | None]:
    """Determine commit message source: file path or stdin content.

    Returns a tuple of (stdin_content, commit_file_path).
    """
    if not args.message:
        return None, None

    if args.commit_msg_file:
        return None, args.commit_msg_file

    stdin_content = stdin_reader.read_piped_input(strip=not args.pr_body)
    if args.ai_attribution_only or args.pr_title or args.pr_body:
        # The text under test is what was piped, a pull request description
        # or title say. None of it is empty text: falling back to HEAD would
        # judge the last commit's message in its place.
        return stdin_content or "", None
    return stdin_content or None, None


def _reads_repository(
    args: argparse.Namespace,
    stdin_content: str | None,
    commit_file_path: str | None,
) -> bool:
    """Whether a requested check has to read the repository.

    A message that comes from a file or stdin needs no repository, and
    neither does a branch name or author piped in on stdin. Anything else
    asks git, and when git cannot read the repository each of those checks
    would come back skipped, which exits 0 as if the run had been judged.
    """
    if args.message and stdin_content is None and commit_file_path is None:
        return True
    if args.tag or args.files or args.no_force_push:
        return True
    if args.branch or args.author_name or args.author_email:
        # Beside --message, stdin is the message, so these read git.
        return args.message or stdin_content is None
    return False


def _report_unreadable_repository(reason: str) -> int:
    """Say that git cannot read the repository, and exit as a setup error."""
    print(
        "Error: git cannot read a repository here, so nothing can be checked:",
        file=sys.stderr,
    )
    print(reason, file=sys.stderr)
    return EXIT_CONFIG_ERROR


def _resolve_stdin_for_non_message(
    args: argparse.Namespace, stdin_reader: StdinReader
) -> tuple[str | None, bool]:
    """Resolve stdin content for non-message validation types.

    Returns the content, and whether it is the pre-push line rebuilt from
    pre-commit's environment rather than anything piped.
    """
    has_non_message_check = any(
        [
            args.branch,
            args.tag,
            args.files,
            args.author_name,
            args.author_email,
            args.no_force_push,
        ]
    )
    if not has_non_message_check:
        return None, False

    stdin_content = stdin_reader.read_piped_input()
    # The push-shaped checks need the pre-push ref lines. Under the
    # pre-commit framework git's native stdin is consumed, so the same data
    # is rebuilt from the PRE_COMMIT_* environment.
    if (args.no_force_push or args.files or args.tag) and stdin_content is None:
        push_input = _build_pre_commit_push_input()
        return push_input, push_input is not None
    return stdin_content, False


def _message_checks(args: argparse.Namespace) -> set[str]:
    """The checks ``--message`` and the flags that imply it request."""
    if args.pr_body:
        checks = set(PR_BODY_CHECKS)
    elif args.ai_attribution_only:
        checks = set(AI_TEXT_CHECKS)
    elif args.pr_title:
        return set(PR_TITLE_CHECKS)
    else:
        return set(MESSAGE_CHECKS)
    if args.ai_attribution == "ignore":
        # Asked on the command line to leave the AI rules out of a
        # description, as commit-check-ci and the GitHub Action and App do
        # when their AI switch is off: its AI declaration (CC501) goes too.
        checks.discard("ai_declaration")
    return checks


def _get_requested_checks(args: argparse.Namespace) -> set[str]:
    """The validation checks the CLI flags request.

    Only membership matters: rules run in catalog order, and this set is what
    the built rules are filtered against.
    """
    requested_checks: set[str] = set()

    if args.message:
        requested_checks |= _message_checks(args)
    if args.branch:
        requested_checks |= BRANCH_CHECKS
    if args.tag:
        requested_checks.add("tag")
    if args.files:
        requested_checks |= FILES_CHECKS
    if args.author_name:
        requested_checks.add("author_name")
    if args.author_email:
        requested_checks.add("author_email")
    if args.no_force_push:
        requested_checks.add("no_force_push")
    if args.pr_files:
        requested_checks |= PR_FILES_CHECKS

    return requested_checks


#: (flag, the checks it requests, what to say when none of them was built).
_UNCONFIGURED_HINTS = (
    (
        "files",
        tuple(sorted(FILES_CHECKS)),
        (
            "--files requested but nothing is configured in the [files] or "
            "[agent] section"
        ),
    ),
    (
        "branch",
        ("branch", "merge_base"),
        (
            "--branch requested but no branch rules are configured "
            "(conventional_branch = false and no require_rebase_target)"
        ),
    ),
    (
        "pr_files",
        tuple(PR_FILES_CHECKS),
        (
            "--pr-files requested but none of max_changed_files, "
            "ai_max_changed_files, max_changed_lines and ai_max_changed_lines "
            "is set in [pull_request]"
        ),
    ),
)


#: What a range is judged on once, not commit by commit.
_ONCE_PER_RANGE = BRANCH_CHECKS | PR_FILES_CHECKS | {"no_force_push"}


def _commits_in_range(range_: str) -> list[str]:
    """The commits ``--rev <base>..<head>`` names, oldest first.

    Three dots mean the same as two: what *head* adds since it left *base*,
    as a pull request shows it. Git's own reading of three dots would add
    the commits that are only on *base*.

    :raises ConfigError: when the range cannot be read as it was written.
    """
    base, _, head = (
        range_.partition("...") if "..." in range_ else range_.partition("..")
    )
    if not base or not head:
        # Git reads a missing end as HEAD. An unset variable in a script
        # would then name an empty range, and pass without checking anything.
        raise ConfigError(
            f"--rev {range_!r} is missing an end; give both, e.g. origin/main..HEAD"
        )
    ends = []
    for end in (base, head):
        commit = resolve_commit(end)
        if not commit:
            raise ConfigError(
                f"--rev {end!r} does not resolve to a commit in this repository"
            )
        ends.append(commit)
    commits = commits_between(*ends)
    # Git lists a range that runs into the end of a shallow clone without an
    # error. Beyond an end on head's side, commits go unchecked; beyond one on
    # base's side, commits that base holds already count as new.
    if commits is None or shallow_ends().intersection(commits_apart(*ends)):
        raise ConfigError(
            f"--rev {range_!r} cannot be listed in full: the clone does not hold "
            "all of its commits. Fetch the rest with git fetch --unshallow"
        )
    return commits


def _run_range(
    rules: list,
    commits: list[str],
    context: ValidationContext,
    args: argparse.Namespace,
    notices: list[dict[str, str]],
) -> int:
    """Check every one of *commits*, and once what is about the whole branch."""
    # What runs once reads the branch's last commit. Handed the range itself, git
    # reads "main...HEAD" its own way and may name a commit that is only on main.
    context = replace(context, rev=commits[-1] if commits else context.rev)
    engine = ValidationEngine([r for r in rules if r.check not in _ONCE_PER_RANGE])
    once = ValidationEngine([r for r in rules if r.check in _ONCE_PER_RANGE])
    # Each commit is read by its own id, with memos of its own.
    contexts = [
        replace(context, rev=commit, files_cache={}, agent_findings_cache={})
        for commit in commits
    ]
    subjects = [get_commit_info("s", commit) for commit in commits]

    if args.output_format != "json":
        parts = [("", once, context)]
        for commit, subject, commit_context in zip(
            commits, subjects, contexts, strict=True
        ):
            heading = f"{commit[:7]} {subject}"
            parts.append((heading, engine, commit_context))
        result = ValidationEngine.validate_range(parts)
        return EXIT_PASS if result == ValidationResult.PASS else EXIT_FAIL

    outcomes = once.validate_all_detailed(context)
    statuses = [o.status for o in outcomes]
    tools: set[str] = set()
    reports = []
    for commit, subject, commit_context in zip(
        commits, subjects, contexts, strict=True
    ):
        checked = engine.validate_all_detailed(commit_context)
        statuses += [o.status for o in checked]
        report: dict[str, object] = {
            "sha": commit,
            "subject": subject,
            "status": overall_status(o.status for o in checked),
            "checks": [o.to_dict() for o in checked],
        }
        if args.message:
            found = ai_tools_in(commit_context, author=not context.not_a_commit)
            tools.update(found)
            report["ai_tools"] = found
            report["fixed_message"] = _fixed_message(engine, commit_context, checked)
        reports.append(report)
    overall = overall_status(statuses)
    whole: dict[str, object] = {
        "status": overall,
        "warnings": count_warnings(statuses),
        "notices": notices,
        "checks": [o.to_dict() for o in outcomes],
        "commits": reports,
    }
    if args.message:
        whole["ai_tools"] = sorted(tools)
    print(json.dumps(whole, indent=2))
    return EXIT_FAIL if overall == "fail" else EXIT_PASS


def _run_json_output(
    engine: ValidationEngine,
    context: ValidationContext,
    args: argparse.Namespace,
    notices: list[dict[str, str]],
) -> int:
    """Run validation and print JSON output.

    ``notices`` lists each setting that is not in force, the lines printed on
    stderr as the config was read, so that they reach the result and not only
    the terminal.

    When a message is checked, ``ai_tools`` lists the AI tools it names (and,
    for a commit, its author), whatever the policy: what a pull request
    is labelled on. ``fixed_message`` is the text to use in its place, when
    every failure in it can be corrected.
    """
    outcomes: list[CheckOutcome] = engine.validate_all_detailed(context)
    overall = overall_status(o.status for o in outcomes)
    report: dict[str, object] = {
        "status": overall,
        "warnings": count_warnings(o.status for o in outcomes),
        "notices": notices,
        "checks": [o.to_dict() for o in outcomes],
    }
    if args.message:
        report["ai_tools"] = ai_tools_in(context, author=not context.not_a_commit)
        report["fixed_message"] = _fixed_message(engine, context, outcomes)
    print(json.dumps(report, indent=2))
    # Only a failure is an error. A skipped run, or one with no checks,
    # validated nothing, but that is not a policy violation, so it must not
    # turn into a non-zero exit.
    return 1 if overall == "fail" else 0


def _rule_texts(rule: ValidationRule) -> dict[str, str]:
    """A rule's error and suggestion, with no placeholder left in them.

    CC504 and CC505 hold two caps, one for every pull request and one for
    AI-attributed ones, and only a run knows which applies: name both.
    """
    error, suggest = rule.error or "", rule.suggest or ""
    if rule.check in PR_FILES_CHECKS:
        caps = {key: cap for key, cap in rule.value.items() if cap}
        limits = " or ".join(
            f"{cap} (AI-attributed)" if key.startswith("ai_") else str(cap)
            for key, cap in caps.items()
        )
        error = error.format(max_files=limits, max_lines=limits)
        suggest = suggest.format(setting=" or ".join(caps))
    return {"error": error, "suggest": suggest}


def _print_config(
    config: dict,
    sources: dict[str, str],
    rules: list,
    notices: list[dict[str, str]],
) -> None:
    """What ``--print-config`` prints: the policy to follow, before it is broken."""
    report = {
        "settings": config,
        # A setting that is not named here is at its default.
        "sources": sources,
        "notices": notices,
        "rules": [
            {
                "rule_id": rule.rule_id,
                "check": rule.check,
                "severity": rule.severity,
                **_rule_texts(rule),
                "docs_url": rule.docs_url or "",
            }
            for rule in rules
            # ignore_authors builds a rule of its own that reports nothing.
            if rule.rule_id
        ],
    }
    # TOML has dates, JSON does not.
    print(json.dumps(report, indent=2, default=str))


def main() -> int:
    """The main entrypoint of commit-check program."""
    _reconfigure_io()
    parser = _get_parser()
    args = parser.parse_args()

    stdin_reader = StdinReader()

    try:
        if args.pr_title and (
            args.ai_attribution_only
            or args.pr_body
            or args.commit_msg_file
            or args.rev is not None
        ):
            # Each of these names its own text to check; a title is only
            # ever piped in, and stdin cannot be two texts at once.
            parser.error(
                "--pr-title checks a title piped on stdin; it cannot be "
                "combined with --pr-body, --ai-attribution-only, --rev or a "
                "commit message file"
            )
        if args.pr_body and (args.commit_msg_file or args.rev is not None):
            parser.error(
                "--pr-body checks a description piped on stdin; it cannot be "
                "combined with --rev or a commit message file"
            )

        # Handle positional commit_msg_file argument for pre-commit compatibility
        if (
            args.commit_msg_file
            or args.ai_attribution_only
            or args.pr_title
            or args.pr_body
        ):
            args.message = True

        commits: list[str] | None = None
        if args.rev is not None:
            if args.commit_msg_file:
                parser.error(
                    "--rev and a commit message file both name the "
                    "thing to check; pass one or the other"
                )
            repo_error = git_repository_error()
            if repo_error:
                return _report_unreadable_repository(repo_error)
            # Fail here, with the revision named, rather than deep inside a
            # validator where the error would surface as a missing message.
            # A revision can hold two dots itself ("HEAD^{/fix a..b}"), so only what
            # names no single commit is read as a range.
            if git_rev_parse_verify(args.rev):
                pass
            elif ".." in args.rev:
                commits = _commits_in_range(args.rev)
            else:
                print(
                    f"Error: --rev {args.rev!r} does not resolve to a commit "
                    "in this repository",
                    file=sys.stderr,
                )
                return EXIT_CONFIG_ERROR

        if args.pr_files is not None:
            base, dots, head = args.pr_files.partition("...")
            if not (base and dots and head):
                parser.error(
                    "--pr-files takes the pull request as <base>...<head>, "
                    "e.g. origin/main...HEAD"
                )
            repo_error = git_repository_error()
            if repo_error:
                return _report_unreadable_repository(repo_error)
            for end in (base, head):
                if not git_rev_parse_verify(end):
                    print(
                        f"Error: --pr-files {end!r} does not resolve to a commit "
                        "in this repository",
                        file=sys.stderr,
                    )
                    return EXIT_CONFIG_ERROR

        if args.commit_msg_file and not os.path.isfile(args.commit_msg_file):
            # Judging HEAD in its place would answer for a different message.
            # A message's text given here, not a path, is the usual slip.
            print(
                f"Error: no commit message file at {args.commit_msg_file!r}; "
                "to check a message's text, pipe it in: "
                "echo '<message>' | commit-check -m",
                file=sys.stderr,
            )
            return EXIT_CONFIG_ERROR

        # Load and merge configuration from all sources: CLI > Env > TOML > Defaults.
        # Each setting found not to be in force is printed on stderr and
        # collected here, for the JSON result.
        notices: list[dict[str, str]] = []
        sources: dict[str, str] = {}
        config_data = ConfigMerger.from_all_sources(
            args, args.config, notices, sources if args.print_config else None
        )

        # When --no-force-push is explicitly passed, override allow_force_push to
        # False so the rule is built even if the TOML config defaults to True.
        if args.no_force_push:
            config_data.setdefault("push", {})["allow_force_push"] = False
            sources["push.allow_force_push"] = "--no-force-push"

        # Build validation rules from config
        try:
            rule_builder = RuleBuilder(config_data, notices)
            all_rules = rule_builder.build_all_rules()
        except ConfigError as e:
            # The merged dict no longer says which file a setting came from,
            # and ``warn`` has no env or CLI form, so it was the TOML file.
            # An explicit --config is named as the user wrote it; otherwise
            # say which of the default locations was found. A setting that
            # also has a flag and a CCHK_* variable names itself, and is
            # left alone: pointing at a file it may not have come from
            # would send the reader to the wrong place.
            if e.setting:
                raise
            source = args.config or find_config_path()
            raise ConfigError(f"{source}: {e}" if source else str(e)) from e

        if args.print_config:
            _print_config(config_data, sources, all_rules, notices)
            return EXIT_PASS

        # Determine which checks to run
        requested_checks = _get_requested_checks(args)
        if not requested_checks:
            _print_intro(args.config)
            return 0

        # Filter rules to only include requested checks
        filtered_rules = [rule for rule in all_rules if rule.check in requested_checks]

        # Some rules exist only when configured, so a flag whose every rule
        # the config switched off would silently validate nothing — say so
        # instead of letting the quiet pass read as a verdict. (--tag always
        # builds its rule, and the author flags always build theirs.)
        built_checks = {rule.check for rule in filtered_rules}
        for requested, checks, hint in _UNCONFIGURED_HINTS:
            if getattr(args, requested) and built_checks.isdisjoint(checks):
                report_notice(notices, f"--{requested.replace('_', '-')}", hint)

        if commits == []:
            report_notice(
                notices, "--rev", f"no commits in {args.rev}, so none was checked"
            )

        engine = ValidationEngine(filtered_rules)

        # Resolve validation context inputs. With --rev the commit itself is
        # the thing under test, so stdin is never consulted: piping and a
        # revision would name two different subjects for the same checks.
        push_from_pre_commit = False
        if args.rev is not None:
            stdin_content, commit_file_path = None, None
        else:
            stdin_content, commit_file_path = _resolve_commit_message_source(
                args, stdin_reader
            )
            if not args.message:
                stdin_content, push_from_pre_commit = _resolve_stdin_for_non_message(
                    args, stdin_reader
                )

        # Next to --message, piped stdin is the message; other checks read git.
        stdin_is_message = args.message and stdin_content is not None

        if args.rev is None and _reads_repository(
            args, stdin_content, commit_file_path
        ):
            repo_error = git_repository_error()
            if repo_error:
                return _report_unreadable_repository(repo_error)

        if args.fix and not commit_file_path:
            parser.error("--fix rewrites a commit message file; pass one")
        if args.fix and commit_file_path and not args.dry_run:
            _fix_message_file(commit_file_path, filtered_rules, config_data)

        # Reset header state for this run
        print_error_header.has_been_called = False

        context = ValidationContext(
            stdin_text=stdin_content,
            commit_file=commit_file_path,
            rev=args.rev,
            config=config_data,
            no_banner=getattr(args, "no_banner", False),
            compact=getattr(args, "compact", False),
            push_upstream_fallback=args.no_force_push
            and (stdin_content is None or stdin_is_message),
            stdin_is_message=stdin_is_message,
            push_from_pre_commit=push_from_pre_commit,
            not_a_commit=args.ai_attribution_only or args.pr_title or args.pr_body,
            pr_range=args.pr_files,
        )

        # Run validation – choose output mode based on --format
        output_format: str = getattr(args, "output_format", "text")
        if commits is not None:
            exit_code = _run_range(filtered_rules, commits, context, args, notices)
        elif output_format == "json":
            exit_code = _run_json_output(engine, context, args, notices)
        else:
            result = engine.validate_all(context)
            exit_code = EXIT_PASS if result == ValidationResult.PASS else EXIT_FAIL

        if args.dry_run and exit_code == EXIT_FAIL:
            # The checks ran and their findings are printed above; only the
            # verdict is softened, so a team can preview a rule set in CI
            # without being blocked by it. Say so, or the green exit reads
            # as a pass.
            print(
                "⊘ dry run: a check failed, but --dry-run forces exit code 0",
                file=sys.stderr,
            )
            return EXIT_PASS
        return exit_code

    except (FileNotFoundError, ConfigError) as e:
        # Nothing was validated, so this is not a verdict on the commit.
        print(f"Error: {e}", file=sys.stderr)
        return EXIT_CONFIG_ERROR
    except Exception as e:  # noqa: BLE001 - last resort: report it, no traceback
        # Some exceptions carry no text (MemoryError, a bare KeyError()), and
        # "Error: " on its own says nothing; name the type instead.
        print(f"Error: {str(e) or type(e).__name__}", file=sys.stderr)
        return EXIT_FAIL


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
