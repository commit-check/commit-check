"""Tests for commit_check.config module."""

import os
import subprocess
import tempfile
from pathlib import Path
from typing import ClassVar
from unittest.mock import MagicMock, patch

import pytest

from commit_check.config import (
    DEFAULT_CONFIG_PATHS,
    MAX_PARENT_CONFIG_BYTES,
    ConfigError,
    _github_shorthand_to_url,
    _load_from_url,
    _resolve_inherit_from,
    deep_merge,
    find_config_path,
    load_config,
)

# String constants used across tests
URLOPEN_MODULE = "commit_check.config._opener.open"
EXAMPLE_CONFIG_URL = "https://example.com/cchk.toml"


class TestConfig:
    @pytest.mark.benchmark
    def test_load_config_with_path_hint(self):
        """Test loading config with explicit path hint."""
        config_content = b"""
[checks]
message = true
branch = true
"""
        with tempfile.NamedTemporaryFile(mode="wb", suffix=".toml", delete=False) as f:
            f.write(config_content)
            f.close()

            try:
                config = load_config(f.name)
                assert "checks" in config
                assert config["checks"]["message"] is True
                assert config["checks"]["branch"] is True
            finally:
                os.unlink(f.name)

    @pytest.mark.benchmark
    def test_load_config_with_nonexistent_path_hint(self):
        """Test loading config when path hint doesn't exist - should raise FileNotFoundError."""
        # Test that specifying a nonexistent config file raises an error
        with pytest.raises(
            FileNotFoundError, match="Specified config file not found: nonexistent.toml"
        ):
            load_config("nonexistent.toml")

    @pytest.mark.benchmark
    def test_load_config_default_cchk_toml(self):
        """Test loading config from default cchk.toml path."""
        config_content = b"""
[checks]
default_cchk = true
"""
        original_cwd = os.getcwd()
        with tempfile.TemporaryDirectory() as tmpdir:
            os.chdir(tmpdir)
            try:
                with open("cchk.toml", "wb") as f:
                    f.write(config_content)

                config = load_config()
                assert "checks" in config
                assert config["checks"]["default_cchk"] is True
            finally:
                os.chdir(original_cwd)

    @pytest.mark.benchmark
    def test_load_config_default_commit_check_toml(self):
        """Test loading config from default commit-check.toml path."""
        config_content = b"""
[checks]
commit_check_toml = true
"""
        original_cwd = os.getcwd()
        with tempfile.TemporaryDirectory() as tmpdir:
            os.chdir(tmpdir)
            try:
                with open("commit-check.toml", "wb") as f:
                    f.write(config_content)

                config = load_config()
                assert "checks" in config
                assert config["checks"]["commit_check_toml"] is True
            finally:
                os.chdir(original_cwd)

    @pytest.mark.benchmark
    def test_load_config_github_cchk_toml(self):
        """Test loading config from .github/cchk.toml path."""
        config_content = b"""
[checks]
github_cchk = true
"""
        original_cwd = os.getcwd()
        with tempfile.TemporaryDirectory() as tmpdir:
            os.chdir(tmpdir)
            try:
                # Create .github directory
                os.makedirs(".github", exist_ok=True)
                with open(".github/cchk.toml", "wb") as f:
                    f.write(config_content)

                config = load_config()
                assert "checks" in config
                assert config["checks"]["github_cchk"] is True
            finally:
                os.chdir(original_cwd)

    @pytest.mark.benchmark
    def test_load_config_github_commit_check_toml(self):
        """Test loading config from .github/commit-check.toml path."""
        config_content = b"""
[checks]
github_commit_check = true
"""
        original_cwd = os.getcwd()
        with tempfile.TemporaryDirectory() as tmpdir:
            os.chdir(tmpdir)
            try:
                # Create .github directory
                os.makedirs(".github", exist_ok=True)
                with open(".github/commit-check.toml", "wb") as f:
                    f.write(config_content)

                config = load_config()
                assert "checks" in config
                assert config["checks"]["github_commit_check"] is True
            finally:
                os.chdir(original_cwd)

    @pytest.mark.benchmark
    def test_load_config_priority_root_over_github(self):
        """Test that root config files have priority over .github folder."""
        root_config = b"""
[checks]
location = "root"
"""
        github_config = b"""
[checks]
location = "github"
"""
        original_cwd = os.getcwd()
        with tempfile.TemporaryDirectory() as tmpdir:
            os.chdir(tmpdir)
            try:
                # Create both root and .github configs
                with open("cchk.toml", "wb") as f:
                    f.write(root_config)
                os.makedirs(".github", exist_ok=True)
                with open(".github/cchk.toml", "wb") as f:
                    f.write(github_config)

                config = load_config()
                assert "checks" in config
                # Should load from root, not .github
                assert config["checks"]["location"] == "root"
            finally:
                os.chdir(original_cwd)

    @pytest.mark.benchmark
    def test_load_config_file_not_found(self):
        """Test returning empty config when no default config files exist."""
        original_cwd = os.getcwd()
        with tempfile.TemporaryDirectory() as tmpdir:
            os.chdir(tmpdir)
            try:
                # Should return empty config when no default files exist
                config = load_config()
                assert config == {}
            finally:
                os.chdir(original_cwd)

    @pytest.mark.benchmark
    def test_load_config_file_not_found_with_invalid_path_hint(self):
        """Test FileNotFoundError when specified path hint doesn't exist."""
        original_cwd = os.getcwd()
        with tempfile.TemporaryDirectory() as tmpdir:
            os.chdir(tmpdir)
            try:
                with pytest.raises(
                    FileNotFoundError,
                    match="Specified config file not found: nonexistent.toml",
                ):
                    load_config("nonexistent.toml")
            finally:
                os.chdir(original_cwd)

    @pytest.mark.benchmark
    def test_default_config_paths_constant(self):
        """Test that DEFAULT_CONFIG_PATHS contains expected paths."""
        assert len(DEFAULT_CONFIG_PATHS) == 4
        assert Path("cchk.toml") in DEFAULT_CONFIG_PATHS
        assert Path("commit-check.toml") in DEFAULT_CONFIG_PATHS
        assert Path(".github/cchk.toml") in DEFAULT_CONFIG_PATHS
        assert Path(".github/commit-check.toml") in DEFAULT_CONFIG_PATHS

    @pytest.mark.benchmark
    def test_toml_load_function_exists(self):
        """Test that toml_load function is properly set up."""
        from commit_check.config import toml_load

        assert callable(toml_load)

        # Test that it can actually parse TOML content
        config_content = b"""
[test]
value = "works"
"""
        with tempfile.NamedTemporaryFile(mode="wb", suffix=".toml", delete=False) as f:
            f.write(config_content)
            f.close()

            try:
                with open(f.name, "rb") as config_file:
                    result = toml_load(config_file)
                assert result == {"test": {"value": "works"}}
            finally:
                os.unlink(f.name)


class TestConfigEdgeCases:
    """Test TOML parsing errors and exception handling."""

    @pytest.mark.benchmark
    def test_load_config_invalid_toml(self):
        """Test handling of invalid TOML syntax."""
        invalid_toml = b"""
[incomplete
missing closing bracket
"""
        with tempfile.NamedTemporaryFile(mode="wb", suffix=".toml", delete=False) as f:
            f.write(invalid_toml)
            f.close()

            try:
                with pytest.raises(ConfigError, match=r"[Ee]xpected") as excinfo:
                    load_config(f.name)
                # The parser's message has a line and column but no file
                # name; the loader adds the path as the user gave it.
                assert str(excinfo.value).startswith(f"{f.name}: ")
                assert isinstance(excinfo.value.__cause__, ValueError)
            finally:
                os.unlink(f.name)

    @pytest.mark.benchmark
    @pytest.mark.skipif(
        os.name == "nt" or os.geteuid() == 0,
        reason="Windows keeps a mode-000 file readable, and so does root",
    )
    def test_load_config_file_permission_error(self):
        """Test handling of file permission errors."""
        config_content = b"""
[checks]
test = true
"""
        with tempfile.NamedTemporaryFile(mode="wb", suffix=".toml", delete=False) as f:
            f.write(config_content)
            f.close()

            try:
                # Remove read permissions to simulate permission error
                os.chmod(f.name, 0o000)

                with pytest.raises(PermissionError):
                    load_config(f.name)
            finally:
                # Restore permissions and clean up
                os.chmod(f.name, 0o644)
                os.unlink(f.name)


class TestDeepMerge:
    """Tests for the deep_merge helper."""

    @pytest.mark.benchmark
    def test_deep_merge_simple(self):
        base = {"a": 1, "b": 2}
        override = {"b": 3, "c": 4}
        assert deep_merge(base, override) is None
        assert base == {"a": 1, "b": 3, "c": 4}

    @pytest.mark.benchmark
    def test_deep_merge_nested(self):
        base = {"commit": {"conventional_commits": True, "subject_max_length": 80}}
        override = {"commit": {"subject_max_length": 72}}
        deep_merge(base, override)
        assert base["commit"]["conventional_commits"] is True
        assert base["commit"]["subject_max_length"] == 72

    @pytest.mark.benchmark
    def test_deep_merge_merges_nested_in_place(self):
        base = {"a": {"x": 1}}
        override = {"a": {"y": 2}}
        deep_merge(base, override)
        assert base["a"] == {"x": 1, "y": 2}

    def test_deep_merge_does_not_alias_new_nested_dicts(self):
        """A nested dict only in *override* is copied, not shared."""
        override = {"files": {"prohibited_patterns": ["*.pem"]}}
        base: dict = {}
        deep_merge(base, override)
        assert base == override
        base["files"]["prohibited_patterns"].append("*.key")
        base["files"]["max_size"] = "1MB"
        assert override == {"files": {"prohibited_patterns": ["*.pem"]}}

    def test_deep_merge_does_not_alias_lists_into_existing_sections(self):
        """A list override into a section *base* already has is copied too."""
        override = {"files": {"prohibited_patterns": ["*.pem"]}}
        base: dict = {"files": {"max_size": "1MB"}}
        deep_merge(base, override)
        assert base == {"files": {"max_size": "1MB", "prohibited_patterns": ["*.pem"]}}
        base["files"]["prohibited_patterns"].append("*.key")
        assert override == {"files": {"prohibited_patterns": ["*.pem"]}}

    def test_deep_merge_replaces_non_dict_with_copied_dict(self):
        base = {"section": "scalar"}
        override = {"section": {"key": ["v"]}}
        deep_merge(base, override)
        assert base["section"] is not override["section"]
        assert base == {"section": {"key": ["v"]}}


class TestResolveInheritFrom:
    """Tests for the _resolve_inherit_from helper."""

    @pytest.mark.benchmark
    def test_no_inherit_from_returns_config_unchanged(self):
        config = {"commit": {"conventional_commits": True}}
        result = _resolve_inherit_from(dict(config))
        assert result == config

    @pytest.mark.benchmark
    def test_inherit_from_local_file(self):
        parent_content = b"""
[commit]
conventional_commits = true
subject_max_length = 100
"""
        with tempfile.NamedTemporaryFile(mode="wb", suffix=".toml", delete=False) as f:
            f.write(parent_content)
            parent_path = f.name

        try:
            config = {
                "inherit_from": parent_path,
                "commit": {"subject_max_length": 72},
            }
            result = _resolve_inherit_from(config)
            # Local config overrides parent
            assert result["commit"]["subject_max_length"] == 72
            # Parent value preserved when not overridden
            assert result["commit"]["conventional_commits"] is True
        finally:
            os.unlink(parent_path)

    @pytest.mark.benchmark
    def test_inherit_from_nonexistent_file_is_ignored(self):
        config = {"inherit_from": "/nonexistent/path/config.toml", "custom": "value"}
        result = _resolve_inherit_from(config)
        assert result == {"custom": "value"}

    @pytest.mark.benchmark
    def test_inherit_from_key_is_removed_from_result(self):
        config = {"inherit_from": "/nonexistent.toml", "commit": {"key": "val"}}
        result = _resolve_inherit_from(config)
        assert "inherit_from" not in result

    @pytest.mark.benchmark
    def test_inherit_from_url_success(self):
        parent_toml = b"[commit]\nsubject_max_length = 100\n"
        mock_response = MagicMock()
        mock_response.read.return_value = parent_toml
        mock_response.__enter__ = lambda s: s
        mock_response.__exit__ = MagicMock(return_value=False)

        with patch(URLOPEN_MODULE, return_value=mock_response):
            config = {
                "inherit_from": EXAMPLE_CONFIG_URL,
                "commit": {"subject_max_length": 72},
            }
            result = _resolve_inherit_from(config)
            assert result["commit"]["subject_max_length"] == 72

    @pytest.mark.benchmark
    def test_inherit_from_url_failure_is_ignored(self):
        import urllib.error

        with patch(
            URLOPEN_MODULE,
            side_effect=urllib.error.URLError("network error"),
        ):
            config = {
                "inherit_from": EXAMPLE_CONFIG_URL,
                "fallback": True,
            }
            result = _resolve_inherit_from(config)
            assert result == {"fallback": True}

    @pytest.mark.benchmark
    def test_inherit_from_http_url_is_rejected(self):
        """HTTP URLs are rejected for security; only HTTPS is allowed."""
        config = {
            "inherit_from": "http://example.com/cchk.toml",
            "fallback": True,
        }
        # urlopen should NOT be called for http:// URLs
        with patch(URLOPEN_MODULE) as mock_urlopen:
            result = _resolve_inherit_from(config)
            mock_urlopen.assert_not_called()
        assert result == {"fallback": True}

    @pytest.mark.benchmark
    def test_inherit_from_github_shorthand(self):
        """Test inherit_from with github: shorthand."""
        parent_toml = b"[commit]\nsubject_max_length = 100\n"
        mock_response = MagicMock()
        mock_response.read.return_value = parent_toml
        mock_response.__enter__ = lambda s: s
        mock_response.__exit__ = MagicMock(return_value=False)

        with patch(URLOPEN_MODULE, return_value=mock_response) as mock_open:
            config = {
                "inherit_from": "github:my-org/.github:cchk.toml",
                "commit": {"subject_max_length": 72},
            }
            result = _resolve_inherit_from(config)

        # Should have fetched the right URL
        call_url = mock_open.call_args[0][0]
        assert "raw.githubusercontent.com" in call_url
        assert "my-org/.github" in call_url
        assert "cchk.toml" in call_url
        # Local override wins
        assert result["commit"]["subject_max_length"] == 72

    @pytest.mark.benchmark
    def test_inherit_from_github_shorthand_with_ref(self):
        """Test inherit_from with github: shorthand specifying a ref."""
        parent_toml = b"[commit]\nconventional_commits = true\n"
        mock_response = MagicMock()
        mock_response.read.return_value = parent_toml
        mock_response.__enter__ = lambda s: s
        mock_response.__exit__ = MagicMock(return_value=False)

        with patch(URLOPEN_MODULE, return_value=mock_response) as mock_open:
            config = {
                "inherit_from": "github:my-org/.github@main:cchk.toml",
            }
            result = _resolve_inherit_from(config)

        call_url = mock_open.call_args[0][0]
        assert "/main/" in call_url
        assert result["commit"]["conventional_commits"] is True


class TestGithubShorthandToUrl:
    """Tests for the _github_shorthand_to_url helper."""

    @pytest.mark.benchmark
    def test_basic_shorthand(self):
        """github:owner/repo:path resolves to raw URL with HEAD."""
        url = _github_shorthand_to_url("github:my-org/.github:cchk.toml")
        assert url == "https://raw.githubusercontent.com/my-org/.github/HEAD/cchk.toml"

    @pytest.mark.benchmark
    def test_shorthand_with_ref(self):
        """github:owner/repo@ref:path resolves to raw URL with given ref."""
        url = _github_shorthand_to_url("github:my-org/.github@main:cchk.toml")
        assert url == "https://raw.githubusercontent.com/my-org/.github/main/cchk.toml"

    @pytest.mark.benchmark
    def test_shorthand_with_subdirectory(self):
        """github:owner/repo:subdir/path resolves correctly."""
        url = _github_shorthand_to_url("github:my-org/config@v1.0:.github/cchk.toml")
        assert (
            url
            == "https://raw.githubusercontent.com/my-org/config/v1.0/.github/cchk.toml"
        )

    @pytest.mark.benchmark
    def test_missing_colon_separator_returns_none(self):
        """Shorthand without file path separator returns None."""
        assert _github_shorthand_to_url("github:my-org/.github") is None

    @pytest.mark.benchmark
    def test_missing_owner_returns_none(self):
        """Shorthand with only a repo name (no owner/repo) returns None."""
        assert _github_shorthand_to_url("github:just-a-name:cchk.toml") is None

    @pytest.mark.benchmark
    def test_empty_path_returns_none(self):
        """Shorthand with empty file path returns None."""
        assert _github_shorthand_to_url("github:my-org/.github:") is None


class TestInheritFromFailuresAreReported:
    """A parent that cannot be loaded is reported on stderr, then ignored.

    The behaviour stays fail-open, as documented: the local config is used on
    its own. Nothing goes to stdout, so ``--format json`` output stays
    parseable.
    """

    LOCAL: ClassVar[dict] = {"commit": {"subject_max_length": 72}}

    @staticmethod
    def _resolve(inherit_from, capsys):
        config = {"inherit_from": inherit_from, "commit": {"subject_max_length": 72}}
        result = _resolve_inherit_from(config)
        out, err = capsys.readouterr()
        assert out == ""
        assert err.count("\n") == 1
        assert err.startswith(f'⊘ inherit_from "{inherit_from}" could not be loaded: ')
        assert err.rstrip().endswith("; continuing with the local config")
        return result, err

    def test_malformed_github_shorthand(self, capsys):
        with patch(URLOPEN_MODULE) as mock_urlopen:
            result, err = self._resolve("github:no-slash-here", capsys)
            mock_urlopen.assert_not_called()
        assert result == self.LOCAL
        assert "github:owner/repo" in err

    def test_unreachable_url(self, capsys):
        import urllib.error

        with patch(
            URLOPEN_MODULE, side_effect=urllib.error.URLError("network unreachable")
        ):
            result, err = self._resolve(EXAMPLE_CONFIG_URL, capsys)
        assert result == self.LOCAL
        assert "network unreachable" in err

    def test_http_url_is_refused(self, capsys):
        with patch(URLOPEN_MODULE) as mock_urlopen:
            result, err = self._resolve("http://example.com/cchk.toml", capsys)
            mock_urlopen.assert_not_called()
        assert result == self.LOCAL
        assert "https://" in err

    def test_unreadable_local_path(self, capsys):
        result, err = self._resolve("/nonexistent/dir/parent.toml", capsys)
        assert result == self.LOCAL
        # The OS's own words: POSIX and Windows phrase it differently.
        assert "No such file" in err or "cannot find the path" in err

    def test_invalid_toml_in_local_parent(self, capsys, tmp_path):
        parent = tmp_path / "parent.toml"
        parent.write_text("[commit\nsubject_max_length = 100\n")
        result, err = self._resolve(str(parent), capsys)
        assert result == self.LOCAL
        assert "line 1" in err

    def test_invalid_toml_in_fetched_parent(self, capsys):
        mock_response = MagicMock()
        mock_response.read.return_value = b"not = valid = toml\n"
        mock_response.__enter__ = lambda s: s
        mock_response.__exit__ = MagicMock(return_value=False)

        with patch(URLOPEN_MODULE, return_value=mock_response):
            result, _err = self._resolve(EXAMPLE_CONFIG_URL, capsys)
        assert result == self.LOCAL

    @pytest.mark.skipif(
        not os.path.exists("/dev/zero"), reason="needs a /dev/zero device"
    )
    def test_device_path_is_refused_without_reading(self, capsys):
        with patch("builtins.open") as mock_open:
            result, err = self._resolve("/dev/zero", capsys)
            mock_open.assert_not_called()
        assert result == self.LOCAL
        assert "not a regular file" in err

    def test_directory_path_is_refused(self, capsys, tmp_path):
        result, err = self._resolve(str(tmp_path), capsys)
        assert result == self.LOCAL
        assert "not a regular file" in err

    def test_oversized_local_parent(self, capsys, tmp_path):
        parent = tmp_path / "parent.toml"
        parent.write_bytes(b"#" * (MAX_PARENT_CONFIG_BYTES + 1))
        result, err = self._resolve(str(parent), capsys)
        assert result == self.LOCAL
        assert "1 MiB limit" in err

    def test_local_parent_at_the_limit_is_read(self, capsys, tmp_path):
        body = b"[commit]\nsubject_max_length = 100\n"
        parent = tmp_path / "parent.toml"
        parent.write_bytes(body + b"#" * (MAX_PARENT_CONFIG_BYTES - len(body)))
        config = {"inherit_from": str(parent), "commit": {"subject_min_length": 5}}
        result = _resolve_inherit_from(config)
        assert result["commit"] == {"subject_max_length": 100, "subject_min_length": 5}
        assert capsys.readouterr().err == ""

    def test_oversized_fetched_parent(self, capsys):
        mock_response = MagicMock()
        mock_response.read.return_value = b"#" * (MAX_PARENT_CONFIG_BYTES + 1)
        mock_response.__enter__ = lambda s: s
        mock_response.__exit__ = MagicMock(return_value=False)

        with patch(URLOPEN_MODULE, return_value=mock_response):
            result, err = self._resolve(EXAMPLE_CONFIG_URL, capsys)
        # The body is read with a bound, never all at once.
        mock_response.read.assert_called_once_with(MAX_PARENT_CONFIG_BYTES + 1)
        assert result == self.LOCAL
        assert "1 MiB limit" in err

    def test_successful_load_prints_nothing(self, capsys, tmp_path):
        parent = tmp_path / "parent.toml"
        parent.write_text("[commit]\nsubject_max_length = 100\n")
        config = {"inherit_from": str(parent), "commit": {"subject_min_length": 5}}
        result = _resolve_inherit_from(config)
        assert result["commit"] == {"subject_max_length": 100, "subject_min_length": 5}
        out, err = capsys.readouterr()
        assert out == "" and err == ""


class TestLoadFromUrl:
    """Tests for the _load_from_url helper."""

    @pytest.mark.benchmark
    def test_load_from_url_success(self):
        toml_content = b"[commit]\nconventional_commits = true\n"
        mock_response = MagicMock()
        mock_response.read.return_value = toml_content
        mock_response.__enter__ = lambda s: s
        mock_response.__exit__ = MagicMock(return_value=False)

        with patch(URLOPEN_MODULE, return_value=mock_response):
            result = _load_from_url(EXAMPLE_CONFIG_URL)
            assert result == {"commit": {"conventional_commits": True}}

    @pytest.mark.benchmark
    def test_load_from_url_network_error(self):
        import urllib.error

        with (
            patch(
                URLOPEN_MODULE,
                side_effect=urllib.error.URLError("network error"),
            ),
            pytest.raises(urllib.error.URLError),
        ):
            _load_from_url(EXAMPLE_CONFIG_URL)

    @pytest.mark.benchmark
    def test_load_from_url_http_error(self):
        import urllib.error

        with (
            patch(
                URLOPEN_MODULE,
                side_effect=urllib.error.HTTPError(
                    EXAMPLE_CONFIG_URL, 404, "Not Found", {}, None
                ),
            ),
            pytest.raises(urllib.error.HTTPError),
        ):
            _load_from_url(EXAMPLE_CONFIG_URL)

    @pytest.mark.benchmark
    def test_load_from_url_rejects_non_https(self):
        with patch(URLOPEN_MODULE) as mock_urlopen:
            with pytest.raises(ValueError, match="https"):
                _load_from_url("http://example.com/cchk.toml")
            mock_urlopen.assert_not_called()


class TestHttpsOnlyRedirects:
    """A parent config fetched over HTTPS must not be redirected off HTTPS."""

    def _redirect(self, target: str):
        import urllib.request

        from commit_check._https import HttpsOnlyRedirectHandler

        req = urllib.request.Request(EXAMPLE_CONFIG_URL)
        handler = HttpsOnlyRedirectHandler()
        return handler.redirect_request(req, None, 302, "Found", {}, target)

    def test_redirect_to_http_is_refused(self):
        import urllib.error

        with pytest.raises(urllib.error.URLError, match="non-HTTPS"):
            self._redirect("http://example.com/cchk.toml")

    def test_redirect_to_https_is_followed(self):
        new_req = self._redirect("https://example.com/moved/cchk.toml")
        assert new_req is not None
        assert new_req.full_url == "https://example.com/moved/cchk.toml"

    def test_opener_is_built_once_on_first_open(self):
        import urllib.request

        from commit_check.config import _LazyOpener

        built = MagicMock()
        with patch.object(urllib.request, "build_opener", return_value=built) as mk:
            lazy = _LazyOpener()
            mk.assert_not_called()
            lazy.open("https://example.com/cchk.toml", timeout=3)
            lazy.open("https://example.com/cchk.toml")
        mk.assert_called_once()
        built.open.assert_any_call("https://example.com/cchk.toml", timeout=3)
        built.open.assert_any_call("https://example.com/cchk.toml", timeout=10)

    def test_opener_uses_the_https_only_handler(self):
        from commit_check._https import HttpsOnlyRedirectHandler
        from commit_check.config import _opener

        assert any(isinstance(h, HttpsOnlyRedirectHandler) for h in _opener.handlers)
        # The default redirect handler must not remain alongside it.
        import urllib.request

        assert not any(
            type(h) is urllib.request.HTTPRedirectHandler for h in _opener.handlers
        )


class TestLoadConfigInheritFrom:
    """Integration tests for load_config with inherit_from."""

    @pytest.mark.benchmark
    def test_load_config_with_inherit_from_local(self):
        parent_content = b"""
[commit]
conventional_commits = true
subject_max_length = 100
"""
        local_content = b"""
inherit_from = "{parent_path}"

[commit]
subject_max_length = 72
"""
        original_cwd = os.getcwd()
        with tempfile.TemporaryDirectory() as tmpdir:
            os.chdir(tmpdir)
            try:
                parent_path = os.path.join(tmpdir, "parent.toml")
                with open(parent_path, "wb") as f:
                    f.write(parent_content)

                # Forward slashes: a Windows backslash is an escape in a TOML string.
                parent_ref = Path(parent_path).as_posix().encode()
                local = local_content.replace(b"{parent_path}", parent_ref)
                with open("cchk.toml", "wb") as f:
                    f.write(local)

                config = load_config()
                assert config["commit"]["conventional_commits"] is True
                assert config["commit"]["subject_max_length"] == 72
            finally:
                os.chdir(original_cwd)


def _git_init(path):
    subprocess.run(["git", "init", "-q", str(path)], check=True)


class TestConfigIsFoundFromASubdirectory:
    """The default paths are repository locations, not cwd-relative ones.

    Run from a subdirectory, the search used to find nothing and the run
    went ahead on the built-in defaults without saying so.
    """

    def test_a_root_config_is_found_from_a_subdirectory(self, tmp_path, monkeypatch):
        _git_init(tmp_path)
        (tmp_path / "cchk.toml").write_text("[commit]\nsubject_max_length = 10\n")
        sub = tmp_path / "pkg" / "src"
        sub.mkdir(parents=True)
        monkeypatch.chdir(sub)
        assert find_config_path().resolve() == (tmp_path / "cchk.toml").resolve()
        assert load_config()["commit"]["subject_max_length"] == 10

    def test_a_config_in_the_current_directory_comes_first(self, tmp_path, monkeypatch):
        # A package in a monorepo with a config of its own keeps using it.
        _git_init(tmp_path)
        (tmp_path / "cchk.toml").write_text("")
        pkg = tmp_path / "pkg"
        (pkg / ".github").mkdir(parents=True)
        (pkg / ".github" / "cchk.toml").write_text("")
        monkeypatch.chdir(pkg)
        with patch("commit_check.config._config_search_root") as mock_root:
            assert find_config_path() == Path(".github/cchk.toml")
            mock_root.assert_not_called()

    def test_a_repository_without_a_config_has_none(self, tmp_path, monkeypatch):
        _git_init(tmp_path)
        (tmp_path / "sub").mkdir()
        monkeypatch.chdir(tmp_path / "sub")
        assert find_config_path() is None

    def test_outside_a_repository_nothing_above_is_searched(
        self, tmp_path, monkeypatch
    ):
        (tmp_path / "sub").mkdir()
        (tmp_path / "cchk.toml").write_text("")
        monkeypatch.chdir(tmp_path / "sub")
        # pytest's temporary directories are not inside a repository.
        assert find_config_path() is None

    def test_a_git_file_marks_the_top_of_a_linked_worktree(self, tmp_path, monkeypatch):
        (tmp_path / ".git").write_text("gitdir: /elsewhere/.git/worktrees/x\n")
        (tmp_path / "cchk.toml").write_text("")
        (tmp_path / "sub").mkdir()
        monkeypatch.chdir(tmp_path / "sub")
        assert find_config_path().resolve() == (tmp_path / "cchk.toml").resolve()


class TestRelativeInheritFrom:
    """A relative ``inherit_from`` is read next to the file that names it."""

    def test_next_to_the_config_file_from_any_directory(self, tmp_path, monkeypatch):
        _git_init(tmp_path)
        github = tmp_path / ".github"
        github.mkdir()
        (github / "base.toml").write_text("[commit]\nsubject_max_length = 50\n")
        (github / "cchk.toml").write_text(
            'inherit_from = "base.toml"\n[commit]\nsubject_min_length = 3\n'
        )
        sub = tmp_path / "sub"
        sub.mkdir()
        for cwd in (tmp_path, sub):
            monkeypatch.chdir(cwd)
            config = load_config()
            assert config["commit"] == {
                "subject_max_length": 50,
                "subject_min_length": 3,
            }

    def test_relative_to_the_current_directory_still_works(
        self, tmp_path, monkeypatch, capsys
    ):
        # Written against the old behaviour: the path is from the repository
        # root, where the CLI is run, not from .github/.
        _git_init(tmp_path)
        github = tmp_path / ".github"
        github.mkdir()
        (tmp_path / "policy").mkdir()
        (tmp_path / "policy" / "base.toml").write_text(
            "[commit]\nsubject_max_length = 50\n"
        )
        (github / "cchk.toml").write_text('inherit_from = "policy/base.toml"\n')
        sub = tmp_path / "sub"
        sub.mkdir()
        # From a subdirectory the same path is read from the repository top.
        for cwd in (tmp_path, sub):
            monkeypatch.chdir(cwd)
            assert load_config()["commit"] == {"subject_max_length": 50}
            assert capsys.readouterr().err == ""

    def test_a_relative_path_found_nowhere_is_reported(
        self, tmp_path, monkeypatch, capsys
    ):
        # Not next to the config, not in the current directory and not at
        # the repository top: the parent is skipped with a warning rather
        # than read from some other place.
        _git_init(tmp_path)
        github = tmp_path / ".github"
        github.mkdir()
        (github / "cchk.toml").write_text(
            'inherit_from = "policy/missing.toml"\n[commit]\nsubject_min_length = 3\n'
        )
        sub = tmp_path / "sub"
        sub.mkdir()
        monkeypatch.chdir(sub)
        assert load_config()["commit"] == {"subject_min_length": 3}
        assert '"policy/missing.toml"' in capsys.readouterr().err

    def test_a_nested_inherit_from_is_reported_not_followed(self, tmp_path, capsys):
        grandparent = tmp_path / "grandparent.toml"
        grandparent.write_text("[commit]\nsubject_min_length = 9\n")
        parent = tmp_path / "parent.toml"
        parent.write_text(
            f'inherit_from = "{grandparent.as_posix()}"\n'
            "[commit]\nsubject_max_length = 50\n"
        )
        result = _resolve_inherit_from({"inherit_from": str(parent)}, tmp_path)
        assert result == {"commit": {"subject_max_length": 50}}
        err = capsys.readouterr().err
        assert (
            f'inherit_from "{grandparent.as_posix()}" in the parent config "{parent}"'
            in err
        )
        assert "only one level of inherit_from is followed" in err

    def test_a_parent_not_loaded_is_collected(self, tmp_path, monkeypatch, capsys):
        """Given a list, load_config adds the notice to it as well as printing it."""
        (tmp_path / "cchk.toml").write_text('inherit_from = "missing.toml"\n')
        monkeypatch.chdir(tmp_path)
        notices: list[dict[str, str]] = []
        assert load_config(notices=notices) == {}
        [notice] = notices
        assert notice["setting"] == "inherit_from"
        assert notice["message"].startswith(
            'inherit_from "missing.toml" could not be loaded: '
        )
        assert capsys.readouterr().err == f"⊘ {notice['message']}\n"

    def test_a_nested_inherit_from_is_collected(self, tmp_path, capsys):
        parent = tmp_path / "parent.toml"
        parent.write_text(
            'inherit_from = "gp.toml"\n[commit]\nsubject_max_length = 50\n'
        )
        notices: list[dict[str, str]] = []
        _resolve_inherit_from({"inherit_from": str(parent)}, tmp_path, notices)
        assert notices == [
            {
                "setting": "inherit_from",
                "message": f'inherit_from "gp.toml" in the parent config "{parent}" '
                "is ignored: only one level of inherit_from is followed",
            }
        ]
