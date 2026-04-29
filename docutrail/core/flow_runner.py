"""Step execution engine — runs DetectedSteps against a live Playwright page."""

from __future__ import annotations

from pathlib import Path

from playwright.async_api import Page, TimeoutError as PlaywrightTimeout

from docutrail.core.extractor import extract_page_snapshot
from docutrail.models import DetectedStep, FlowState

# How long to wait for a selector before giving up (ms)
_SELECTOR_TIMEOUT = 8_000


async def _execute_step(page: Page, step: DetectedStep) -> None:
    """Dispatch a single step action to the Playwright page."""
    action = step.action_type.lower()

    if action == "navigate":
        target = step.input_value or step.selector or step.action
        await page.goto(str(target), wait_until="networkidle")

    elif action == "fill":
        if not step.selector:
            raise ValueError(f"Step {step.step_number}: 'fill' requires a selector")
        await page.wait_for_selector(step.selector, timeout=_SELECTOR_TIMEOUT)
        await page.fill(step.selector, step.input_value or "")

    elif action == "click":
        if not step.selector:
            raise ValueError(f"Step {step.step_number}: 'click' requires a selector")
        await page.wait_for_selector(step.selector, timeout=_SELECTOR_TIMEOUT)
        await page.click(step.selector)

    elif action == "observe":
        pass  # Observe steps document state without interaction

    else:
        raise ValueError(f"Step {step.step_number}: unknown action_type '{action}'")


async def run_flow(
    page: Page,
    steps: list[DetectedStep],
    take_screenshots: bool,
    output_dir: Path,
) -> list[FlowState]:
    """Execute all steps in sequence and capture before/after snapshots.

    Args:
        page: Active Playwright page.
        steps: Steps to execute.
        take_screenshots: Whether to save PNG screenshots after each step.
        output_dir: Directory where screenshots are written.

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

        except (PlaywrightTimeout, ValueError) as exc:
            state.skipped = True
            state.skip_reason = str(exc)

        if take_screenshots and state.executed:
            screenshot_path = output_dir / f"docutrail-step-{step.step_number}.png"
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
) -> list[FlowState]:
    """Re-execute a subset of steps and merge results back into the state list.

    Args:
        page: Active Playwright page.
        states: Current full list of :class:`~docutrail.models.FlowState`.
        step_numbers: 1-based step numbers to re-run.
        take_screenshots: Whether to capture new screenshots.
        output_dir: Directory for screenshots.

    Returns:
        Updated state list with re-run steps replaced.
    """
    target_steps = [
        s.step for s in states if s.step.step_number in step_numbers
    ]
    fresh_states = await run_flow(page, target_steps, take_screenshots, output_dir)

    # Build a lookup keyed by step_number for fast replacement
    fresh_by_number = {fs.step.step_number: fs for fs in fresh_states}

    return [
        fresh_by_number.get(state.step.step_number, state)
        for state in states
    ]
