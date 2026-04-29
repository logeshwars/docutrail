"""Health and provider info endpoints."""

from __future__ import annotations

from fastapi import APIRouter

from docutrail.core.providers import PROVIDER_MODELS, is_claude_code_installed

router = APIRouter(tags=["meta"])


@router.get("/health")
async def health() -> dict:
    """Return a simple liveness check."""
    return {"status": "ok"}


@router.get("/providers")
async def list_providers() -> dict:
    """Return available providers, their default models, and availability status."""
    claude_code_available = is_claude_code_installed()

    providers = []
    for name, model in PROVIDER_MODELS.items():
        entry: dict = {"name": name, "default_model": model}
        if name == "claude-code":
            entry["available"] = claude_code_available
            entry["note"] = (
                "Uses the installed Claude Code CLI — no API key required"
                if claude_code_available
                else "Install Claude Code CLI: https://claude.ai/code"
            )
        providers.append(entry)

    return {"providers": providers}
