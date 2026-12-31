import pytest

from commit_check import config

ORG_CONFIG = "github:commit-check/.github:cchk.toml"


@pytest.fixture(autouse=True)
def _org_config_stays_offline(monkeypatch):
    """Treat the organization config as empty instead of fetching it.

    A test that runs ``main()`` from the repository root loads this
    repository's own ``cchk.toml``, which inherits that file over HTTPS.
    """
    load = config._load_parent_config
    monkeypatch.setattr(
        config,
        "_load_parent_config",
        lambda value, *args: {} if value == ORG_CONFIG else load(value, *args),
    )


@pytest.fixture(autouse=True)
def _plain_git_identity(monkeypatch, tmp_path_factory):
    """Run every test as the same plain developer.

    The author rules read the identity git would record: ``GIT_AUTHOR_*``
    when set, else ``author.name`` and ``author.email``, else ``user.name``
    and ``user.email``. Left to the machine, a coding agent's own identity
    (``Claude <noreply@anthropic.com>``) turns clean commits into
    AI-authored ones, and a runner that exports ``GIT_AUTHOR_NAME``
    overrides what a test mocks. System config is left out too: Git for
    Windows sets ``core.autocrlf`` there. ``safe.directory`` lets git read
    the checkout when another user owns it, as in a container.
    """
    for name in (
        "GIT_AUTHOR_NAME",
        "GIT_AUTHOR_EMAIL",
        "GIT_COMMITTER_NAME",
        "GIT_COMMITTER_EMAIL",
    ):
        monkeypatch.delenv(name, raising=False)
    gitconfig = tmp_path_factory.getbasetemp() / "gitconfig"
    if not gitconfig.exists():
        gitconfig.write_text(
            "[user]\n"
            "\tname = Test Developer\n"
            "\temail = developer@example.com\n"
            "[safe]\n"
            "\tdirectory = *\n",
            encoding="utf-8",
        )
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(gitconfig))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")


@pytest.fixture(autouse=True)
def _no_hook_environment(monkeypatch):
    """Run every test as a command typed in a shell, not as a git hook.

    git sets ``GIT_EDITOR=:`` for the hooks of a commit that opens no
    editor, and a message file is read differently then. A test suite
    started from a hook would inherit it.
    """
    monkeypatch.delenv("GIT_EDITOR", raising=False)
