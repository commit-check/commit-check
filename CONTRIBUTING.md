# Contributing

Thank you for investing your time in contributing to our project! We welcome feedback, bug reports, and pull requests!

## New contributor guide

Our development branch is `main`. When submitting pull requests, please adhere to the following guidelines:

* Add tests for any new features and bug fixes.
* Put a reasonable amount of comments into the code.
* Fork [commit-check](https://github.com/commit-check/commit-check) on your GitHub user account.
* Create a branch from `main`, make your changes on the new branch, and then create a PR against the `main` branch of the commit-check repository.
* Separate unrelated changes into multiple pull requests for better review and management.

By contributing any code or documentation to this repository (by raising pull requests or otherwise), you explicitly agree to the [License Agreement](https://github.com/commit-check/commit-check/blob/main/LICENSE).

## Architecture

### Overview

Commit-check validates Git commit metadata using a pipeline of configurable validators. The key flow is:

```
CLI args / Env vars / TOML file
           │
           ▼
      ConfigMerger          ← Merges all config sources (priority: CLI > Env > TOML > Defaults)
           │
           ▼
       RuleBuilder           ← Builds ValidationRule objects from merged config + rules catalog
           │
           ▼
    ValidationEngine         ← Iterates over rules, picks the right validator for each
           │
           ▼
   BaseValidator subclasses  ← Each validator performs one focused check
           │
           ▼
   Exit code 0 / 1 (rejected) / 2 (config error)
```

### Module responsibilities

```
commit_check/
├── __init__.py          # Package constants: DEFAULT_COMMIT_TYPES, DEFAULT_BRANCH_TYPES, DEFAULT_BOOLEAN_RULES
├── main.py              # CLI entry point, argument parsing, StdinReader
├── api.py               # Public Python API (validate_message, validate_branch, ...) without a subprocess
├── ci.py                # commit-check-ci: checks a whole merge or pull request on GitLab CI and Bitbucket Pipelines
├── config.py            # TOML file loading (stdlib tomllib), inherit_from, deep_merge
├── _https.py            # HTTPS-only opener for an inherit_from URL, imported only when one is used
├── config_merger.py     # ConfigMerger: merges CLI → Env → TOML → Defaults
├── rule_builder.py      # RuleBuilder: creates ValidationRule objects from config + catalog
├── rules_catalog.py     # Catalog of all rules (COMMIT_RULES, BRANCH_RULES, PUSH_RULES, FILES_RULES, AGENT_CONFIG_RULES, PULL_REQUEST_RULES, TAG_RULES)
├── engine.py            # ValidationEngine, BaseValidator ABC, ValidationContext, ValidationResult
├── fixes.py             # Suggested fixes printed with a failure (header, case, WIP, sign-off, branch type)
├── ai_signatures.py     # detect_ai_signatures / has_ai_signature for the ai_attribution rule
├── ai_signatures_data.py # Registry of known AI tool signatures (pure data)
├── agent_config.py      # The agent config rules (CC601-CC604): reads agent_configs.toml and matches the files a commit changes
├── agent_configs.toml   # Per agent: the config files it reads and the risky settings in them (data)
├── ai_policy.py         # The "disclose" policy: reads a message's AI signatures against the accepted trailers and names the corrected message
├── imperatives.py       # IMPERATIVES / NON_IMPERATIVE_LOOKALIKES sets used by the -s stem test in CC003 (not an allow-list)
└── util.py              # Git operations, output formatting (_print_failure)
```

### Validator class hierarchy

```
BaseValidator (ABC)
├── CommitMessageValidator        # Full message: conventional commits format
├── SubjectValidator (ABC)
│   ├── SubjectCapitalizationValidator  # First letter must be uppercase
│   ├── SubjectImperativeValidator      # Subject must start with imperative verb
│   └── SubjectLengthValidator          # Subject length min/max
├── AuthorValidator               # Author name and email format
├── BranchValidator               # Branch naming conventions
├── TagValidator                  # Tag name pattern
├── FilesValidator                # Committed file size, path pattern, path length
│   └── AgentConfigValidator      # Risky settings in committed agent config files (CC601-CC604)
├── MergeBaseValidator            # Merge base / rebase target
├── SignoffValidator              # Signed-off-by trailer presence
├── BodyValidator                 # Commit body presence
├── BodyLineLengthValidator       # Body line length (CC018)
├── ForcePushValidator            # Non-fast-forward push detection
├── CommitTypeValidator           # Handles merge/revert/fixup/wip/empty commits
├── AiAttributionValidator        # AI tool signatures in the message
├── AiAuthorValidator             # An AI tool as the commit's author (CC017)
├── AiDeclarationValidator        # AI declaration checkboxes in a PR description (CC501)
├── IssueReferenceValidator       # Issue reference in a PR description (CC502)
├── DescriptionLengthValidator    # Length of a PR description in the author's own words (CC503)
└── _PullRequestSizeValidator     # Files and lines a pull request changes
    ├── ChangedFilesValidator     # CC504
    └── ChangedLinesValidator     # CC505
```

### Configuration priority cascade

| Priority | Source | Example |
|----------|--------|---------|
| 1 (highest) | CLI arguments | `--subject-max-length=72` |
| 2 | Environment variables | `CCHK_SUBJECT_MAX_LENGTH=72` |
| 3 | TOML config files | `cchk.toml`, `.github/cchk.toml`, etc. |
| 4 (lowest) | Built-in defaults | defined in `commit_check/__init__.py` |

## Development setup

### Prerequisites

- Python 3.11 or newer
- `nox` for running build sessions: `pip install nox`

### Install in development mode

```bash
git clone https://github.com/commit-check/commit-check.git
cd commit-check
pip install -e ".[test]"
```

### Run tests

```bash
# Fastest: run pytest directly
pytest tests/ -v

# With coverage report
nox -s coverage
```

### Lint and format

```bash
# Run all pre-commit hooks (ruff, mypy, codespell, etc.)
nox -s lint

# Or install hooks for automatic checks on every commit
pre-commit install
```

### Documentation

The user documentation lives in a separate repository and is served from
https://commit-check.com; this repository only carries `README.md`. There is no
docs build session here.

### Test the pre-commit hook locally

```bash
pre-commit try-repo  ./../commit-check/ check-message --verbose --hook-stage commit-msg --commit-msg-filename .git/COMMIT_EDITMSG
```

### Debug commit-check wheel package

```bash
python3 -m pip install --upgrade pip
pip install -e ./../commit-check/
commit-check -m
```

## Test commit-check pre-commit hook on GitHub

```yaml
-   repo: https://github.com/commit-check/commit-check
    rev: the tag or revision # update it to test commit hash
    hooks:
    -   id: check-message
    -   id: check-branch
    -   id: check-author-email
```

We appreciate your contributions to make Commit Check even better!
