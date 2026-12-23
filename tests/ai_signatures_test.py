"""Tests for commit_check.ai_signatures — the AI tool signature database."""

import time

import pytest

from commit_check.ai_signatures import (
    ALL_KNOWN_TOOLS,
    ALL_PATTERNS,
    detect_ai_author,
    detect_ai_signatures,
    find_session_links,
    find_trailers,
    groups,
    has_ai_signature,
    tool_named_in,
)
from commit_check.ai_signatures_data import (
    ROLE_CO_AUTHOR,
    ROLE_DISCLOSURE,
    ROLE_SIGNOFF,
    ROLE_STAMP,
    ROLES,
)


class TestDetectAiSignatures:
    """Tests for detect_ai_signatures()."""

    @pytest.mark.benchmark
    def test_no_signatures_in_clean_commit(self):
        """A clean commit message with no AI references returns empty list."""
        message = (
            "feat: add streaming endpoint\n\nSigned-off-by: Alice <alice@example.com>"
        )
        result = detect_ai_signatures(message)
        assert result == []

    @pytest.mark.benchmark
    def test_claude_co_author_with_noreply_email(self):
        """Co-authored-by: Claude with anthropic noreply is detected."""
        message = (
            "feat: implement feature\n\nCo-authored-by: Claude <noreply@anthropic.com>"
        )
        result = detect_ai_signatures(message)
        assert len(result) >= 1
        assert any(s["tool"] == "Claude Code" for s in result)

    @pytest.mark.benchmark
    def test_claude_code_with_github_noreply(self):
        """Co-authored-by: Claude with GitHub noreply is detected."""
        message = "feat: implement feature\n\nCo-authored-by: Claude <12345+Claude@users.noreply.github.com>"
        result = detect_ai_signatures(message)
        assert len(result) >= 1
        assert any(s["tool"] == "Claude Code" for s in result)

    @pytest.mark.benchmark
    def test_human_claude_with_personal_email_ignored(self):
        """A human named Claude with a personal email is NOT detected."""
        message = "feat: add feature\n\nCo-authored-by: Claude Dubois <claude.dubois@gmail.com>"
        result = detect_ai_signatures(message)
        claude_hits = [s for s in result if s["tool"] == "Claude Code"]
        assert len(claude_hits) == 0

    @pytest.mark.benchmark
    def test_claude_model_name_with_noreply_email(self):
        """Model-name co-author with anthropic noreply is detected."""
        message = (
            "feat: add feature\n\n"
            "Co-authored-by: Claude Opus 4.5 (1M context) <noreply@anthropic.com>"
        )
        result = detect_ai_signatures(message)
        assert any(s["tool"] == "Claude Code" for s in result)

    @pytest.mark.benchmark
    def test_space_separated_model_name_detected(self):
        """Space-separated model names with a version are detected."""
        for trailer in (
            "Co-authored-by: Claude Sonnet 4.5 <noreply@anthropic.com>",
            "Co-authored-by: Gemini 2.5 Pro <gemini@example.com>",
            "Co-authored-by: GPT 4 Turbo",
        ):
            message = f"feat: add feature\n\n{trailer}"
            assert has_ai_signature(message), trailer

    @pytest.mark.benchmark
    def test_human_name_with_ordinal_ignored(self):
        """A human name with an ordinal suffix is NOT detected."""
        message = (
            "feat: add feature\n\nCo-authored-by: Claude Dubois 3rd <claude@gmail.com>"
        )
        assert not has_ai_signature(message)

    @pytest.mark.benchmark
    def test_copilot_with_noreply_email(self):
        """Co-authored-by: Copilot with GitHub noreply is detected."""
        message = (
            "fix: resolve bug\n\n"
            "Co-authored-by: Copilot <175728472+Copilot@users.noreply.github.com>"
        )
        result = detect_ai_signatures(message)
        assert len(result) >= 1
        assert any(s["tool"] == "GitHub Copilot" for s in result)

    @pytest.mark.benchmark
    def test_copilot_bare_name(self):
        """Co-authored-by: Copilot (bare, no email) is detected."""
        message = "fix: resolve bug\n\nCo-authored-by: Copilot"
        result = detect_ai_signatures(message)
        assert len(result) >= 1
        assert any(s["tool"] == "GitHub Copilot" for s in result)

    @pytest.mark.benchmark
    def test_kernel_format_with_tool_list(self):
        """Assisted-by with kernel-style tool list is detected."""
        message = (
            "refactor: clean up API\n\n"
            "Assisted-by: Claude:claude-3-opus coccinelle sparse"
        )
        result = detect_ai_signatures(message)
        assert len(result) >= 1
        assert any("Assisted-by" in s["matched_text"] for s in result)

    @pytest.mark.benchmark
    def test_kernel_format_simple(self):
        """Assisted-by with just tool:model is detected."""
        message = "refactor: clean up API\n\nAssisted-by: Claude:claude-sonnet-4"
        result = detect_ai_signatures(message)
        assert len(result) >= 1
        assert any("Assisted-by" in s["matched_text"] for s in result)

    @pytest.mark.benchmark
    def test_multiple_ai_tools_detected(self):
        """Multiple AI tool signatures are all detected."""
        message = (
            "feat: implement feature\n\n"
            "Co-authored-by: Claude <noreply@anthropic.com>\n"
            "Co-authored-by: Copilot <175728472+Copilot@users.noreply.github.com>"
        )
        result = detect_ai_signatures(message)
        tools = {s["tool"] for s in result}
        assert "Claude Code" in tools
        assert "GitHub Copilot" in tools

    @pytest.mark.benchmark
    def test_dedup_matched_text(self):
        """Duplicate matched text is reported only once."""
        message = "feat: add feature\n\nAssisted-by: Claude:claude-sonnet-4"
        result = detect_ai_signatures(message)
        matched_texts = [s["matched_text"] for s in result]
        assert len(matched_texts) == len(set(matched_texts))

    @pytest.mark.benchmark
    def test_human_co_author_not_detected(self):
        """A human Co-authored-by is not flagged."""
        message = "feat: add feature\n\nCo-authored-by: Jane Doe <jane@example.com>"
        result = detect_ai_signatures(message)
        # None of the known AI patterns should match a common human name
        assert len(result) == 0

    @pytest.mark.benchmark
    def test_claude_session_trailer(self):
        """Claude-Session: trailer is detected."""
        message = "feat: update config\n\nClaude-Session: sess_abc123"
        result = detect_ai_signatures(message)
        assert len(result) >= 1
        assert any("Claude-Session" in s["matched_text"] for s in result)

    @pytest.mark.benchmark
    def test_emoji_marker_detected(self):
        """🤖 Generated with Claude marker is detected."""
        message = "feat: add feature\n\n🤖 Generated with Claude Code"
        result = detect_ai_signatures(message)
        assert len(result) >= 1
        assert any("Claude Code" == s["tool"] for s in result)

    @pytest.mark.benchmark
    def test_continue_co_author_with_noreply_email(self):
        """Co-authored-by: Continue with the continue.dev address is detected."""
        message = "feat: add feature\n\nCo-Authored-By: Continue <noreply@continue.dev>"
        result = detect_ai_signatures(message)
        assert any(s["tool"] == "Continue" for s in result)

    @pytest.mark.benchmark
    def test_continue_body_marker_detected(self):
        """The ``Generated with [Continue](...)`` body marker is detected."""
        message = "feat: add feature\n\nGenerated with [Continue](https://continue.dev)"
        result = detect_ai_signatures(message)
        assert any(s["tool"] == "Continue" for s in result)

    @pytest.mark.benchmark
    def test_continue_word_in_body_not_flagged(self):
        """The common word 'continue' in a message body is not a signature."""
        message = "fix: continue on error when the queue is empty"
        assert detect_ai_signatures(message) == []

    @pytest.mark.benchmark
    def test_mistral_vibe_default_signature(self):
        """Both lines Mistral Vibe's system prompt asks for are detected."""
        message = (
            "feat: add feature\n\n"
            "Generated by Mistral Vibe.\n"
            "Co-Authored-By: Mistral Vibe <vibe@mistral.ai>"
        )
        result = detect_ai_signatures(message)
        assert {s["tool"] for s in result} == {"Mistral Vibe"}
        assert {s["role"] for s in result} == {ROLE_STAMP, ROLE_CO_AUTHOR}

    @pytest.mark.benchmark
    def test_vibe_word_in_body_not_flagged(self):
        """The word 'vibe' in a message is not Mistral Vibe's mark."""
        message = "fix: keep the vibe check\n\nGenerated by the release script."
        assert detect_ai_signatures(message) == []

    @pytest.mark.benchmark
    @pytest.mark.parametrize(
        "line",
        [
            "Generated with [Claude Code](https://claude.com/claude-code)",
            "Generated with Claude Code",
            "Generated by Claude Code.",
            "_Generated by [Claude Code](https://claude.ai/code/session_01Cx)_",
            "*Generated with Claude Code*",
        ],
    )
    def test_claude_code_notice_without_emoji(self, line):
        """Claude Code's notice still counts once the emoji is gone."""
        result = detect_ai_signatures(f"feat: add feature\n\n{line}")
        assert [(s["tool"], s["role"]) for s in result] == [("Claude Code", ROLE_STAMP)]

    @pytest.mark.benchmark
    def test_claude_code_session_link_line(self):
        """A line that is only a Claude Code session link is its mark."""
        message = "feat: add feature\n\nhttps://claude.ai/code/session_016y2DnP4kiXgy"
        result = detect_ai_signatures(message)
        assert [(s["tool"], s["role"]) for s in result] == [("Claude Code", ROLE_STAMP)]

    @pytest.mark.benchmark
    @pytest.mark.parametrize(
        ("line", "tool"),
        [
            (
                "Codex Cloud task: https://chatgpt.com/codex/tasks/task_e_6aed1fa617a0",
                "OpenAI Codex",
            ),
            (
                (
                    "Link to Devin run: https://app.devin.ai/sessions/"
                    "14b6a5aba8ec4d10bae1f478cf62563c"
                ),
                "Devin",
            ),
            (
                (
                    "*PR created automatically by Jules for task "
                    "[1785](https://jules.google.com/task/1785) started by @someone*"
                ),
                "Jules",
            ),
            (
                (
                    '<div><a href="https://cursor.com/agents/bc-9595a2d4-04f1-437a'
                    '?cursor_ref=pr_footer">Open in Web</a></div>'
                ),
                "Cursor",
            ),
            (
                (
                    '<a href="https://cursor.com/background-agent?bcId=bc-9595a2d4-04f1">'
                    "Open in Cursor</a>"
                ),
                "Cursor",
            ),
        ],
    )
    def test_agent_run_links(self, line, tool):
        """The link an agent leaves to its run, as in a pull request description."""
        result = detect_ai_signatures(f"Add the parser\n\n{line}")
        assert [(s["tool"], s["role"]) for s in result] == [(tool, ROLE_STAMP)]

    @pytest.mark.benchmark
    @pytest.mark.parametrize(
        "message",
        [
            "docs: link the docs\n\nSee https://cursor.com/docs and https://jules.google.com/.",
            "docs: link the product\n\nSee https://chatgpt.com/codex for details.",
            "fix: drop the old prompt\n\nThe old flow was generated with Claude Code prompts.",
            "docs: explain the rule\n\nA body citing https://claude.ai/code/session_016y mid sentence.",
            "fix: stop the crush on startup\n\nThe crush happened with an empty cache.",
        ],
    )
    def test_prose_about_the_tools_not_flagged(self, message):
        """Naming a tool in a sentence is not the tool's mark."""
        assert detect_ai_signatures(message) == []

    @pytest.mark.benchmark
    def test_crush_default_signature(self):
        """Crush's notice and its default Assisted-by trailer are detected."""
        message = (
            "feat: add feature\n\n💘 Generated with Crush\n\nAssisted-by: Crush:gpt-5"
        )
        result = detect_ai_signatures(message)
        assert [(s["tool"], s["role"]) for s in result] == [
            ("Crush", ROLE_DISCLOSURE),
            ("Crush", ROLE_STAMP),
        ]

    @pytest.mark.benchmark
    def test_aider_suffix_pattern(self):
        """Co-authored-by with (aider) suffix is detected."""
        message = (
            "feat: add feature\n\nCo-authored-by: Some Dev (aider) <dev@example.com>"
        )
        result = detect_ai_signatures(message)
        assert len(result) >= 1
        assert any(s["tool"] == "Aider" for s in result)

    @pytest.mark.parametrize(
        "trailer",
        [
            "Co-authored-by: aider (gpt-4o) <aider@aider.chat>",
            "Co-authored-by: aider (anthropic/claude-sonnet-4) <aider@aider.chat>",
        ],
    )
    def test_aider_default_co_author_trailer(self, trailer):
        """aider's default trailer names the model between name and address."""
        result = detect_ai_signatures(f"feat: add feature\n\n{trailer}")
        assert [s["tool"] for s in result] == ["Aider"]

    @pytest.mark.benchmark
    def test_generic_model_name_detected(self):
        """Model names like claude-sonnet-4 in Co-authored-by are detected."""
        message = (
            "feat: add feature\n\nCo-authored-by: claude-sonnet-4 <bot@example.com>"
        )
        result = detect_ai_signatures(message)
        assert len(result) >= 1
        assert any(s["tool"] == "Generic AI" for s in result)

    @pytest.mark.benchmark
    def test_generic_gpt_model_detected(self):
        """gpt-4-turbo in Co-authored-by is detected."""
        message = "feat: add feature\n\nCo-authored-by: gpt-4-turbo <bot@example.com>"
        result = detect_ai_signatures(message)
        assert len(result) >= 1
        assert any(s["tool"] == "Generic AI" for s in result)

    @pytest.mark.benchmark
    def test_all_known_tools_have_patterns(self):
        """All known tools have at least one pattern."""
        for tool in ALL_KNOWN_TOOLS:
            assert len(tool.patterns) >= 1, f"{tool.name} has no patterns"

    @pytest.mark.benchmark
    def test_all_patterns_compile(self):
        """All patterns in the master registry compile successfully."""
        for regex, tool_name, desc, kind, role in ALL_PATTERNS:
            assert regex is not None, f"{tool_name}: {desc} has None regex"
            assert kind in ("trailer", "body_marker"), (
                f"{tool_name}: invalid kind {kind}"
            )
            assert role in ROLES, f"{tool_name}: invalid role {role}"

    @pytest.mark.benchmark
    def test_kind_field_correct_for_body_marker(self):
        """Body markers have kind='body_marker', not 'trailer'."""
        message = "feat: add feature\n\nGenerated by AI"
        result = detect_ai_signatures(message)
        for r in result:
            if r["description"].startswith("``Generated by AI"):
                assert r["kind"] == "body_marker", (
                    f"Expected body_marker, got {r['kind']}"
                )

    @pytest.mark.benchmark
    def test_kind_field_correct_for_trailer(self):
        """Trailers have kind='trailer'."""
        message = "feat: add feature\n\nCo-authored-by: Claude <noreply@anthropic.com>"
        result = detect_ai_signatures(message)
        for r in result:
            assert r["kind"] == "trailer", f"Expected trailer, got {r['kind']}"


class TestHasAiSignature:
    """Tests for has_ai_signature()."""

    @pytest.mark.benchmark
    def test_clean_message(self):
        """Returns False for a clean commit message."""
        assert has_ai_signature("feat: add feature") is False

    @pytest.mark.benchmark
    def test_with_ai_signature(self):
        """Returns True when AI signature present."""
        assert (
            has_ai_signature(
                "feat: add feature\n\nCo-authored-by: Claude <noreply@anthropic.com>"
            )
            is True
        )

    @pytest.mark.benchmark
    def test_empty_message(self):
        """Returns False for empty message."""
        assert has_ai_signature("") is False


class TestHumanNameFalsePositives:
    """Human co-authors whose names overlap with AI tool/model tokens.

    The generic model-name pattern requires a hyphenated model suffix
    (e.g. ``claude-sonnet-4``), so a bare human first name — even with a
    personal email — must never be flagged.
    """

    @pytest.mark.benchmark
    @pytest.mark.parametrize(
        "trailer",
        [
            "Co-authored-by: Claude <claude.dubois@gmail.com>",
            "Co-authored-by: Gemini Rossi <gemini@rossi.it>",
            "Co-authored-by: gpt <someone@example.com>",
            "Co-authored-by: Claude Monet <claude@monet.fr>",
            "Co-authored-by: Jules Verne <jules@example.com>",
            "Co-authored-by: Jules <jules@example.com>",
            "Co-authored-by: Amp <amp@example.com>",
            # Same domain as the OpenHands agent, but a person's address.
            "Co-authored-by: Graham Neubig <graham@all-hands.dev>",
            # A person's GitHub noreply address, and a name that only
            # contains Copilot.
            "Co-authored-by: Jane Dev <12345+jane@users.noreply.github.com>",
            "Co-authored-by: Copilot Fan <copilot@example.com>",
            # A person who signs with the first name alone.
            "Co-authored-by: Devin <devin@example.org>",
            "Signed-off-by: Devin <devin@example.org>",
            # Made-with names other things too; only Cursor is Cursor's mark.
            "Made-with: love",
            "Made-with: Cursors and arrows",
            # "Continue" is a common word and a possible surname; only the
            # continue.dev noreply address is Continue's mark.
            # "Vibe" alone is a word and a name; only "Mistral Vibe" and
            # Vibe's own address name the tool.
            "Co-authored-by: Vibe Smith <vibe@example.com>",
            "Co-authored-by: Jane Dev <jane@mistral.ai>",
            "Co-authored-by: Qwen Li <qwen@example.com>",
            "Co-authored-by: Continue <dev@example.com>",
            "Co-authored-by: Alex Continue <alex@example.com>",
            # A person at Continue signing with their own @continue.dev address
            # is a human, not the bot's noreply@ address.
            "Signed-off-by: Jane <jane@continue.dev>",
            # A look-alike domain must not satisfy the continue.dev anchor.
            "Co-authored-by: Continue <noreply@continue.dev.evil.com>",
            # People credited for a review or a report keep their own names,
            # even at an AI vendor's domain.
            "Reviewed-by: Alice <alice@anthropic.com>",
            "Reviewed-by: Claude Dubois <claude@example.org>",
            "Reported-by: Devin <devin@example.org>",
            # "Warp" and "Crush" are words and names; only their agents'
            # addresses name the tools.
            "Co-authored-by: Warp <warp@example.com>",
            "Co-authored-by: Jane Dev <jane@warp.dev>",
            "Co-authored-by: Crush Smith <crush@example.com>",
        ],
    )
    def test_bare_human_name_not_detected(self, trailer):
        """A human co-author is not treated as an AI signature."""
        message = f"feat: add feature\n\n{trailer}"
        assert detect_ai_signatures(message) == []
        assert has_ai_signature(message) is False

    @pytest.mark.benchmark
    @pytest.mark.parametrize(
        "trailer",
        [
            "Co-authored-by: claude-sonnet-4 <bot@example.com>",
            "Co-authored-by: gpt-4-turbo <bot@example.com>",
            "Co-authored-by: gemini-1.5-pro",
        ],
    )
    def test_model_identifier_still_detected(self, trailer):
        """A hyphenated AI model identifier is still caught by Generic AI."""
        message = f"feat: add feature\n\n{trailer}"
        assert has_ai_signature(message) is True


class TestSignatureDatabase:
    """Tests for the structure and completeness of the signature database."""

    @pytest.mark.benchmark
    def test_all_tools_have_unique_names(self):
        """All known tools have unique display names."""
        names = [t.name for t in ALL_KNOWN_TOOLS]
        assert len(names) == len(set(names))

    @pytest.mark.benchmark
    def test_all_patterns_have_description(self):
        """All patterns have a non-empty description."""
        for regex, tool_name, desc, kind, role in ALL_PATTERNS:
            assert desc, f"Pattern for {tool_name} is missing a description"

    @pytest.mark.benchmark
    def test_claude_code_variant_detection(self):
        """Various Claude Code trailer formats are detected."""
        variants = [
            "Co-authored-by: Claude",
            "Co-authored-by: Claude <noreply@anthropic.com>",
            "Co-authored-by: Claude Code <noreply@anthropic.com>",
            "Assisted-by: Claude:claude-sonnet-4-20250514",
            "Assisted-by: Claude:claude-3-opus coccinelle sparse",
            "Claude-Session: sess_abc123",
            "Claude-Workflow: workflow_xyz",
        ]
        for variant in variants:
            message = f"feat: add feature\n\n{variant}"
            result = detect_ai_signatures(message)
            assert len(result) >= 1, f"Failed to detect: {variant}"

    @pytest.mark.benchmark
    def test_generic_ai_catch_all(self):
        """Assisted-by with any AI agent is caught by Generic AI."""
        message = "feat: update code\n\nAssisted-by: gpt-4:openai"
        result = detect_ai_signatures(message)
        assert len(result) >= 1

    @pytest.mark.benchmark
    def test_human_name_not_detected(self):
        """Common human names that could overlap with AI tool names."""
        # Devin is both a human name and an AI tool name
        message = (
            "feat: add feature\n\nCo-authored-by: Devin Booker <devin.booker@gmail.com>"
        )
        result = detect_ai_signatures(message)
        devin_hits = [s for s in result if s["tool"] == "Devin"]
        # With a personal email, Devin should NOT be detected
        assert len(devin_hits) == 0


def _only(message: str) -> dict[str, str]:
    """The one signature in *message*, asserting there is exactly one."""
    result = detect_ai_signatures(message)
    assert len(result) == 1, result
    return result[0]


class TestRoles:
    """Every signature says how it places the tool: that is what a policy rules on.

    The disclosure trailers are read as the policies write them — the Linux
    kernel's ``Assisted-by: LLM [tools]`` (since August 2026, and its earlier
    ``AGENT:MODEL``), Fedora's free tool name, FluxCD's ``agent/model``, the
    ASF's ``Generated-by`` — and attributed to the tool the value names.
    """

    @pytest.mark.parametrize(
        "trailer, tool, role",
        [
            (
                "Co-authored-by: Claude <noreply@anthropic.com>",
                "Claude Code",
                ROLE_CO_AUTHOR,
            ),
            (
                "Co-developed-by: Claude <noreply@anthropic.com>",
                "Claude Code",
                ROLE_CO_AUTHOR,
            ),
            (
                "Co-authored-by: Copilot <175728472+Copilot@users.noreply.github.com>",
                "GitHub Copilot",
                ROLE_CO_AUTHOR,
            ),
            (
                "Signed-off-by: Claude <noreply@anthropic.com>",
                "Claude Code",
                ROLE_SIGNOFF,
            ),
            (
                "Signed-off-by: gpt-4-turbo <bot@example.com>",
                "Generic AI",
                ROLE_SIGNOFF,
            ),
            ("Assisted-by: LLM coccinelle sparse", "Generic AI", ROLE_DISCLOSURE),
            (
                "Assisted-by: Claude:claude-3-opus coccinelle sparse",
                "Claude Code",
                ROLE_DISCLOSURE,
            ),
            ("Assisted-by: ChatGPTv5", "Generic AI", ROLE_DISCLOSURE),
            ("Assisted-by: claude-code/claude-opus-4", "Claude Code", ROLE_DISCLOSURE),
            ("Generated-by: GitHub Copilot", "GitHub Copilot", ROLE_DISCLOSURE),
            ("assisted-by: LLM", "Generic AI", ROLE_DISCLOSURE),
            ("Claude-Session: sess_abc123", "Claude Code", ROLE_STAMP),
            ("Co-authored-by: Amp <amp@ampcode.com>", "Amp", ROLE_CO_AUTHOR),
            (
                "Amp-Thread-ID: https://ampcode.com/threads/T-5b2c9a1e-0f4d-4c3a",
                "Amp",
                ROLE_STAMP,
            ),
            (
                "Co-authored-by: openhands <openhands@all-hands.dev>",
                "OpenHands",
                ROLE_CO_AUTHOR,
            ),
            (
                "Signed-off-by: openhands <openhands@all-hands.dev>",
                "OpenHands",
                ROLE_SIGNOFF,
            ),
            (
                (
                    "Co-authored-by: factory-droid[bot] "
                    "<138933559+factory-droid[bot]@users.noreply.github.com>"
                ),
                "Factory Droid",
                ROLE_CO_AUTHOR,
            ),
            (
                (
                    "Co-authored-by: google-labs-jules[bot] "
                    "<12345+google-labs-jules[bot]@users.noreply.github.com>"
                ),
                "Jules",
                ROLE_CO_AUTHOR,
            ),
            ("Assisted-by: OpenHands", "OpenHands", ROLE_DISCLOSURE),
            # What Mistral Vibe's system prompt asks the model to write.
            (
                "Co-Authored-By: Mistral Vibe <vibe@mistral.ai>",
                "Mistral Vibe",
                ROLE_CO_AUTHOR,
            ),
            ("Co-authored-by: Vibe <vibe@mistral.ai>", "Mistral Vibe", ROLE_CO_AUTHOR),
            ("Assisted-by: Mistral Vibe", "Mistral Vibe", ROLE_DISCLOSURE),
            # Qwen Code's default co-author line.
            (
                "Co-authored-by: Qwen-Coder <qwen-coder@alibabacloud.com>",
                "Qwen Code",
                ROLE_CO_AUTHOR,
            ),
            (
                "Signed-off-by: Qwen-Coder <qwen-coder@alibabacloud.com>",
                "Qwen Code",
                ROLE_SIGNOFF,
            ),
            ("Assisted-by: Qwen Code", "Qwen Code", ROLE_DISCLOSURE),
            # A tool credited with a review, a test, the idea: a stamp.
            (
                "Reviewed-by: Claude Code <noreply@anthropic.com>",
                "Claude Code",
                ROLE_STAMP,
            ),
            (
                "Suggested-by: GitHub Copilot <198982749+Copilot@users.noreply.github.com>",
                "GitHub Copilot",
                ROLE_STAMP,
            ),
            ("Tested-by: Codex <bot@example.com>", "OpenAI Codex", ROLE_STAMP),
            ("Helped-by: claude-sonnet-4", "Generic AI", ROLE_STAMP),
            (
                "Reported-by: Cursor Agent <cursoragent@cursor.com>",
                "Cursor",
                ROLE_STAMP,
            ),
            # Warp's agent address, and Crush's co-author style.
            ("Co-authored-by: Warp <agent@warp.dev>", "Warp", ROLE_CO_AUTHOR),
            ("Signed-off-by: Warp <agent@warp.dev>", "Warp", ROLE_SIGNOFF),
            ("Co-Authored-By: Crush <crush@charm.land>", "Crush", ROLE_CO_AUTHOR),
            # Agents that commit through their own GitHub App.
            (
                (
                    "Co-authored-by: claude[bot] "
                    "<209825114+claude[bot]@users.noreply.github.com>"
                ),
                "Claude Code",
                ROLE_CO_AUTHOR,
            ),
            (
                (
                    "Co-authored-by: cursor[bot] "
                    "<206951365+cursor[bot]@users.noreply.github.com>"
                ),
                "Cursor",
                ROLE_CO_AUTHOR,
            ),
            (
                (
                    "Co-authored-by: chatgpt-codex-connector[bot] "
                    "<199175422+chatgpt-codex-connector[bot]@users.noreply.github.com>"
                ),
                "OpenAI Codex",
                ROLE_CO_AUTHOR,
            ),
            (
                (
                    "Co-authored-by: amazon-q-developer[bot] "
                    "<208079219+amazon-q-developer[bot]@users.noreply.github.com>"
                ),
                "Amazon Q Developer",
                ROLE_CO_AUTHOR,
            ),
            ("Assisted-by: Amazon Q Developer", "Amazon Q Developer", ROLE_DISCLOSURE),
            # git reads a blank before the colon as the same trailer.
            (
                "Co-authored-by : Claude <noreply@anthropic.com>",
                "Claude Code",
                ROLE_CO_AUTHOR,
            ),
            ("Assisted-by\t: LLM", "Generic AI", ROLE_DISCLOSURE),
            # What Cursor's agent writes, and its address under another name.
            (
                "Co-authored-by: Cursor Agent <cursoragent@cursor.com>",
                "Cursor",
                ROLE_CO_AUTHOR,
            ),
            (
                "Co-authored-by: cursor-bot <cursoragent@cursor.com>",
                "Cursor",
                ROLE_CO_AUTHOR,
            ),
            # What Devin writes, and its app's address under another name.
            (
                (
                    "Co-Authored-By: Devin AI "
                    "<158243242+devin-ai-integration[bot]@users.noreply.github.com>"
                ),
                "Devin",
                ROLE_CO_AUTHOR,
            ),
            (
                (
                    "Co-authored-by: devin-ai-integration[bot] "
                    "<158243242+devin-ai-integration[bot]@users.noreply.github.com>"
                ),
                "Devin",
                ROLE_CO_AUTHOR,
            ),
            ("Signed-off-by: Devin AI <devin@example.com>", "Devin", ROLE_SIGNOFF),
            # What Copilot's coding agent leaves: its session-log link on
            # each commit, and its bot account when the PR is squash-merged.
            (
                (
                    "Agent-Logs-Url: https://github.com/octo/repo/sessions/"
                    "6155349e-f665-47fa-a156-cd1c84dd40c3"
                ),
                "GitHub Copilot",
                ROLE_STAMP,
            ),
            # The trailer Cursor adds to the commits it writes.
            ("Made-with: Cursor", "Cursor", ROLE_STAMP),
            # aider's default trailer, with the model it ran.
            (
                "Co-authored-by: aider (gpt-4o) <aider@aider.chat>",
                "Aider",
                ROLE_CO_AUTHOR,
            ),
            (
                (
                    "Co-authored-by: copilot-swe-agent[bot] "
                    "<198982749+Copilot@users.noreply.github.com>"
                ),
                "GitHub Copilot",
                ROLE_CO_AUTHOR,
            ),
            # Continue's CLI signs with its own address; "continue" is a common
            # word, so the continue.dev address is what makes it Continue's.
            (
                "Co-authored-by: Continue <noreply@continue.dev>",
                "Continue",
                ROLE_CO_AUTHOR,
            ),
            (
                "Signed-off-by: Continue <noreply@continue.dev>",
                "Continue",
                ROLE_SIGNOFF,
            ),
        ],
    )
    def test_trailer(self, trailer, tool, role):
        signature = _only(f"feat: add feature\n\n{trailer}")
        assert (signature["tool"], signature["role"]) == (tool, role)
        assert signature["kind"] == "trailer"
        assert signature["matched_text"] == trailer
        assert signature["value"] == trailer.split(":", 1)[1].strip()

    def test_body_marker_is_a_stamp(self):
        signature = _only(
            "feat: add feature\n\n"
            "🤖 Generated with [Claude Code](https://claude.com/claude-code)"
        )
        assert signature["role"] == ROLE_STAMP
        assert signature["kind"] == "body_marker"
        assert signature["trailer"] == signature["value"] == ""

    def test_a_human_sign_off_is_not_a_signature(self):
        assert (
            detect_ai_signatures("feat: x\n\nSigned-off-by: Jane <jane@example.com>")
            == []
        )
        assert (
            detect_ai_signatures(
                "feat: x\n\nSigned-off-by: Claude Dubois <claude.dubois@gmail.com>"
            )
            == []
        )

    def test_a_disclosure_match_stays_on_its_own_line(self):
        """The optional tool list must not swallow the trailer below it."""
        message = (
            "fix: x\n\n"
            "Assisted-by: Claude:claude-3-opus coccinelle sparse\n"
            "Signed-off-by: Jane Dev <jane@example.com>"
        )
        assert _only(message)["matched_text"] == (
            "Assisted-by: Claude:claude-3-opus coccinelle sparse"
        )


class TestDetectAiAuthor:
    """A commit's author is judged as the same identity on a co-author line."""

    @pytest.mark.parametrize(
        "name, email, tool",
        [
            (
                "google-labs-jules[bot]",
                "161369871+google-labs-jules[bot]@users.noreply.github.com",
                "Jules",
            ),
            ("openhands", "openhands@all-hands.dev", "OpenHands"),
            ("Jane Dev (aider)", "jane@example.com", "Aider"),
            ("Copilot", "198982749+Copilot@users.noreply.github.com", "GitHub Copilot"),
            (
                "claude[bot]",
                "209825114+claude[bot]@users.noreply.github.com",
                "Claude Code",
            ),
            ("Claude", "noreply@anthropic.com", "Claude Code"),
            ("Mistral Vibe", "vibe@mistral.ai", "Mistral Vibe"),
            # Warp's cloud agent when no git identity is set.
            ("Warp", "agent@warp.dev", "Warp"),
            # A name alone, as some tools leave the address empty.
            ("google-labs-jules[bot]", "", "Jules"),
        ],
    )
    def test_ai_authors(self, name, email, tool):
        assert detect_ai_author(name, email) == tool

    @pytest.mark.parametrize(
        "name, email",
        [
            ("Jane Dev", "jane@example.com"),
            ("Claude Monet", "claude@monet.fr"),
            ("Jules Verne", "jules@example.com"),
            ("Devin", "devin@example.org"),
            ("dependabot[bot]", "49699333+dependabot[bot]@users.noreply.github.com"),
            ("renovate[bot]", "29139614+renovate[bot]@users.noreply.github.com"),
            (
                "github-actions[bot]",
                "41898282+github-actions[bot]@users.noreply.github.com",
            ),
            ("", ""),
        ],
    )
    def test_people_and_maintenance_bots(self, name, email):
        assert detect_ai_author(name, email) is None

    def test_line_breaks_in_an_identity_cannot_smuggle_a_trailer(self):
        """The identity is folded onto one line before it is read."""
        assert (
            detect_ai_author("Jane\nCo-authored-by: Claude", "jane@example.com") is None
        )


class TestToolNamedIn:
    @pytest.mark.parametrize(
        "text, tool",
        [
            ("Claude Code", "Claude Code"),
            ("claude-code/claude-opus-4", "Claude Code"),
            ("noreply@anthropic.com", "Claude Code"),
            ("codex/gpt-5", "OpenAI Codex"),
            ("copilot/fix-42", "GitHub Copilot"),
            ("(aider)", "Aider"),
            ("Amp", "Amp"),
            ("ampcode.com", "Amp"),
            ("OpenHands", "OpenHands"),
            ("factory-droid[bot]", "Factory Droid"),
            ("google-labs-jules[bot]", "Jules"),
            ("Mistral Vibe", "Mistral Vibe"),
            ("Qwen Code", "Qwen Code"),
            ("qwen-coder", "Qwen Code"),
            ("Crush:gpt-5", "Crush"),
            ("Amazon Q Developer", "Amazon Q Developer"),
            ("vibe", None),
            ("LLM coccinelle sparse", None),
            ("", None),
            # A name inside a longer word is a different word: "Raider" was
            # read as Aider before the patterns were bounded.
            ("Raider", None),
            ("Claudette", None),
            ("Example", None),
            ("android", None),
        ],
    )
    def test_names(self, text, tool):
        assert tool_named_in(text) == tool


class TestPatternIndex:
    """Only the patterns a message could match are measured, and all of them.

    The catalog grew faster than the scan may: a message is measured against
    the trailers it carries, so adding a tool costs nothing for the commits
    that do not name it. The index is derived from the same keys the
    patterns are built from, so it cannot fall behind them.
    """

    @pytest.mark.parametrize(
        "message",
        [
            "feat: add feature",
            "feat: add feature\n\nSigned-off-by: Alice <alice@example.com>",
            "feat: x\n\nCo-authored-by: Claude <noreply@anthropic.com>",
            "feat: x\n\nASSISTED-BY: LLM",
            "feat: x\n\n🤖 Generated with [Claude Code](https://claude.com/claude-code)",
            "feat: x\n\nClaude-Session: abc\nCo-developed-by: Copilot",
            "feat: x\n\nNot-a-trailer here: still prose",
            "feat: x\n\nCo-authored-by : Cursor Agent <cursoragent@cursor.com>",
            "feat: x\n\nMade-with: Cursor\nCo-authored-by: Cursor <cursoragent@cursor.com>",
            (
                "feat: x\n\nAgent-Logs-Url: https://github.com/o/r/sessions/1\n"
                "Co-authored-by: copilot-swe-agent[bot] "
                "<198982749+Copilot@users.noreply.github.com>"
            ),
            (
                "feat: x\n\nCo-Authored-By: Devin AI "
                "<158243242+devin-ai-integration[bot]@users.noreply.github.com>"
            ),
            "feat: x\n\nCo-authored-by: Devin <devin@example.org>",
        ],
    )
    def test_the_grouped_scan_finds_what_every_pattern_would(self, message):
        """The compiled groups agree with measuring each pattern separately.

        This is what keeps the two representations honest: ``ALL_PATTERNS``
        is one regex per pattern, the scanner is one regex per trailer key,
        and a branch lost in the alternation would show up here. Order is
        compared as a set, because grouping moves every pattern reading a
        key to where that key first appears in the catalog.
        """
        full = set()
        for regex, tool_name, desc, kind, role in ALL_PATTERNS:
            for match in regex.finditer(message):
                full.add(match.group(0).strip())
        found = detect_ai_signatures(message)
        assert {s["matched_text"] for s in found} == full
        assert has_ai_signature(message) is bool(found)

    def test_the_most_specific_branch_of_a_group_wins(self):
        """Alternation is tried in catalog order, as separate patterns were.

        A Claude co-author line matches the Claude branch and the generic
        model-name branch alike; the tool reported is the specific one.
        """
        claude = _only(
            "feat: x\n\nCo-authored-by: Claude Sonnet 4.5 <noreply@anthropic.com>"
        )
        assert claude["tool"] == "Claude Code"
        generic = _only("feat: x\n\nCo-authored-by: gpt-4-turbo <bot@example.com>")
        assert generic["tool"] == "Generic AI"

    def test_every_branch_of_a_group_can_be_told_apart(self):
        """One capturing group per branch, so a match names its own pattern.

        A body marker is a group of one and carries no branch; the value
        patterns must otherwise capture nothing of their own, or the branch
        numbers would no longer line up with the members.
        """
        for group in groups():
            if group.keys:
                assert group.regex.groups == len(group.members), group.keys
            else:
                assert len(group.members) == 1


class TestFindTrailers:
    def test_finds_accepted_keys_in_any_case_and_keeps_their_spelling(self):
        message = (
            "feat: add x\n\n"
            "Some body text: with a colon\n\n"
            "assisted-by: LLM\n"
            "Generated-by:   GitHub Copilot   \n"
            "Signed-off-by: Jane <jane@example.com>\n"
            "Assisted-by:"
        )
        assert find_trailers(message, ["Assisted-by", "Generated-by"]) == [
            ("assisted-by", "LLM", "assisted-by: LLM"),
            ("Generated-by", "GitHub Copilot", "Generated-by:   GitHub Copilot   "),
            ("Assisted-by", "", "Assisted-by:"),
        ]

    def test_a_blank_before_the_colon_is_still_the_trailer(self):
        """git reads ``Assisted-by : LLM`` as ``Assisted-by: LLM``."""
        assert find_trailers("feat: x\n\nAssisted-by \t: LLM", ["Assisted-by"]) == [
            ("Assisted-by", "LLM", "Assisted-by \t: LLM")
        ]

    def test_a_carriage_return_is_line_ending_not_value(self):
        crlf = "feat: x\r\n\r\nAssisted-by: Claude Code\r\nGenerated-by:\r\n"
        assert [
            value
            for _, value, _ in find_trailers(crlf, ["Assisted-by", "Generated-by"])
        ] == [
            "Claude Code",
            "",
        ]

    def test_only_a_line_starting_with_the_key_counts_and_the_key_is_literal(self):
        assert (
            find_trailers("feat: x\n\nsee Assisted-by: LLM above", ["Assisted-by"])
            == []
        )
        assert find_trailers("feat: x\n\nAIxTool: yes", ["AI.Tool"]) == []
        assert find_trailers("feat: x\n\nAI.Tool: yes", []) == []


class TestLinearMatching:
    """Long runs of spaces in a trailer line are read one way, not every way.

    Each of these took several seconds before; a second is a generous bound
    for what is now a few milliseconds.
    """

    SPACES = " " * 50_000

    @pytest.mark.parametrize(
        "line",
        [
            "Co-authored-by:" + SPACES + "x",
            "Co-authored-by: Codex" + SPACES + "x",
            "Co-authored-by: a (aider)" + SPACES + "x",
            "Co-authored-by: aider (" + SPACES + "<aider@aider.chat>x",
            "Assisted-by: a" + SPACES + "b",
        ],
    )
    def test_detection(self, line):
        message = f"feat: x\n\n{line}"
        start = time.monotonic()
        detect_ai_signatures(message)
        for regex, *_ in ALL_PATTERNS:
            regex.search(message)
        assert time.monotonic() - start < 1

    def test_find_trailers(self):
        message = "feat: x\n\nAssisted-by: a" + self.SPACES + "b" + self.SPACES
        start = time.monotonic()
        found = find_trailers(message, ["Assisted-by"])
        assert time.monotonic() - start < 1
        assert [value for _, value, _ in found] == ["a" + self.SPACES + "b"]

    def test_spaces_around_a_value_still_match(self):
        found = detect_ai_signatures("feat: x\n\nCo-authored-by:   Codex   \n")
        assert [s["tool"] for s in found] == ["OpenAI Codex"]


@pytest.mark.parametrize(
    "trailer", ["Assisted-by: none", "Assisted-by: None ", "Generated-by: NONE"]
)
def test_a_none_disclosure_is_no_ai_signature(trailer):
    """It says no tool helped, so it must not label or reject the commit."""
    assert detect_ai_signatures(f"fix: typo\n\n{trailer}") == []


class TestFindSessionLinks:
    """The links ``allow_ai_session_links = false`` keeps out (CC019)."""

    @pytest.mark.parametrize(
        ("tool", "line"),
        [
            ("Claude Code", "Claude-Session: https://claude.ai/code/session_01ABC"),
            ("Claude Code", "claude-session : 01ABC"),
            ("Claude Code", "https://claude.ai/code/session_01ABC"),
            ("Claude Code", "[Session](https://claude.ai/code/session_01ABC)"),
            ("Claude Code", "See https://claude.ai/code/session_01ABC for why."),
            ("GitHub Copilot", "Agent-Logs-Url: https://github.com/o/r/sessions/1"),
            (
                "OpenAI Codex",
                "Codex Cloud task: https://chatgpt.com/codex/tasks/task_e_1",
            ),
            ("Cursor", "https://cursor.com/agents/bc-0a1b"),
            (
                "Devin",
                "Link to Devin run: https://app.devin.ai/sessions/" + "0a1b2c3d" * 4,
            ),
            ("Amp", "Amp-Thread-ID: https://ampcode.com/threads/T-1"),
            ("Jules", "https://jules.google.com/task/123"),
            ("Claude Code", "- Claude-Session: 01ABC"),
            ("GitHub Copilot", "* Agent-Logs-Url: https://github.com/o/r/sessions/1"),
            (
                "GitHub Copilot",
                "Agent-Logs-Url: https://github.com/o/r/sessions/1 (agent logs)",
            ),
            ("Amp", "- Amp-Thread-ID: https://ampcode.com/threads/T-1"),
            ("Amp", "* https://ampcode.com/threads/T-01a2"),
            (
                "Claude Code",
                "[project thread](https://claude.ai/code/project/chan_01A?thread=c)",
            ),
            (
                "OpenAI Codex",
                "[Codex Task](https://chatgpt.com/codex/cloud/tasks/task_e_1)",
            ),
            (
                "Devin",
                "https://app.devin.ai/desktop/session/" + "0a1b2c3d" * 4,
            ),
        ],
    )
    def test_a_link_is_found_with_its_tool(self, tool, line):
        assert find_session_links(f"fix: x\n\n  {line}  \n") == [(tool, line)]

    @pytest.mark.parametrize(
        "line",
        [
            "Assisted-by: Claude Code:claude-opus-5-5",
            "Co-authored-by: Claude <noreply@anthropic.com>",
            "Generated with [Claude Code](https://claude.com/claude-code)",
            "Drop the Claude-Session: trailer from our template",
            "Claude-Session:",
            "Claude-Session: string",
            "Claude-Session: header is now parsed",
            "- Agent-Logs-Url: string",
            "https://claude.ai/code",
            "https://ampcode.com/manual",
        ],
    )
    def test_other_ai_marks_are_not_links(self, line):
        assert find_session_links(f"fix: x\n\n{line}") == []
