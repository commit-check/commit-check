"""Git queries (branch, commits, files, identities, push ranges) and the
terminal rendering of failures (header, quoted message, hyperlinks)."""

from __future__ import annotations

import os
import re
import subprocess
import sys
from collections.abc import Iterable, Sequence
from pathlib import Path
from subprocess import CalledProcessError

from commit_check import BOLD, DIM, GREEN, RED, RESET_COLOR, YELLOW
from commit_check.rules_catalog import display_name

# C0 and C1 control characters, and DEL, except the newline and tab that a
# multi-line commit message legitimately carries.
_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")


def printable(text: str) -> str:
    """Make commit-controlled text safe to print as terminal or CI-log text.

    The values printed on failure come from whoever wrote the commit, branch
    or tag. Printed raw, an escape sequence in them drives the reader's
    terminal (OSC 52 can write the clipboard), and a line beginning with
    ``::`` is a GitHub Actions workflow command, able to forge annotations
    or mask log text. So control characters are shown as ``\\xNN`` escapes,
    and such a line gets a backslash before its ``::`` — the runner ignores
    leading whitespace, so indenting it would not be enough. The runner also
    reads the older ``##[command]`` form anywhere in a line, so ``##[`` is
    broken up the same way. JSON output is escaped by the encoder and does
    not pass through here.
    """
    if text.isprintable() and "::" not in text and "##[" not in text:
        return text  # nothing to escape: the common case
    text = _CONTROL_CHARS.sub(lambda m: f"\\x{ord(m.group()):02x}", text)
    text = text.replace("##[", "#\\#[")
    return "\n".join(
        line.replace("::", "\\::", 1) if line.lstrip().startswith("::") else line
        for line in text.split("\n")
    )


def _print_failure(
    check: dict,
    actual: str,
    no_banner: bool = False,
    compact: bool = False,
    value_shown: bool = False,
) -> None:
    """Print a standardized failure message.

    ``value_shown`` says the value is already on screen, quoted above the
    blocks by :func:`print_quoted_message`, so the block's first line names
    the rule only instead of repeating the value.

    A rule whose ``severity`` is ``"warn"`` prints the same block with the
    word ``warning`` in place of ``failed``, no rejection header, and one
    closing line saying the run is not failed by it.
    """
    rule_id = check.get("rule_id", "")
    warn = check.get("severity") == "warn"
    # A list of findings, one a line, under a head such as "3 settings".
    head = check.get("value_head")
    items = actual.splitlines() if head else []
    if compact:
        compact_value = printable(actual.splitlines()[0]) if actual else actual
        if len(items) > 1:
            compact_value += f" (+{len(items) - 1} more)"
        name = display_name(check["check"])
        label = f"{rule_id} {name}" if rule_id else name
        print(f"[{'WARN' if warn else 'FAIL'}] {label}: {compact_value}")
        return
    # The header announces a rejection; a warning rejects nothing.
    if not warn and not no_banner and not print_error_header.has_been_called:
        print_error_header(rejection_headline([check["check"]]))
    docs_url = check.get("docs_url", "") or ""
    # The value, and an error or suggestion built from it, are the commit's
    # text; see printable() for why they are not printed raw.
    print_error_message(
        check["check"],
        printable(check.get("error", "")),
        printable(head or actual),
        items=[printable(item) for item in items],
        rule_id=rule_id,
        docs_url=docs_url,
        warn=warn,
        spec_name=check.get("spec_name", "") or "",
        spec_url=check.get("spec_url", "") or "",
        show_value=not value_shown,
    )
    if check.get("suggest"):
        print_suggestion(printable(check["suggest"]))
    # When the ID above is already a link, repeating the URL only adds a line
    # to read. Without hyperlink support — a pipe, a CI log — it is the only
    # way the reader gets the address at all, so it stays.
    if docs_url and not (rule_id and supports_hyperlinks()):
        print(
            f"{_DETAIL_INDENT}{DIM}Docs:{RESET_COLOR}    {DIM}{docs_url}{RESET_COLOR}"
        )
    if warn:
        print(
            f"{_DETAIL_INDENT}{DIM}This rule is set to warn in the config; "
            f"it does not fail the run.{RESET_COLOR}"
        )
    # Blank line closes the whole block, rather than splitting it before the
    # documentation link.
    print()


# Where CI systems name the branch under test. Their checkouts are usually a
# detached HEAD, where git has no branch to report. Tried in order: within
# one system, a pull or merge request's source branch comes first, because
# the plain branch variable of such a build names something else.
_CI_BRANCH_VARIABLES = (
    "GITHUB_HEAD_REF",  # GitHub Actions, pull request
    "GITHUB_REF_NAME",  # GitHub Actions, push; the tag, on a tag push
    "CI_MERGE_REQUEST_SOURCE_BRANCH_NAME",  # GitLab CI, merge request pipeline
    "CI_COMMIT_BRANCH",  # GitLab CI, branch pipeline
    "BITBUCKET_BRANCH",  # Bitbucket Pipelines
    "SYSTEM_PULLREQUEST_SOURCEBRANCH",  # Azure Pipelines, pull request
    "BUILD_SOURCEBRANCH",  # Azure Pipelines, branch build
)

# Jenkins multibranch names are generic enough to be set by hand elsewhere,
# so they are read only inside a Jenkins build, and not in a tag build, where
# BRANCH_NAME is the tag (TAG_NAME is set too).
_JENKINS_BRANCH_VARIABLES = (
    "CHANGE_BRANCH",  # pull request source branch
    "BRANCH_NAME",  # branch build; "PR-24" on a pull request
)


def _ci_branch_name() -> str:
    """The branch a CI system says it is building, or ``""``.

    Azure Pipelines gives full refs (``refs/heads/feature/tools``); the branch
    is what follows ``refs/heads/``. Any other ref — a tag, a pull request's
    merge ref — names no branch and is passed over. So is ``GITHUB_REF_NAME``
    in a GitHub Actions tag build (``GITHUB_REF_TYPE=tag``), where it holds
    the tag.
    """
    names: tuple[str, ...] = _CI_BRANCH_VARIABLES
    if os.getenv("GITHUB_REF_TYPE") == "tag":
        names = tuple(name for name in names if name != "GITHUB_REF_NAME")
    if os.getenv("JENKINS_URL") and not os.getenv("TAG_NAME"):
        names += _JENKINS_BRANCH_VARIABLES
    for name in names:
        value = (os.getenv(name) or "").strip()
        if value.startswith("refs/heads/"):
            value = value.removeprefix("refs/heads/")
        elif value.startswith("refs/"):
            continue
        if value:
            return value
    return ""


def ci_source_commit() -> str:
    """The pull request's own last commit, when a CI system builds a merge.

    Bitbucket Pipelines merges the destination branch into the local source
    branch before a pull request step runs, and a GitLab merged results
    pipeline checks out a merge of the two. Either way the checkout already
    contains the target, so asking whether the branch is rebased onto it
    always says yes. The commit each system names instead is the branch tip
    the author pushed: ``BITBUCKET_COMMIT`` in a pull request step
    (``BITBUCKET_PR_ID`` set), ``CI_MERGE_REQUEST_SOURCE_BRANCH_SHA`` in a
    merged results pipeline (empty in other merge request pipelines, which
    check out the branch tip itself). ``""`` when neither applies.
    """
    if os.getenv("BITBUCKET_PR_ID"):
        return (os.getenv("BITBUCKET_COMMIT") or "").strip()
    return (os.getenv("CI_MERGE_REQUEST_SOURCE_BRANCH_SHA") or "").strip()


def get_branch_name() -> str:
    """Identify current branch name.
    .. note::
        With Git 2.22 and above supports `git branch --show-current`
        Please open an issue at https://github.com/commit-check/commit-check/issues
        if you encounter any issue.

    On a detached HEAD — the usual CI checkout — git reports no branch, so
    the name comes from the CI system's environment (GitHub Actions, GitLab
    CI, Bitbucket Pipelines, Azure Pipelines, Jenkins), and is ``HEAD``
    when none names one.

    :returns: A `str` describing the current branch name.
    :raises ValueError: when the name is not valid UTF-8.
    """
    try:
        # Git 2.22 and above supports `git branch --show-current`
        commands = ["git", "branch", "--show-current"]
        branch_name = cmd_output(commands)
    except CalledProcessError:
        branch_name = ""

    # The name is given back to git, and one with a replaced character could
    # be the name of another branch.
    if "\ufffd" in branch_name:
        raise ValueError(f"the branch name {branch_name.strip()!r} is not valid UTF-8")

    if not branch_name:
        branch_name = _ci_branch_name() or "HEAD"
    return branch_name.strip()


def get_tags_at(rev: str = "HEAD") -> list[str]:
    """List the tags pointing at a revision.

    :param rev: Revision whose tags to list, ``HEAD`` by default.
    :returns: Tag names pointing at the revision, oldest first. When the
        repository has none there but the run is a GitHub Actions tag build
        (``GITHUB_REF_TYPE=tag``) checking that build's own revision, the
        pushed tag name from ``GITHUB_REF_NAME`` stands in — a shallow or
        partial checkout may not carry the tag ref even though the workflow
        was triggered by it.
    """
    # Run git directly: cmd_output() returns stderr text on a nonzero exit,
    # and a git diagnostic must not be parsed as a tag name.
    result = subprocess.run(
        ["git", "tag", "--points-at", rev],
        capture_output=True,
        check=False,
        encoding="utf-8",
    )
    output = result.stdout if result.returncode == 0 else ""

    tags = [line.strip() for line in output.splitlines() if line.strip()]
    if (
        not tags
        and os.getenv("GITHUB_REF_TYPE") == "tag"
        # Only the workflow's own revision may borrow the event's tag name:
        # with --rev at another commit the pushed tag says nothing about it.
        and rev in ("HEAD", os.getenv("GITHUB_SHA"))
    ):
        ref_name = os.getenv("GITHUB_REF_NAME", "").strip()
        if ref_name:
            tags = [ref_name]
    return tags


_SIZE_UNITS = {"B": 1, "KB": 1024, "MB": 1024**2, "GB": 1024**3}


def parse_size(value) -> int | None:
    """Parse a human file size into bytes.

    Accepts an ``int`` (bytes) or a string with an optional binary unit
    suffix — ``"5MB"``, ``"500 KB"``, ``"1gb"``, ``"12345"`` — where
    ``KB``/``MB``/``GB`` are powers of 1024.

    :param value: The configured size.
    :returns: The size in bytes, or ``None`` when the value is empty,
        non-positive, or not a size at all — an unusable limit disables the
        rule rather than failing every file.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    if not isinstance(value, str):
        return None

    text = value.strip().upper().replace(" ", "")
    if not text:
        return None
    for suffix, factor in sorted(_SIZE_UNITS.items(), key=lambda kv: -len(kv[0])):
        if text.endswith(suffix):
            number = text[: -len(suffix)]
            break
    else:
        number, factor = text, 1
    try:
        size = int(float(number) * factor)
    except (ValueError, OverflowError):
        return None
    return size if size > 0 else None


def format_size(size: int) -> str:
    """Render a byte count with the largest fitting binary unit."""
    for suffix in ("GB", "MB", "KB"):
        factor = _SIZE_UNITS[suffix]
        if size >= factor:
            value = size / factor
            text = f"{value:.1f}".rstrip("0").rstrip(".")
            return f"{text} {suffix}"
    return f"{size} B"


#: Cap on the characters of pathspec arguments handed to one ``git ls-tree``.
#: Windows refuses a command line over 32 KiB, and a batch that overflows
#: would drop the files it carried from the checked set.
_LS_TREE_ARG_BUDGET = 24_000

#: Cap on the number of pathspecs in one batch, independent of their length.
_LS_TREE_BATCH = 500


def _pathspec_batches(paths: list[str]) -> list[list[str]]:
    """Group paths into ``git ls-tree`` pathspec batches.

    Batches are bounded by both count and total length: a commit can touch
    more files than one command line holds, and a few very long paths can
    overflow it well before the count cap.

    ``:(top,literal)`` keeps each path a literal path anchored at the
    repository root — literal because a file name may contain glob
    characters, top because pathspecs are otherwise read relative to the
    current directory, which would match nothing when commit-check runs
    from a subdirectory.
    """
    batches: list[list[str]] = []
    batch: list[str] = []
    budget = 0
    for path in paths:
        spec = f":(top,literal){path}"
        if batch and (
            len(batch) >= _LS_TREE_BATCH or budget + len(spec) > _LS_TREE_ARG_BUDGET
        ):
            batches.append(batch)
            batch, budget = [], 0
        batch.append(spec)
        budget += len(spec) + 1
    if batch:
        batches.append(batch)
    return batches


def _blob_sizes(output: str) -> list[tuple[str, int]]:
    """Parse ``git ls-tree -l -z`` output into ``(path, size)`` pairs.

    Non-blob entries such as submodules carry ``-`` where a size belongs
    and are left out.
    """
    files: list[tuple[str, int]] = []
    for entry in output.split("\0"):
        if "\t" not in entry:
            continue
        header, path = entry.split("\t", 1)
        # <mode> <type> <sha> <size>
        fields = header.split()
        if len(fields) == 4 and fields[1] == "blob" and fields[3].isdigit():
            files.append((path, int(fields[3])))
    return files


def get_commit_files(rev: str = "HEAD") -> list[tuple[str, int]]:
    """List the files a commit touches, with their sizes at that commit.

    Deletions are excluded — removing a file adds nothing to police — and so
    are non-blob entries such as submodules. Sizes are the blob sizes as of
    the commit, not whatever the working tree holds now.

    For a merge commit the files are those the merge brings onto the branch
    it lands on: the diff against its first parent. A merge is diffed
    explicitly against that parent rather than with ``-m``, which emits a
    diff per parent — that would both repeat a path and drag in files the
    *other* parent already carried, failing a merge over a file it never
    introduced.

    :param rev: Revision whose changed files to list, ``HEAD`` by default.
    :returns: ``(path, size_in_bytes)`` pairs, empty when the revision does
        not resolve, touches nothing, or cannot be measured.
    """
    # "<sha> <parent>..." — names the first parent and says whether there is
    # one, in a single call that also rejects an unresolvable revision.
    lineage = subprocess.run(
        ["git", "rev-list", "--parents", "-n", "1", rev],
        capture_output=True,
        check=False,
        encoding="utf-8",
    )
    if lineage.returncode != 0:
        return []
    parents = lineage.stdout.split()[1:]
    # A root commit has nothing to diff against, so --root compares it to
    # the empty tree; anything else is a two-tree diff against parent one.
    scope = ["--root", rev] if not parents else [parents[0], rev]

    diff = subprocess.run(
        [
            "git",
            "diff-tree",
            "--no-commit-id",
            "--name-only",
            "--diff-filter=d",
            "-r",
            "-z",
            *scope,
        ],
        capture_output=True,
        check=False,
        encoding="utf-8",
    )
    if diff.returncode != 0:
        return []
    paths = [p for p in diff.stdout.split("\0") if p]
    if not paths:
        return []

    files: list[tuple[str, int]] = []
    for batch in _pathspec_batches(paths):
        try:
            tree = subprocess.run(
                ["git", "ls-tree", "-r", "-l", "-z", "--full-tree", rev, "--", *batch],
                capture_output=True,
                check=False,
                encoding="utf-8",
            )
        except OSError:
            # An unrunnable command line (length limits, missing git) leaves
            # this batch unmeasured; see below for why that ends the lookup.
            return []
        if tree.returncode != 0:
            # A partial result would under-report: the rules would pass on
            # the files that were measured while the rest went unchecked.
            # Report nothing instead, which the validators surface as a skip
            # ("not validated") rather than a silent pass.
            return []
        files.extend(_blob_sizes(tree.stdout))
    return files


def _git_stdout(*args: str) -> str | None:
    """What ``git <args>`` prints, or ``None`` when it fails."""
    result = subprocess.run(
        ["git", *args],
        capture_output=True,
        check=False,
        encoding="utf-8",
        errors="replace",
    )
    return result.stdout if result.returncode == 0 else None


def _pull_request_diff(base: str, head: str, *options: str) -> str | None:
    """``git diff <options>`` from the merge base of *base* and *head* to *head*.

    ``None`` when the two have no merge base in this clone, as when it is too
    shallow to reach it, or git cannot diff them.
    """
    merge_base = _git_stdout("merge-base", "--end-of-options", base, head)
    if not merge_base:
        return None
    return _git_stdout(
        "diff",
        "--no-ext-diff",
        # diff.relative and diff.ignoreSubmodules would leave files out.
        "--no-relative",
        "--ignore-submodules=none",
        "--find-renames",
        "-z",
        *options,
        "--end-of-options",
        merge_base.strip(),
        head,
        "--",
    )


def count_changed_files(base: str, head: str) -> int | None:
    """How many files *head* changes since its merge base with *base*.

    Counted as a forge's "Files changed" tab counts them: added, changed and
    deleted files each once, a rename once, a file added and removed again
    not at all. ``None`` when the two have no merge base in this clone, as
    when it is too shallow to reach it, or git cannot diff them.
    """
    paths = _pull_request_diff(base, head, "--name-only")
    if paths is None:
        return None
    return len([p for p in paths.split("\0") if p])


#: Lock files: written by a package manager, not by the author, and often
#: thousands of lines for a one-line dependency change. CC505 leaves their
#: lines out, matched by file name in any folder.
LOCK_FILES = frozenset(
    {
        "Cargo.lock",
        "Gemfile.lock",
        "Package.resolved",
        "Pipfile.lock",
        "Podfile.lock",
        "bun.lock",
        "composer.lock",
        "flake.lock",
        "go.sum",
        "gradle.lockfile",
        "mix.lock",
        "npm-shrinkwrap.json",
        "package-lock.json",
        "packages.lock.json",
        "pdm.lock",
        "pnpm-lock.yaml",
        "poetry.lock",
        "pubspec.lock",
        "uv.lock",
        "yarn.lock",
    }
)


def count_changed_lines(base: str, head: str) -> int | None:
    """How many lines *head* adds and removes since its merge base with *base*.

    Each added and each removed line counts once, as a forge's "+ / −" count
    does, except in :data:`LOCK_FILES`. A binary file, and a file renamed
    without a change, add none. ``None`` as for :func:`count_changed_files`.
    """
    stat = _pull_request_diff(base, head, "--numstat")
    if stat is None:
        return None
    total = 0
    # With -z a line is "<added>\t<removed>\t<path>\0", or for a rename
    # "<added>\t<removed>\t\0<old path>\0<new path>\0".
    fields = iter(stat.split("\0"))
    for entry in fields:
        if not entry:
            continue
        added, removed, path = entry.split("\t", 2)
        if not path:
            next(fields, "")  # the old path
            path = next(fields, "")
        if added == "-" or path.rsplit("/", 1)[-1] in LOCK_FILES:
            continue
        total += int(added) + int(removed)
    return total


def get_range_authors_and_messages(base: str, head: str) -> list[tuple[str, str, str]]:
    """``(author name, author email, message)`` of each commit in *base*..*head*."""
    log = _git_stdout(
        *PLAIN_LOG,
        "-z",
        "--format=%an%x1f%ae%x1f%B",
        "--end-of-options",
        f"{base}..{head}",
        "--",
    )
    commits = []
    for entry in (log or "").split("\0"):
        if entry:
            name, email, message = entry.split("\x1f", 2)
            commits.append((name, email, message))
    return commits


def get_file_text(rev: str, path: str) -> str | None:
    """The contents of *path* as committed in *rev*, or ``None``.

    Read from the commit, not the working tree, for the same reason
    :func:`get_commit_files` measures blob sizes: what is checked is what
    was committed. Bytes that are not UTF-8 are replaced rather than
    refused; the files read this way are config files, and a stray byte in
    a comment should not hide the settings around it.
    """
    result = subprocess.run(
        ["git", "cat-file", "blob", f"{rev}:{path}"],
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        return None
    return result.stdout.decode("utf-8", errors="replace")


def get_push_commits(local_sha: str, remote_sha: str) -> list[str]:
    """List the commits a push introduces, newest first.

    A pre-push hook is told both ends of what is being pushed. Checking only
    the tip would let anything committed earlier in the same push through,
    so the range the remote does not have yet is what gets checked.

    :param local_sha: The sha being pushed.
    :param remote_sha: What the remote currently has, all zeroes for a new ref.
    :returns: The commit shas in the pushed range; where the remote's sha is
        unknown to this clone, the commits no remote-tracking ref reaches;
        the tip alone if neither can be computed.
    """
    # A new ref carries every commit the remote cannot already reach.
    unreached = [local_sha, "--not", "--remotes"]
    if set(remote_sha) == {"0"}:
        ranges = [unreached]
    else:
        # A forced push over commits never fetched names a remote sha this
        # clone lacks, and the range from it cannot be read. What no
        # remote-tracking ref reaches is then the nearest answer, and it still
        # covers the commits before the tip.
        ranges = [[f"{remote_sha}..{local_sha}"], unreached]
    for args in ranges:
        result = subprocess.run(
            ["git", "rev-list", *args],
            capture_output=True,
            check=False,
            encoding="utf-8",
        )
        if result.returncode == 0:
            return [line for line in result.stdout.split() if line]
    # Neither can be computed; that still leaves the tip worth checking.
    return [local_sha]


def get_upstream_branch() -> str:
    """Return the configured upstream ref for the current branch.

    :returns: The upstream tracking ref (e.g. ``origin/main``), or "" if none
        is configured.
    """
    result = subprocess.run(
        ["git", "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{upstream}"],
        capture_output=True,
        check=False,
        encoding="utf-8",
    )
    if result.returncode == 0 and result.stdout:
        return result.stdout.strip()
    return ""


def get_upstream_remote_sha(upstream_ref: str) -> str:
    """Return the current remote SHA for an upstream ref when available.

    :param upstream_ref: An upstream tracking ref (e.g. ``origin/main``).
    :returns: The 40-character remote SHA, or "" if not available.
    """
    parts = upstream_ref.split("/", 1)
    if len(parts) != 2:
        return ""

    remote_name, branch_name = parts
    return get_remote_branch_sha(remote_name, branch_name)


def get_remote_branch_sha(remote_name: str, branch_name: str) -> str:
    """Return the current remote SHA for a branch when available.

    :param remote_name: Git remote name, e.g. ``origin``.
    :param branch_name: Branch name on the remote, e.g. ``main``.
    :returns: The 40-character remote SHA, or "" if not available.
    """
    if not remote_name or not branch_name:
        return ""

    result = subprocess.run(
        ["git", "ls-remote", "--exit-code", remote_name, f"refs/heads/{branch_name}"],
        capture_output=True,
        check=False,
        encoding="utf-8",
    )
    if result.returncode != 0 or not result.stdout:
        return ""

    return result.stdout.split()[0].strip()


def fetch_upstream_ref(upstream_ref: str) -> bool:
    """Fetch an upstream branch so its tip commit is available locally.

    :param upstream_ref: An upstream tracking ref (e.g. ``origin/main``).
    :returns: ``True`` if the fetch succeeded, ``False`` otherwise.
    """
    parts = upstream_ref.split("/", 1)
    if len(parts) != 2:
        return False

    remote_name, branch_name = parts
    result = subprocess.run(
        ["git", "fetch", "--quiet", "--no-tags", remote_name, branch_name],
        capture_output=True,
        check=False,
        encoding="utf-8",
    )
    return result.returncode == 0


def get_git_remotes() -> list[str]:
    """Return configured git remote names."""
    result = subprocess.run(
        ["git", "remote"],
        capture_output=True,
        check=False,
        encoding="utf-8",
    )
    if result.returncode != 0 or not result.stdout:
        return []
    return [line.strip() for line in result.stdout.splitlines() if line.strip()]


def fetch_remote_ref(remote_name: str, remote_ref: str) -> bool:
    """Fetch a remote ref so its objects are available locally.

    :param remote_name: The git remote name, e.g. ``origin``.
    :param remote_ref: The full ref name, e.g. ``refs/heads/main``.
    :returns: ``True`` if the fetch succeeded, ``False`` otherwise.
    """
    if not remote_name or not remote_ref:
        return False

    result = subprocess.run(
        ["git", "fetch", "--quiet", "--no-tags", remote_name, remote_ref],
        capture_output=True,
        check=False,
        encoding="utf-8",
    )
    return result.returncode == 0


def has_commits() -> bool:
    """Check if there are any commits in the current branch.
    :returns: `True` if there are commits, `False` otherwise.
    """
    try:
        subprocess.run(
            ["git", "rev-parse", "--verify", "HEAD"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=True,
        )
        return True
    except subprocess.CalledProcessError:
        return False


def git_repository_error() -> str | None:
    """Why git cannot read a repository here, or ``None`` when it can.

    git refuses outright outside a work tree, and in one owned by another
    user unless ``safe.directory`` allows it (a mounted checkout in a
    container, say). Every git call then fails, and each check would read
    that as "nothing to check" and pass the run as skipped, so the reason
    git gives is what the caller reports instead.

    A repository with no commits yet is readable: this asks for the git
    directory, not for HEAD.

    :returns: git's own message, or a sentence saying git could not run.
    """
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--git-dir"],
            capture_output=True,
            check=False,
            encoding="utf-8",
            errors="replace",
        )
    except OSError as e:
        return f"git could not be run: {e}"
    if result.returncode == 0:
        return None
    return result.stderr.strip() or f"git rev-parse exited {result.returncode}"


def git_rev_parse_verify(rev: str) -> bool:
    """Check whether a revision resolves in the current repository.
    :param rev: any revision expression, e.g. ``HEAD^2``

    :returns: `True` if the revision resolves, `False` otherwise.
    """
    try:
        subprocess.run(
            ["git", "rev-parse", "--verify", "--quiet", f"{rev}^{{commit}}"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=True,
        )
        return True
    except subprocess.CalledProcessError:
        return False


def git(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


def resolve_commit(rev: str) -> str:
    """The full id of the commit ``rev`` names, or ``""`` when the clone lacks it."""
    if not rev:
        return ""
    result = git(
        "rev-parse", "--verify", "--quiet", "--end-of-options", f"{rev}^{{commit}}"
    )
    return result.stdout.strip() if result.returncode == 0 else ""


def shallow_ends() -> set[str]:
    """The commits a shallow clone stops at: their parents were not fetched."""
    path = git("rev-parse", "--git-path", "shallow").stdout.strip()
    try:
        return set(Path(path).read_text(encoding="ascii").split())
    except OSError:
        return set()


def is_merge_commit(rev: str = "HEAD") -> bool:
    """Whether git records the commit at *rev* with more than one parent.

    That is what makes a commit a merge, whatever its message says: a merge
    whose message was reworded to ``feat: bring in the parser`` still has
    two parents. The commit itself is read, as it names its parents even
    where a shallow clone stops and the history commands list none.

    :param rev: Revision of the commit, ``HEAD`` by default.
    :returns: `True` for a merge commit; `False` for any other commit, and
        when the revision does not resolve or git cannot run.
    """
    try:
        commit = _git_stdout("cat-file", "commit", rev)
    except OSError:
        return False
    # One "parent <sha>" line each, in the headers before the first blank line.
    headers = (commit or "").partition("\n\n")[0].split("\n")
    return sum(line.startswith("parent ") for line in headers) > 1


def _git_path(name: str) -> str | None:
    """Where git keeps the file *name* of the repository's git directory."""
    try:
        path = _git_stdout("rev-parse", "--git-path", name)
    except OSError:
        return None
    return path.removesuffix("\n") or None if path else None


def is_pending_merge_message(path: str) -> bool:
    """Whether *path* is the message of a merge commit git is making now.

    A commit-msg hook runs before the commit exists, so it has no parents to
    count. While a merge is under way git keeps ``MERGE_HEAD`` in the git
    directory, and the hook is handed ``MERGE_MSG`` (``git merge``) or
    ``COMMIT_EDITMSG`` (``git commit`` after resolving a conflict). Both are
    asked for: a message file from anywhere else says nothing about the merge
    that may happen to be under way in the repository.

    :param path: The commit message file the check was given.
    :returns: `True` when *path* is git's own message file and a merge is in
        progress, `False` otherwise.
    """
    merge_head = _git_path("MERGE_HEAD")
    if not merge_head or not os.path.isfile(merge_head):
        return False
    given = os.path.realpath(path)
    for name in ("MERGE_MSG", "COMMIT_EDITMSG"):
        own = _git_path(name)
        if own and os.path.realpath(own) == given:
            return True
    return False


#: ``git log`` without the signature check that ``log.showSignature`` prints in
#: front of each commit. Set as a config value: git before 2.10 refuses
#: ``--no-show-signature``, and every commit would fail. The output is read as
#: UTF-8, whatever ``i18n.logOutputEncoding`` or ``i18n.commitEncoding`` say.
PLAIN_LOG = (
    "-c",
    "log.showSignature=false",
    "-c",
    "i18n.logOutputEncoding=UTF-8",
    "log",
)

#: What :func:`get_commit_info` answers without asking git, by format and full
#: commit id. An id names one content for good, so an entry is never stale.
_COMMIT_INFO: dict[tuple[str, str], str] = {}

#: The formats the checks read a commit in.
_COMMIT_FORMATS = ("s", "b", "B", "an", "ae", "an%x1f%ae")


def commits_between(base: str, head: str) -> list[str] | None:
    """The ids of the commits *head* adds to *base*, oldest first.

    ``None`` when git cannot list them. Their messages and authors are read
    in the same call, for :func:`get_commit_info`: each rule asks for them
    again, which over a long branch would be hundreds of git calls.
    """
    fields = "%x00".join(("%H", *(f"%{f}" for f in _COMMIT_FORMATS)))
    listed = git(
        *PLAIN_LOG,
        "--reverse",
        f"--format={fields}%x00",
        f"{base}..{head}",
    )
    if listed.returncode != 0:
        return None
    # A message cannot hold a NUL. Git ends each commit with a newline, which
    # lands in front of the next one's id.
    values = listed.stdout.split("\0")[:-1]
    size = 1 + len(_COMMIT_FORMATS)
    commits = []
    for start in range(0, len(values), size):
        sha = values[start].strip()
        commits.append(sha)
        for name, value in zip(
            _COMMIT_FORMATS, values[start + 1 : start + size], strict=True
        ):
            _COMMIT_INFO[name, sha] = value
    return commits


def commits_apart(one: str, other: str) -> list[str]:
    """The ids of the commits that only one of the two revisions holds."""
    return git("rev-list", f"{one}...{other}").stdout.split()


def get_commit_info(format_string: str, sha: str = "HEAD") -> str:
    """Get latest commits information
    :param format_string: could be
        - s  - subject
        - an - author name
        - ae - author email
        - b  - body
        - H  - commit hash
    more: https://git-scm.com/docs/pretty-formats

    :returns: A `str`.
    """
    known = _COMMIT_INFO.get((format_string, sha))
    if known is not None:
        return known
    try:
        commands = [
            "git",
            *PLAIN_LOG,
            "-n",
            "1",
            f"--pretty=format:%{format_string}",
            f"{sha}",
        ]
        output = cmd_output(commands)
    except CalledProcessError:
        output = ""
    return output


def get_git_config_value(key: str) -> str:
    """Get a value from git config.
    :param key: git config key, e.g., 'user.name' or 'user.email'
    :returns: The configured value as a `str`, or empty string if not set.
    """
    try:
        commands = ["git", "config", "--get", key]
        output = cmd_output(commands)
        return output.strip()
    except CalledProcessError:
        return ""


# git's scissors line, after the comment character and a space. ``git commit
# -v`` writes it above the diff, and git drops it and everything below it.
SCISSORS_LINE = "------------------------ >8 ------------------------"

# The characters ``core.commentChar = auto`` chooses from, in git's order.
_AUTO_COMMENT_CHARS = "#;@!$%^&|:"


def _comment_char(lines: list[str]) -> str:
    """The comment character git used when it wrote these message lines.

    ``core.commentChar`` or ``core.commentString`` names it, whichever comes
    last, as git reads them as one setting; ``#`` when unset. ``auto`` lets git
    pick a character no line of the message starts with, and the file does not
    say which: its scissors line names it when there is one, and otherwise
    the comment block git appends ends the file, so the last non-blank line
    names it if it starts with one of the characters git picks from.
    """
    output = cmd_output(
        ["git", "config", "--get-regexp", r"^core\.comment(char|string)$"]
    )
    # Split on the newline git ends each setting with and nothing else: a
    # value may hold a character ``str.splitlines`` breaks on (U+2028).
    settings = [line.partition(" ") for line in output.rstrip("\n").split("\n")]
    # git learned ``core.commentString`` in 2.45; an older one ignores it.
    if any(key == "core.commentstring" for key, _, _ in settings):
        version = re.search(r"(\d+)\.(\d+)", cmd_output(["git", "version"]))
        if version and (int(version[1]), int(version[2])) < (2, 45):
            settings = [s for s in settings if s[0] != "core.commentstring"]
    configured = settings[-1][2] if settings else ""
    # git reads "auto" in any case.
    if configured.lower() != "auto":
        return configured or "#"
    for line in lines:
        if line[:1] in _AUTO_COMMENT_CHARS and line[1:] == f" {SCISSORS_LINE}":
            return line[0]
    last = next((line for line in reversed(lines) if line.strip()), "")
    return last[0] if last[:1] in _AUTO_COMMENT_CHARS else "#"


def _git_keeps_comment_lines(lines: list[str], comment: str) -> bool:
    """Whether git will store the lines that start with the comment character.

    git drops them under the ``strip`` cleanup only, which is its default
    when the message goes through the editor. A message given with ``-m`` or
    ``-F``, or reused by ``--amend --no-edit``, is cleaned of whitespace
    alone, so ``git commit -m "#42 fix the parser"`` records that subject.
    ``commit.cleanup`` names another mode for both cases; a ``--cleanup``
    option on the command line cannot be seen from a hook.

    git sets ``GIT_EDITOR=:`` for the hooks when it opens no editor. Someone
    can set the same value to skip the editor, and git then strips as usual:
    that file ends with the comment block git wrote for the editor, whose
    lines have a space, a tab or nothing after the comment character.

    A message of comment lines alone is kept when its first line is one of
    them: git stores a message given that way, having removed the blank
    lines before it. The block git wrote for the editor starts with a blank
    line, and left alone it is an empty message.
    """
    cleanup = get_git_config_value("commit.cleanup")
    if cleanup == "strip":
        return False
    if cleanup in ("whitespace", "verbatim", "scissors"):
        return True
    if os.environ.get("GIT_EDITOR") != ":":
        return False
    written = [line for line in lines if line.strip()]
    if all(line.startswith(comment) for line in written):
        return bool(lines[0].strip())
    last = written[-1]
    if not last.startswith(comment):
        return True
    return last[len(comment) :][:1] not in ("", " ", "\t")


def split_message_comments(text: str) -> tuple[str, str]:
    """Split a commit message file into the message git will store and the rest.

    git runs the commit-msg hook before it cleans the message, so the file
    still holds the comment block written for the editor and, under ``git
    commit -v``, a scissors line followed by the whole diff. Checking that as
    the message lets a comment satisfy ``require_body`` and a sign-off in the
    diff satisfy ``require_signed_off_by``. The message is what git's cleanup
    leaves: everything from the scissors line on goes, every line that
    starts with the comment character goes when git will drop it (see
    :func:`_git_keeps_comment_lines`), and so do the blank lines left at the
    end. The rest is those comment lines and the scissors block, in order,
    for a caller that writes the file back.
    """
    lines = text.split("\n")
    if lines[-1] == "":
        lines.pop()
    tail: list[str] = []
    # A message with no line that starts with punctuation holds nothing git
    # strips, whatever the comment character (git's are punctuation), so the
    # git call is skipped. That covers a file written by ``git commit -m``.
    if not any(
        line[:1] and not (line[0].isalnum() or line[0].isspace()) for line in lines
    ):
        while lines and not lines[-1].strip():
            lines.pop()
        return "\n".join(lines), ""
    comment = _comment_char(lines)
    scissors = f"{comment} {SCISSORS_LINE}"
    if scissors in lines:
        cut = lines.index(scissors)
        lines, tail = lines[:cut], lines[cut:]
    dropped: list[str] = []
    kept = lines
    if any(line.startswith(comment) for line in lines) and (
        not _git_keeps_comment_lines(lines, comment)
    ):
        kept = [line for line in lines if not line.startswith(comment)]
        dropped = [line for line in lines if line.startswith(comment)]
    while kept and not kept[-1].strip():
        kept.pop()
    return "\n".join(kept), "".join(f"{line}\n" for line in dropped + tail)


def read_commit_message_file(path: str) -> str:
    """Read a commit message file and return the message git will store.

    See :func:`split_message_comments`. Errors from opening the file are
    left to the caller.
    """
    with open(path, encoding="utf-8") as f:
        return split_message_comments(f.read())[0]


def get_git_user_identity() -> tuple[str, str]:
    """The configured ``user.name`` and ``user.email``, in one git call.

    Either part is an empty string when it is not set.
    """
    # cmd_output never raises; an unset key yields an empty output.
    output = cmd_output(["git", "config", "--get-regexp", r"^user\.(name|email)$"])
    identity = {"user.name": "", "user.email": ""}
    for line in output.splitlines():
        key, _, value = line.partition(" ")
        if key in identity:
            identity[key] = value.strip()
    return identity["user.name"], identity["user.email"]


def get_pending_author_identity() -> tuple[str, str]:
    """The author name and email the next commit will carry, or two blanks.

    ``git var GIT_AUTHOR_IDENT`` answers as ``git commit`` would: from
    ``GIT_AUTHOR_NAME`` / ``GIT_AUTHOR_EMAIL`` when they are set (a tool
    that commits under its own name sets them), else from ``user.name`` /
    ``user.email``. With neither, git prints an error, which matches nothing.
    """
    output = cmd_output(["git", "var", "GIT_AUTHOR_IDENT"]).strip()
    match = re.fullmatch(r"(.*) <([^<>\n]*)> \d+ [+-]\d{4}", output)
    if not match:
        return "", ""
    return match.group(1).strip(), match.group(2).strip()


def get_commit_author_identity(sha: str = "HEAD") -> tuple[str, str]:
    """The author name and email of a commit, in one git call."""
    name, _, email = get_commit_info("an%x1f%ae", sha).partition("\x1f")
    return name.strip(), email.strip()


def git_merge_base(target_branch: str, current_branch: str) -> int:
    """Check ancestors for a given commit.
    :param target_branch: target branch
    :param current_branch: default is HEAD

    :returns: 0 if ancestor exists, 1 if not, 128 if git command fails.
    """
    try:
        commands = [
            "git",
            "merge-base",
            "--is-ancestor",
            f"{target_branch}",
            f"{current_branch}",
        ]
        result = subprocess.run(
            commands, capture_output=True, check=False, encoding="utf-8"
        )
        return result.returncode
    except CalledProcessError:
        return 128


def cmd_output(commands: list) -> str:
    """Run command
    :param commands: list of commands

    :returns: Get `str` output.
    """
    # Git takes an author name or a message in any bytes; a strict decode
    # raised on one that is not UTF-8, and nothing was checked.
    result = subprocess.run(
        commands,
        capture_output=True,
        check=False,
        encoding="utf-8",
        errors="replace",
    )
    if result.returncode == 0 and result.stdout is not None:
        return result.stdout
    elif result.stderr != "":
        return result.stderr
    else:
        return ""


def track_print_call(func):
    def wrapper(*args, **kwargs):
        wrapper.has_been_called = True
        return func(*args, **kwargs)

    wrapper.has_been_called = False  # Initialize as False
    return wrapper


#: What the header says was rejected, by the check that failed. A check not
#: listed here is about the commit itself: its message, its author, the files
#: it touches.
_REJECTED_SUBJECTS = {
    "branch": "Branch",
    "merge_base": "Branch",
    "tag": "Tag",
    "no_force_push": "Push",
    "max_changed_files": "Pull request",
    "max_changed_lines": "Pull request",
}

#: Detail lines (explanation, suggestion, docs) sit under the failing value,
#: indented past the marker so the rule IDs form a column to scan down.
_DETAIL_INDENT = "  "


def _symbol(fancy: str, plain: str) -> str:
    """*fancy* when stdout can encode it, else *plain*.

    A Windows console on a legacy code page cannot print every symbol, and a
    failure report that crashes with UnicodeEncodeError reports nothing.
    """
    try:
        fancy.encode(getattr(sys.stdout, "encoding", None) or "ascii")
    except (UnicodeEncodeError, LookupError):
        return plain
    return fancy


def rejection_headline(checks: Iterable[str]) -> str:
    """The header's text, naming what the failing *checks* rejected.

    A developer who pushed a badly named branch reads "Commit rejected" and
    goes looking at their commit, so the line names the branch, tag or push
    when that is what failed. When the failures span more than one of those
    it names none of them rather than the wrong one.
    """
    subjects = {_REJECTED_SUBJECTS.get(check, "Commit") for check in checks}
    if len(subjects) == 1:
        return f"{subjects.pop()} rejected by Commit Check"
    return "Rejected by Commit Check"


@track_print_call
def print_error_header(
    headline: str = "Commit rejected by Commit Check", failed: int = 0
) -> None:
    """Print the one-line rejection header, then a blank line.

    :param headline: the text, from :func:`rejection_headline`
    :param failed: how many enforced checks failed; named when given
    """
    count = ""
    if failed:
        noun = "check" if failed == 1 else "checks"
        count = f" {DIM}· {failed} {noun} failed{RESET_COLOR}"
    print(f"{BOLD}{RED}{_symbol('✖', 'x')} {headline}{RESET_COLOR}{count}")
    print()


def print_heading(heading: str) -> None:
    """Print the line that says which commit the failures below it are in."""
    print(f"{BOLD}{printable(heading)}{RESET_COLOR}")


#: Terminals known to render OSC 8 hyperlinks, by ``TERM_PROGRAM``.
_HYPERLINK_TERM_PROGRAMS = frozenset(
    {"iTerm.app", "WezTerm", "vscode", "Hyper", "ghostty", "rio"}
)


def supports_hyperlinks() -> bool:
    """Whether the terminal renders OSC 8 hyperlinks.

    A terminal that does not understand the escape sequence may print its
    payload as visible junk, so this errs towards saying no. The signals are
    the ones the wider tooling ecosystem settled on, which is why a link that
    works in ``ruff`` works here too.

    Piped or redirected output always says no: the sequence would end up in
    the file, and a CI log is read as plain text.

    ``FORCE_HYPERLINK`` overrides the detection in both directions, following
    the convention ``FORCE_COLOR`` established: ``0`` turns links off even on a
    terminal that renders them, any other value turns them on.
    """
    forced = os.environ.get("FORCE_HYPERLINK")
    if forced:
        return forced != "0"
    if not sys.stdout.isatty():
        return False
    if os.environ.get("TERM") == "dumb":
        return False
    if os.environ.get("TERM_PROGRAM") in _HYPERLINK_TERM_PROGRAMS:
        return True
    if "kitty" in os.environ.get("TERM", ""):
        return True
    # GNOME Terminal and the other VTE-based terminals, from 0.50 onwards.
    try:
        return int(os.environ.get("VTE_VERSION", "0")) >= 5000
    except ValueError:
        return False


def hyperlink(text: str, url: str) -> str:
    """Wrap ``text`` in an OSC 8 hyperlink pointing at ``url``."""
    return f"\033]8;;{url}\033\\{text}\033]8;;\033\\"


def print_error_message(
    check_type: str,
    error: str,
    reason: str,
    rule_id: str = "",
    docs_url: str = "",
    warn: bool = False,
    spec_name: str = "",
    spec_url: str = "",
    show_value: bool = True,
    items: Sequence[str] = (),
) -> None:
    """Print error message.

    :param check_type: the check that failed, e.g. ``subject_imperative``
    :param error: the human-readable explanation of the failure
    :param reason: the offending value
    :param rule_id: stable rule ID, e.g. ``CC003`` (omitted when empty)
    :param docs_url: the rule's documentation, linked from the ID when the
        terminal supports it
    :param warn: the rule is reported, not enforced: say ``warning`` rather
        than ``failed``, and colour the value as a caution, not an error
    :param spec_name: name of the specification mentioned in ``error``, linked
        from the name when the terminal supports it
    :param spec_url: address of that specification; ``error`` carries it as a
        trailing ``. See {spec_url}``, dropped once the name is a link
    :param show_value: print ``reason`` after the verdict; off when the value
        is already quoted above, so the line names the rule only
    :param items: what ``reason`` counts, such as ``3 settings``: printed
        one a line under the verdict, before the explanation

    :returns: Give error messages to user
    """
    name = display_name(check_type)
    label = rule_id
    if rule_id and docs_url and supports_hyperlinks():
        label = hyperlink(rule_id, docs_url)
    prefix = f"{BOLD}{label}{RESET_COLOR} " if rule_id else ""
    if warn:
        marker, verdict, colour = _symbol("▲", "!"), "warning", YELLOW
    else:
        marker, verdict, colour = _symbol("✖", "x"), "failed", RED
    head = (
        f"{colour}{marker}{RESET_COLOR} {prefix}{YELLOW}{name}{RESET_COLOR} {verdict}"
    )
    if show_value:
        # A whole commit message is the value of several rules; its subject
        # names the commit, and the rest would push the explanation off the
        # screen.
        first, _, rest = reason.partition("\n")
        more = sum(1 for line in rest.splitlines() if line.strip())
        tail = ""
        if more:
            tail = f" {DIM}(+{more} more line{'s' if more > 1 else ''}){RESET_COLOR}"
        head += f": {colour}{first}{RESET_COLOR}{tail}"
    print(head)
    bullet = _symbol("•", "-")
    for item in items:
        print(f"{_DETAIL_INDENT}{colour}{bullet} {item}{RESET_COLOR}")
    if error:
        # Same trade-off as the Docs: line above — once the spec name is a
        # link, spelling out its address only adds noise; without hyperlink
        # support the untouched text is how the reader gets the URL at all.
        if spec_name and spec_url and supports_hyperlinks():
            error = error.replace(f". See {spec_url}", "")
            error = error.replace(spec_name, hyperlink(spec_name, spec_url))
        print(f"{_DETAIL_INDENT}{error}")


#: Lines of a quoted message shown before the rest is folded into one
#: ``…`` line. A line a rule points at is shown wherever it is.
_QUOTE_MAX_LINES = 12


def print_quoted_message(
    message: str, marked: Iterable[int] = (), missing: Iterable[str] = ()
) -> None:
    """Print a commit message once, in a gutter, above the rules it failed.

    Several rules read the same message. Quoting it here lets each failure
    block name its rule without repeating the message, and the lines a rule
    points at (the ``marked`` line numbers, from 0) are shown in red, the
    way a diff shows what to change. Lines a rule requires and the message
    lacks (a ``Signed-off-by`` trailer) follow in green, marked missing.
    """
    lines = printable(message).split("\n")
    while lines and not lines[-1].strip():
        lines.pop()
    marked = set(marked)
    shown = set(range(min(len(lines), _QUOTE_MAX_LINES))) | marked
    bar = f"{DIM}{_symbol('│', '|')}{RESET_COLOR}"
    folded = 0
    for number, line in enumerate(lines):
        if number not in shown:
            folded += 1
            continue
        if folded:
            print(f"{_DETAIL_INDENT}{bar} {DIM}… {folded} more{RESET_COLOR}")
            folded = 0
        if number in marked:
            line = f"{RED}{line}{RESET_COLOR}"
        print(f"{_DETAIL_INDENT}{bar} {line}".rstrip())
    if folded:
        print(f"{_DETAIL_INDENT}{bar} {DIM}… {folded} more{RESET_COLOR}")
    for line in missing:
        note = f"{DIM}{_symbol('←', '<-')} missing{RESET_COLOR}"
        print(f"{_DETAIL_INDENT}{bar} {GREEN}{printable(line)}{RESET_COLOR}  {note}")
    print()


def print_suggestion(suggest: str) -> None:
    """Print suggestion to user
    :param suggest: what message to print out
    """
    if suggest:
        print(
            f"{_DETAIL_INDENT}{BOLD}{GREEN}Suggest:{RESET_COLOR} {GREEN}{suggest}{RESET_COLOR}"
        )
