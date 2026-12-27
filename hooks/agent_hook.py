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
    r"commit\b|cherry-pick|revert|am\b|merge .*: Merge made"
    r"|rebase.*\((?!start|finish|abort|skip)"
)
#: Rules an agent does not write for. The advice on the author is to set a git
#: identity, which is the user's to do.
NOT_TOLD = ("author_name", "author_email", "tag")
#: The most commits judged after one command, the latest ones.
MAX_COMMITS = 10
TIMEOUT = 30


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


def report(cwd: str, *args: str) -> dict:
    """The CLI's JSON report, empty when it could not judge."""
    done = commit_check(cwd, *args, "--format", "json")
    try:
        return json.loads(done.stdout) if done else {}
    except ValueError:
        return {}


def policy_file(cwd: str) -> str:
    """The repository's config file, found where the CLI finds it."""
    top = git(cwd, "rev-parse", "--show-toplevel")
    for folder in (cwd, top) if top else ():
        for name in CONFIG_FILES:
            if (Path(folder) / name).is_file():
                return name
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

    def is_new(self, kind: str, item: str) -> bool:
        """Whether *item* was not noted as *kind* before; it is from now on."""
        known = self.data.setdefault(kind, [])
        if item in known:
            return False
        known.append(item)
        return True

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        draft = self.path.with_suffix(f".{os.getpid()}")
        draft.write_text(json.dumps(self.data), encoding="utf-8")
        draft.replace(self.path)


def commits_made(cwd: str, since: float) -> list[str]:
    """The commits made here since *since*, oldest first.

    The reflog tells them from the ones a pull or a checkout brought in, and
    still has them after a push.
    """
    made = []
    log = git(cwd, "reflog", "-n", "200", "--format=%H%x00%ct%x00%gs", "HEAD")
    for line in log.splitlines():
        sha, date, action = line.split("\0", 2)
        if int(date) >= int(since) and MADE_A_COMMIT.match(action):
            made.append(sha)
    return list(dict.fromkeys(reversed(made)))


def is_kept(cwd: str, sha: str) -> bool:
    """Whether a branch still has the commit, which an amend takes away."""
    return bool(git(cwd, "branch", "--contains", sha))


def is_pushed(cwd: str, sha: str) -> bool:
    return bool(
        git(cwd, "for-each-ref", "--count=1", "--contains", sha, "refs/remotes")
    )


def describe(rule: dict) -> str:
    """One line for a rule or a failed check: its ID, the rule, what to do."""
    return f"- {rule['rule_id']}: {rule['error'].rstrip('.')}. {rule['suggest']}"


def findings(checks: list[dict]) -> list[str]:
    return [describe(check) for check in checks if check["status"] == "fail"]


def judge(cwd: str, sha: str) -> str:
    """What is wrong with a commit's message, empty when nothing is."""
    result = report(cwd, "--message", "--rev", sha)
    lines = findings(result.get("checks", []))
    if not lines:
        return ""
    lines.insert(0, git(cwd, "log", "-1", "--abbrev=7", "--format=%h %s", sha))
    if result.get("fixed_message"):
        lines.append(f"This message passes:\n\n{result['fixed_message']}\n")
    if is_pushed(cwd, sha):
        lines.append("It is already pushed: ask the user before you rewrite it.")
    return "\n".join(lines)


def judge_new_commits(cwd: str, memory: Memory) -> list[str]:
    """What is wrong with the commits made since the last look."""
    made = commits_made(cwd, memory.data["since"])[-MAX_COMMITS:]
    new = [s for s in made if memory.is_new("judged", s) and is_kept(cwd, s)]
    if not new:
        return []
    problems = []
    for sha in new:
        problem = judge(cwd, sha)
        if problem:
            problems.append(problem)
            memory.is_new("failed", sha)
    branch = git(cwd, "branch", "--show-current")
    if branch and memory.is_new("branches", branch):
        checks = report(cwd, "--branch").get("checks", [])
        lines = findings([c for c in checks if c["check"] == "branch"])
        if lines:
            advice = (
                "Rename it if you chose the name and have not pushed it; "
                "otherwise tell the user."
            )
            problems.append("\n".join([f"Branch {branch}", *lines, advice]))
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
        rules = json.loads(done.stdout)["rules"] if done else []
    except ValueError:
        rules = []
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
            "Correct the last commit with git commit --amend, earlier ones by rebase.",
        ]
    )


def stop(event: dict, cwd: str, policy: str) -> str:
    if event.get("stop_hook_active"):
        return ""
    memory = Memory(event["session_id"])
    judge_new_commits(cwd, memory)
    problems = [
        judge(cwd, sha)
        for sha in memory.data.get("failed", [])
        if is_kept(cwd, sha) and not is_pushed(cwd, sha) and memory.is_new("asked", sha)
    ]
    memory.save()
    if not any(problems):
        return ""
    return "\n\n".join(
        [
            f"commit-check: these commits break the policy in {policy}.",
            *filter(None, problems),
            "Correct them, unless the user wants them as they are: then say so.",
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
