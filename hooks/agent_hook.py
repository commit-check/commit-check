"""Tell an AI agent the commit policy, and which of its commits break it.

Claude Code, Codex and Copilot run this file on three events: when a session
starts, after a shell command, and before the agent stops. The event is a JSON
object on standard input, the answer one on standard output; no output means
nothing to say.

It does nothing in a repository without a commit-check config file, and it
only advises: no command is refused and no commit is changed.

It runs on the user's own Python rather than the one commit-check is
installed in, so it uses the standard library only and has to work on the
3.9 that macOS ships.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

CONFIG_FILES = (
    "cchk.toml",
    "commit-check.toml",
    ".github/cchk.toml",
    ".github/commit-check.toml",
)
#: How a reflog entry reads when it made a commit, not when it moved to one.
MADE_A_COMMIT = re.compile(
    r"commit\b|revert|(?:merge|pull)\b.*: Merge made"
    r"|(?:pull|rebase)\b.*\((?:reword|squash)\):"
)
#: How it reads when it copied one, message and all. ``git pull --rebase``
#: writes the same steps under its own name, and a cherry-pick that stopped at
#: a conflict ends as a commit.
COPIED_A_COMMIT = re.compile(
    r"cherry-pick|commit \(cherry-pick\)|am\b|(?:pull|rebase)\b.*\((?:pick|edit|fixup|continue)\):"
)
#: Rules an agent does not write for. The advice on the author is to set a git
#: identity, which is the user's to do.
NOT_TOLD = ("author_name", "author_email", "tag")
#: The most commits judged after one command. The next one goes on from there.
MAX_COMMITS = 10
#: Shorter than the 30 seconds after which Copilot ends the hook itself, which
#: would leave no note that the check was tried.
TIMEOUT = 20


def run(args: list[str], cwd: str) -> subprocess.CompletedProcess[str] | None:
    """The finished process, or ``None`` when it did not start or hung."""
    try:
        return subprocess.run(
            args,
            cwd=cwd,
            check=False,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=TIMEOUT,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None


def git(cwd: str, *args: str) -> str:
    """What git printed, empty when it failed."""
    done = run(["git", *args], cwd)
    return done.stdout.strip() if done and done.returncode == 0 else ""


def commit_check(cwd: str, *args: str) -> subprocess.CompletedProcess[str] | None:
    """Run the installed CLI, or the released one through uv."""
    if shutil.which("commit-check"):
        command = ["commit-check"]
    elif shutil.which("uvx"):
        command = ["uvx", "commit-check>=2.29,<3"]
    else:
        return None
    return run([*command, *args], cwd)


def report(cwd: str, *args: str) -> dict | None:
    """The CLI's JSON report, ``None`` when it could not judge."""
    done = commit_check(cwd, *args, "--format", "json")
    try:
        return json.loads(done.stdout) if done else None
    except ValueError:
        return None


def policy_file(cwd: str) -> str:
    """The repository's config file, found where the CLI finds it.

    Named from *cwd*, so the agent can open it as it is given.
    """
    top = git(cwd, "rev-parse", "--show-toplevel")
    for folder in (cwd, top) if top else ():
        for name in CONFIG_FILES:
            path = Path(folder) / name
            if path.is_file():
                return name if folder == cwd else path.as_posix()
    return ""


class Memory:
    """What this session was told already, kept in the plugin's data folder."""

    def __init__(self, session_id: str):
        folder = os.environ["CLAUDE_PLUGIN_DATA"]
        name = hashlib.sha256(session_id.encode()).hexdigest()[:16]
        self.path = Path(folder) / f"session-{name}.json"
        try:
            self.data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            # Installed in the middle of a session: the command that just ran
            # is the first one to look at.
            self.data = {"since": time.time() - 60}

    def has(self, kind: str, item: str) -> bool:
        return item in self.data.get(kind, [])

    def add(self, kind: str, item: str) -> None:
        self.data.setdefault(kind, []).append(item)

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        draft = self.path.with_suffix(f".{os.getpid()}")
        draft.write_text(json.dumps(self.data), encoding="utf-8")
        draft.replace(self.path)


def commits_made(cwd: str, since: float) -> list[str]:
    """The commits made here since *since*, oldest first.

    The reflog tells them from the ones a pull or a checkout brought in, and
    still has them after a push. A copy counts when the original was written
    since *since* too: rebasing a branch does not make its messages the agent's.
    """
    made = []
    fields = "--format=%H%x00%ct%x00%at%x00%gs"
    log = git(cwd, "reflog", "--no-show-signature", "-n", "200", fields, "HEAD")
    # Not splitlines(): a subject may hold a character it takes for a newline.
    for line in filter(None, log.split("\n")):
        sha, date, written, action = line.split("\0", 3)
        if COPIED_A_COMMIT.match(action):
            date = min(date, written, key=int)
        elif not MADE_A_COMMIT.match(action):
            continue
        if int(date) >= int(since):
            made.append(sha)
    return list(dict.fromkeys(reversed(made)))


def is_kept(cwd: str, sha: str) -> bool:
    """Whether a branch still has the commit, which an amend takes away."""
    return bool(git(cwd, "branch", "--contains", sha))


def elsewhere(cwd: str, sha: str) -> str:
    """The branch that has the commit, when what is checked out does not."""
    if not git(cwd, "rev-list", "-n", "1", sha, "--not", "HEAD"):
        return ""
    args = ("--count=1", "--format=%(refname:short)", "--contains", sha, "refs/heads")
    return git(cwd, "for-each-ref", *args)


def is_pushed(cwd: str, sha: str) -> bool:
    return bool(
        git(cwd, "for-each-ref", "--count=1", "--contains", sha, "refs/remotes")
    )


def describe(rule: dict) -> str:
    """One line for a rule or a failed check: its ID, the rule, what to do."""
    return f"- {rule['rule_id']}: {rule['error'].rstrip('.')}. {rule['suggest']}"


def findings(checks: list[dict]) -> list[str]:
    return [describe(check) for check in checks if check["status"] == "fail"]


def judge(cwd: str, sha: str) -> str | None:
    """What is wrong with a commit's message, empty when nothing is.

    ``None`` when the CLI could not tell.
    """
    result = report(cwd, "--message", "--rev", sha)
    if result is None:
        return None
    lines = findings(result["checks"])
    if not lines:
        return ""
    show = ("log", "-1", "--no-show-signature", "--abbrev=7", "--format=%h %s")
    lines.insert(0, git(cwd, *show, sha))
    branch = elsewhere(cwd, sha)
    if branch:
        lines.append(f"It is on {branch}, not on what is checked out in {cwd}.")
    if result.get("fixed_message"):
        lines.append(f"This message passes:\n\n{result['fixed_message']}\n")
    if is_pushed(cwd, sha):
        lines.append("It is already pushed: ask the user before you rewrite it.")
    return "\n".join(lines)


def judge_branch(cwd: str, branch: str) -> str | None:
    """What is wrong with the branch's name, in the way of :func:`judge`."""
    result = report(cwd, "--branch")
    if result is None:
        return None
    lines = findings([c for c in result["checks"] if c["check"] == "branch"])
    if not lines:
        return ""
    advice = (
        "Rename it if you chose the name and have not pushed it; "
        "otherwise tell the user."
    )
    return "\n".join([f"Branch {branch}", *lines, advice])


def judge_new_commits(cwd: str, memory: Memory, retry: bool = False) -> list[str]:
    """What is wrong with the commits made since the last look.

    What the CLI could not judge is left for a look that may *retry*: without
    a network it takes until the timeout, too long after every command.
    """
    made = commits_made(cwd, memory.data["since"])
    new = [sha for sha in made if not memory.has("judged", sha)]
    if not retry:
        new = [sha for sha in new if not memory.has("tried", sha)]
    waiting, new = new, new[:MAX_COMMITS]
    kept = [sha for sha in new if is_kept(cwd, sha)]
    problems: list[str] = []
    for sha in kept:
        problem = judge(cwd, sha)
        if problem is None:
            for one in waiting:
                memory.add("tried", one)
            return problems
        memory.add("judged", sha)
        if problem:
            memory.add("failed", sha)
            problems.append(problem)
    for sha in set(new).difference(kept):
        memory.add("judged", sha)
    branch = git(cwd, "branch", "--show-current")
    if kept and branch and not memory.has("branches", branch):
        problem = judge_branch(cwd, branch)
        if problem is not None:
            memory.add("branches", branch)
        if problem:
            problems.append(problem)
    return problems


def session_start(event: dict, cwd: str, policy: str) -> str:
    memory = Memory(event["session_id"])
    # A resumed or compacted session starts again, with its commits still
    # to answer for.
    if not memory.path.exists():
        now = time.time()
        # git keeps whole seconds: a commit may be older and look as new.
        memory.data = {"since": now, "judged": commits_made(cwd, now)}
        memory.save()
    intro = f"This repository has a commit policy in {policy}, checked by commit-check."
    done = commit_check(cwd, "--print-config")
    if done and done.returncode == 2 and done.stderr.startswith("Error:"):
        return f"{intro} It cannot be read; tell the user:\n{done.stderr.strip()}"
    try:
        printed = json.loads(done.stdout) if done else {}
    except ValueError:
        printed = {}
    rules = printed.get("rules")
    if done and not rules:
        return (
            f"{intro} Read that file before you commit or name a branch: the "
            "commit-check here did not list the rules. Version 2.29 and later "
            "can; tell the user to upgrade it."
        )
    if not rules:
        return (
            f"{intro} Read that file before you commit or name a branch. The "
            "commits you make cannot be checked here until commit-check is "
            "installed: pipx install commit-check"
        )
    lines = [
        describe(rule)
        for rule in rules
        if rule["severity"] == "error" and rule["check"] not in NOT_TOLD
    ]
    return "\n".join(
        [
            f"{intro} Commits and branch names have to follow these rules:",
            *lines,
            *(notice["message"] for notice in printed.get("notices", [])),
            "Do not get around them with --no-verify or by editing the policy.",
        ]
    )


def post_tool_use(event: dict, cwd: str, policy: str) -> str:
    memory = Memory(event["session_id"])
    problems = judge_new_commits(cwd, memory)
    memory.save()
    if not problems:
        return ""
    return "\n\n".join(
        [
            f"commit-check: this breaks the policy in {policy}.",
            *problems,
            (
                "Correct a commit that is not pushed, the last one with git commit "
                "--amend, an earlier one by rebase. If you did not make it, leave "
                "it and tell the user."
            ),
        ]
    )


def stop(event: dict, cwd: str, policy: str) -> str:
    if event.get("stop_hook_active"):
        return ""
    memory = Memory(event["session_id"])
    told = list(memory.data.get("failed", []))
    problems = judge_new_commits(cwd, memory, retry=True)
    for sha in memory.data.get("failed", []):
        if memory.has("asked", sha) or not is_kept(cwd, sha):
            continue
        if sha in told and not is_pushed(cwd, sha):
            problem = judge(cwd, sha)
            if problem is None:
                break
            if problem:
                problems.append(problem)
        memory.add("asked", sha)
    memory.save()
    if not problems:
        return ""
    return "\n\n".join(
        [
            f"commit-check: this still breaks the policy in {policy}.",
            *problems,
            "Correct it, unless the user made it or wants it as it is: then say so.",
        ]
    )


def answer(event: dict) -> str:
    cwd, name = event["cwd"], event["hook_event_name"]
    policy = policy_file(cwd)
    if not policy:
        return ""
    handlers = {"SessionStart": session_start, "PostToolUse": post_tool_use}
    return handlers.get(name, stop)(event, cwd, policy)


def main() -> None:
    # Windows looks in the current folder first, which would run a git.exe
    # that the repository holds.
    os.environ["NoDefaultCurrentDirectoryInExePath"] = "1"
    event = json.loads(sys.stdin.buffer.read())
    text, name = answer(event), event["hook_event_name"]
    output: dict
    if not text:
        return
    if name == "Stop":
        output = {"decision": "block", "reason": text}
    elif "COPILOT_PLUGIN_DATA" in os.environ:
        output = {"additionalContext": text}
    else:
        output = {
            "hookSpecificOutput": {"hookEventName": name, "additionalContext": text}
        }
    print(json.dumps(output))


if __name__ == "__main__":
    main()
