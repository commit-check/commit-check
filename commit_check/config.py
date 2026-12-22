"""Finding and reading the TOML config file, following ``inherit_from``."""

from __future__ import annotations

import copy
import io
import os
import stat
import sys
import tomllib
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import urllib.request

toml_load = tomllib.load


class ConfigError(ValueError):
    """A configuration that cannot be used: a TOML file that does not parse,
    or a setting that names something that does not exist.

    The message names the offending file where there is one. The CLI reports
    these as exit code 2, apart from a rejected commit (exit code 1), so a
    wrapper can tell a broken policy from a broken commit.

    ``setting`` names the configuration key at fault, for the keys that can
    arrive from a CLI flag or a ``CCHK_*`` variable as well as from the file.
    Naming the file as their source would be a guess, so the message names
    the setting instead and the CLI leaves the file out.
    """

    def __init__(self, message: str, *, setting: str | None = None) -> None:
        super().__init__(message)
        self.setting = setting


def report_notice(
    notices: list[dict[str, str]] | None,
    setting: str,
    message: str,
    mark: str = "⊘",
) -> None:
    """Say that a setting is not in force, on stderr and in *notices*.

    The line on stderr is what a person reads in a terminal; *notices* is
    what reaches the result, ``--format json`` and the Python API, where a
    line printed beside the output is lost. Each entry is
    ``{"setting": ..., "message": ...}``: *setting* names what is not in
    force, as the CLI already writes it (``[files] max_size``,
    ``inherit_from``, a ``CCHK_*`` variable, ``--files``), and *message* is
    the stderr line without its leading *mark*.

    :param notices: The list to add the notice to, or ``None`` to print it only.
    """
    print(f"{mark} {message}", file=sys.stderr)
    if notices is not None:
        notices.append({"setting": setting, "message": message})


DEFAULT_CONFIG_PATHS = [
    Path("cchk.toml"),
    Path("commit-check.toml"),
    Path(".github/cchk.toml"),
    Path(".github/commit-check.toml"),
]


def deep_merge(base: dict[str, Any], override: dict[str, Any]) -> None:
    """Deep merge *override* into *base*, modifying *base* in place.

    Every value taken from *override* is copied before being assigned, so
    nothing the caller passed in (a nested dict or a list such as
    ``prohibited_patterns``) is ever aliased into *base*: a later change to
    *base* cannot reach back and change the caller's config.
    """
    for key, value in override.items():
        if key in base and isinstance(base[key], dict) and isinstance(value, dict):
            deep_merge(base[key], value)
        else:
            base[key] = copy.deepcopy(value)


def _github_shorthand_to_url(value: str) -> str | None:
    """Convert a ``github:`` shorthand to a raw GitHub content URL.

    Supported formats (modelled after Release Drafter's convention):

    * ``github:owner/repo:path/to/file.toml``
      → ``https://raw.githubusercontent.com/owner/repo/HEAD/path/to/file.toml``
    * ``github:owner/repo@ref:path/to/file.toml``
      → ``https://raw.githubusercontent.com/owner/repo/ref/path/to/file.toml``

    :param value: The raw ``inherit_from`` value starting with ``github:``.
    :returns: A resolved HTTPS URL, or ``None`` if the format is unrecognized.
    """
    # Strip the "github:" prefix
    rest = value[len("github:") :]

    # The path separator between repo spec and file path is ":"
    if ":" not in rest:
        return None

    repo_spec, file_path = rest.split(":", 1)
    if not repo_spec or not file_path:
        return None

    # Support optional ref via "@": "owner/repo@ref"
    if "@" in repo_spec:
        repo_part, ref = repo_spec.split("@", 1)
    else:
        repo_part, ref = repo_spec, "HEAD"

    if "/" not in repo_part:
        return None

    return f"https://raw.githubusercontent.com/{repo_part}/{ref}/{file_path}"


class _LazyOpener:
    """The HTTPS-only opener, built on first use.

    Importing ``urllib`` and building the opener are not free, and most runs
    never fetch a parent config at all, so the cost is paid only by the run
    that does.
    """

    def __init__(self) -> None:
        self._opener: urllib.request.OpenerDirector | None = None

    @property
    def handlers(self) -> list[urllib.request.BaseHandler]:
        return list(self._get().handlers)  # type: ignore[attr-defined]

    def _get(self) -> urllib.request.OpenerDirector:
        if self._opener is None:
            from commit_check._https import build_opener

            self._opener = build_opener()
        return self._opener

    def open(self, url: str, timeout: float = 10):  # type: ignore[no-untyped-def]
        return self._get().open(url, timeout=timeout)


_opener = _LazyOpener()


# The largest parent config ``inherit_from`` will read, from a URL or a file.
# A real policy file is a few kilobytes; the cap is there so that a path such
# as ``/dev/zero``, or a URL that never stops sending, fails like any other
# parent that cannot be loaded instead of filling memory.
MAX_PARENT_CONFIG_BYTES = 1024 * 1024


def _read_capped(f: Any) -> bytes:
    """Read at most :data:`MAX_PARENT_CONFIG_BYTES` from *f*.

    One byte more than the cap is requested, so a body that is exactly at
    the cap is accepted and anything longer is told apart from it.

    :raises ValueError: If *f* holds more than the cap.
    """
    data = f.read(MAX_PARENT_CONFIG_BYTES + 1)
    if len(data) > MAX_PARENT_CONFIG_BYTES:
        raise ValueError(
            f"larger than the {MAX_PARENT_CONFIG_BYTES // (1024 * 1024)} MiB limit"
        )
    return data


def _load_from_url(url: str) -> dict[str, Any]:
    """Load TOML config from an HTTPS URL.

    :param url: HTTPS URL pointing to a TOML config file.
    :returns: Parsed config dict.
    :raises ValueError: If the URL does not use HTTPS, the body is larger than
        :data:`MAX_PARENT_CONFIG_BYTES`, or it is not valid TOML
        (``TOMLDecodeError``).
    :raises OSError: If the URL cannot be fetched, or redirects off HTTPS
        (``urllib.error.URLError`` is an ``OSError``).
    """
    if not url.startswith("https://"):
        raise ValueError("only https:// URLs are accepted")
    with _opener.open(url, timeout=10) as response:
        data = _read_capped(response)
    return toml_load(io.BytesIO(data))


def _load_parent_config(
    inherit_from: str, base_dir: Path | None = None
) -> dict[str, Any]:
    """Load the parent config named by an ``inherit_from`` value.

    A relative local path is looked for next to the config file that names
    it (*base_dir*) first, so the reference holds wherever the CLI is run
    from, then in the current directory, and last at the top of the git
    work tree, so a path written relative to either still resolves.

    :raises ValueError: For a malformed ``github:`` shorthand, a non-HTTPS URL,
        a local path that is not a regular file, a parent larger than
        :data:`MAX_PARENT_CONFIG_BYTES`, or one that is not valid TOML
        (``TOMLDecodeError``).
    :raises OSError: For an unreachable URL or an unreadable local file.
    """
    if inherit_from.startswith("github:"):
        url = _github_shorthand_to_url(inherit_from)
        if url is None:
            raise ValueError('expected "github:owner/repo[@ref]:path/to/file.toml"')
        return _load_from_url(url)
    if inherit_from.startswith(("https://", "http://")):
        return _load_from_url(inherit_from)
    path = Path(inherit_from)
    if not path.is_absolute():
        if base_dir is not None and (base_dir / path).exists():
            path = base_dir / path
        elif not path.exists():
            root = _config_search_root()
            if root is not None and (root / path).exists():
                path = root / path
    # Checked before opening: a device such as /dev/zero never ends, and
    # opening a FIFO blocks until something writes to it.
    if not stat.S_ISREG(os.stat(path).st_mode):
        raise ValueError("not a regular file")
    with open(path, "rb") as f:
        data = _read_capped(f)
    return toml_load(io.BytesIO(data))


def _resolve_inherit_from(
    config: dict[str, Any],
    base_dir: Path | None = None,
    notices: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    """Resolve ``inherit_from`` directive, merging parent config with local.

    The ``inherit_from`` key at the top level of a config file may be:

    * A ``github:owner/repo:path`` shorthand (fetches via raw.githubusercontent.com)
    * An HTTPS URL pointing to a TOML config file
    * A local file path

    HTTP (non-TLS) URLs are rejected to prevent MITM attacks.  The parent
    config is loaded first; local settings override the parent.

    Only one level is followed: an ``inherit_from`` in the parent itself is
    dropped with a notice rather than fetched.

    :param config: Already-parsed local TOML dict (may contain ``inherit_from``).
    :param base_dir: Directory of the config file, for a relative local path.
    :param notices: Where to add a notice for a parent that was not loaded,
        as well as printing it; see :func:`report_notice`.
    :returns: Merged config with parent settings applied as base.
    """
    inherit_from = config.pop("inherit_from", None)
    if not inherit_from or not isinstance(inherit_from, str):
        return config

    # Fail open, as documented: a parent that cannot be loaded leaves the
    # local config in force. Say so rather than silently, on stderr so that
    # stdout stays clean for --format json, and in the notices it carries.
    # TOMLDecodeError is a ValueError; URLError is an OSError.
    try:
        parent = _load_parent_config(inherit_from, base_dir)
    except (OSError, ValueError) as e:
        report_notice(
            notices,
            "inherit_from",
            f'inherit_from "{inherit_from}" could not be loaded: {e}; '
            "continuing with the local config",
        )
        parent = {}

    # Left in place it would reach the merged config and be reported as an
    # unknown setting, which reads as a typo rather than a limit.
    if "inherit_from" in parent:
        nested = parent.pop("inherit_from")
        report_notice(
            notices,
            "inherit_from",
            f'inherit_from "{nested}" in the parent config "{inherit_from}" is '
            "ignored: only one level of inherit_from is followed",
        )

    if parent:
        deep_merge(parent, config)
        return parent
    return config


def _load_toml_file(path: Path, shown_as: str | None = None) -> dict[str, Any]:
    """Parse one TOML file, naming it in the error when it does not parse.

    ``TOMLDecodeError`` carries a line and column but no file name, and the
    CLI can be reading any of four default locations, so without the name
    the user is left to guess which file is broken.

    :param path: File to read.
    :param shown_as: The path as the user wrote it, for the error message.
    :raises ConfigError: If the file is not valid TOML.
    """
    with open(path, "rb") as f:
        try:
            return toml_load(f)
        except ValueError as e:  # TOMLDecodeError is a ValueError
            raise ConfigError(f"{shown_as or path}: {e}") from e


def _config_search_root() -> Path | None:
    """The top of the git work tree, or ``None`` outside one.

    The default config paths are repository locations, so they are searched
    from the top, wherever in the work tree the run starts.

    The top is the nearest directory up from the current one that holds a
    ``.git`` directory, or a ``.git`` file as in a linked worktree or a
    submodule. Looking for it costs a few ``stat`` calls, not a ``git
    rev-parse --show-toplevel`` process.
    """
    # os.path rather than pathlib: this runs on every run without a config,
    # and building a Path per parent costs several times the stat calls.
    directory = os.getcwd()
    while True:
        if os.path.exists(os.path.join(directory, ".git")):
            return Path(directory)
        parent = os.path.dirname(directory)
        if parent == directory:
            return None
        directory = parent


def find_config_path(path_hint: str = "") -> Path | None:
    """The config file a run reads, or ``None`` when there is none.

    With ``path_hint`` that is the hint, canonicalised, if it exists. Without
    one it is the first of :data:`DEFAULT_CONFIG_PATHS` that exists in the
    current directory, as before, or failing that at the top of the git work
    tree, given in full. A package in a monorepo with a config of its own
    keeps using it. Kept separate from :func:`load_config` so an error found
    later, in a setting the merged dict no longer attributes to a file, can
    still name the file.
    """
    if path_hint:
        p = Path(path_hint).resolve()
        return p if p.exists() else None
    for candidate in DEFAULT_CONFIG_PATHS:
        if candidate.exists():
            return candidate
    root = _config_search_root()
    if root is None or root == Path.cwd():
        # The current directory was searched above.
        return None
    for candidate in DEFAULT_CONFIG_PATHS:
        if (root / candidate).exists():
            return root / candidate
    return None


def own_settings(path: Path) -> tuple[dict[str, Any], str | None]:
    """What the file at *path* sets itself, and the parent it inherits from.

    :func:`load_config` returns the two merged, which no longer says which of
    them a setting came from.
    """
    config = _load_toml_file(path)
    parent = config.pop("inherit_from", None)
    return config, parent if parent and isinstance(parent, str) else None


def load_config(
    path_hint: str = "", notices: list[dict[str, str]] | None = None
) -> dict[str, Any]:
    """Load and validate config from TOML file.

    Supports ``inherit_from`` at the top level to merge an organization-level
    configuration from a local file path, a ``github:`` shorthand, or an HTTPS
    URL before applying local overrides.

    :param notices: Where to add a notice for an ``inherit_from`` that was not
        followed, as well as printing it; see :func:`report_notice`.
    :raises FileNotFoundError: If ``path_hint`` names a file that does not exist.
    :raises ConfigError: If the file is not valid TOML; the message names it.
    """
    path = find_config_path(path_hint)
    if path is None:
        if path_hint:
            raise FileNotFoundError(f"Specified config file not found: {path_hint}")
        # No default config file: run on the built-in defaults.
        return {}
    return _resolve_inherit_from(
        _load_toml_file(path, shown_as=path_hint or None), path.parent, notices
    )
