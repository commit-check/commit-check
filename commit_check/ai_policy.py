"""A commit message read against the ``disclose`` AI attribution policy.

``disclose`` welcomes AI assistance on three conditions, one rule each: it
is disclosed with one of the project's trailers (CC014), the tool is not
credited as a co-author (CC015), and it does not sign off (CC016). Nothing
here can see assistance that left no trace, so the first is judged on the
traces there are — a co-author line, a sign-off, a vendor's own mark, a
disclosure under some other trailer — none of which counts as the
disclosure the project asked for.

Everything here is pure: no git, no output. The validator in
:mod:`commit_check.engine` turns a report into a verdict.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache

from commit_check.ai_signatures import (
    detect_ai_signatures,
    find_trailers,
    is_none_disclosure,
)
from commit_check.ai_signatures_data import (
    GENERIC_AI,
    PERSON_TRAILERS,
    ROLE_CO_AUTHOR,
    ROLE_DISCLOSURE,
    ROLE_SIGNOFF,
)
from commit_check.fixes import append_trailer, rewrite_lines

#: One signature as :func:`detect_ai_signatures` reports it.
Signature = dict[str, str]

_PERSON_KEYS = frozenset(key.lower() for key in PERSON_TRAILERS)


@dataclass(frozen=True)
class Disclosure:
    """A trailer with an accepted key, and whether it counts."""

    key: str  # as written in the message
    value: str
    line: str
    # Why it does not count: "empty" (no value), "pattern" (the value does
    # not match ai_disclosure_pattern); "" when it does.
    problem: str = ""

    @property
    def ok(self) -> bool:
        return not self.problem

    @property
    def says_none(self) -> bool:
        """Whether it declares that no AI tool helped (``Assisted-by: none``)."""
        return is_none_disclosure(self.value)


@dataclass(frozen=True)
class AiPolicyReport:
    """What one message says about AI assistance, sorted by what each rule asks."""

    disclosures: list[Disclosure]
    #: The tool credited under a person trailer the project does not accept
    #: as a disclosure.
    co_author_lines: list[Signature]
    #: The tool certifying the Developer Certificate of Origin.
    signoff_lines: list[Signature]
    #: A disclosure written with a trailer the project does not accept.
    other_disclosures: list[Signature]
    #: A vendor's own mark: a "Generated with" line, a session-ID trailer.
    stamps: list[Signature]

    @property
    def disclosed(self) -> bool:
        """Whether an accepted, well-formed disclosure names a tool."""
        return any(d.ok and not d.says_none for d in self.disclosures)

    @property
    def declared(self) -> bool:
        """Whether an accepted disclosure says either way, ``none`` included."""
        return any(d.ok for d in self.disclosures)

    @property
    def says_none(self) -> list[Disclosure]:
        """The disclosures that declare no AI tool helped."""
        return [d for d in self.disclosures if d.says_none]

    @property
    def malformed(self) -> list[Disclosure]:
        return [d for d in self.disclosures if d.problem]

    @property
    def evidence(self) -> list[Signature]:
        """Every sign of AI assistance that is not itself an accepted disclosure."""
        return [
            *self.co_author_lines,
            *self.signoff_lines,
            *self.other_disclosures,
            *self.stamps,
        ]

    @property
    def undisclosed(self) -> bool:
        """AI assistance shows, and no accepted disclosure says so."""
        return bool(self.evidence) and not self.disclosed

    @property
    def compliant(self) -> bool:
        return not (
            self.undisclosed
            or self.malformed
            or self.co_author_lines
            or self.signoff_lines
            # "none" beside a tool contradicts itself.
            or (self.says_none and self.disclosed)
        )


def analyze(message: str, accepted: list[str], pattern: str = "") -> AiPolicyReport:
    """Read *message* under a policy accepting the *accepted* trailers.

    :param accepted: The trailer keys that disclose AI assistance, in the
        project's spelling; matched case-insensitively.
    :param pattern: A regex the disclosure's value must match from its
        start (``re.match``), or empty for any non-empty value.

    The three rules ask about the same message under the same settings, so
    the reading is memoised; the report is shared and never modified.
    """
    return _analyze(message, tuple(accepted), pattern)


def _problem_with(value: str, pattern: str) -> str:
    """Why a disclosure does not count, or ``""`` when it does."""
    if not value:
        return "empty"
    # "none" is the one value every project's pattern accepts: it names no
    # tool, so there is no agent/model to write.
    if pattern and not is_none_disclosure(value) and not re.match(pattern, value):
        return "pattern"
    return ""


def _read_disclosures(
    message: str, accepted: list[str], pattern: str, ai_lines: set[str]
) -> list[Disclosure]:
    """The accepted trailers the message carries, and whether each counts.

    A person trailer discloses a tool only when its value names one.
    """
    disclosures = []
    for key, value, line in find_trailers(message, accepted):
        line = line.strip()
        if key.lower() in _PERSON_KEYS and line not in ai_lines:
            continue
        disclosures.append(Disclosure(key, value, line, _problem_with(value, pattern)))
    return disclosures


def _by_role(
    signatures: list[Signature], disclosure_lines: set[str]
) -> tuple[list[Signature], list[Signature], list[Signature], list[Signature]]:
    """The signatures that are not accepted disclosures, sorted by role."""
    buckets: dict[str, list[Signature]] = {
        ROLE_CO_AUTHOR: [],
        ROLE_SIGNOFF: [],
        ROLE_DISCLOSURE: [],
        "stamp": [],
    }
    for signature in signatures:
        if signature["matched_text"] in disclosure_lines:
            continue
        role = signature["role"]
        buckets[role if role in buckets else "stamp"].append(signature)
    return (
        buckets[ROLE_CO_AUTHOR],
        buckets[ROLE_SIGNOFF],
        buckets[ROLE_DISCLOSURE],
        buckets["stamp"],
    )


@lru_cache(maxsize=8)
def _analyze(message: str, accepted: tuple[str, ...], pattern: str) -> AiPolicyReport:
    """:func:`analyze`, with the arguments in a form a cache can key on."""
    signatures = detect_ai_signatures(message)
    ai_lines = {s["matched_text"] for s in signatures}
    disclosures = _read_disclosures(message, list(accepted), pattern, ai_lines)
    co_authors, signoffs, others, stamps = _by_role(
        signatures, {d.line for d in disclosures}
    )
    return AiPolicyReport(disclosures, co_authors, signoffs, others, stamps)


def _disclosed_value(signature: Signature) -> str:
    """What the disclosure written for *signature* should say.

    The name the tool gave itself, minus any email — the most specific thing
    the commit already carries ("Claude Opus 4.5" rather than "Claude Code")
    — and the name it is known by when the line has none.
    """
    if signature["role"] == ROLE_DISCLOSURE:
        return signature["value"]
    name = signature["value"].split("<", 1)[0].strip()
    return name or signature["tool"]


def propose_fix(
    message: str, report: AiPolicyReport, accepted: list[str], pattern: str = ""
) -> str | None:
    """The message corrected to comply, or ``None`` when that takes a guess.

    A line that credits the tool as a person, or discloses it under another
    trailer, becomes the disclosure when the message has none and goes when
    it has one. A vendor's own mark stays and the disclosure is added beside
    it. A disclosure someone wrote badly is theirs to rewrite. The result is
    read again under the same policy before it is offered.
    """
    if report.compliant or report.malformed:
        return None
    key = accepted[0]
    needed = not report.disclosed
    rewrites: dict[str, str | None] = {
        signature["matched_text"]: (
            f"{key}: {_disclosed_value(signature)}" if needed else None
        )
        for signature in (
            *report.co_author_lines,
            *report.signoff_lines,
            *report.other_disclosures,
        )
    }
    rewritten = bool(rewrites)
    fixed = (rewrite_lines(message, rewrites) if rewrites else None) or message
    # Every way to fall short shows a tool helped, so "none" is not true.
    fixed = _drop_lines(fixed, {d.line.strip() for d in report.says_none})
    if needed and not rewritten:
        appended = _append_stamp_disclosures(fixed, report, key)
        if appended is None:
            return None
        fixed = appended
    if fixed == message or not analyze(fixed, accepted, pattern).compliant:
        return None
    return fixed


def _drop_lines(message: str, lines: set[str]) -> str:
    """*message* without the lines that are exactly one of *lines*.

    A whole line, not a part of one: a body line that quotes a trailer
    ("Write Assisted-by: none when ...") is the author's text and stays.
    """
    kept = [line for line in message.splitlines() if line.strip() not in lines]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(kept)).strip()


def _append_stamp_disclosures(
    message: str, report: AiPolicyReport, key: str
) -> str | None:
    """*message* with a disclosure for every tool only a vendor's mark names.

    Nothing is rewritten then, and the disclosure is added. A mark that
    names no particular tool gives nothing to write after the key.
    """
    tools = list(dict.fromkeys(s["tool"] for s in report.stamps))
    if GENERIC_AI.name in tools:
        return None
    for tool in tools:
        message = append_trailer(message, f"{key}: {tool}")
    return message
