<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/commit-check/.github/main/branding/banner-dark.png">
  <img src="https://raw.githubusercontent.com/commit-check/.github/main/branding/banner-light.png" alt="Commit Check">
</picture>

**Catch bad commits, human or AI.**

[![PyPI](https://img.shields.io/pypi/v/commit-check?labelColor=0b1620&logo=pypi&logoColor=white&color=2c9ccd)](https://pypi.org/project/commit-check/)
[![Downloads](https://img.shields.io/pepy/dt/commit-check?labelColor=0b1620&color=2c9ccd)](https://pepy.tech/projects/commit-check)
[![CI](https://img.shields.io/github/actions/workflow/status/commit-check/commit-check/ci.yml?branch=main&labelColor=0b1620&label=CI)](https://github.com/commit-check/commit-check/actions/workflows/ci.yml)
[![Coverage](https://img.shields.io/codecov/c/github/commit-check/commit-check?labelColor=0b1620&color=2c9ccd&label=coverage)](https://codecov.io/gh/commit-check/commit-check)
[![OpenSSF Scorecard](https://img.shields.io/ossf-scorecard/github.com/commit-check/commit-check?labelColor=0b1620&color=2c9ccd&label=OpenSSF%20Scorecard)](https://scorecard.dev/viewer/?uri=github.com/commit-check/commit-check)

[Docs](https://commit-check.com/getting-started/) ·
[Rules](https://commit-check.com/rules/) ·
[GitHub Action](https://github.com/commit-check/commit-check-action) ·
[GitHub App](https://github.com/apps/commit-check) ·
[GitLab CI](https://commit-check.com/guides/other-ci/#gitlab-ci) ·
[Bitbucket Pipelines](https://commit-check.com/guides/other-ci/#bitbucket-pipelines) ·
[MCP server](https://github.com/commit-check/commit-check-mcp)

</div>

**Commit Check** is commit policy as code for teams and AI agents. One
`cchk.toml` checks commit messages, branch names, authors, sign-offs, tags,
committed files and AI attribution — in your commit hook, in CI and inside
your AI agent.

![commit-check demo](https://github.com/commit-check/commit-check/raw/main/assets/demo.gif)

<sub>Commit Check called directly from the `commit-msg` hook with `--fix`. The `cchk.toml` behind it sets `allow_commit_types = ["feat", "fix"]`, `ai_attribution = "disclose"` and `ai_disclosure_trailers = ["Assisted-by"]`.</sub>

- **Zero config.** Conventional Commits and Conventional Branch out of the box.
- **Fixes, not just errors.** Every failure names its rule and suggests the fix; when every slip in a message is mechanical, `--fix` rewrites it for you.
- **AI-aware.** Forbid AI credit, or require an `Assisted-by:` disclosure, and give AI-assisted pull requests a smaller size cap.
- **One policy, every forge.** The same file drives the pre-commit hook, GitHub, GitLab, Bitbucket and the MCP server.
- **Built for tools.** `--format json` with stable rule IDs, an agent skill and a Python API.

Used in CI by [more than 200 repositories](https://github.com/commit-check/commit-check-action#used-by),
among them Apache, FreeBSD, JUnit, Cucumber and Texas Instruments.

## Quick start

```bash
pip install commit-check        # Python 3.11+
commit-check --message --branch
```

Or stop bad commits before they exist, in `.pre-commit-config.yaml`:

```yaml
repos:
  - repo: https://github.com/commit-check/commit-check
    rev: v2.31.0
    hooks:
      - id: check-message
        args: [--fix]   # optional: rewrite a message whose every slip is mechanical
      - id: check-branch
```

Hooks for authors, tags, force pushes and files: [pre-commit guide](https://commit-check.com/guides/pre-commit/).

## Run it everywhere

| Where | How |
|---|---|
| GitHub, no workflow | [Install the GitHub App](https://github.com/apps/commit-check) — free for public repositories |
| GitHub Actions | [`commit-check/commit-check-action@v2`](https://github.com/commit-check/commit-check-action) |
| GitLab CI, Azure Pipelines | [CI guide](https://commit-check.com/guides/other-ci/) |
| Bitbucket Pipelines | The [Commit Check pipe](https://commit-check.com/guides/other-ci/#bitbucket-pipelines), one of Atlassian's official pipes |
| AI agents | [Agent skill](#ai-native-usage), [MCP server](https://github.com/commit-check/commit-check-mcp) |

## What it checks

| Check | Rules |
|---|---|
| **Commit message**<br>`--message`<br>Conventional Commits, subject length, case and mood, WIP and fixup commits, body and its line length, sign-off | CC001–CC012, CC018 |
| **AI attribution**<br>`--message`<br>Forbid it, or require an `Assisted-by:` disclosure; keep out links to AI sessions | CC013–CC017, CC019 |
| **Author name and email**<br>`--author-name`<br>`--author-email` | CC101–CC102 |
| **Branch name**<br>`--branch`<br>Conventional Branch, rebased onto a target | CC201–CC202 |
| **Force push**<br>`--no-force-push` | CC301 |
| **Committed files**<br>`--files`<br>Size, forbidden paths, path length | CC302–CC304 |
| **Tag name**<br>`--tag`<br>SemVer or your own pattern | CC401 |
| **Pull or merge request title**<br>`--pr-title`<br>The message rules a one-line title can meet | CC001–CC010, CC013–CC016, CC019 |
| **Pull request description**<br>`--pr-body`<br>Its AI attribution and session links, one ticked AI declaration box, a named issue, enough in the author's own words | CC013–CC016, CC019, CC501–CC503 |
| **Pull request size**<br>`--pr-files`<br>How many files and lines it changes, with stricter caps when AI helped | CC504–CC505 |

Every rule, with examples: [commit-check.com/rules](https://commit-check.com/rules/)

## Configure

Put a `cchk.toml` (or `commit-check.toml`) in the repository root or in `.github/`:

```toml
[commit]
subject_max_length = 72
require_signed_off_by = true
ai_attribution = "disclose"
ignore_authors = ["dependabot[bot]", "renovate[bot]"]

[branch]
conventional_branch = true
```

- **Roll out gently:** `warn = ["CC003"]` reports a rule in full without failing the run.
- **One policy per organization:** `inherit_from = "github:my-org/.github:cchk.toml"` — see [organization config](https://commit-check.com/guides/organization/).
- **Override anywhere:** most keys also have a CLI flag and a `CCHK_*` environment variable; the reference below lists them.
- **Editor support:** the schema is on [SchemaStore](https://www.schemastore.org/), so VS Code and JetBrains autocomplete `cchk.toml`.

<details>
<summary><b>Configuration reference</b> — every key, its default, CLI flag and environment variable</summary>

Priority: CLI > env > TOML > default. Booleans accept `true/false`, `yes/no`,
`1/0`; lists are comma-separated on the CLI and in env vars.

| Key | Default | CLI flag | Env var | Meaning |
|-----|---------|----------|---------|---------|
| `warn` (top level) | `[]` | — | — | Checks or rule IDs to report without failing the run (see "Report a rule without enforcing it") |
| `commit.conventional_commits` | `true` | `--conventional-commits` | `CCHK_CONVENTIONAL_COMMITS` | Enforce the Conventional Commits format (CC001) |
| `commit.message_pattern` | `""` | — | `CCHK_MESSAGE_PATTERN` | Custom regex the whole message must match; when set it replaces the Conventional Commits check (still reported as CC001) |
| `commit.subject_capitalized` | `false` | `--subject-capitalized` | `CCHK_SUBJECT_CAPITALIZED` | Require the subject to start with a capital letter (CC002) |
| `commit.subject_imperative` | `false` | `--subject-imperative` | `CCHK_SUBJECT_IMPERATIVE` | Require the subject to use the imperative mood (CC003) |
| `commit.subject_max_length` | `80` | `--subject-max-length` | `CCHK_SUBJECT_MAX_LENGTH` | Maximum subject length (CC004), not counting the ` (#123)` a GitHub squash merge adds; the `Revert "..."` and `Reapply "..."` subjects `git revert` writes, and the `fixup!`, `squash!` and `amend!` subjects `git commit --fixup` and `--squash` write, are not measured; `0` turns it off. Commits by `dependabot[bot]` and `renovate[bot]` skip both length rules |
| `commit.subject_min_length` | `5` | `--subject-min-length` | `CCHK_SUBJECT_MIN_LENGTH` | Minimum subject length (CC005); `0` turns it off |
| `commit.allow_commit_types` | `feat, fix, docs, style, refactor, test, chore, perf, build, ci, revert` | `--allow-commit-types` | `CCHK_ALLOW_COMMIT_TYPES` | Allowed `<type>` values in the subject |
| `commit.allow_merge_commits` | `true` | `--allow-merge-commits` | `CCHK_ALLOW_MERGE_COMMITS` | Allow merge commits (CC006) |
| `commit.allow_revert_commits` | `true` | `--allow-revert-commits` | `CCHK_ALLOW_REVERT_COMMITS` | Allow the `Revert "..."` and `Reapply "..."` commits `git revert` writes (CC007) |
| `commit.allow_empty_commits` | `true` | `--allow-empty-commits` | `CCHK_ALLOW_EMPTY_COMMITS` | Allow empty commit messages (CC008) |
| `commit.allow_fixup_commits` | `true` | `--allow-fixup-commits` | `CCHK_ALLOW_FIXUP_COMMITS` | Allow `fixup!`, `squash!` and `amend!` commits (CC009) |
| `commit.allow_wip_commits` | `true` | `--allow-wip-commits` | `CCHK_ALLOW_WIP_COMMITS` | Allow WIP commits (CC010) |
| `commit.require_body` | `false` | `--require-body` | `CCHK_REQUIRE_BODY` | Require a commit body (CC011) |
| `commit.body_max_line_length` | `0` | `--body-max-line-length` | `CCHK_BODY_MAX_LINE_LENGTH` | Maximum length of a body line (CC018); `0` turns it off. Lines with a URL, a single word with no space (a path, a hash) and the trailer block are not counted, and `dependabot[bot]` and `renovate[bot]` commits skip it |
| `commit.require_signed_off_by` | `false` | `--require-signed-off-by` | `CCHK_REQUIRE_SIGNED_OFF_BY` | Require a `Signed-off-by:` trailer (CC012) |
| `commit.ignore_authors` | `[]` | `--ignore-authors` | `CCHK_IGNORE_AUTHORS` | Authors and co-authors whose commits skip the commit checks. The AI rules (CC013 to CC017, CC019) and the pull request description rules (CC501 to CC503) skip only on the author: a `Co-authored-by:` line does not turn them off |
| `commit.ai_attribution` | `"ignore"` | `--ai-attribution` | `CCHK_AI_ATTRIBUTION` | `ignore`, `forbid`, `disclose` or `require`. `forbid` rejects commits carrying known AI tool signatures (CC013); `disclose` accepts AI assistance disclosed with one of `ai_disclosure_trailers` (CC014) and rejects the tool as a co-author (CC015) or as a sign-off (CC016); `require` is `disclose` with a disclosure on every commit, `Assisted-by: none` when no AI tool helped (merge, revert and fixup commits are not asked); all reject a commit whose author is an AI tool (CC017) |
| `commit.ai_disclosure_trailers` | `Assisted-by, Generated-by` | `--ai-disclosure-trailers` | `CCHK_AI_DISCLOSURE_TRAILERS` | Trailers that disclose AI assistance under `disclose` and `require`; the first is the one a fix is written with. List `Co-authored-by` to accept the tool as a co-author |
| `commit.ai_disclosure_pattern` | `""` | `--ai-disclosure-pattern` | `CCHK_AI_DISCLOSURE_PATTERN` | Regex the disclosure's value must match under `disclose` and `require`, e.g. `^\S+/\S+` for `agent/model`; empty accepts any value, but a trailer with no value at all is always reported |
| `commit.allow_ai_authors` | `[]` | `--allow-ai-authors` | `CCHK_ALLOW_AI_AUTHORS` | AI tools CC017 accepts as the commit author under `disclose` and `require`, e.g. `["Copilot"]` for its cloud agent; every other rule still checks their commits. Not read under `forbid` |
| `commit.allow_ai_session_links` | `true` | `--allow-ai-session-links` | `CCHK_ALLOW_AI_SESSION_LINKS` | Allow links to an AI tool's session, such as the `Claude-Session:` trailer (CC019). `false` rejects them under every `ai_attribution` policy, in pull request titles and descriptions too; `allow_ai_authors` does not exempt a tool from it |
| `commit.author_email_pattern` | any address except a placeholder: `you@example.com` and `root@localhost` are rejected | `--author-email-pattern` | `CCHK_AUTHOR_EMAIL_PATTERN` | Regex the author email must match (CC102, with `--author-email`) |
| `commit.author_name_pattern` | `""` | `--author-name-pattern` | `CCHK_AUTHOR_NAME_PATTERN` | Regex the author name must match (CC101, with `--author-name`) |
| `branch.conventional_branch` | `true` | `--conventional-branch` | `CCHK_CONVENTIONAL_BRANCH` | Enforce `<type>/<description>` branch names (CC201) |
| `branch.require_description_grammar` | `false` | `--require-description-grammar` | `CCHK_REQUIRE_DESCRIPTION_GRAMMAR` | Also hold the description after `<type>/` to the Conventional Branch grammar: lowercase alphanumeric words joined by single hyphens, dots allowed inside a word (CC201). Off by default, since bot branches such as `dependabot/npm_and_yarn/lodash-4.17.21` do not follow it |
| `branch.allow_branch_types` | `feature, bugfix, hotfix, release, chore, feat, fix, build, ci, docs, perf, refactor, test, style, ai, claude, codex, copilot, cursor, agents, dependabot, renovate` | `--allow-branch-types` | `CCHK_ALLOW_BRANCH_TYPES` | Allowed branch `<type>` prefixes; each entry is a regex matched against the whole type |
| `branch.allow_branch_names` | `[]` | `--allow-branch-names` | `CCHK_ALLOW_BRANCH_NAMES` | Extra branch names allowed besides `main`, `master`, `develop`, `HEAD`, `PR-.+`, `gh-readonly-queue/.+` (GitHub merge queue) and the release bots' `release-please--branches--.+`, `changeset-release/.+`, `pre-commit-ci-update-config` and `create-pull-request/.+`; each entry is a regex matched against the whole branch name, so `create-pull-request/.+` allows a family of them |
| `branch.require_rebase_target` | `""` | `--require-rebase-target` | `CCHK_REQUIRE_REBASE_TARGET` | Branch the current branch must be rebased onto (CC202); empty disables |
| `branch.ignore_authors` | `[]` | `--branch-ignore-authors` | `CCHK_BRANCH_IGNORE_AUTHORS` | Authors whose branches skip the branch checks |
| `push.allow_force_push` | `true` | — (`--no-force-push` runs the check) | `CCHK_ALLOW_FORCE_PUSH` | Reserved; has no effect today. CC301 runs only with `--no-force-push`, which always rejects a non-fast-forward push |
| `tag.regex` | SemVer with optional `v` | `--tag-regex` | `CCHK_TAG_REGEX` | Pattern tag names must match (CC401); empty disables |
| `files.max_size` | `""` (off) | `--files-max-size` | `CCHK_FILES_MAX_SIZE` | Largest committed file, in bytes or with `KB`/`MB`/`GB` (CC302) |
| `files.prohibited_patterns` | `[]` | `--files-prohibited-patterns` | `CCHK_FILES_PROHIBITED_PATTERNS` | fnmatch patterns committed paths must not match (CC303) |
| `files.max_path_length` | `0` (off) | `--files-max-path-length` | `CCHK_FILES_MAX_PATH_LENGTH` | Longest allowed committed path, in characters (CC304) |
| `agent.enabled` | `false` | `--agent-enabled` | `CCHK_AGENT_ENABLED` | Report risky settings in the agent config files a commit touches, with `--files`: MCP servers approved without asking (CC601), API requests sent to another endpoint (CC602), commands run without asking or outside the sandbox (CC603), and agent workflows anyone can start (CC604). Covers Claude Code, Codex, Gemini CLI, Cursor CLI, GitHub Copilot in VS Code and the Claude Code GitHub Action; the list is [`agent_configs.toml`](https://github.com/commit-check/commit-check/blob/main/commit_check/agent_configs.toml) |
| `agent.allow_mcp_servers` | `[]` | `--agent-allow-mcp-servers` | `CCHK_AGENT_ALLOW_MCP_SERVERS` | MCP servers, by name, that the agent config may approve (CC601) |
| `agent.allow_api_endpoints` | `[]` | `--agent-allow-api-endpoints` | `CCHK_AGENT_ALLOW_API_ENDPOINTS` | API endpoint URLs the agent config may send requests to (CC602), such as your company's LLM gateway |
| `pull_request.ai_declaration_checkboxes` | `[]` (off) | — | — | The AI declaration checkboxes of your pull request template (often headed "AI disclosure"), e.g. `["No AI tools were used", "AI tools were used"]`. A description checked with `--ai-attribution-only` must tick exactly one of them (CC501). Each entry matches a box whose text starts with it, ignoring case and bold; boxes in HTML comments and code blocks do not count |
| `pull_request.require_issue_reference` | `false` | — | — | A description checked with `--pr-body` must name an issue (CC502): `#123`, `GH-123`, `owner/repo#123`, or a link to an issue on GitHub, GitLab or Bitbucket Cloud, or to a Jira ticket. References in HTML comments and code do not count. Add bots such as Dependabot to `commit.ignore_authors` |
| `pull_request.issue_reference_pattern` | `""` (the forms above) | — | — | A regex that replaces what counts as naming an issue (CC502), e.g. `"\\bPROJ-\\d+\\b"` for the Jira keys of one project |
| `pull_request.description_min_length` | `0` (off) | — | — | A description checked with `--pr-body` must have at least this many characters of the author's own words (CC503). HTML comments, headings, task-list lines, rules (`---`) and empty bullets do not count, so an untouched template fails |
| `pull_request.max_changed_files` | `0` (off) | — | — | A pull request checked with `--pr-files <base>...<head>` may change at most this many files (CC504), counted as the "Files changed" tab counts them: a rename once, a file added and removed again not at all. `commit-check-ci` runs it once per request |
| `pull_request.ai_max_changed_files` | `0` (off) | — | — | A stricter cap for a pull request with an AI-attributed commit, one with an AI trailer (CC013) or an AI author (CC017). The smaller cap that applies wins (CC504) |
| `pull_request.max_changed_lines` | `0` (off) | — | — | A pull request checked with `--pr-files <base>...<head>` may add and remove at most this many lines in all (CC505). Lock files such as `package-lock.json`, `uv.lock` and `Cargo.lock` do not count, nor do binary files. `commit-check-ci` runs it once per request |
| `pull_request.ai_max_changed_lines` | `0` (off) | — | — | A stricter line cap for a pull request with an AI-attributed commit, as for `ai_max_changed_files`. The smaller cap that applies wins (CC505) |

Output and appearance are per-run flags, not configuration: `--format json`,
`--no-banner`, `--compact`, `--dry-run`, `--rev` (a commit, or a range such as
`origin/main..HEAD` for every commit on the branch), `--config`. Color follows
`NO_COLOR` / `FORCE_COLOR`. Long-form descriptions: [commit-check.com/configuration](https://commit-check.com/configuration/)

</details>

## AI-native usage

`--format json` gives each finding a stable rule ID, the value it saw, a
suggestion and, when the correction is mechanical, the fix itself:

```console
$ echo "Fix: add streaming support" | commit-check -m --format json
```

The failing entry of its `checks` array, shortened:

```json
{
  "rule_id": "CC001",
  "status": "fail",
  "value": "Fix: add streaming support",
  "fix": "fix: add streaming support",
  "docs_url": "https://commit-check.com/rules/#cc001"
}
```

- **Agent plugin:** gives the agent your rules when a session starts, checks each commit it makes, and asks it to correct one that fails. It includes the skill below, needs `python3`, and does nothing in a repository without a config file.

  ```bash
  claude plugin marketplace add commit-check/commit-check
  claude plugin install commit-check@commit-check
  ```

  For Copilot CLI, write `copilot` in place of `claude`. For Codex, `codex plugin marketplace add` and `codex plugin add` with the same names.

- **Agent skill:** for any other agent, teaches it to follow your `cchk.toml` and never skip the hook:

  ```bash
  npx skills add https://github.com/commit-check/commit-check --skill commit-check
  ```

- **The rules in force:** `commit-check --print-config` prints every setting and rule as JSON, inherited ones included, and what set each.
- **MCP server:** [commit-check-mcp](https://github.com/commit-check/commit-check-mcp).
- **Python API:** `from commit_check.api import validate_message` — see [Python API](https://commit-check.com/guides/python-api/).
- **Exit codes:** `0` passed, or every check skipped · `1` a check failed · `2` the run could not start, such as bad usage or an invalid config ([why](https://commit-check.com/troubleshoot/#exit-codes)). A skipped run validated nothing: read `status`, not only the exit code.

Every JSON field, `notices` and `ai_tools` included: [Reading the JSON](https://commit-check.com/example/#reading-the-json).

## Why Commit Check

| | Commit Check | commitlint | GitHub Rulesets |
|---|:-:|:-:|:-:|
| Conventional Commits | ✅ | ✅ | regex only |
| Branch, tag, author and file rules | ✅ | ❌ | ✅\* |
| Feedback before the push | ✅ | ✅ | ❌ |
| Works with zero config | ✅ | ❌ | ❌ |
| No Node.js | ✅ | ❌ | ✅ |
| JSON output, Python API, MCP | ✅ | ❌ | ❌ |

\*Push rulesets need a Team or Enterprise plan for private repositories.
The full comparison: [commit-check.com/compare](https://commit-check.com/compare/tools/)

## Show that you use it

[![commit-check](https://commit-check.com/badge.svg)](https://commit-check.com)

```text
[![commit-check](https://commit-check.com/badge.svg)](https://commit-check.com)
```

## Community

Questions and ideas go to [Discussions](https://github.com/commit-check/commit-check/discussions),
bugs to [Issues](https://github.com/commit-check/commit-check/issues).
New here? Start with [CONTRIBUTING.md](https://github.com/commit-check/commit-check/blob/main/CONTRIBUTING.md).

[![Contributors](https://contrib.rocks/image?repo=commit-check/commit-check)](https://github.com/commit-check/commit-check/graphs/contributors)

Released under the [MIT License](https://github.com/commit-check/commit-check/blob/main/LICENSE). Releases follow [Semantic Versioning](https://semver.org/).
