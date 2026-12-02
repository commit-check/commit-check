"""How much of a branch's history AI tools helped write: ``commit-check-report``.

Reads only git, so it answers the same on GitHub, GitLab, Bitbucket Cloud
and Bitbucket Data Center: walk the branch's first-parent history in a
date range, take every merge (and every squash that names its pull
request) as a pull request, and sort each pull request and commit into
three: an AI tool shows in it, it says no AI tool helped
(``Assisted-by: none``), or it says nothing.

It counts the traces a commit carries: a disclosure trailer, a tool as
co-author or author, a vendor's own mark. Help that left no trace is not
seen, so the AI share is a floor. ``require_ai_disclosure`` in the
``[commit]`` config turns "says nothing" into a failure, which is what
makes the floor the real number.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import re
import subprocess
import sys
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime

from commit_check import BOLD, DEFAULT_AI_DISCLOSURE_TRAILERS, DIM, RESET_COLOR
from commit_check.ai_signatures import (
    detect_ai_author,
    detect_ai_signatures,
    find_trailers,
    is_none_disclosure,
)
from commit_check.ai_signatures_data import (
    GENERIC_AI,
    PERSON_TRAILER_KEYS,
    ROLE_DISCLOSURE,
)
from commit_check.config import ConfigError
from commit_check.config_merger import ConfigMerger
from commit_check.engine import (
    is_autosquash_subject,
    is_merge_subject,
    is_revert_subject,
)
from commit_check.main import _VersionAction

#: What a pull request or commit is, as the report sorts it.
AI = "ai"
NONE = "none"
UNDECLARED = "undeclared"

#: How each one is named in the text report.
STATUS_NAMES = {
    AI: "AI-assisted",
    NONE: "No AI (declared)",
    UNDECLARED: "Not declared",
}

# The pull request a merge or squash commit names, by the message each forge
# writes by default. GitHub and Bitbucket Data Center merges (and Data
# Center squashes) start "Merge pull request #12"; Bitbucket Cloud writes
# "Merged in <branch> (pull request #12)"; a GitHub squash ends its subject
# with "(#12)"; GitLab ends the message with "See merge request group/x!12",
# or with the request's URL in recent versions.
_REQUEST_PATTERNS = (
    re.compile(r"^Merge pull request #(\d+)\b"),
    re.compile(r"^Merged in \S+ \(pull request #(\d+)\)"),
    re.compile(r"\(#(\d+)\)$"),
)
_GITLAB_REQUEST = re.compile(
    r"^See merge request \S*(?:!|/-/merge_requests/)(\d+)\s*$", re.MULTILINE
)
#: A subject a forge wrote for a merge or squash, not the request's title.
_FORGE_SUBJECT = re.compile(
    r"^(?:Merge pull request #\d+|Merged in \S+ \(pull request #)"
)
#: Where a merge message's list of merged commits, or its trailers, begin.
_NOT_A_TITLE = re.compile(
    r"^(?:\* commit |commit [0-9a-f]{7,}|Squashed commit|Merge in |See merge request "
    r"|[A-Za-z][\w-]*-by:\s)"
)
_SQUASH_SUFFIX = re.compile(r"\(#\d+\)$")

#: What a spreadsheet would read as the start of a formula.
_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")

#: Fields end in NUL, and ``git log -z`` ends each commit in one: no
#: commit message can hold a NUL, so none can break a record in two.
_FIELDS = ("%H", "%P", "%cI", "%aN", "%aE", "%B")
_LOG_FORMAT = "%x00".join(_FIELDS)


class Stop(Exception):
    """The report cannot be made; the message says why."""


@dataclass
class Commit:
    sha: str
    parents: list[str]
    date: str
    author_name: str
    author_email: str
    message: str

    @property
    def subject(self) -> str:
        return self.message.split("\n", 1)[0]

    @property
    def written_by_git(self) -> bool:
        """A merge, revert or fixup commit: git wrote it, nobody declares it."""
        subject = self.subject
        return (
            len(self.parents) > 1
            or is_merge_subject(subject)
            or is_revert_subject(subject)
            or is_autosquash_subject(subject)
        )


@dataclass
class Finding:
    """What one commit says about AI assistance."""

    tools: list[str]
    says_none: bool

    @property
    def status(self) -> str:
        if self.tools:
            return AI
        return NONE if self.says_none else UNDECLARED


@dataclass
class PullRequest:
    number: str  # "" when the merge names none
    title: str
    merged: str
    sha: str
    commits: list[Commit] = field(default_factory=list)
    tools: list[str] = field(default_factory=list)
    status: str = UNDECLARED


def _git(*args: str, stdin: str | None = None) -> str:
    result = subprocess.run(
        ["git", *args],
        input=stdin,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if result.returncode != 0:
        raise Stop(result.stderr.strip() or f"git {args[0]} failed")
    return result.stdout


def resolve(rev: str) -> str:
    """*rev* as a commit SHA.

    The revision reaches git on standard input, never on the command line,
    where git reads only revisions: a value such as ``--output=<file>``
    cannot arrive in place of one as an option.
    """
    try:
        return _git(
            "rev-list",
            "--no-walk",
            "--max-count=1",
            "--stdin",
            stdin=f"{rev}^{{commit}}\n",
        ).strip()
    except Stop:
        raise Stop(f"{rev!r} is not a commit in this repository") from None


def git_log(*args: str) -> list[Commit]:
    """The commits ``git log`` lists for *args*, newest first.

    Every revision in *args* is a SHA git itself printed.
    """
    output = _git("log", "-z", f"--format={_LOG_FORMAT}", *args)
    values = output.split("\0")
    width = len(_FIELDS)
    commits = []
    for start in range(0, len(values) - width + 1, width):
        sha, parents, date, name, email, message = values[start : start + width]
        # Newer git writes UTC as "Z", older as "+00:00": one form for all.
        date = datetime.fromisoformat(date).isoformat()
        commits.append(Commit(sha, parents.split(), date, name, email, message.strip()))
    return commits


def request_number(commit: Commit) -> str:
    """The pull request number *commit*'s message names, or ``""``."""
    for pattern in _REQUEST_PATTERNS:
        match = pattern.search(commit.subject)
        if match:
            return match.group(1)
    match = _GITLAB_REQUEST.search(commit.message)
    return match.group(1) if match else ""


def request_title(commit: Commit) -> str:
    """The pull request's title, as well as the merge message gives it.

    A forge's merge subject ("Merge pull request #12 from x") names the
    request, not its title; GitHub, Bitbucket and GitLab write the title on
    a line of its own after it, before any list of the merged commits. A
    GitHub squash's subject is the title itself.
    """
    subject = commit.subject
    if len(commit.parents) < 2 and not _FORGE_SUBJECT.match(subject):
        return _SQUASH_SUFFIX.sub("", subject).rstrip()
    body = commit.message.split("\n", 1)[1] if "\n" in commit.message else ""
    for line in body.splitlines():
        line = line.strip()
        if not line:
            continue
        if _NOT_A_TITLE.match(line):
            break
        return line
    return subject


def read_commit(commit: Commit, accepted: list[str]) -> Finding:
    """The AI tools *commit* names, and whether it says none helped.

    A disclosure that names a tool the catalog does not know ("Assisted-by:
    Rovo Dev") is reported by the name it was given rather than as a
    generic AI tool.
    """
    # A squash message can quote each squashed commit indented, as git log
    # shows it ("Squashed commit of the following"); the trailers count
    # there too.
    text = "\n".join(line.strip() for line in commit.message.splitlines())
    tools: list[str] = []
    for signature in detect_ai_signatures(text):
        tool = signature["tool"]
        if (
            tool == GENERIC_AI.name
            and signature["role"] == ROLE_DISCLOSURE
            and signature["value"]
        ):
            tool = signature["value"]
        tools.append(tool)
    author = detect_ai_author(commit.author_name, commit.author_email)
    if author:
        tools.append(author)
    says_none = False
    seen = {s["matched_text"] for s in detect_ai_signatures(text)}
    for key, value, line in find_trailers(text, accepted):
        if is_none_disclosure(value):
            says_none = True
        elif value and line not in seen and key.lower() not in PERSON_TRAILER_KEYS:
            # A trailer only this project uses ("AI-Tool: Internal
            # Assistant") discloses the tool it names, as CC014 reads it.
            tools.append(value)
    return Finding(sorted(set(tools)), says_none)


def _split(commit: Commit) -> tuple[PullRequest | None, list[Commit]]:
    """The pull request a first-parent *commit* merged, and its commits.

    A merge brings the commits of its other parents (an octopus merge has
    several); a squash that names its pull request is that pull request's
    only commit; anything else reached the branch directly, and is no pull
    request.
    """
    number = request_number(commit)
    merged = commit.parents[1:]
    if not merged and not number:
        return None, []
    request = PullRequest(number, request_title(commit), commit.date, commit.sha)
    if not merged:
        # Bitbucket Data Center words a squash like a merge, so only a
        # fixup or revert squash is one git wrote.
        subject = commit.subject
        if not (is_autosquash_subject(subject) or is_revert_subject(subject)):
            request.commits = [commit]
        return request, []
    inside = git_log(*merged, f"^{commit.parents[0]}", "--")
    request.commits = [c for c in inside if not c.written_by_git]
    return request, inside


def _settle(
    request: PullRequest, inside: list[Commit], findings: dict[str, Finding]
) -> None:
    """Sort *request* by what its commits, and its merge message, say.

    A commit git wrote (a fixup, a merge of the base) is not counted, but a
    tool it names still shows the pull request had AI help.
    """
    own = [findings[c.sha] for c in request.commits]
    tools = {t for c in [*inside, *request.commits] for t in findings[c.sha].tools}
    tools.update(findings[request.sha].tools)
    request.tools = sorted(tools)
    if request.tools:
        request.status = AI
    elif own and all(f.status == NONE for f in own):
        request.status = NONE


def build(
    rev: str, since: str | None, until: str | None, accepted: list[str]
) -> tuple[list[PullRequest], list[Commit], dict[str, Finding]]:
    """The pull requests merged into *rev* in the range, the commits pushed
    straight to it, and what every commit says."""
    # --since would stop the walk at the first older commit; a merge
    # recorded with an earlier date than its parent's would end it early.
    window = [f"--since-as-filter={since}"] if since else []
    window += [f"--until={until}"] if until else []
    requests: list[PullRequest] = []
    direct: list[Commit] = []
    findings: dict[str, Finding] = {}

    tip = resolve(rev)
    if _git("rev-parse", "--is-shallow-repository").strip() == "true":
        raise Stop(
            "this clone is shallow, so its history ends early and the counts "
            "would be short: run git fetch --unshallow, or clone with full "
            "depth (GIT_DEPTH: 0 on GitLab, clone: depth: full on Bitbucket)"
        )
    merged: list[tuple[PullRequest, list[Commit]]] = []
    for commit in git_log("--first-parent", *window, tip, "--"):
        request, inside = _split(commit)
        if request is None:
            direct.append(commit)
        else:
            requests.append(request)
            merged.append((request, inside))
        # A merge's own message can carry trailers too (GitLab copies the
        # description into it).
        for item in [commit, *inside]:
            findings[item.sha] = read_commit(item, accepted)

    for request, inside in merged:
        _settle(request, inside, findings)
    return requests, direct, findings


def summarize(
    requests: list[PullRequest],
    direct: list[Commit],
    findings: dict[str, Finding],
) -> dict[str, object]:
    """The counts the report prints, also its JSON form."""
    counted = [c for r in requests for c in r.commits] + [
        c for c in direct if not c.written_by_git
    ]
    commit_status = Counter(findings[c.sha].status for c in counted)
    request_status = Counter(r.status for r in requests)
    by_tool = Counter(t for r in requests for t in r.tools)
    return {
        "pull_requests": {
            "total": len(requests),
            **{s: request_status.get(s, 0) for s in STATUS_NAMES},
        },
        "commits": {
            "total": len(counted),
            **{s: commit_status.get(s, 0) for s in STATUS_NAMES},
        },
        "tools": dict(by_tool.most_common()),
        "direct_commits": len([c for c in direct if not c.written_by_git]),
    }


def _share(part: int, whole: int) -> str:
    return f"{round(100 * part / whole)}%" if whole else "-"


def render_text(
    summary: dict[str, object], rev: str, since: str | None, until: str | None
) -> str:
    span = (
        f"{since or 'the start'} to {until or 'now'}"
        if since or until
        else "all history"
    )
    lines = [
        f"{BOLD}AI assistance on {rev}{RESET_COLOR} {DIM}· {span}{RESET_COLOR}",
        "",
    ]
    for key, noun in (("pull_requests", "Pull requests"), ("commits", "Commits")):
        counts: dict[str, int] = summary[key]  # type: ignore[assignment]
        total = counts["total"]
        lines.append(f"{BOLD}{noun:<20}{total:>5}{RESET_COLOR}")
        for status, name in STATUS_NAMES.items():
            lines.append(
                f"  {name:<18}{counts[status]:>5}  {DIM}{_share(counts[status], total):>4}{RESET_COLOR}"
            )
        lines.append("")
    tools: dict[str, int] = summary["tools"]  # type: ignore[assignment]
    if tools:
        lines.append(
            f"{BOLD}Tools{RESET_COLOR} {DIM}· pull requests each one helped with{RESET_COLOR}"
        )
        width = max(len(t) for t in tools)
        for tool, count in tools.items():
            lines.append(f"  {tool:<{max(width, 18)}}{count:>5}")
        lines.append("")
    direct = summary["direct_commits"]
    if direct:
        lines.append(
            f"{DIM}{direct} commit{'s' if direct != 1 else ''} reached {rev} "
            f"without a pull request; counted under Commits only.{RESET_COLOR}"
        )
    lines.append(
        f"{DIM}Counts what commits declare or show. Help that left no trace is "
        f"not seen: set require_ai_disclosure to make every commit say.{RESET_COLOR}"
    )
    return "\n".join(lines)


def request_rows(requests: list[PullRequest]) -> list[dict[str, object]]:
    return [
        {
            "number": r.number,
            "title": r.title,
            "merged": r.merged,
            "sha": r.sha,
            "status": r.status,
            "tools": r.tools,
            "commits": len(r.commits),
        }
        for r in requests
    ]


def _inert(text: str) -> str:
    """*text* as a spreadsheet shows it, never as a formula it runs."""
    return f"'{text}" if text.startswith(_FORMULA_START) else text


def render_csv(requests: list[PullRequest]) -> str:
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(["number", "title", "merged", "sha", "status", "tools", "commits"])
    for row in request_rows(requests):
        writer.writerow(
            [
                row["number"],
                _inert(str(row["title"])),
                row["merged"],
                row["sha"],
                row["status"],
                "; ".join(row["tools"]),  # type: ignore[arg-type]
                row["commits"],
            ]
        )
    return out.getvalue().rstrip("\n")


def accepted_trailers(config_path: str | None) -> list[str]:
    """The disclosure trailers the project's config accepts."""
    config = ConfigMerger.from_all_sources(argparse.Namespace(), config_path)
    raw = config.get("commit", {}).get(
        "ai_disclosure_trailers", DEFAULT_AI_DISCLOSURE_TRAILERS
    )
    if isinstance(raw, str):
        raw = raw.split(",")
    trailers = [t.strip().rstrip(":") for t in raw if isinstance(t, str) and t.strip()]
    return trailers or list(DEFAULT_AI_DISCLOSURE_TRAILERS)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="commit-check-report",
        description=(
            "Report how many pull requests and commits merged into a branch "
            "AI tools helped write, from git history alone."
        ),
    )
    parser.add_argument("-v", "--version", action=_VersionAction)
    parser.add_argument(
        "--since",
        metavar="DATE",
        help="count what was merged on or after DATE (any date git accepts, "
        "e.g. 2026-10-01 or '3 months ago')",
    )
    parser.add_argument(
        "--until",
        metavar="DATE",
        help="count what was merged on or before DATE",
    )
    parser.add_argument(
        "--rev",
        metavar="REVISION",
        default="HEAD",
        help="the branch the pull requests were merged into (default: HEAD)",
    )
    parser.add_argument(
        "--format",
        choices=["text", "json", "csv"],
        default="text",
        help="text (default) for people; json for tools; csv lists every "
        "pull request, for a spreadsheet",
    )
    parser.add_argument(
        "-c",
        "--config",
        help="path to the config file whose ai_disclosure_trailers to read",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """The ``commit-check-report`` command. Exits 0, or 2 when it cannot run."""
    args = _parser().parse_args(argv)
    try:
        accepted = accepted_trailers(args.config)
        requests, direct, findings = build(args.rev, args.since, args.until, accepted)
    except (Stop, ConfigError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 2
    summary = summarize(requests, direct, findings)
    if args.format == "json":
        print(
            json.dumps(
                {**summary, "pull_request_list": request_rows(requests)}, indent=2
            )
        )
    elif args.format == "csv":
        print(render_csv(requests))
    else:
        print(render_text(summary, args.rev, args.since, args.until))
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
