"""Rule builder that creates validation rules from config and catalog."""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from typing import Any

from commit_check import (
    AI_ATTRIBUTION_POLICIES,
    DEFAULT_AI_ATTRIBUTION,
    DEFAULT_AI_DISCLOSURE_PATTERN,
    DEFAULT_AI_DISCLOSURE_TRAILERS,
    DEFAULT_BOOLEAN_RULES,
    DEFAULT_BRANCH_NAMES,
    DEFAULT_BRANCH_TYPES,
    DEFAULT_COMMIT_TYPES,
    DEFAULT_ISSUE_REFERENCE_PATTERN,
    DEFAULT_PUSH_RULES,
    DEFAULT_TAG_REGEX,
    DEFAULT_TEST_PATTERNS,
    FILES_PERMISSIONS,
    GIT_AUTOSQUASH_SUBJECT_PATTERN,
    GIT_MERGE_SUBJECT_PATTERN,
    GIT_REVERT_SUBJECT_PATTERN,
)
from commit_check.agent_config import ALLOWLISTS
from commit_check.ai_signatures_data import PERSON_TRAILER_KEYS
from commit_check.config import ConfigError, report_notice
from commit_check.config_merger import get_default_config
from commit_check.rules_catalog import (
    AGENT_CONFIG_RULES,
    BRANCH_RULES,
    COMMIT_RULES,
    FILES_RULES,
    PUSH_RULES,
    RULES_BY_CHECK,
    TAG_RULES,
    RuleCatalogEntry,
)
from commit_check.util import format_size, parse_size

#: The checks each ``ai_attribution`` policy builds. ``forbid`` rejects every
#: AI signature under one rule; ``disclose`` asks for three things, one rule
#: each, so a project can warn on one while enforcing the others; ``require``
#: asks the same, with CC014 owed by every commit. All reject a tool as the
#: commit's author (CC017).
_DISCLOSE_CHECKS = frozenset(
    {"ai_disclosure", "ai_co_author", "ai_signoff", "ai_author"}
)
_AI_CHECKS_BY_POLICY: dict[str, frozenset[str]] = {
    "ignore": frozenset(),
    "forbid": frozenset({"ai_attribution", "ai_author"}),
    "disclose": _DISCLOSE_CHECKS,
    "require": _DISCLOSE_CHECKS,
}
_AI_CHECKS: frozenset[str] = frozenset().union(*_AI_CHECKS_BY_POLICY.values())

#: A git trailer token: letters, digits and hyphens, and no colon.
_TRAILER_KEY = re.compile(r"^[A-Za-z][A-Za-z0-9-]*$")

#: The description grammar from conventionalbranch.org's spec.json, used when
#: [branch] require_description_grammar is on; otherwise the description is ".+".
_STRICT_BRANCH_DESCRIPTION = r"[a-z0-9]+(?:\.[a-z0-9]+)*(?:-[a-z0-9]+(?:\.[a-z0-9]+)*)*"
_STRICT_BRANCH_SUGGEST = (
    "Use <type>/<description> with an allowed type and a lowercase, "
    "hyphen-separated description (e.g. feature/add-login), "
    "or add the branch to allow_branch_names in config"
)


# Lookup tables for the top-level ``warn`` list, built once at import: a
# check name or rule ID in any case maps to the catalog's check name.
_CHECKS_BY_LOWER_NAME = {check.lower(): check for check in RULES_BY_CHECK}
_CHECKS_BY_LOWER_ID = {
    entry.rule_id.lower(): entry.check
    for entry in RULES_BY_CHECK.values()
    if entry.rule_id
}


@dataclass(frozen=True)
class ValidationRule:
    """A complete validation rule with all necessary information."""

    check: str
    regex: str | None = None
    error: str | None = None
    suggest: str | None = None
    value: Any = None
    allowed: list[str] | None = None
    ignored: list[str] | None = None
    # "error" fails the run; "warn" is reported in full but never fails it.
    # Set from the top-level ``warn`` list in the config.
    severity: str = "error"
    # Whether the catalog's specification applies to this rule. False when the
    # config replaced the format with its own ``message_pattern``: that rule
    # still reports as CC001, but its failure must not point the reader at
    # Conventional Commits.
    enforces_spec: bool = True
    # CC014 under ``ai_attribution = "require"``: a commit with no
    # disclosure at all fails too, not only one whose AI assistance shows.
    required: bool = False

    @property
    def rule_id(self) -> str | None:
        """Stable rule ID from the catalog, e.g. ``CC003``."""
        entry = RULES_BY_CHECK.get(self.check)
        return entry.rule_id if entry else None

    @property
    def docs_url(self) -> str | None:
        """Link to this rule's section in the rules reference."""
        entry = RULES_BY_CHECK.get(self.check)
        return entry.docs_url if entry else None

    @property
    def spec_name(self) -> str | None:
        """Name of the specification the rule enforces, from the catalog."""
        entry = RULES_BY_CHECK.get(self.check)
        return entry.spec_name if entry and self.enforces_spec else None

    @property
    def spec_url(self) -> str | None:
        """Address of the specification the rule enforces, from the catalog."""
        entry = RULES_BY_CHECK.get(self.check)
        return entry.spec_url if entry and self.enforces_spec else None

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary for backward compatibility."""
        result: dict[str, Any] = {
            "check": self.check,
            "regex": self.regex or "",
            "error": self.error or "",
            "suggest": self.suggest or "",
            "severity": self.severity,
        }
        if self.rule_id:
            result["rule_id"] = self.rule_id
        if self.docs_url:
            result["docs_url"] = self.docs_url
        if self.spec_name and self.spec_url:
            result["spec_name"] = self.spec_name
            result["spec_url"] = self.spec_url
        if self.value is not None:
            result["value"] = self.value
        if self.allowed:
            result["allowed"] = self.allowed
            result["allowed_types"] = self.allowed  # Backward compatibility
        if self.ignored:
            result["ignored"] = self.ignored
        return result


#: The [files] setting that says who may make the change CC305 and CC306
#: police, and what each says under ``humans``.
_PERMISSION_KEYS = {
    "test_deletion": "allow_test_deletion",
    "continue_on_error": "allow_continue_on_error",
}
_HUMANS_ONLY_ERRORS = {
    "test_deletion": "Only people may delete test files, and this commit is AI-assisted",
    "continue_on_error": "Only people may let a failing step pass, and this commit is AI-assisted",
}


# The items commit-check ships as defaults for the list settings below. They
# are known to compile, and checking them anyway costs a real re.compile each
# (34 with the default config) in every fresh process.
_DEFAULT_LIST_ITEMS = frozenset(
    DEFAULT_COMMIT_TYPES + DEFAULT_BRANCH_TYPES + DEFAULT_BRANCH_NAMES
)


def _check_list_items(items: list[str], setting: str) -> None:
    """Refuse an item of *setting* a user added that is not a valid regex."""
    for item in items:
        if item not in _DEFAULT_LIST_ITEMS:
            _checked_regex(item, setting)


def _checked_regex(pattern: str, setting: str) -> str:
    """*pattern*, once it is known to compile.

    An unusable pattern otherwise fails on its first ``re.match``, deep
    inside a validator, where main's catch-all prints it as a bare
    "missing ), unterminated subpattern at position 1" and returns exit
    code 1 -- the code a rejected commit gets, with nothing to say which of
    the settings holds the pattern. Compiling it while the rule is built
    names the setting and makes it a configuration error (exit code 2).
    """
    try:
        re.compile(pattern)
    except re.error as e:
        raise ConfigError(
            f"{setting} is not a valid regex: {pattern!r} ({e})", setting=setting
        ) from e
    return pattern


def _string_setting(value: Any, setting: str) -> str:
    """*value*, once it is known to be a string, stripped.

    A number or a boolean used to reach ``.strip()`` and come back from
    main's catch-all as "'int' object has no attribute 'strip'" under exit
    code 1, the code a rejected commit gets.
    """
    if not isinstance(value, str):
        raise ConfigError(f"{setting} must be a string, got {value!r}", setting=setting)
    return value.strip()


def _string_list(
    section: dict[str, Any], key: str, default: list[str], setting: str
) -> list[str]:
    """``section[key]`` as a list of strings, a comma-separated string split.

    ``--allow-commit-types`` and ``CCHK_ALLOW_COMMIT_TYPES`` already split
    on commas; the same string in the TOML file was iterated letter by
    letter, so ``"feat,fix"`` allowed a type called ``f``. Anything else
    that is not a list of strings is refused rather than guessed at.
    """
    value = section.get(key, default)
    # The built-in default needs no checking, and this runs on every rule
    # set built, so it is returned as is.
    if value is default:
        return value
    if isinstance(value, list):
        for item in value:
            if not isinstance(item, str):
                break
        else:
            return value
    elif isinstance(value, str):
        return [item.strip() for item in value.split(",") if item.strip()]
    raise ConfigError(
        f"{setting} must be a list of strings, got {value!r}", setting=setting
    )


#: The settings that take ``true`` or ``false``, as (section, key).
_BOOLEAN_SETTINGS = tuple(
    (section, key)
    for section, defaults in get_default_config().items()
    for key, default in defaults.items()
    if isinstance(default, bool)
)


def _declaration_checkboxes(section: dict[str, Any]) -> list[str]:
    """``[pull_request] ai_declaration_checkboxes``, as the boxes' texts.

    A single string is one box. A list is not split on commas, as other
    lists are, because a box's text is a sentence and may hold one
    ("If AI tools were used, I have disclosed which ones"). Anything else,
    or an empty text, is refused rather than read as "no declaration
    asked for", which would leave the rule the author wrote unenforced.
    """
    setting = "[pull_request] ai_declaration_checkboxes"
    raw = section.get("ai_declaration_checkboxes")
    if raw is None:
        return []
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list) or not all(isinstance(item, str) for item in raw):
        raise ConfigError(
            f"{setting} must be a list of the boxes' texts, e.g. "
            '["No AI tools were used", "AI tools were used"], got ' + repr(raw),
            setting=setting,
        )
    options: list[str] = []
    for item in raw:
        text = " ".join(item.split())
        if not text:
            raise ConfigError(
                f"{setting} cannot hold an empty text: each entry is the text "
                "of one box in the pull request template",
                setting=setting,
            )
        if text.casefold() not in {o.casefold() for o in options}:
            options.append(text)
    return options


def _whole_number(section: dict[str, Any], key: str) -> int:
    """``[pull_request] <key>``, a whole number; 0 when it is not set."""
    setting = f"[pull_request] {key}"
    value = section.get(key, 0)
    # bool is an int: ``true`` would become a limit of 1.
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(
            f"{setting} must be a whole number, got {value!r}", setting=setting
        )
    return value


def _description_length_rule(section: dict[str, Any]) -> ValidationRule | None:
    """CC503, when ``[pull_request] description_min_length`` is above 0."""
    length = _whole_number(section, "description_min_length")
    if length <= 0:
        return None
    catalog_entry = RULES_BY_CHECK["description_min_length"]
    return ValidationRule(
        check=catalog_entry.check,
        value=length,
        error=(catalog_entry.error or "").format(min_len=length),
        suggest=catalog_entry.suggest,
    )


def _size_cap_rule(section: dict[str, Any], check: str) -> ValidationRule | None:
    """CC504 or CC505, when ``<check>`` or ``ai_<check>`` is above 0.

    *check* is ``max_changed_files`` or ``max_changed_lines``. The value holds
    both caps, 0 for one that is off: the AI cap applies only when a commit in
    the pull request is AI-attributed.
    """
    caps = {key: max(_whole_number(section, key), 0) for key in (check, f"ai_{check}")}
    if not any(caps.values()):
        return None
    catalog_entry = RULES_BY_CHECK[check]
    return ValidationRule(
        check=catalog_entry.check,
        value=caps,
        error=catalog_entry.error,
        suggest=catalog_entry.suggest,
    )


def _issue_reference_rule(section: dict[str, Any]) -> ValidationRule | None:
    """CC502, when ``[pull_request] require_issue_reference`` is true.

    ``issue_reference_pattern`` replaces what counts as naming an issue; it
    is refused when the rule is off too, so a typo in it does not wait to
    surface until the day the rule is turned on.
    """
    required = section.get("require_issue_reference", False)
    if not isinstance(required, bool):
        setting = "[pull_request] require_issue_reference"
        raise ConfigError(
            f"{setting} must be true or false, got {required!r}", setting=setting
        )
    setting = "[pull_request] issue_reference_pattern"
    pattern = _string_setting(section.get("issue_reference_pattern", ""), setting)
    if pattern:
        _checked_regex(pattern, setting)
    if not required:
        return None
    catalog_entry = RULES_BY_CHECK["issue_reference"]
    suggest = catalog_entry.suggest
    if pattern:
        suggest = f"Name the issue this change is for, in a form that matches {pattern}"
    return ValidationRule(
        check=catalog_entry.check,
        regex=pattern or DEFAULT_ISSUE_REFERENCE_PATTERN,
        error=catalog_entry.error,
        suggest=suggest,
    )


def _check_booleans(config: dict[str, Any]) -> None:
    """Refuse a boolean setting given anything but ``true`` or ``false``.

    ``"false"`` is a non-empty string, so it used to turn the rule on.
    """
    for section, key in _BOOLEAN_SETTINGS:
        values = config.get(section)
        if not isinstance(values, dict):
            continue
        value = values.get(key)
        if value is not None and not isinstance(value, bool):
            setting = f"[{section}] {key}"
            raise ConfigError(
                f"{setting} must be true or false, got {value!r}", setting=setting
            )


def _check_author_lists(config: dict[str, Any]) -> None:
    """Make each ``ignore_authors`` a list, or refuse it.

    A string such as ``"renovate[bot], Bot User"`` was tested with ``in``,
    which on a string is a substring match: any author whose name was part
    of it, ``bot`` or ``Bot``, skipped every check. A comma-separated string
    is now split, as ``--ignore-authors`` and ``CCHK_IGNORE_AUTHORS`` split it.
    """
    for section in ("commit", "branch"):
        values = config.get(section)
        if isinstance(values, dict) and "ignore_authors" in values:
            values["ignore_authors"] = _string_list(
                values, "ignore_authors", [], f"[{section}] ignore_authors"
            )


class RuleBuilder:
    """Builds validation rules from config and catalog entries.

    :param notices: Where to add a notice for each ``[files]`` setting that
        cannot be used, as well as printing it; see
        :func:`~commit_check.config.report_notice`.
    """

    def __init__(
        self,
        config: dict[str, Any],
        notices: list[dict[str, str]] | None = None,
    ):
        self.config = config
        self.notices = notices
        self.commit_config = config.get("commit", {})
        self.branch_config = config.get("branch", {})
        self.push_config = config.get("push", {})
        self.tag_config = config.get("tag", {})
        self.files_config = config.get("files", {})
        _check_booleans(config)
        _check_author_lists(config)
        self.warn_checks = self._resolve_warn_list(config.get("warn", []))

    def build_all_rules(self) -> list[ValidationRule]:
        """Build all validation rules from config."""
        rules = []
        rules.extend(self._build_commit_rules())
        rules.extend(self._build_branch_rules())
        rules.extend(self._build_push_rules())
        rules.extend(self._build_files_rules())
        rules.extend(self._build_agent_config_rules())
        rules.extend(self._build_tag_rules())
        rules.extend(self._build_pull_request_rules())
        if not self.warn_checks:
            return rules
        return [
            replace(rule, severity="warn") if rule.check in self.warn_checks else rule
            for rule in rules
        ]

    @staticmethod
    def _resolve_warn_list(names: Any) -> frozenset[str]:
        """The checks the top-level ``warn`` list demotes to warnings.

        Entries name a check (``branch``) or a rule ID (``CC201``), in any
        case. A name nothing matches is refused rather than ignored: a typo that silently
        left the rule enforcing would be discovered by whoever it blocked.
        """
        # The common config lists nothing, and the builder runs once per
        # check; that path pays for nothing here. Only an absent key, an
        # empty list or an empty string mean "nothing": ``warn = false`` is
        # a type error, not a way to switch warnings off.
        if names is None or names == []:
            return frozenset()
        if isinstance(names, str):
            names = [names] if names.strip() else []
        if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
            raise ConfigError(
                'warn must be a list of rule names, e.g. warn = ["branch"]'
            )
        resolved = set()
        for name in names:
            key = name.strip().lower()
            if key in _CHECKS_BY_LOWER_NAME:
                resolved.add(_CHECKS_BY_LOWER_NAME[key])
            elif key in _CHECKS_BY_LOWER_ID:
                resolved.add(_CHECKS_BY_LOWER_ID[key])
            else:
                known = ", ".join(sorted(RULES_BY_CHECK))
                raise ConfigError(
                    f"warn names an unknown rule {name!r}. Known rules: {known}"
                )
        return frozenset(resolved)

    def _build_commit_rules(self) -> list[ValidationRule]:
        """Build commit-related validation rules."""
        rules = []

        for catalog_entry in COMMIT_RULES:
            rule = self._build_single_rule(catalog_entry, self.commit_config)
            if rule:
                rules.append(rule)

        return rules

    def _build_branch_rules(self) -> list[ValidationRule]:
        """Build branch-related validation rules."""
        rules = []

        for catalog_entry in BRANCH_RULES:
            rule = self._build_single_rule(catalog_entry, self.branch_config)
            if rule:
                rules.append(rule)

        return rules

    def _build_push_rules(self) -> list[ValidationRule]:
        """Build push-related validation rules."""
        rules = []

        for catalog_entry in PUSH_RULES:
            rule = self._build_push_rule(catalog_entry)
            if rule:
                rules.append(rule)

        return rules

    def _build_files_rules(self) -> list[ValidationRule]:
        """Build file-metadata validation rules.

        All are off by default: each rule exists only when its
        [files] setting carries a usable value, and malformed values (a
        non-table section, an unparsable size, a non-list pattern set)
        disable the rule rather than failing every commit. CC305 and CC306
        refuse a value they do not know, as other choices do.
        """
        if isinstance(self.files_config, dict):
            files_config = self.files_config
        else:
            # A scalar [files] carries no settings to read, so every rule
            # below would report "not configured" — say what is actually
            # wrong instead of letting the section disappear silently.
            if self.files_config:
                report_notice(
                    self.notices,
                    "[files]",
                    f"[files] must be a table, got {self.files_config!r}; "
                    "the file rules are disabled",
                )
            files_config = {}
        builders = {
            "file_size": self._build_file_size_rule,
            "file_pattern": self._build_file_pattern_rule,
            "path_length": self._build_path_length_rule,
            "test_deletion": self._build_permission_rule,
            "continue_on_error": self._build_permission_rule,
        }
        #: The [files] key each rule reads, for reporting unusable values.
        settings = {
            "file_size": "max_size",
            "file_pattern": "prohibited_patterns",
            "path_length": "max_path_length",
        }

        rules = []
        for catalog_entry in FILES_RULES:
            builder = builders.get(catalog_entry.check)
            rule = builder(catalog_entry, files_config) if builder else None
            if rule:
                rules.append(rule)
                continue
            # A value that was set but could not be used disables its rule.
            # Staying quiet would leave a policy the author believes is in
            # force silently absent, so name the setting and its value.
            key = settings.get(catalog_entry.check)
            configured = files_config.get(key) if key else None
            if configured:
                report_notice(
                    self.notices,
                    f"[files] {key}",
                    f"[files] {key} = {configured!r} is not usable; "
                    f"{catalog_entry.rule_id} {catalog_entry.name} is disabled",
                )
        return rules

    @staticmethod
    def _build_file_size_rule(
        catalog_entry: RuleCatalogEntry, files_config: dict[str, Any]
    ) -> ValidationRule | None:
        """Build the file size rule when max_size parses to a usable limit."""
        max_size = parse_size(files_config.get("max_size"))
        if max_size is None:
            return None
        rendered = format_size(max_size)
        return ValidationRule(
            check=catalog_entry.check,
            error=(catalog_entry.error or "").format(max_size=rendered),
            suggest=(catalog_entry.suggest or "").format(max_size=rendered),
            value=max_size,
        )

    @staticmethod
    def _build_file_pattern_rule(
        catalog_entry: RuleCatalogEntry, files_config: dict[str, Any]
    ) -> ValidationRule | None:
        """Build the prohibited-pattern rule from the usable list entries."""
        raw = files_config.get("prohibited_patterns")
        patterns = (
            [p for p in raw if isinstance(p, str) and p.strip()]
            if isinstance(raw, list)
            else []
        )
        if not patterns:
            return None
        return ValidationRule(
            check=catalog_entry.check,
            error=catalog_entry.error,
            suggest=catalog_entry.suggest,
            value=patterns,
        )

    @staticmethod
    def _build_path_length_rule(
        catalog_entry: RuleCatalogEntry, files_config: dict[str, Any]
    ) -> ValidationRule | None:
        """Build the path length rule when max_path_length is a positive int."""
        max_len = files_config.get("max_path_length")
        if isinstance(max_len, bool) or not isinstance(max_len, int) or max_len <= 0:
            return None
        return ValidationRule(
            check=catalog_entry.check,
            error=(catalog_entry.error or "").format(max_len=max_len),
            suggest=(catalog_entry.suggest or "").format(max_len=max_len),
            value=max_len,
        )

    @staticmethod
    def _build_permission_rule(
        catalog_entry: RuleCatalogEntry, files_config: dict[str, Any]
    ) -> ValidationRule | None:
        """Build CC305 or CC306 unless its setting is ``anyone``.

        The value holds who the rule stops, ``humans`` (in AI-assisted
        commits) or ``nobody``, and for CC305 the test patterns.
        """
        key = _PERMISSION_KEYS[catalog_entry.check]
        setting = f"[files] {key}"
        who = files_config.get(key, "anyone")
        if who not in FILES_PERMISSIONS:
            raise ConfigError(
                f"{setting} must be one of {', '.join(FILES_PERMISSIONS)}, got {who!r}",
                setting=setting,
            )
        if who == "anyone":
            return None
        value: dict[str, Any] = {"who": who}
        suggest = catalog_entry.suggest
        if catalog_entry.check == "test_deletion":
            value["patterns"] = _string_list(
                files_config,
                "test_patterns",
                DEFAULT_TEST_PATTERNS,
                "[files] test_patterns",
            )
            if who == "nobody":
                # No one may delete it, so a person doing it is no way out.
                suggest = "Keep the test"
        return ValidationRule(
            check=catalog_entry.check,
            error=_HUMANS_ONLY_ERRORS[catalog_entry.check]
            if who == "humans"
            else catalog_entry.error,
            suggest=suggest,
            value=value,
        )

    def _build_agent_config_rules(self) -> list[ValidationRule]:
        """Build the agent config rules, CC601 to CC604.

        Off by default, all four at once: ``[agent] enabled = true``
        turns them on. Each rule that has an allowlist carries it as
        ``allowed``. ``warn`` can demote any of them on its own.
        """
        section = self.config.get("agent", {})
        if not isinstance(section, dict):
            if section:
                report_notice(
                    self.notices,
                    "[agent]",
                    f"[agent] must be a table, got {section!r}; "
                    "the agent config rules are disabled",
                )
            return []
        if section.get("enabled") is not True:
            return []
        rules = []
        for catalog_entry in AGENT_CONFIG_RULES:
            key = ALLOWLISTS.get(catalog_entry.check)
            allowed = _string_list(section, key, [], f"[agent] {key}") if key else None
            rules.append(
                ValidationRule(
                    check=catalog_entry.check,
                    error=catalog_entry.error,
                    suggest=catalog_entry.suggest,
                    allowed=allowed,
                )
            )
        return rules

    def _build_pull_request_rules(self) -> list[ValidationRule]:
        """Build the pull request rules.

        CC501 exists only when ``[pull_request] ai_declaration_checkboxes``
        names the boxes, CC502 only when ``require_issue_reference`` is true,
        CC503 only when ``description_min_length`` is above 0, CC504
        only when ``max_changed_files`` or ``ai_max_changed_files`` is and
        CC505 only when ``max_changed_lines`` or ``ai_max_changed_lines`` is; the table
        is otherwise the GitHub App's, and its other keys are not read here.
        """
        section = self.config.get("pull_request", {})
        if not isinstance(section, dict):
            return []
        rules = []
        options = _declaration_checkboxes(section)
        if options:
            catalog_entry = RULES_BY_CHECK["ai_declaration"]
            listed = ", ".join(f'"{option}"' for option in options)
            rules.append(
                ValidationRule(
                    check=catalog_entry.check,
                    allowed=options,
                    error=catalog_entry.error,
                    suggest=(catalog_entry.suggest or "").format(options=listed),
                )
            )
        for rule in (
            _issue_reference_rule(section),
            _description_length_rule(section),
            _size_cap_rule(section, "max_changed_files"),
            _size_cap_rule(section, "max_changed_lines"),
        ):
            if rule:
                rules.append(rule)
        return rules

    def _build_tag_rules(self) -> list[ValidationRule]:
        """Build tag-related validation rules.

        The tag rule is always built — like every check it only runs when
        requested (``--tag``). An empty ``regex`` in the ``[tag]`` section
        deliberately disables the pattern match.
        """
        rules = []

        # Malformed config (a non-table [tag], a non-string regex) falls back
        # to the defaults instead of surfacing as an AttributeError or a
        # TypeError from re.match deep inside the validator.
        tag_config = self.tag_config if isinstance(self.tag_config, dict) else {}

        for catalog_entry in TAG_RULES:
            if catalog_entry.check == "tag":
                regex = tag_config.get("regex", DEFAULT_TAG_REGEX)
                regex = regex.strip() if isinstance(regex, str) else DEFAULT_TAG_REGEX
                if regex:
                    regex = _checked_regex(regex, "[tag] regex")
                rules.append(
                    ValidationRule(
                        check=catalog_entry.check,
                        regex=regex or None,
                        error=catalog_entry.error,
                        suggest=catalog_entry.suggest,
                    )
                )

        return rules

    def _build_push_rule(
        self, catalog_entry: RuleCatalogEntry
    ) -> ValidationRule | None:
        """Build a single push validation rule from catalog entry and config."""
        check = catalog_entry.check

        if check == "no_force_push":
            allow = self.push_config.get(
                "allow_force_push", DEFAULT_PUSH_RULES["allow_force_push"]
            )
            # When allow_force_push is True (default), force pushes are permitted
            # so no blocking rule is needed. Only build the rule when it's False.
            if allow:
                return None
            return ValidationRule(
                check=catalog_entry.check,
                error=catalog_entry.error,
                suggest=catalog_entry.suggest,
                value=False,
            )

        return None

    def _build_single_rule(
        self, catalog_entry: RuleCatalogEntry, section_config: dict[str, Any]
    ) -> ValidationRule | None:
        """Build a single validation rule from catalog entry and config."""
        check = catalog_entry.check

        # Handle special cases that need custom logic
        if check == "message":
            return self._build_conventional_commit_rule(catalog_entry)
        elif check == "branch":
            return self._build_conventional_branch_rule(catalog_entry)
        elif check == "subject_max_length":
            return self._build_length_rule(catalog_entry, "subject_max_length")
        elif check == "subject_min_length":
            return self._build_length_rule(catalog_entry, "subject_min_length")
        elif check == "body_max_line_length":
            return self._build_length_rule(catalog_entry, "body_max_line_length")
        elif check == "ignore_authors":
            return self._build_author_list_rule(catalog_entry, "ignore_authors")
        elif check in _AI_CHECKS:
            return self._build_ai_attribution_rule(catalog_entry)
        elif check == "author_email":
            return self._build_author_pattern_rule(
                catalog_entry, "author_email_pattern"
            )
        elif check == "author_name":
            return self._build_author_pattern_rule(catalog_entry, "author_name_pattern")
        elif check == "merge_base":
            return self._build_merge_base_rule(catalog_entry)
        else:
            return self._build_boolean_rule(catalog_entry, section_config)

    def _build_conventional_commit_rule(
        self, catalog_entry: RuleCatalogEntry
    ) -> ValidationRule | None:
        """Build conventional commit message rule.

        When ``message_pattern`` is set in config, it takes precedence over
        the auto-generated conventional-commits regex.  This allows teams to
        enforce custom formats such as JIRA smart commits
        (``PROJ-123: description``).
        """
        custom_pattern = _string_setting(
            self.commit_config.get("message_pattern", ""), "[commit] message_pattern"
        )
        if custom_pattern:
            custom_pattern = _checked_regex(custom_pattern, "[commit] message_pattern")
            # A team that opted out of Conventional Commits must not be told
            # to follow it: the pattern they chose is the one fact that fixes
            # their message, so the failure names it and links to no spec.
            return ValidationRule(
                check=catalog_entry.check,
                regex=custom_pattern,
                error=f"The commit message does not match the required pattern: {custom_pattern}",
                suggest=(
                    f"Write the message so that it matches {custom_pattern} "
                    "(set by message_pattern in the [commit] config)"
                ),
                enforces_spec=False,
            )

        if not self.commit_config.get("conventional_commits", True):
            return None

        allowed_types = self._get_allowed_commit_types()
        _check_list_items(allowed_types, "[commit] allow_commit_types")
        regex = self._build_conventional_commit_regex(allowed_types)

        types_str = ", ".join(allowed_types)
        suggest = (
            f"Use <type>(<scope>): <description>, where <type> is one of: {types_str}"
        )

        return ValidationRule(
            check=catalog_entry.check,
            regex=regex,
            error=catalog_entry.error,
            suggest=suggest,
            allowed=allowed_types,
        )

    def _build_conventional_branch_rule(
        self, catalog_entry: RuleCatalogEntry
    ) -> ValidationRule | None:
        """Build conventional branch naming rule."""
        if not self.branch_config.get("conventional_branch", True):
            return None

        allowed_types = self._get_allowed_branch_types()
        allowed_names = self._get_allowed_branch_names()
        # Each item goes into one combined regex, where a broken one would
        # surface as an unnamed error at the first match.
        _check_list_items(allowed_types, "[branch] allow_branch_types")
        _check_list_items(allowed_names, "[branch] allow_branch_names")
        regex = self._build_conventional_branch_regex(allowed_types, allowed_names)
        strict = self.branch_config.get("require_description_grammar", False)

        return ValidationRule(
            check=catalog_entry.check,
            regex=regex,
            error=catalog_entry.error,
            suggest=_STRICT_BRANCH_SUGGEST if strict else catalog_entry.suggest,
            allowed=allowed_types,
        )

    def _build_length_rule(
        self, catalog_entry: RuleCatalogEntry, config_key: str
    ) -> ValidationRule | None:
        """Build a subject or body line length rule; 0 switches the rule off."""
        length = self.commit_config.get(config_key)
        if length is None:
            return None
        # bool is an int: ``true`` used to become a limit of 1 character.
        if isinstance(length, bool) or not isinstance(length, int):
            setting = f"[commit] {config_key}"
            raise ConfigError(
                f"{setting} must be a whole number, got {length!r}", setting=setting
            )
        # 0 turns the rule off, as max_path_length = 0 does. It used to be a
        # limit of 0 characters, so a project that only wanted the AI check
        # had to pick an arbitrary large number to get rid of the length one.
        if length <= 0:
            return None

        # The suggestion is templated on the same values as the error: naming
        # the configured length is the whole point of the advice, and "the
        # configured minimum" told the reader less than the error above it.
        error = (
            catalog_entry.error.format(max_len=length, min_len=length)
            if catalog_entry.error
            else None
        )
        suggest = (
            catalog_entry.suggest.format(max_len=length, min_len=length)
            if catalog_entry.suggest
            else None
        )

        return ValidationRule(
            check=catalog_entry.check,
            error=error,
            suggest=suggest,
            value=length,
        )

    def _build_author_list_rule(
        self, catalog_entry: RuleCatalogEntry, config_key: str
    ) -> ValidationRule | None:
        """Build author allow/ignore list rule."""
        author_list = self.commit_config.get(config_key)
        if not isinstance(author_list, list) or not author_list:
            return None

        if config_key == "ignore_authors":
            return ValidationRule(check=catalog_entry.check, ignored=author_list)
        return None

    def _build_author_pattern_rule(
        self, catalog_entry: RuleCatalogEntry, config_key: str
    ) -> ValidationRule | None:
        """Build author name or email validation rule."""
        regex = catalog_entry.regex
        setting = f"[commit] {config_key}"
        configured = _string_setting(self.commit_config.get(config_key, ""), setting)
        if configured:
            regex = _checked_regex(configured, setting)

        return ValidationRule(
            check=catalog_entry.check,
            regex=regex,
            error=catalog_entry.error,
            suggest=catalog_entry.suggest,
        )

    def _build_merge_base_rule(
        self, catalog_entry: RuleCatalogEntry
    ) -> ValidationRule | None:
        """Build merge base validation rule."""
        target = self.branch_config.get("require_rebase_target")
        if not isinstance(target, str) or not target:
            return None

        return ValidationRule(
            check=catalog_entry.check,
            regex=target,
            error=catalog_entry.error,
            suggest=catalog_entry.suggest,
        )

    def _build_ai_attribution_rule(
        self, catalog_entry: RuleCatalogEntry
    ) -> ValidationRule | None:
        """Build one of the AI attribution rules, when the policy asks for it.

        ``forbid`` builds CC013 and CC017. ``disclose`` and ``require`` build
        CC014–CC017, each carrying the accepted trailers and the value
        pattern, so any one of them can judge a message by itself. ``ignore``
        builds nothing.
        """
        policy = self._ai_policy()
        if catalog_entry.check not in _AI_CHECKS_BY_POLICY[policy]:
            return None
        if policy == "forbid":
            return ValidationRule(
                check=catalog_entry.check,
                value=policy,
                error=catalog_entry.error or "",
                suggest=catalog_entry.suggest or "",
            )

        trailers = self._ai_disclosure_trailers()
        if policy == "require" and all(
            t.lower() in PERSON_TRAILER_KEYS for t in trailers
        ):
            # "Co-authored-by: none" credits nobody, so a commit no tool
            # helped would have no line it could write.
            setting = "[commit] ai_disclosure_trailers"
            raise ConfigError(
                f"{setting} needs a trailer such as Assisted-by under "
                f'ai_attribution = "require"',
                setting=setting,
            )
        # The catalog text names the first accepted trailer, the one a fix
        # is written with.
        return ValidationRule(
            check=catalog_entry.check,
            value=policy,
            regex=self._ai_disclosure_pattern() or None,
            allowed=trailers,
            error=(catalog_entry.error or "").format(trailer=trailers[0]),
            suggest=(catalog_entry.suggest or "").format(trailer=trailers[0]),
            required=policy == "require" and catalog_entry.check == "ai_disclosure",
        )

    def _ai_policy(self) -> str:
        """The ``ai_attribution`` policy, once it is known to be one.

        Any other value used to disable the check without a word, so a
        config that read as enforcing enforced nothing.
        """
        policy = self.commit_config.get("ai_attribution", DEFAULT_AI_ATTRIBUTION)
        if policy not in AI_ATTRIBUTION_POLICIES:
            setting = "[commit] ai_attribution"
            raise ConfigError(
                f"{setting} must be one of {', '.join(AI_ATTRIBUTION_POLICIES)}, "
                f"got {policy!r}",
                setting=setting,
            )
        return policy

    def _ai_disclosure_trailers(self) -> list[str]:
        """The trailers that disclose AI assistance, as the config spells them.

        A trailer is a token such as ``Assisted-by``; a trailing colon is
        forgiven. ``Signed-off-by`` is refused: it certifies the Developer
        Certificate of Origin, which only a person can do.
        """
        setting = "[commit] ai_disclosure_trailers"
        raw = self.commit_config.get(
            "ai_disclosure_trailers", DEFAULT_AI_DISCLOSURE_TRAILERS
        )
        if isinstance(raw, str):
            raw = raw.split(",")
        elif not isinstance(raw, list):
            raw = [raw]
        trailers: list[str] = []
        for item in raw:
            # Only a string can name a trailer: str(True) would pass the
            # token test and enforce a trailer called "True".
            name = item.strip().rstrip(":").strip() if isinstance(item, str) else ""
            if name == "" and isinstance(item, str):
                continue
            if not _TRAILER_KEY.match(name) or name.lower() == "signed-off-by":
                raise ConfigError(
                    f"{setting} cannot use {item!r}: a trailer is a token such as "
                    "Assisted-by, and never Signed-off-by, which only a person may add",
                    setting=setting,
                )
            if name.lower() not in {t.lower() for t in trailers}:
                trailers.append(name)
        if not trailers:
            raise ConfigError(
                f'{setting} must name at least one trailer, e.g. ["Assisted-by"]',
                setting=setting,
            )
        return trailers

    def _ai_disclosure_pattern(self) -> str:
        """The regex a disclosure's value must match, or empty for any value.

        Another type is refused rather than read as "no pattern", which
        would leave the rule the author wrote silently unenforced.
        """
        setting = "[commit] ai_disclosure_pattern"
        pattern = self.commit_config.get(
            "ai_disclosure_pattern", DEFAULT_AI_DISCLOSURE_PATTERN
        )
        if not isinstance(pattern, str):
            raise ConfigError(
                f"{setting} must be a regex string, got {pattern!r}", setting=setting
            )
        pattern = pattern.strip()
        return _checked_regex(pattern, setting) if pattern else ""

    def _build_boolean_rule(
        self, catalog_entry: RuleCatalogEntry, section_config: dict[str, Any]
    ) -> ValidationRule | None:
        """Build boolean-based validation rule."""
        check = catalog_entry.check

        default_value = DEFAULT_BOOLEAN_RULES.get(check, True)
        config_value = section_config.get(check, default_value)

        # For "allow_*" rules, only create rule if they're disabled (False)
        # For "require_*" rules, only create rule if they're enabled (True)
        if (
            (check.startswith("allow_") and config_value is True)
            or (check.startswith("require_") and config_value is False)
            or (
                check in ["subject_capitalized", "subject_imperative"]
                and config_value is False
            )
        ):
            return None

        # The case and mood rules judge the description, so they look past a
        # "type(scope)!:" prefix -- but only a prefix that is one: a type the
        # team allows, under Conventional Commits. With those off, "Added:
        # support" or "oops: lowercase" is the subject itself and is judged
        # from its first word. An empty list tells the validator to strip
        # nothing.
        allowed = None
        if check in ("subject_capitalized", "subject_imperative"):
            conventional = self.commit_config.get("conventional_commits", True)
            allowed = self._get_allowed_commit_types() if conventional else []

        return ValidationRule(
            check=catalog_entry.check,
            regex=catalog_entry.regex,
            error=catalog_entry.error,
            suggest=catalog_entry.suggest,
            value=config_value,
            allowed=allowed,
        )

    def _get_allowed_commit_types(self) -> list[str]:
        """Get deduplicated list of allowed commit types."""
        types = _string_list(
            self.commit_config,
            "allow_commit_types",
            DEFAULT_COMMIT_TYPES,
            "[commit] allow_commit_types",
        )
        return list(dict.fromkeys(types))  # Preserve order, remove duplicates

    def _get_allowed_branch_types(self) -> list[str]:
        """Get deduplicated list of allowed branch types."""
        types = _string_list(
            self.branch_config,
            "allow_branch_types",
            DEFAULT_BRANCH_TYPES,
            "[branch] allow_branch_types",
        )
        return list(dict.fromkeys(types))  # Preserve order, remove duplicates

    def _get_allowed_branch_names(self) -> list[str]:
        """Get deduplicated list of allowed branch names."""
        names = _string_list(
            self.branch_config,
            "allow_branch_names",
            DEFAULT_BRANCH_NAMES,
            "[branch] allow_branch_names",
        )
        return list(dict.fromkeys(names))  # Preserve order, remove duplicates

    def _build_conventional_commit_regex(self, allowed_types: list[str]) -> str:
        """Build regex for conventional commit messages."""
        types_pattern = "|".join(sorted(set(allowed_types)))
        # Subjects git writes itself are exempt from the format rule; whether
        # they are allowed at all is CC006/CC007/CC009's call. Git writes each
        # prefix exactly as below, trailing space or quote included, so author
        # prose such as "Merged ...", "Merge the parser tables" or
        # "fixup!! ..." is still held to the format.
        git_prefixes = rf"^(?:{GIT_MERGE_SUBJECT_PATTERN}|{GIT_REVERT_SUBJECT_PATTERN}|{GIT_AUTOSQUASH_SUBJECT_PATTERN})"
        return (
            rf"^({types_pattern})(\([\w\-\.]+\))?(!)?: [^\n]+([\s\S]*)|{git_prefixes}"
        )

    def _build_conventional_branch_regex(
        self, allowed_types: list[str], allowed_names: list[str]
    ) -> str:
        """Build regex for conventional branch names."""
        types_pattern = "|".join(allowed_types)
        # Configured types and names are regular expressions, as they have
        # always been: the built-in "PR-.+" is one, and the Action's own
        # config allows "create-pull-request/.+" that way. Every alternative
        # is anchored at both ends so a name has to match the whole branch
        # name, not merely its start ("main-backup" is not "main"). develop
        # is the specification's third trunk branch, beside main and master.
        # gh-readonly-queue/<base>/pr-<N>-<sha> is the branch GitHub's merge
        # queue creates and runs merge_group checks on; nobody names it.
        # The rest are the branches release bots open their pull requests
        # from, under names their users cannot change without configuring
        # the bot: release-please (release-please--branches--<base>, with
        # --components--<name> in a monorepo), Changesets
        # (changeset-release/<base>), pre-commit.ci's autoupdate and
        # peter-evans/create-pull-request (create-pull-request/patch).
        names_pattern = (
            "master|main|develop|HEAD|PR-.+|gh-readonly-queue/.+"
            "|release-please--branches--.+|changeset-release/.+"
            "|pre-commit-ci-update-config|create-pull-request/.+"
        )
        if allowed_names:
            names_pattern += "|" + "|".join(allowed_names)
        description_pattern = (
            _STRICT_BRANCH_DESCRIPTION
            if self.branch_config.get("require_description_grammar", False)
            else ".+"
        )
        return rf"^(?:{types_pattern})/{description_pattern}$|^(?:{names_pattern})$"
