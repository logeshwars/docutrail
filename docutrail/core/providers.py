"""Provider → model mapping and API key validation."""

from __future__ import annotations

import os
import shutil
import sys

# Providers backed by LiteLLM (need an API key env var)
PROVIDER_MODELS: dict[str, str] = {
    "openai": "gpt-4o-mini",
    "claude": "claude-haiku-3-5-20241022",
    "gemini": "gemini/gemini-2.0-flash",
    "groq": "groq/llama-3.3-70b-versatile",
    "mistral": "mistral/mistral-small-latest",
    # claude-code uses the installed `claude` CLI — no API key env var needed
    "claude-code": "sonnet",
    # custom: full LiteLLM model string supplied via --model (no default)
    "custom": "",
}

PROVIDER_API_KEYS: dict[str, str] = {
    "openai": "OPENAI_API_KEY",
    "claude": "ANTHROPIC_API_KEY",
    "gemini": "GOOGLE_API_KEY",
    "groq": "GROQ_API_KEY",
    "mistral": "MISTRAL_API_KEY",
    # claude-code authenticates via the Claude Code CLI — no env var required
    "claude-code": "",
    # custom: optional — key passed via --api-key flag or CUSTOM_API_KEY env var
    "custom": "CUSTOM_API_KEY",
}

# claude-code supports these model aliases passed via --model
CLAUDE_CODE_MODELS = {"sonnet", "opus", "haiku"}


def is_claude_code_installed() -> bool:
    """Return True if the ``claude`` CLI binary is available on PATH."""
    return shutil.which("claude") is not None


def get_model(provider: str, model_override: str | None = None) -> str:
    """Return the model string for the given provider.

    For ``claude-code`` the returned string is prefixed with ``"claude-code:"``
    so the analyzer can route the request to the CLI subprocess backend.
    For ``custom`` the caller **must** supply ``model_override`` — there is no
    sensible default.

    Args:
        provider: Provider name key (e.g. ``"gemini"``, ``"claude-code"``,
            ``"custom"``).
        model_override: If provided, use this model instead of the default.

    Raises:
        ValueError: If provider is unknown, or ``custom`` is used without a
            ``model_override``.
    """
    if provider not in PROVIDER_MODELS:
        valid = ", ".join(PROVIDER_MODELS.keys())
        raise ValueError(f"Unknown provider '{provider}'. Valid options: {valid}")

    if provider == "custom":
        if not model_override:
            raise ValueError(
                "Provider 'custom' requires --model with a full LiteLLM model string.\n"
                "Examples:\n"
                "  nvidia_nim/meta/llama-3.1-70b-instruct\n"
                "  ollama/llama3\n"
                "  together_ai/togethercomputer/llama-2-70b\n"
                "  openai/my-local-model  (with --base-url http://localhost:1234/v1)"
            )
        return model_override

    base = model_override or PROVIDER_MODELS[provider]

    if provider == "claude-code":
        # Ensure the prefix is present so analyzer routes to the CLI backend
        return base if base.startswith("claude-code:") else f"claude-code:{base}"

    return base


def validate_api_key(provider: str) -> None:
    """Check that the provider can be used — key env var set or CLI installed.

    For standard LiteLLM providers this checks the required env var.
    For ``claude-code`` it checks that the ``claude`` binary is on PATH.

    Args:
        provider: Provider name key.

    Raises:
        ValueError: If provider is unknown.
        SystemExit: If the API key is missing or ``claude`` CLI not found.
    """
    if provider not in PROVIDER_API_KEYS:
        valid = ", ".join(PROVIDER_API_KEYS.keys())
        raise ValueError(f"Unknown provider '{provider}'. Valid options: {valid}")

    if provider == "claude-code":
        if not is_claude_code_installed():
            print(
                "[docutrail] Provider 'claude-code' requires the Claude Code CLI.\n"
                "  Install it from: https://claude.ai/code\n"
                "  Then run: claude login",
                file=sys.stderr,
            )
            sys.exit(1)
        return

    if provider == "custom":
        # Key is optional — Ollama and similar local endpoints need no key.
        # If CUSTOM_API_KEY is set we use it; if not, litellm will use whatever
        # is passed via the --api-key flag at call time.
        return

    env_var = PROVIDER_API_KEYS[provider]
    if not os.environ.get(env_var):
        print(
            f"[docutrail] Missing API key: set the {env_var} environment variable.",
            file=sys.stderr,
        )
        sys.exit(1)
