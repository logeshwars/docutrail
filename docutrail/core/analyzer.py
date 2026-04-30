"""AI-powered step detection using LiteLLM or the Claude Code CLI."""

from __future__ import annotations

import asyncio
import json
import re

import litellm

from docutrail.models import DetectedStep, FlowState, PageSnapshot

# Maximum markdown characters sent to the LLM to keep prompts manageable
_MARKDOWN_PREVIEW_CHARS = 3000

# Model string prefix that signals the claude-code subprocess backend
_CLAUDE_CODE_PREFIX = "claude-code:"


def _is_claude_code_model(model: str) -> bool:
    return model.startswith(_CLAUDE_CODE_PREFIX)


def _claude_code_alias(model: str) -> str:
    """``"claude-code:sonnet"`` → ``"sonnet"``."""
    return model.split(":", 1)[1]

_GOAL_VALIDATION_PROMPT = """You are validating a documentation goal for a web crawling tool.

The goal should describe what a user is trying to learn or accomplish on a website.
Good examples:
- "How to log in to GitHub"
- "How to create a new project in Jira"
- "Steps to set up two-factor authentication"

Bad examples (explain why):
- "asdf" → not a real goal
- "do stuff" → too vague to generate useful documentation
- "hack the site" → not a documentation goal
- "x" → too short, meaningless

Goal to validate: "{goal}"

Respond with a JSON object only:
{{
  "valid": true/false,
  "reason": "one sentence explaining why if invalid, empty string if valid",
  "suggestion": "improved version of the goal if invalid, empty string if valid"
}}"""

_STEP_SCHEMA = """{
  "step_number": 1,
  "title": "Short title",
  "description": "1-2 sentence user-facing guide description",
  "action": "Human-readable action e.g. 'Click the Login button'",
  "selector": "Valid CSS selector (id, class, attribute, or :has-text()). Never use :contains(). Use null if no reliable selector exists.",
  "input_value": "FULL URL if action_type is navigate (e.g. https://example.com/login), otherwise the text to type for fill, or null",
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
    """Run ``claude --output-format json`` with prompt fed via stdin.

    Prompt is passed through stdin (not ``-p`` arg) to avoid OS argument-length
    limits when the page snapshot is large.  Authentication is handled by
    Claude Code's stored credentials — no API key env var is needed.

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
        "--output-format", "json",
        "--model", model_alias,
        "-p", "-",          # read prompt from stdin
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await proc.communicate(input=prompt.encode())

    raw_output = stdout.decode(errors="replace").strip()

    # Try to parse JSON first — claude puts error details in stdout JSON even
    # on non-zero exit, so check that before falling back to stderr.
    try:
        data = json.loads(raw_output)
    except json.JSONDecodeError:
        # Non-JSON output: treat as plain text if exit 0, else raise with stderr
        if proc.returncode != 0:
            error_text = stderr.decode(errors="replace").strip() or raw_output
            raise RuntimeError(
                f"claude CLI exited with code {proc.returncode}: {error_text}"
            )
        return raw_output

    if data.get("is_error"):
        result_msg = data.get("result", "unknown error")
        raise RuntimeError(f"claude CLI error: {result_msg}")

    if proc.returncode != 0:
        # Unexpected non-zero exit despite parseable JSON — surface it
        result_msg = data.get("result", stderr.decode(errors="replace").strip())
        raise RuntimeError(
            f"claude CLI exited with code {proc.returncode}: {result_msg}"
        )

    return data.get("result", raw_output)


# ── LiteLLM backend ──────────────────────────────────────────────────────────

async def _complete_via_litellm(
    prompt: str,
    model: str,
    api_base: str | None = None,
    api_key: str | None = None,
) -> str:
    """Run a completion via LiteLLM and return the response text.

    Args:
        prompt: Full prompt text.
        model: LiteLLM model string.
        api_base: Optional custom API base URL (for NVIDIA NIM, Ollama, vLLM,
            LM Studio, etc.).
        api_key: Optional API key override. Falls back to the relevant env var
            when omitted.
    """
    kwargs: dict = {}
    if api_base:
        kwargs["api_base"] = api_base
    if api_key:
        kwargs["api_key"] = api_key

    response = await litellm.acompletion(
        model=model,
        messages=[{"role": "user", "content": prompt}],
        **kwargs,
    )
    return response.choices[0].message.content or ""


# ── Unified completion dispatch ───────────────────────────────────────────────

async def _complete(
    prompt: str,
    model: str,
    api_base: str | None = None,
    api_key: str | None = None,
) -> str:
    """Route to claude-code subprocess or LiteLLM based on model string prefix."""
    if _is_claude_code_model(model):
        return await _complete_via_claude_code(prompt, _claude_code_alias(model))
    return await _complete_via_litellm(prompt, model, api_base=api_base, api_key=api_key)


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
    api_base: str | None = None,
    api_key: str | None = None,
) -> list[DetectedStep]:
    """Detect documentation steps from a page snapshot.

    Supports any LiteLLM model string, ``"claude-code:<alias>"``, or a fully
    custom model with an explicit ``api_base`` (NVIDIA NIM, Ollama, vLLM, etc.).

    Args:
        snapshot: The extracted page data.
        goal: User-specified documentation goal.
        model: LiteLLM model string or ``"claude-code:sonnet"`` /
            ``"claude-code:opus"`` / ``"claude-code:haiku"``.
        api_base: Optional custom API base URL for self-hosted / third-party
            endpoints (e.g. ``"http://localhost:11434"`` for Ollama).
        api_key: Optional API key override. Ignored for ``claude-code``.

    Returns:
        List of :class:`~docutrail.models.DetectedStep` objects.

    Raises:
        ValueError: If the LLM response cannot be parsed after one retry.
    """
    prompt = _build_prompt(snapshot, goal)
    raw = await _complete(prompt, model, api_base=api_base, api_key=api_key)

    try:
        return _parse_steps(raw)
    except (ValueError, json.JSONDecodeError, KeyError):
        strict_prompt = _build_prompt(snapshot, goal, strict=True)
        retry_raw = await _complete(strict_prompt, model, api_base=api_base, api_key=api_key)
        return _parse_steps(retry_raw)


async def reanalyze_steps(
    snapshot: PageSnapshot,
    goal: str,
    model: str,
    feedback: str,
    existing_steps: list[DetectedStep],
    api_base: str | None = None,
    api_key: str | None = None,
) -> list[DetectedStep]:
    """Re-run step detection incorporating user feedback.

    Args:
        snapshot: Current page snapshot.
        goal: Original or corrected goal.
        model: LiteLLM model string or ``"claude-code:<alias>"``.
        feedback: Free-text feedback from the user.
        existing_steps: Previously detected steps shown to the LLM for context.
        api_base: Optional custom API base URL.
        api_key: Optional API key override.

    Returns:
        Updated list of :class:`~docutrail.models.DetectedStep` objects.
    """
    prompt = _build_prompt(
        snapshot,
        goal,
        feedback=feedback,
        existing_steps=existing_steps,
    )
    raw = await _complete(prompt, model, api_base=api_base, api_key=api_key)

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
        retry_raw = await _complete(strict_prompt, model, api_base=api_base, api_key=api_key)
        return _parse_steps(retry_raw)


# ── Two-pass re-analysis from execution states ────────────────────────────────

_REANALYSIS_CHARS = 2000


def _build_reanalysis_prompt(
    initial_snapshot: PageSnapshot,
    goal: str,
    states: "list[FlowState]",
) -> str:
    """Build a prompt that includes before/after page context for every step."""
    headings_text = "\n".join(initial_snapshot.headings) or "(none)"
    markdown_preview = initial_snapshot.markdown[:_MARKDOWN_PREVIEW_CHARS]

    step_contexts: list[str] = []
    for state in states:
        s = state.step
        after_md = state.snapshot_after.markdown[:_REANALYSIS_CHARS] if state.snapshot_after else ""
        after_headings = (
            ", ".join(state.snapshot_after.headings[:10])
            if state.snapshot_after and state.snapshot_after.headings
            else ""
        )
        after_interactables = ""
        if state.snapshot_after and state.snapshot_after.interactables:
            parts = []
            for el in state.snapshot_after.interactables[:15]:
                label = el.text or el.aria_label or el.placeholder or ""
                if label:
                    parts.append(f"<{el.tag}> {label!r}")
            after_interactables = ", ".join(parts)

        ctx = (
            f"Step {s.step_number} (original): {s.title} — {s.action}\n"
            f"  Executed: {state.executed}  Skipped: {state.skipped}\n"
        )
        if after_headings:
            ctx += f"  Headings after: {after_headings}\n"
        if after_interactables:
            ctx += f"  UI elements after: {after_interactables}\n"
        if after_md:
            ctx += f"  Page content after:\n{after_md}\n"
        step_contexts.append(ctx)

    return f"""You are a technical documentation assistant refining steps for a user guide.

Goal: {goal}

Initial page: {initial_snapshot.title} ({initial_snapshot.url})
Initial headings: {headings_text}
Initial page content:
{markdown_preview}

The following steps were executed in a live browser. Each entry shows the original step
plus the actual page state AFTER that step ran (revealing modals, forms, wizard pages, etc.).
Use this post-execution context to write more accurate, specific steps.

{chr(10).join(step_contexts)}

Rewrite the steps using the actual UI elements and content revealed after each interaction.
- If a step opened a form, list the actual fields visible in the "UI elements after" data
- If a step revealed a wizard, name the wizard stage from the headings
- Keep the same number of steps and same step_number values
- Use exact button/field names from the post-execution data

Return ONLY a valid JSON array. No markdown, no commentary.
Each object must match this schema exactly:
{_STEP_SCHEMA}"""


async def reanalyze_steps_from_states(
    initial_snapshot: PageSnapshot,
    goal: str,
    states: "list[FlowState]",
    model: str,
    api_base: str | None = None,
    api_key: str | None = None,
) -> "list[DetectedStep] | None":
    """Re-detect steps using post-execution page context (modals, forms, wizard pages).

    This is a second analysis pass that runs after the flow executes. Each step's
    after-snapshot may reveal UI that was hidden on the initial page (e.g. a form
    that opens after clicking a button). The resulting steps are more accurate
    and contain real field names and labels.

    Returns ``None`` on any error so the caller can fall back to the original steps.
    """
    try:
        prompt = _build_reanalysis_prompt(initial_snapshot, goal, states)
        raw = await _complete(prompt, model, api_base=api_base, api_key=api_key)
        steps = _parse_steps(raw)
        # Only accept if count matches — mismatch means something went wrong
        if len(steps) != len(states):
            return None
        return steps
    except Exception:
        return None


# ── LLM agent: decide next action ────────────────────────────────────────────

_AGENT_ACTION_PROMPT = """You are a browser automation agent. Your job is to decide the single next action to take on the current page to make progress toward the goal.

Goal: {goal}

Current page: {title} ({url})

Page headings: {headings}

Visible UI elements (tag, label/text, type):
{interactables}

Page content (excerpt):
{markdown}

Actions taken so far in this session:
{history}

Decide the SINGLE best next action. Respond with JSON only:
{{
  "reasoning": "one sentence explaining why this action",
  "action_type": "click | fill | navigate | observe | done",
  "selector": "CSS selector or Playwright locator (e.g. button:has-text('Next')) or null",
  "input_value": "text to type for fill actions, URL for navigate, null otherwise",
  "label": "human-readable description of what this action does (e.g. 'Click Next to advance wizard')",
  "is_done": false
}}

Rules:
- Use "done" action_type and set is_done=true when the goal is fully achieved or no more progress is possible
- Prefer attribute selectors ([aria-label="..."], [placeholder="..."]) over generic tag selectors
- For buttons use: button:has-text('exact label')
- For inputs use: input[placeholder='...'] or [aria-label='...']
- Never repeat an action already in the history
- If stuck (same page, no new elements), set is_done=true"""

_AGENT_CONTEXT_CHARS = 1500
_AGENT_MAX_INTERACTABLES = 25


async def decide_next_action(
    snapshot: PageSnapshot,
    goal: str,
    history: list[str],
    model: str,
    api_base: str | None = None,
    api_key: str | None = None,
) -> dict | None:
    """Ask the LLM what single action to take next on the current page.

    Args:
        snapshot: Current page state.
        goal: The documentation goal being pursued.
        history: List of human-readable descriptions of actions already taken.
        model: LiteLLM model string or ``"claude-code:<alias>"``.
        api_base: Optional custom API base URL.
        api_key: Optional API key override.

    Returns:
        Dict with keys: reasoning, action_type, selector, input_value, label, is_done.
        Returns ``None`` on parse failure.
    """
    interactables_text = "\n".join(
        " | ".join(filter(None, [
            f"<{el.tag}>",
            el.text or el.aria_label or el.placeholder or "",
            el.type or el.role or "",
        ]))
        for el in snapshot.interactables[:_AGENT_MAX_INTERACTABLES]
    )
    history_text = "\n".join(f"- {h}" for h in history) if history else "(none yet)"

    prompt = _AGENT_ACTION_PROMPT.format(
        goal=goal,
        title=snapshot.title,
        url=snapshot.url,
        headings=", ".join(snapshot.headings[:10]) or "(none)",
        interactables=interactables_text or "(none)",
        markdown=snapshot.markdown[:_AGENT_CONTEXT_CHARS],
        history=history_text,
    )

    try:
        raw = await _complete(prompt, model, api_base=api_base, api_key=api_key)
        cleaned = re.sub(r"```(?:json)?", "", raw).strip().strip("`")
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start == -1 or end == -1:
            return None
        return json.loads(cleaned[start:end + 1])
    except Exception:
        return None


# ── Goal validation ───────────────────────────────────────────────────────────

class GoalValidationResult:
    """Result of an LLM-based goal validation check."""

    __slots__ = ("valid", "reason", "suggestion")

    def __init__(self, valid: bool, reason: str, suggestion: str) -> None:
        self.valid = valid
        self.reason = reason
        self.suggestion = suggestion

    def __repr__(self) -> str:  # pragma: no cover
        return (
            f"GoalValidationResult(valid={self.valid}, "
            f"reason={self.reason!r}, suggestion={self.suggestion!r})"
        )


_GOAL_MIN_LEN = 10
_GOAL_MAX_LEN = 500


def _validate_goal_basic(goal: str) -> "GoalValidationResult | None":
    """Fast string checks before calling the LLM.

    Returns a failed result if the goal is clearly bad, or ``None`` to
    signal the goal should proceed to LLM validation.
    """
    stripped = goal.strip()

    if not stripped:
        return GoalValidationResult(
            valid=False,
            reason="Goal cannot be empty.",
            suggestion="Describe what a user should learn, e.g. 'How to log in to the app'.",
        )
    if len(stripped) < _GOAL_MIN_LEN:
        return GoalValidationResult(
            valid=False,
            reason=f"Goal is too short ({len(stripped)} chars, minimum {_GOAL_MIN_LEN}).",
            suggestion=f"Expand the goal: '{stripped}...'",
        )
    if len(stripped) > _GOAL_MAX_LEN:
        return GoalValidationResult(
            valid=False,
            reason=f"Goal is too long ({len(stripped)} chars, maximum {_GOAL_MAX_LEN}).",
            suggestion="Summarise in one clear sentence.",
        )
    return None


async def validate_goal(
    goal: str,
    model: str,
    api_base: str | None = None,
    api_key: str | None = None,
) -> "GoalValidationResult":
    """Validate a documentation goal using basic checks then LLM semantics.

    Fast string checks run first — the LLM is only called when those pass,
    keeping cost and latency low for obviously bad inputs.

    Args:
        goal: The user-supplied documentation goal.
        model: LiteLLM model string or ``"claude-code:<alias>"``.
        api_base: Optional custom API base URL.
        api_key: Optional API key override.

    Returns:
        :class:`GoalValidationResult` with ``valid``, ``reason``, and
        ``suggestion`` fields.
    """
    basic = _validate_goal_basic(goal)
    if basic is not None:
        return basic

    prompt = _GOAL_VALIDATION_PROMPT.format(goal=goal)
    try:
        raw = await _complete(prompt, model, api_base=api_base, api_key=api_key)
        cleaned = re.sub(r"```(?:json)?", "", raw).strip()
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start == -1 or end == -1:
            return GoalValidationResult(valid=True, reason="", suggestion="")
        data = json.loads(cleaned[start : end + 1])
        return GoalValidationResult(
            valid=bool(data.get("valid", True)),
            reason=data.get("reason", ""),
            suggestion=data.get("suggestion", ""),
        )
    except Exception:
        # Validation is best-effort — never block the pipeline on LLM errors
        return GoalValidationResult(valid=True, reason="", suggestion="")


# ── LLM-powered doc content generation ───────────────────────────────────────

# Characters of page markdown included per step for context (before + after)
_STEP_CONTEXT_CHARS = 2500
# Max interactable elements to include per snapshot (most relevant ones first)
_MAX_INTERACTABLES = 20

_DOC_GEN_PROMPT = """You are a senior technical writer producing a Docusaurus MDX user guide.
Your output will be published directly — write as if a real human expert wrote it.

## Application context
Page title: {title}
Application URL: {url}
Documentation goal: {goal}

## Page content overview (what the user sees on arrival)
{page_overview}

## UI elements on the landing page (buttons, inputs, links, dropdowns)
{page_interactables}

## Recorded steps with live browser context
Each step includes what the page looked like BEFORE and AFTER the action was taken.
If a step opened a multi-step wizard, the wizard pages are listed separately.
{steps_detail}

## Output format (follow exactly)

1. YAML frontmatter (id, title, description, sidebar_label, tags: [generated, docutrail])
2. One-sentence intro: what the guide covers and what the user will have at the end
3. `## Prerequisites` — 2-4 specific bullets (role needed, prior setup required, etc.)
4. For each step, write a `## Step N: <Title>` section:
   a. 2-4 sentences describing what to do and where to find it in the UI
   b. If the step reveals a **multi-step wizard** (wizard pages listed in context):
      - Write one `### <Wizard Stage Name>` sub-section per wizard page
      - Each sub-section gets its own field table + tip admonition
   c. If the step reveals a **form or modal**: write a field table immediately after the prose:
      | Field | Required | Description |
      |-------|----------|-------------|
      Use placeholders/aria-labels from the "UI elements after" data as field names.
      Add a practical example value in the Description column (e.g. `HR Policies`, `2024`)
   d. `:::tip Action` — one imperative sentence with exact UI label bolded
   e. `:::note Expected Result` — what the user sees on screen after completing this step
   f. For optional/skippable steps: use `:::info` instead of `:::note`, explain it can be skipped
5. `## What's Next` section with 3 bullet points for logical follow-up actions in this app

## Critical rules
- Use EXACT UI label names from interactables (e.g. **Create Store**, not "the button")
- Bold every UI element: **Save**, **Document Stores**, **Next**, **+ New**
- Field table Required column: "Yes" or "No" only
- Numbered sub-lists (1. 2. 3.) for sequential actions within a section
- No raw CSS selectors, JSON keys, variable names
- No filler: "simply", "just", "easy", "straightforward", "please"
- Second-person imperative voice: "Click **Save**" not "You should click"
- Output raw MDX only — no ```mdx wrapper

## Reference example (match this structure exactly)
---
id: create-document-store
title: Create a Document Store
description: How to create and configure a Document Store in Acme Knowledge Base.
sidebar_label: Create a Document Store
tags:
  - generated
  - docutrail
---

# Create a Document Store

This guide walks you through creating a Document Store in Acme Knowledge Base, including configuring access control and reviewing settings before creation.

## Prerequisites

- An Acme Knowledge Base account with **Admin** or **Editor** permissions
- At least one organisation workspace set up

## Step 1: Open Document Stores

Click **Document Stores** in the left navigation sidebar to open the stores list.
This is where all existing stores are listed and where you initiate the creation of new ones.

:::tip Action

Click **Document Stores** in the left navigation menu.

:::

:::note Expected Result

The Document Stores page opens, showing existing stores in a list with a **+ Create Store** button in the top-right corner.

:::

## Step 2: Create a New Store

Click **+ Create Store** to open the three-step creation wizard.

### Store Details

Fill in the store's basic information:

| Field | Required | Description |
|-------|----------|-------------|
| **Name** | Yes | Unique name for the store (e.g. `HR Policies`, `Product Docs`) |
| **Description** | No | What this store contains — visible to teammates |
| **Tags** | No | Labels for filtering (e.g. `hr`, `internal`, `2024`) |
| **Access Type** | Yes | `Private` — only you; `Public` — all teammates in your org |

:::tip Action

Fill in the **Name** and **Access Type** fields, then click **Next**.

:::

:::note Expected Result

The wizard advances to the Access Control step.

:::

### Access Control

Optionally assign roles that can access this store:

1. Type a role name in the **Roles** field
2. Select the matching role from the dropdown
3. Repeat for each role to add

:::info Skip This Step

You can leave **Roles** empty and configure access after the store is created.

:::

:::tip Action

Add roles or click **Next** to skip.

:::

### Review

Confirm the store name, access type, and assigned roles, then click **Create**.

:::tip Action

Click **Create** to finish creating the store.

:::

:::note Expected Result

The store is created and you are taken to its detail page.

:::

## What's Next

- **Add datasets** — click **+ Add Dataset** on the store detail page to start ingesting documents
- **Configure access** — open the **Access Control** tab to share the store with specific roles or teammates
- **Test search** — use the **Test** tab to run a search query across all datasets in this store"""


def _format_interactables(snapshot: "PageSnapshot | None", max_items: int = _MAX_INTERACTABLES) -> str:
    if not snapshot or not snapshot.interactables:
        return "(none)"
    lines = []
    for el in snapshot.interactables[:max_items]:
        parts = [f"<{el.tag}>"]
        if el.text:
            parts.append(f'text="{el.text}"')
        if el.aria_label:
            parts.append(f'aria-label="{el.aria_label}"')
        if el.placeholder:
            parts.append(f'placeholder="{el.placeholder}"')
        if el.type:
            parts.append(f'type="{el.type}"')
        if el.role:
            parts.append(f'role="{el.role}"')
        lines.append(" ".join(parts))
    return "\n".join(lines)


def _build_doc_gen_prompt(title: str, goal: str, states: list[FlowState]) -> str:
    first_snapshot = next(
        (s.snapshot_before or s.snapshot_after for s in states if s.snapshot_before or s.snapshot_after),
        None,
    )
    page_overview = first_snapshot.markdown[:_STEP_CONTEXT_CHARS] if first_snapshot else "(not available)"
    page_interactables = _format_interactables(first_snapshot)
    app_url = first_snapshot.url if first_snapshot else ""

    step_lines: list[str] = []
    for state in states:
        s = state.step
        before_md = state.snapshot_before.markdown[:_STEP_CONTEXT_CHARS] if state.snapshot_before else ""
        after_md = state.snapshot_after.markdown[:_STEP_CONTEXT_CHARS] if state.snapshot_after else ""
        after_headings = (
            ", ".join(state.snapshot_after.headings[:10])
            if state.snapshot_after and state.snapshot_after.headings else ""
        )
        after_interactables = _format_interactables(state.snapshot_after)

        status = "executed" if state.executed else (
            f"skipped ({state.skip_reason})" if state.skipped else "pending"
        )
        block = (
            f"### Step {s.step_number}: {s.title}\n"
            f"- Action type: {s.action_type}\n"
            f"- Instruction: {s.action}\n"
            f"- Description: {s.description}\n"
            f"- Expected outcome: {s.expected_outcome}\n"
            f"- Execution status: {status}\n"
        )
        if before_md:
            block += f"- Page content BEFORE:\n{before_md}\n"
        if after_md:
            block += f"- Page content AFTER:\n{after_md}\n"
        if after_headings:
            block += f"- Headings AFTER (use to name wizard stages): {after_headings}\n"
        if after_interactables and after_interactables != "(none)":
            block += f"- UI elements AFTER (use exact names for field tables):\n{after_interactables}\n"

        # Wizard pages captured by walking through Next buttons
        if state.wizard_snapshots:
            block += f"- WIZARD PAGES ({len(state.wizard_snapshots)} pages captured):\n"
            for wi, wsnap in enumerate(state.wizard_snapshots, start=1):
                w_headings = ", ".join(wsnap.headings[:5]) if wsnap.headings else ""
                w_interactables = _format_interactables(wsnap, max_items=15)
                w_md = wsnap.markdown[:_STEP_CONTEXT_CHARS]
                block += (
                    f"  Wizard page {wi}:\n"
                    + (f"    Headings: {w_headings}\n" if w_headings else "")
                    + (f"    UI elements: {w_interactables}\n" if w_interactables != "(none)" else "")
                    + (f"    Content:\n{w_md}\n" if w_md else "")
                )

        step_lines.append(block)

    return _DOC_GEN_PROMPT.format(
        title=title,
        url=app_url,
        goal=goal,
        page_overview=page_overview,
        page_interactables=page_interactables,
        steps_detail="\n".join(step_lines),
    )


async def generate_doc_with_llm(
    title: str,
    goal: str,
    states: list[FlowState],
    model: str,
    api_base: str | None = None,
    api_key: str | None = None,
) -> str | None:
    """Use the LLM to write high-quality MDX documentation from flow states.

    Falls back to ``None`` on any error so the caller can use the template
    generator instead.

    Args:
        title: Page title.
        goal: User-supplied documentation goal.
        states: Executed/skipped flow states.
        model: LiteLLM model string or ``"claude-code:<alias>"``.
        api_base: Optional custom API base URL.
        api_key: Optional API key override.

    Returns:
        MDX string, or ``None`` if the LLM call fails.
    """
    try:
        prompt = _build_doc_gen_prompt(title, goal, states)
        raw = await _complete(prompt, model, api_base=api_base, api_key=api_key)
        # Strip accidental outer code fences
        cleaned = re.sub(r"^```(?:mdx|markdown)?\n?", "", raw.strip(), flags=re.IGNORECASE)
        cleaned = re.sub(r"\n?```$", "", cleaned.strip())
        return cleaned.strip()
    except Exception:
        return None
