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
