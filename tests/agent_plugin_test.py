"""The agent plugin: its manifests, and the hook every agent runs.

The hook is run the way an agent runs it, as a process that is handed an
event, in a real repository and with the real CLI.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import sysconfig
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
HOOK = ROOT / "hooks" / "agent_hook.py"
CLAUDE_TRAILER = "Co-authored-by: Claude <noreply@anthropic.com>"
POLICY = '[commit]\nai_attribution = "forbid"\nsubject_max_length = 60\n'


def _load(path):
    return json.loads((ROOT / path).read_text(encoding="utf-8"))


class Agent:
    """An agent session in a repository with a policy of its own."""

    def __init__(self, repo: Path, data: Path, copilot: bool):
        self.repo, self.copilot = repo, copilot
        self.env = {**os.environ, "CLAUDE_PLUGIN_DATA": str(data)}
        if copilot:
            self.env["COPILOT_PLUGIN_DATA"] = str(data)
        self.path = os.pathsep.join([sysconfig.get_path("scripts"), os.environ["PATH"]])
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "Jane Doe")
        self.git("config", "user.email", "jane@company.com")
        self.git("commit", "-q", "--allow-empty", "-m", "made before the session")
        (repo / "cchk.toml").write_text(POLICY, encoding="utf-8")

    def git(self, *args):
        return subprocess.run(
            ["git", *args],
            cwd=self.repo,
            check=True,
            capture_output=True,
            encoding="utf-8",
        ).stdout.strip()

    def commit(self, message, *flags):
        self.git("commit", "-q", "--allow-empty", "-m", message, *flags)
        return self.git("rev-parse", "--short=7", "HEAD")

    def send(self, name, **fields):
        """What the hook answers to an event; ``None`` when it stays silent."""
        event = {"hook_event_name": name, "session_id": "s/1", "cwd": str(self.repo)}
        done = subprocess.run(
            [sys.executable, str(HOOK)],
            input=json.dumps({**event, **fields}),
            env={**self.env, "PATH": self.path},
            cwd=ROOT,
            check=False,
            capture_output=True,
            encoding="utf-8",
        )
        assert (done.returncode, done.stderr) == (0, "")
        return json.loads(done.stdout) if done.stdout else None

    def _context(self, name):
        answer = self.send(name)
        if answer is None:
            return None
        if self.copilot:
            assert list(answer) == ["additionalContext"]
            return answer["additionalContext"]
        output = answer["hookSpecificOutput"]
        assert output["hookEventName"] == name
        return output["additionalContext"]

    def start(self):
        return self._context("SessionStart")

    def ran_a_command(self):
        return self._context("PostToolUse")

    def stop(self, again=False):
        answer = self.send("Stop", stop_hook_active=again)
        if answer is None:
            return None
        assert answer["decision"] == "block"
        return answer["reason"]


@pytest.fixture
def agent(request, tmp_path):
    repo, data = tmp_path / "repo", tmp_path / "data"
    repo.mkdir()
    return Agent(repo, data, getattr(request, "param", False))


#: Copilot reads the answer from another field than Claude Code and Codex do.
for_every_agent = pytest.mark.parametrize(
    "agent", [False, True], ids=["claude-codex", "copilot"], indirect=True
)


class TestSessionStart:
    @for_every_agent
    def test_the_rules_in_force_are_told_before_the_first_commit(self, agent):
        text = agent.start()
        assert "cchk.toml" in text
        assert "one of: feat, fix, docs" in text
        assert "at most 60 characters" in text
        assert "does not accept AI attribution" in text
        # The user's identity is not for the agent to set.
        assert "user.email" not in text

    def test_a_repository_without_a_policy_is_left_alone(self, agent):
        (agent.repo / "cchk.toml").unlink()
        assert agent.start() is None
        agent.commit("whatever this is")
        assert agent.ran_a_command() is None
        assert agent.stop() is None

    def test_outside_a_repository_it_is_silent(self, agent, tmp_path):
        agent.repo = tmp_path / "gone"
        assert agent.start() is None

    def test_a_subfolder_has_the_policy_of_its_repository(self, agent):
        agent.repo = agent.repo / "src"
        agent.repo.mkdir()
        text = agent.start()
        assert "at most 60 characters" in text
        # An agent told only the name would look for it in the subfolder.
        assert "/repo/cchk.toml" in text

    def test_without_the_cli_the_agent_is_pointed_to_the_policy(self, agent, tmp_path):
        """Nothing can be checked, but the agent can still read the rules."""
        only_git = tmp_path / "bin"
        only_git.mkdir()
        if os.name == "nt":
            pytest.skip("git.exe needs the folder it was installed in")
        (only_git / "git").symlink_to(shutil.which("git"))
        agent.path = str(only_git)
        text = agent.start()
        assert "cchk.toml" in text
        assert "pipx install commit-check" in text
        agent.commit("whatever this is")
        assert agent.ran_a_command() is None

    def test_a_cli_too_old_to_list_the_rules_is_to_be_upgraded(self, agent, tmp_path):
        """It is installed, so telling how to install it would not help."""
        if os.name == "nt":
            pytest.skip("the stand-in is a shell script")
        old = tmp_path / "bin" / "commit-check"
        old.parent.mkdir()
        old.write_text("#!/bin/sh\necho 'usage: commit-check' >&2; exit 2\n")
        old.chmod(0o755)
        agent.path = os.pathsep.join([str(old.parent), agent.path])
        text = agent.start()
        assert "upgrade" in text
        assert "pipx install" not in text

    def test_a_parent_policy_that_is_missing_is_reported(self, agent):
        (agent.repo / "cchk.toml").write_text(
            'inherit_from = "gone.toml"\n', encoding="utf-8"
        )
        assert "gone.toml" in agent.start()

    def test_a_broken_policy_is_reported(self, agent):
        (agent.repo / "cchk.toml").write_text("[commit\n", encoding="utf-8")
        assert "Error:" in agent.start()


class TestPostToolUse:
    @for_every_agent
    def test_a_bad_commit_is_named_with_what_to_change(self, agent):
        agent.start()
        sha = agent.commit("Added a parser")
        text = agent.ran_a_command()
        assert f"{sha} Added a parser" in text
        assert "CC001" in text
        assert "git commit --amend" in text

    def test_a_good_commit_is_silent(self, agent):
        agent.start()
        agent.git("switch", "-q", "-c", "feature/parser")
        agent.commit("feat: add a parser")
        assert agent.ran_a_command() is None

    def test_it_says_so_once(self, agent):
        agent.start()
        agent.commit("Added a parser")
        assert agent.ran_a_command()
        assert agent.ran_a_command() is None

    def test_commits_from_before_the_session_are_not_the_agents(self, agent):
        agent.start()
        assert agent.ran_a_command() is None

    def test_commits_of_others_are_not_the_agents(self, agent, tmp_path):
        """A pull brings in commits no one here can change."""
        upstream = tmp_path / "upstream.git"
        agent.git("clone", "-q", "--bare", ".", str(upstream))
        agent.git("remote", "add", "origin", str(upstream))
        agent.start()
        agent.commit("Someone else's commit")
        agent.git("push", "-q", "origin", "main")
        agent.git("reset", "-q", "--hard", "HEAD~1")
        agent.git("reflog", "expire", "--expire=now", "--all")
        agent.git("pull", "-q", "--ff-only", "origin", "main")
        assert "Someone else's commit" in agent.git("log", "-1", "--format=%s")
        assert agent.ran_a_command() is None

    def test_rebasing_a_branch_does_not_make_its_commits_the_agents(
        self, agent, monkeypatch
    ):
        with monkeypatch.context() as earlier:
            for who in ("AUTHOR", "COMMITTER"):
                earlier.setenv(f"GIT_{who}_DATE", "2026-01-01T00:00:00Z")
            agent.git("switch", "-q", "-c", "feature/parser")
            agent.commit("The user's own commit")
            agent.git("switch", "-q", "main")
            agent.commit("feat: add a lexer")
            agent.git("switch", "-q", "feature/parser")
        agent.start()
        agent.commit("Added a parser")
        agent.git("rebase", "-q", "main")
        text = agent.ran_a_command()
        assert "Added a parser" in text
        assert "The user's own commit" not in text
        agent.git("switch", "-q", "main")
        agent.git("cherry-pick", "--allow-empty", "feature/parser~1")
        assert agent.ran_a_command() is None

    def test_a_copy_that_met_a_conflict_is_still_the_users(self, agent, monkeypatch):
        parser = agent.repo / "parser.py"
        with monkeypatch.context() as earlier:
            for who in ("AUTHOR", "COMMITTER"):
                earlier.setenv(f"GIT_{who}_DATE", "2026-01-01T00:00:00Z")
            agent.git("switch", "-q", "-c", "feature/parser")
            parser.write_text("theirs", encoding="utf-8")
            agent.git("add", "parser.py")
            agent.commit("The user's own commit")
            agent.git("switch", "-q", "main")
            parser.write_text("ours", encoding="utf-8")
            agent.git("add", "parser.py")
            agent.commit("feat: add a parser")
        agent.start()
        with pytest.raises(subprocess.CalledProcessError):
            agent.git("cherry-pick", "feature/parser")
        parser.write_text("both", encoding="utf-8")
        agent.git("add", "parser.py")
        agent.git("-c", "core.editor=true", "cherry-pick", "--continue")
        assert agent.git("log", "-1", "--format=%s") == "The user's own commit"
        assert agent.ran_a_command() is None

    def test_a_merge_made_by_a_pull_is_the_agents(self, agent, tmp_path):
        policy = "[commit]\nallow_merge_commits = false\n"
        (agent.repo / "cchk.toml").write_text(policy, encoding="utf-8")
        upstream = tmp_path / "upstream.git"
        agent.commit("feat: add a lexer")
        agent.git("clone", "-q", "--bare", ".", str(upstream))
        agent.git("reset", "-q", "--hard", "HEAD~1")
        agent.start()
        agent.commit("feat: add a parser")
        agent.git("pull", "-q", "--no-rebase", "--no-edit", str(upstream), "main")
        assert "CC006" in agent.ran_a_command()

    def test_a_commit_is_followed_through_a_pull_that_rebases(self, agent, tmp_path):
        upstream = tmp_path / "upstream.git"
        agent.commit("feat: add a lexer")
        agent.git("clone", "-q", "--bare", ".", str(upstream))
        agent.git("remote", "add", "origin", str(upstream))
        agent.git("reset", "-q", "--hard", "HEAD~1")
        agent.start()
        agent.commit("Added a parser")
        assert agent.ran_a_command()
        agent.git("pull", "-q", "--rebase", "origin", "main")
        assert "Added a parser" in agent.stop()

    def test_a_commit_on_another_branch_says_where_it_is(self, agent):
        """An amend would rewrite whatever is checked out instead."""
        agent.start()
        agent.git("switch", "-q", "-c", "feature/parser")
        agent.commit("Added a parser")
        agent.git("switch", "-q", "main")
        assert "It is on feature/parser" in agent.ran_a_command()

    @pytest.mark.parametrize("character", ["\x0c", "\x85", "\u2028"])
    def test_an_odd_character_in_a_subject_is_no_line_break(self, agent, character):
        agent.start()
        agent.commit(f"Added{character}a parser")
        assert "CC001" in agent.ran_a_command()

    def test_a_pushed_commit_is_not_to_be_rewritten_unasked(self, agent, tmp_path):
        upstream = tmp_path / "upstream.git"
        agent.git("clone", "-q", "--bare", ".", str(upstream))
        agent.git("remote", "add", "origin", str(upstream))
        agent.start()
        sha = agent.commit("Added a parser")
        agent.git("push", "-q", "origin", "main")
        text = agent.ran_a_command()
        assert f"{sha} Added a parser" in text
        assert "already pushed" in text
        assert "ask the user" in text
        assert agent.stop() is None

    def test_a_corrected_message_is_offered(self, agent):
        agent.start()
        agent.commit("Fix: close the file", "-m", CLAUDE_TRAILER)
        text = agent.ran_a_command()
        assert "fix: close the file" in text
        assert "CC013" in text

    def test_a_bad_branch_name_is_reported_once(self, agent):
        agent.start()
        agent.git("switch", "-q", "-c", "nonsense")
        agent.commit("feat: add a parser")
        assert "CC201" in agent.ran_a_command()
        agent.commit("feat: add a lexer")
        assert agent.ran_a_command() is None

    def test_every_commit_is_judged_however_many_come_at_once(self, agent):
        agent.start()
        agent.git("switch", "-q", "-c", "feature/parser")
        for n in range(12):
            agent.commit("feat: add a parser" if 0 < n < 11 else f"Added {n}")
        assert "Added 0" in agent.ran_a_command()
        assert "Added 11" in agent.ran_a_command()

    def test_a_check_that_could_not_run_is_made_later(self, agent, tmp_path):
        if os.name == "nt":
            pytest.skip("the stand-in is a shell script")
        agent.start()
        agent.git("switch", "-q", "-c", "nonsense")
        agent.commit("Added a parser")
        agent.commit("Added a lexer")
        broken = tmp_path / "bin" / "commit-check"
        broken.parent.mkdir()
        runs = tmp_path / "runs"
        broken.write_text(f"#!/bin/sh\necho >> '{runs}'\nexit 1\n")
        broken.chmod(0o755)
        path = agent.path
        agent.path = os.pathsep.join([str(broken.parent), path])
        assert agent.ran_a_command() is None
        # Every command would wait for it when it is the network that is gone.
        assert agent.ran_a_command() is None
        assert len(runs.read_text().splitlines()) == 1
        agent.commit("Added a printer")
        assert agent.ran_a_command() is None
        assert agent.ran_a_command() is None
        assert len(runs.read_text().splitlines()) == 2
        assert agent.stop() is None
        agent.path = path
        text = agent.stop()
        assert "CC001" in text
        assert "CC201" in text


class TestStop:
    def test_a_bad_branch_no_tool_call_reported_is_found(self, agent):
        agent.start()
        agent.git("switch", "-q", "-c", "nonsense")
        agent.commit("feat: add a parser")
        assert "CC201" in agent.stop()
        assert agent.stop() is None

    def test_a_commit_the_policy_has_come_to_allow_is_let_go(self, agent):
        agent.start()
        agent.commit("Added a parser")
        agent.ran_a_command()
        (agent.repo / "cchk.toml").write_text(
            "[commit]\nconventional_commits = false\n", encoding="utf-8"
        )
        assert agent.stop() is None

    def test_an_agent_that_leaves_a_bad_commit_is_asked_once(self, agent):
        agent.start()
        sha = agent.commit("Added a parser")
        agent.ran_a_command()
        assert f"{sha} Added a parser" in agent.stop()
        # The user may want it so: it does not come up on every turn.
        assert agent.stop() is None

    def test_a_corrected_commit_ends_it(self, agent):
        agent.start()
        agent.commit("Added a parser")
        agent.ran_a_command()
        agent.git("commit", "-q", "--amend", "--allow-empty", "-m", "feat: add it")
        assert agent.ran_a_command() is None
        assert agent.stop() is None

    def test_a_commit_no_tool_call_reported_is_found(self, agent):
        agent.start()
        agent.commit("Added a parser")
        assert "Added a parser" in agent.stop()

    def test_an_agent_already_asked_to_go_on_is_let_go(self, agent):
        agent.start()
        agent.commit("Added a parser")
        assert agent.stop(again=True) is None


class TestManifests:
    def test_the_marketplace_offers_the_plugin(self):
        (entry,) = _load(".claude-plugin/marketplace.json")["plugins"]
        plugin = _load(".claude-plugin/plugin.json")
        assert entry["name"] == plugin["name"] == "commit-check"
        assert entry["description"] == plugin["description"]

    def test_every_event_runs_the_hook(self):
        events = _load("hooks/hooks.json")["hooks"]
        assert set(events) == {"SessionStart", "PostToolUse", "Stop"}
        for (group,) in events.values():
            (handler,) = group["hooks"]
            path = re.fullmatch(
                r'python3 "\$\{CLAUDE_PLUGIN_ROOT\}/(.+)"', handler["command"]
            ).group(1)
            assert ROOT / path == HOOK

    @pytest.mark.parametrize("tool", ["Bash", "bash", "PowerShell", "powershell"])
    def test_only_shell_commands_are_followed(self, tool):
        """Copilot names its shells in lower case, the others do not."""
        (group,) = _load("hooks/hooks.json")["hooks"]["PostToolUse"]
        assert re.fullmatch(group["matcher"], tool)
        assert not re.fullmatch(group["matcher"], "Read")
