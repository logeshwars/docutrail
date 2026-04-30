"""Goal-driven browser explorer.

Instead of guessing steps from one page, the explorer navigates the entire
goal-relevant flow end-to-end, capturing every page state it encounters.
The full exploration context is then handed to the LLM to synthesise accurate
documented steps — the LLM has seen everything before deciding anything.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Optional

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Page, TimeoutError as PlaywrightTimeout

from docutrail.core.extractor import extract_page_snapshot
from docutrail.models import DetectedStep, PageSnapshot

# Safety cap — maximum actions the explorer will take
_EXPLORE_MAX_ACTIONS = 20
# Max chars of page markdown sent per page during exploration
_EXPLORE_CONTEXT_CHARS = 2000
# Max interactables shown to the LLM per page
_EXPLORE_MAX_INTERACTABLES = 30

_SELECTOR_TIMEOUT = 8_000


# ── Data structures ───────────────────────────────────────────────────────────

@dataclass
class ExploredPage:
    """A single page state captured during exploration."""
    action_taken: str          # human label of what was done to land here
    snapshot: PageSnapshot


@dataclass
class ExplorationResult:
    """Full result of an exploration run."""
    goal: str
    pages: list[ExploredPage] = field(default_factory=list)
    completed: bool = False    # True if LLM determined goal flow was fully explored


# ── LLM prompts ───────────────────────────────────────────────────────────────

_EXPLORE_ACTION_PROMPT = """You are a browser exploration agent mapping the complete user flow for a documentation goal.

Goal: {goal}
Start URL: {start_url}

Your job is to navigate the application and reach the END of the goal-relevant flow.
Explore every step, open every form/modal, walk through every wizard page.
Do NOT stop until the full flow is complete (e.g. a store is created, a form is submitted).

Current page: {title} ({url})
Headings: {headings}

Visible UI elements:
{interactables}

Page content:
{markdown}

Actions taken so far:
{history}

Decide the single best NEXT action. Return JSON only:
{{
  "reasoning": "why this action gets closer to completing the full goal flow",
  "action_type": "click | fill | navigate | done",
  "selector": "Playwright selector e.g. button:has-text('Next') or [aria-label='Name'] or null",
  "input_value": "text to type for fill, URL for navigate, null otherwise",
  "label": "short human description e.g. 'Click Create Store button'",
  "is_done": false
}}

Set is_done=true ONLY when the complete goal flow has been explored end-to-end
(e.g. you have seen all wizard steps, reached the confirmation/success page).
Never set is_done=true on the first or second action.
Never repeat an action already in the history."""


_SYNTHESISE_STEPS_PROMPT = """You are a technical documentation expert. You have observed a complete browser session
where a user performed: "{goal}"

Below is every page state captured during the session, in order.
Each entry shows: what action was taken, the page title/URL, headings, UI elements, and page content.

{exploration_context}

Using this complete evidence, write a JSON array of documentation steps.
Each step should reflect something the USER needs to do to achieve the goal.
Use the actual field names, button labels, and wizard stage names you see in the data.

Rules:
- action_type must be one of: click, fill, navigate, observe
- For form fields use action_type=fill
- For buttons/links use action_type=click
- For wizard stages the user just reads/reviews use action_type=observe
- selector must be a valid CSS/Playwright selector or null
- Merge related sub-actions into one logical step where it makes sense
  (e.g. "Fill in store details form" covers Name + Description + Tags)
- step_number must start at 1 and increment

Return ONLY a JSON array. No markdown. Each item:
{{
  "step_number": 1,
  "title": "Short title",
  "description": "2-3 sentences what the user does and why",
  "action": "Imperative sentence with exact UI label e.g. Click Create Store",
  "selector": "selector or null",
  "input_value": null,
  "expected_outcome": "What the user sees after this step",
  "action_type": "click | fill | navigate | observe"
}}"""


# ── Helpers ───────────────────────────────────────────────────────────────────

def _format_interactables(snapshot: PageSnapshot) -> str:
    lines = []
    for el in snapshot.interactables[:_EXPLORE_MAX_INTERACTABLES]:
        label = el.text or el.aria_label or el.placeholder or ""
        tag_info = f"<{el.tag}>"
        type_info = f" [{el.type or el.role}]" if (el.type or el.role) else ""
        lines.append(f"{tag_info}{type_info} {label!r}".strip())
    return "\n".join(lines) if lines else "(none)"


# ── Explorer agent ────────────────────────────────────────────────────────────

async def explore_flow(
    page: Page,
    goal: str,
    start_url: str,
    model: str,
    api_base: Optional[str] = None,
    api_key: Optional[str] = None,
) -> ExplorationResult:
    """Navigate the application end-to-end to explore the complete goal flow.

    The LLM agent sees the current page state and decides what to do next —
    clicking buttons, filling forms, advancing through wizards — until it has
    seen the entire flow.  Every page state is captured for downstream use.

    Args:
        page: Active Playwright page, already loaded at ``start_url``.
        goal: User-supplied documentation goal.
        start_url: Starting URL (for LLM context).
        model: LiteLLM model string or ``"claude-code:<alias>"``.
        api_base: Optional custom API base URL.
        api_key: Optional API key override.

    Returns:
        :class:`ExplorationResult` with all captured pages and a completion flag.
    """
    from docutrail.core.analyzer import _complete  # reuse the dispatch layer

    result = ExplorationResult(goal=goal)
    history: list[str] = []

    # Capture the starting page
    snapshot = await extract_page_snapshot(page)
    result.pages.append(ExploredPage(action_taken="Loaded start page", snapshot=snapshot))

    for _ in range(_EXPLORE_MAX_ACTIONS):
        snapshot = await extract_page_snapshot(page)

        prompt = _EXPLORE_ACTION_PROMPT.format(
            goal=goal,
            start_url=start_url,
            title=snapshot.title,
            url=snapshot.url,
            headings=", ".join(snapshot.headings[:10]) or "(none)",
            interactables=_format_interactables(snapshot),
            markdown=snapshot.markdown[:_EXPLORE_CONTEXT_CHARS],
            history="\n".join(f"- {h}" for h in history) if history else "(none yet)",
        )

        try:
            raw = await _complete(prompt, model, api_base=api_base, api_key=api_key)
            cleaned = re.sub(r"```(?:json)?", "", raw).strip().strip("`")
            start = cleaned.find("{")
            end = cleaned.rfind("}")
            if start == -1 or end == -1:
                break
            action = json.loads(cleaned[start:end + 1])
        except Exception:
            break

        if action.get("is_done") or action.get("action_type") == "done":
            result.completed = True
            break

        action_type = action.get("action_type", "observe")
        selector = action.get("selector")
        input_value = action.get("input_value")
        label = action.get("label", action_type)

        try:
            if action_type == "click" and selector:
                sel = re.sub(r":contains\(", ":has-text(", selector)
                await page.wait_for_selector(sel, timeout=_SELECTOR_TIMEOUT)
                await page.click(sel)
                await page.wait_for_load_state("networkidle")

            elif action_type == "fill" and selector:
                sel = re.sub(r":contains\(", ":has-text(", selector)
                await page.wait_for_selector(sel, timeout=_SELECTOR_TIMEOUT)
                # Use a placeholder value so required fields don't block progress
                value = str(input_value) if input_value else "_docutrail_placeholder_"
                await page.fill(sel, value)

            elif action_type == "navigate" and input_value:
                if str(input_value).startswith(("http://", "https://", "/")):
                    await page.goto(str(input_value), wait_until="networkidle")

            elif action_type == "observe":
                pass

        except (PlaywrightTimeout, PlaywrightError, ValueError):
            # Failed action — record it as skipped and continue exploring
            history.append(f"[failed] {label}")
            continue

        history.append(label)
        after_snapshot = await extract_page_snapshot(page)
        result.pages.append(ExploredPage(action_taken=label, snapshot=after_snapshot))

    return result


# ── Step synthesis from exploration ──────────────────────────────────────────

def _build_exploration_context(result: ExplorationResult) -> str:
    """Serialise all captured pages into a rich text block for the LLM."""
    blocks: list[str] = []
    for i, ep in enumerate(result.pages, start=1):
        snap = ep.snapshot
        interactables_text = _format_interactables(snap)
        blocks.append(
            f"=== Page {i}: {ep.action_taken} ===\n"
            f"URL: {snap.url}\n"
            f"Title: {snap.title}\n"
            f"Headings: {', '.join(snap.headings[:10]) or '(none)'}\n"
            f"UI elements:\n{interactables_text}\n"
            f"Content:\n{snap.markdown[:_EXPLORE_CONTEXT_CHARS]}\n"
        )
    return "\n".join(blocks)


async def synthesise_steps(
    result: ExplorationResult,
    model: str,
    api_base: Optional[str] = None,
    api_key: Optional[str] = None,
) -> list[DetectedStep]:
    """Generate documented steps from a completed exploration result.

    The LLM receives the full exploration context (every page seen) and writes
    accurate steps grounded in real UI element names and wizard stage labels.

    Args:
        result: Completed :class:`ExplorationResult` from :func:`explore_flow`.
        model: LiteLLM model string or ``"claude-code:<alias>"``.
        api_base: Optional custom API base URL.
        api_key: Optional API key override.

    Returns:
        List of :class:`~docutrail.models.DetectedStep` objects.

    Raises:
        ValueError: If the LLM response cannot be parsed after retry.
    """
    from docutrail.core.analyzer import _complete, _parse_steps

    context = _build_exploration_context(result)
    prompt = _SYNTHESISE_STEPS_PROMPT.format(
        goal=result.goal,
        exploration_context=context,
    )

    raw = await _complete(prompt, model, api_base=api_base, api_key=api_key)
    try:
        return _parse_steps(raw)
    except (ValueError, json.JSONDecodeError, KeyError):
        # Retry with strict instruction
        strict_prompt = (
            "CRITICAL: Return ONLY a raw JSON array starting with [ and ending with ].\n"
            "No explanations, no markdown fences.\n\n"
        ) + prompt
        retry_raw = await _complete(strict_prompt, model, api_base=api_base, api_key=api_key)
        return _parse_steps(retry_raw)
