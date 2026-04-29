"""AI-powered step detection using LiteLLM or the Claude Code CLI."""

from __future__ import annotations

import asyncio
import json
import re

import litellm

from docutrail.models import DetectedStep, PageSnapshot

# Maximum markdown characters sent to the LLM to keep prompts manageable
_MARKDOWN_PREVIEW_CHARS = 3000

# Model string prefix that signals the claude-code subprocess backend
_CLAUDE_CODE_PREFIX = "claude-code:"


def _is_claude_code_model(model: str) -> bool:
    return model.startswith(_CLAUDE_CODE_PREFIX)


def _claude_code_alias(model: str) -> str:
    """``"claude-code:sonnet"`` → ``"sonnet"``."""
    return model.split(":", 1)[1]

_STEP_SCHEMA = """{
  "step_number": 1,
  "title": "Short title",
  "description": "1-2 sentence user-facing guide description",
  "action": "Human-readable action e.g. 'Click the Login button'",
  "selector": "#css-selector-or-null",
  "input_value": null,
  "expected_outcome": "What the user should see after this step",
  "action_type": "click | fill | navigate | observe"
}"""


def _build_prompt(
    snapshot: PageSnapshot,
    goal: str,
    *,
    feedback: str | None = None,
    existing_steps: list[DetectedStep] | None = None,
    strict: bool = False,
) -> str:
    interactables_json = json.dumps(
        [e.model_dump(exclude_none=True) for e in snapshot.interactables],
        indent=2,
    )
    headings_text = "\n".join(snapshot.headings) or "(none)"
    markdown_preview = snapshot.markdown[:_MARKDOWN_PREVIEW_CHARS]

    base = f"""You are a technical documentation assistant.

Goal: {goal}

Page Title: {snapshot.title}
Page URL: {snapshot.url}

Headings:
{headings_text}

Interactable Elements (JSON):
{interactables_json}

Page Content (first {_MARKDOWN_PREVIEW_CHARS} chars):
{markdown_preview}
"""

    if existing_steps:
        existing_json = json.dumps(
            [s.model_dump() for s in existing_steps], indent=2
        )
        base += f"\nPrevious Steps (for reference):\n{existing_json}\n"

    if feedback:
        base += f"\nUser Feedback: {feedback}\n"

    instruction = (
        "Return ONLY a valid JSON array of step objects. "
        "No markdown, no commentary, no code fences. "
        "Each object must match this schema exactly:\n"
        f"{_STEP_SCHEMA}"
    )

    if strict:
        instruction = (
            "CRITICAL: Return ONLY a raw JSON array. "
            "No explanations, no markdown, no ```json fences. "
            "Start your response with [ and end with ].\n"
            f"Schema: {_STEP_SCHEMA}"
        )

    return base + "\n" + instruction


# ── Claude Code CLI backend ──────────────────────────────────────────────────

async def _complete_via_claude_code(prompt: str, model_alias: str) -> str:
    """Run ``claude -p <prompt> --model <alias> --output-format json``.

    Uses the ``--bare`` flag to skip plugin/MCP discovery for faster startup.
    Authentication is handled by Claude Code's stored credentials — no API
    key env var is needed.

    Args:
        prompt: Full prompt text.
        model_alias: Claude Code model alias (``"sonnet"``, ``"opus"``,
            ``"haiku"``).

    Returns:
        The ``result`` string from the Claude Code JSON response.

    Raises:
        RuntimeError: If the subprocess exits non-zero or the response is
            malformed.
    """
    proc = await asyncio.create_subprocess_exec(
        "claude",
        "--bare",
        "--output-format", "json",
        "--model", model_alias,
        "-p", prompt,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await proc.communicate()

    if proc.returncode != 0:
        error_text = stderr.decode(errors="replace").strip()
        raise RuntimeError(
            f"claude CLI exited with code {proc.returncode}: {error_text}"
        )

    raw_output = stdout.decode(errors="replace").strip()

    try:
        data = json.loads(raw_output)
    except json.JSONDecodeError:
        # Older Claude Code versions may return plain text — use it directly
        return raw_output

    if data.get("is_error"):
        raise RuntimeError(f"claude CLI returned error response: {data}")

    return data.get("result", raw_output)


# ── LiteLLM backend ──────────────────────────────────────────────────────────

async def _complete_via_litellm(prompt: str, model: str) -> str:
    """Run a completion via LiteLLM and return the response text."""
    response = await litellm.acompletion(
        model=model,
        messages=[{"role": "user", "content": prompt}],
    )
    return response.choices[0].message.content or ""


# ── Unified completion dispatch ───────────────────────────────────────────────

async def _complete(prompt: str, model: str) -> str:
    """Route to claude-code subprocess or LiteLLM based on model string prefix."""
    if _is_claude_code_model(model):
        return await _complete_via_claude_code(prompt, _claude_code_alias(model))
    return await _complete_via_litellm(prompt, model)


# ── JSON parser ───────────────────────────────────────────────────────────────

def _parse_steps(raw: str) -> list[DetectedStep]:
    """Extract and validate a JSON step array from a raw LLM response."""
    # Strip markdown code fences if the model included them anyway
    cleaned = re.sub(r"```(?:json)?", "", raw).strip()

    # Find the outermost JSON array
    start = cleaned.find("[")
    end = cleaned.rfind("]")
    if start == -1 or end == -1:
        raise ValueError("No JSON array found in LLM response")

    data = json.loads(cleaned[start : end + 1])
    return [DetectedStep(**item) for item in data]


async def analyze_steps(
    snapshot: PageSnapshot,
    goal: str,
    model: str,
) -> list[DetectedStep]:
    """Detect documentation steps from a page snapshot.

    Supports any LiteLLM model string **or** ``"claude-code:<alias>"`` to use
    the locally installed Claude Code CLI (no API key env var required).

    Args:
        snapshot: The extracted page data.
        goal: User-specified documentation goal.
        model: LiteLLM model string or ``"claude-code:sonnet"`` /
            ``"claude-code:opus"`` / ``"claude-code:haiku"``.

    Returns:
        List of :class:`~docutrail.models.DetectedStep` objects.

    Raises:
        ValueError: If the LLM response cannot be parsed after one retry.
    """
    prompt = _build_prompt(snapshot, goal)
    raw = await _complete(prompt, model)

    try:
        return _parse_steps(raw)
    except (ValueError, json.JSONDecodeError, KeyError):
        strict_prompt = _build_prompt(snapshot, goal, strict=True)
        retry_raw = await _complete(strict_prompt, model)
        return _parse_steps(retry_raw)


async def reanalyze_steps(
    snapshot: PageSnapshot,
    goal: str,
    model: str,
    feedback: str,
    existing_steps: list[DetectedStep],
) -> list[DetectedStep]:
    """Re-run step detection incorporating user feedback.

    Args:
        snapshot: Current page snapshot.
        goal: Original or corrected goal.
        model: LiteLLM model string or ``"claude-code:<alias>"``.
        feedback: Free-text feedback from the user.
        existing_steps: Previously detected steps shown to the LLM for context.

    Returns:
        Updated list of :class:`~docutrail.models.DetectedStep` objects.
    """
    prompt = _build_prompt(
        snapshot,
        goal,
        feedback=feedback,
        existing_steps=existing_steps,
    )
    raw = await _complete(prompt, model)

    try:
        return _parse_steps(raw)
    except (ValueError, json.JSONDecodeError, KeyError):
        strict_prompt = _build_prompt(
            snapshot,
            goal,
            feedback=feedback,
            existing_steps=existing_steps,
            strict=True,
        )
        retry_raw = await _complete(strict_prompt, model)
        return _parse_steps(retry_raw)
