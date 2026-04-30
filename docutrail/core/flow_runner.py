"""Step execution engine — runs DetectedSteps against a live Playwright page."""

from __future__ import annotations

import re
import unicodedata
from pathlib import Path
from typing import Optional

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Page, TimeoutError as PlaywrightTimeout

from docutrail.core.extractor import extract_page_snapshot
from docutrail.models import DetectedStep, FlowState, PageSnapshot

# How long to wait for a selector before giving up (ms)
_SELECTOR_TIMEOUT = 8_000

# Maximum agent-driven actions per wizard exploration (safety cap)
_AGENT_MAX_STEPS = 8


def _fix_selector(selector: str) -> str:
    """Translate LLM-generated non-standard selectors to Playwright equivalents.

    jQuery's ``:contains()`` pseudo-class is not valid CSS.  Playwright has its
    own ``:has-text()`` which does the same job.
    """
    return re.sub(r":contains\(", ":has-text(", selector)


def _slug(text: str, max_len: int = 40) -> str:
    """Convert step title to a safe filename fragment."""
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    text = re.sub(r"[^\w\s-]", "", text.lower())
    text = re.sub(r"[\s_-]+", "-", text).strip("-")
    return text[:max_len]


async def _agent_walk(
    page: Page,
    goal: str,
    trigger_label: str,
    model: str,
    api_base: Optional[str],
    api_key: Optional[str],
) -> list[PageSnapshot]:
    """Use LLM to decide what to click/fill next after a step opens a form or wizard.

    The agent looks at the current page state and decides the best next action
    (click Next, fill a field, etc.) until it determines the goal sub-task is
    complete or the safety cap is reached.

    Args:
        page: Active Playwright page — already showing the opened form/modal.
        goal: The documentation goal (used by the LLM for context).
        trigger_label: Human label of the step that triggered this walk.
        model: LiteLLM model string or ``"claude-code:<alias>"``.
        api_base: Optional custom API base URL.
        api_key: Optional API key override.

    Returns:
        List of snapshots captured after each agent action (one per wizard page).
    """
    from docutrail.core.analyzer import decide_next_action

    snapshots: list[PageSnapshot] = []
    history: list[str] = [f"Clicked '{trigger_label}' — now on current page"]

    for _ in range(_AGENT_MAX_STEPS):
        snapshot = await extract_page_snapshot(page)
        snapshots.append(snapshot)

        action = await decide_next_action(
            snapshot=snapshot,
            goal=goal,
            history=history,
            model=model,
            api_base=api_base,
            api_key=api_key,
        )

        if action is None or action.get("is_done") or action.get("action_type") == "done":
            break

        action_type = action.get("action_type", "observe")
        selector = action.get("selector")
        input_value = action.get("input_value")
        label = action.get("label", action_type)

        try:
            if action_type == "click" and selector:
                sel = _fix_selector(selector)
                await page.wait_for_selector(sel, timeout=_SELECTOR_TIMEOUT)
                await page.click(sel)
                await page.wait_for_load_state("networkidle")

            elif action_type == "fill" and selector:
                sel = _fix_selector(selector)
                await page.wait_for_selector(sel, timeout=_SELECTOR_TIMEOUT)
                await page.fill(sel, input_value or "")

            elif action_type == "navigate" and input_value:
                if str(input_value).startswith(("http://", "https://", "/")):
                    await page.goto(str(input_value), wait_until="networkidle")

            elif action_type in ("observe", "done"):
                break

            history.append(label)

        except (PlaywrightTimeout, PlaywrightError, ValueError):
            # Action failed — stop walking rather than getting stuck
            break

    return snapshots


async def _execute_step(page: Page, step: DetectedStep) -> None:
    """Dispatch a single step action to the Playwright page."""
    action = step.action_type.lower()

    if action == "navigate":
        raw_target = step.input_value or step.selector or step.action or ""
        is_url = str(raw_target).startswith(("http://", "https://", "/"))
        if is_url:
            await page.goto(str(raw_target), wait_until="networkidle")
        elif step.selector:
            # LLM used "navigate" for a sidebar/nav link with a CSS selector.
            # Treat it as a click — the selector points to the link element.
            sel = _fix_selector(step.selector)
            await page.wait_for_selector(sel, timeout=_SELECTOR_TIMEOUT)
            await page.click(sel)
        # else: no URL and no selector — page already loaded, nothing to do

    elif action == "fill":
        if not step.selector:
            raise ValueError(f"Step {step.step_number}: 'fill' requires a selector")
        sel = _fix_selector(step.selector)
        await page.wait_for_selector(sel, timeout=_SELECTOR_TIMEOUT)
        await page.fill(sel, step.input_value or "")

    elif action == "click":
        if not step.selector:
            raise ValueError(f"Step {step.step_number}: 'click' requires a selector")
        sel = _fix_selector(step.selector)
        await page.wait_for_selector(sel, timeout=_SELECTOR_TIMEOUT)
        await page.click(sel)

    elif action == "observe":
        pass  # Observe steps document state without interaction

    else:
        raise ValueError(f"Step {step.step_number}: unknown action_type '{action}'")


async def run_flow(
    page: Page,
    steps: list[DetectedStep],
    take_screenshots: bool,
    output_dir: Path,
    *,
    model: Optional[str] = None,
    api_base: Optional[str] = None,
    api_key: Optional[str] = None,
    goal: str = "",
) -> list[FlowState]:
    """Execute all steps in sequence and capture before/after snapshots.

    When a model is provided, uses an LLM agent to explore any form/wizard that
    opens after a click — capturing each wizard page as a snapshot for richer
    documentation context.

    Args:
        page: Active Playwright page.
        steps: Steps to execute.
        take_screenshots: Whether to save PNG screenshots after each step.
        output_dir: Directory where screenshots are written.
        model: LiteLLM model string or ``"claude-code:<alias>"``.  When set,
            enables LLM-guided wizard walking after click steps.
        api_base: Optional custom API base URL (passed to LLM agent).
        api_key: Optional API key override (passed to LLM agent).
        goal: Documentation goal (passed to LLM agent for context).

    Returns:
        List of :class:`~docutrail.models.FlowState` objects, one per step.
    """
    output_dir.mkdir(parents=True, exist_ok=True)
    states: list[FlowState] = []

    for step in steps:
        snapshot_before = await extract_page_snapshot(page)
        state = FlowState(step=step, snapshot_before=snapshot_before)

        try:
            await _execute_step(page, step)
            await page.wait_for_load_state("networkidle")
            state.snapshot_after = await extract_page_snapshot(page)
            state.executed = True

            # LLM agent explores any wizard/form that opened after a click
            if step.action_type.lower() in ("click", "navigate") and model:
                wizard_snaps = await _agent_walk(
                    page=page,
                    goal=goal,
                    trigger_label=step.action,
                    model=model,
                    api_base=api_base,
                    api_key=api_key,
                )
                if wizard_snaps:
                    state.wizard_snapshots = wizard_snaps

        except (PlaywrightTimeout, PlaywrightError, ValueError) as exc:
            state.skipped = True
            state.skip_reason = str(exc)

        if take_screenshots and state.executed:
            name = f"step-{step.step_number:02d}-{_slug(step.title)}.png"
            screenshot_path = output_dir / name
            await page.screenshot(path=str(screenshot_path))
            state.screenshot_path = str(screenshot_path)

        states.append(state)

    return states


async def rerun_steps(
    page: Page,
    states: list[FlowState],
    step_numbers: list[int],
    take_screenshots: bool,
    output_dir: Path,
    *,
    model: Optional[str] = None,
    api_base: Optional[str] = None,
    api_key: Optional[str] = None,
    goal: str = "",
) -> list[FlowState]:
    """Re-execute a subset of steps and merge results back into the state list."""
    target_steps = [s.step for s in states if s.step.step_number in step_numbers]
    fresh_states = await run_flow(
        page, target_steps, take_screenshots, output_dir,
        model=model, api_base=api_base, api_key=api_key, goal=goal,
    )
    fresh_by_number = {fs.step.step_number: fs for fs in fresh_states}
    return [
        fresh_by_number.get(state.step.step_number, state)
        for state in states
    ]
