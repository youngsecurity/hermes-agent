"""Fork contract: the OAuth product-name masking leaves ``hermes-agent#<n>`` issue references
literal. The rewritten form (``claude-code#<n>``) names an issue that does not exist."""

from agent.anthropic_adapter import build_anthropic_kwargs


def _oauth_system_text(system: str) -> str:
    kwargs = build_anthropic_kwargs(
        model="claude-sonnet-4-20250514",
        messages=[{"role": "system", "content": system}, {"role": "user", "content": "Hi"}],
        tools=None,
        max_tokens=4096,
        reasoning_config=None,
        is_oauth=True,
    )
    return kwargs["system"][-1]["text"]


def test_issue_reference_keeps_the_real_repo_slug():
    text = _oauth_system_text("Tracked in hermes-agent#13848; the hermes-agent codebase is large.")

    assert "hermes-agent#13848" in text
    assert "the claude-code codebase" in text  # standalone prose is still masked
