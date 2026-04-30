"""Agentic browser loop — LLM drives the browser step by step.

The agentic loop is the core of docutrail's new architecture:
  1. Extract visible text of the current page (no class selectors)
  2. Ask the LLM: what do you see, what's next, are we done?
  3. LLM returns: action + screenshot label + wizard state + is_done
  4. Execute action → take screenshot → loop back
  5. Stop when LLM says is_done: true or max_iterations reached

Also exposes ``run_flow`` / ``rerun_steps`` for the Phase 3 execution pass
(re-running synthesised steps for verification screenshots).
"""

from __future__ import annotations

import json
import os
import re
import unicodedata
from pathlib import Path
from typing import List, Optional

import litellm
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Page, TimeoutError as PlaywrightTimeout
from rich.console import Console

from docutrail.core.extractor import extract_page_as_text, extract_page_snapshot
from docutrail.core.screenshot import (
    make_screenshot_filename,
    screenshot_with_highlight,
    take_full_screenshot,
)
from docutrail.models import (
    ActionDecision,
    DetectedStep,
    FlowState,
    FormField,
    NavElement,
    PageSnapshot,
    StepResult,
    WizardState,
)

_console = Console()
_SELECTOR_TIMEOUT = 8_000

# ── Agentic loop prompt ───────────────────────────────────────────────────────

LOOP_PROMPT = """
You are controlling a browser to document a web application feature.

GOAL: {goal}
DOC ID: {doc_id}

CURRENT PAGE — VISIBLE CONTENT:
{visible_text}

BUTTONS ON PAGE:
{buttons}

FORM FIELDS ON PAGE (by visible label):
{form_fields}

LINKS ON PAGE:
{links}

HEADINGS ON PAGE:
{headings}

ALERTS / STATUS MESSAGES:
{alerts}

STEPS ALREADY COMPLETED THIS SESSION:
{completed_steps}

CURRENT ITERATION: {iteration} / {max_iterations}

---

INSTRUCTIONS:

1. Read the visible content carefully. Understand what page/state we are on.

2. Extract all form fields VISIBLE RIGHT NOW — use the label text exactly.

3. Detect wizard state by reading visible text patterns like:
   "Step 1 of 3", "Step 2: Access Control", "1. Details  2. Access  3. Review"
   These appear in headings, progress bars (visible as text), or breadcrumbs.

4. Decide the SINGLE NEXT ACTION to progress toward the GOAL.
   Action locators MUST use visible text only:
   - role + visible button/link text
   - visible label text for form fields
   - visible placeholder text
   - visible link text
   NEVER reference CSS classes, IDs (unless semantic), or DOM structure.

   If the SAME button/link label appears more than once on the page (e.g. two
   "Save" buttons, multiple "Edit" links in a table), set match_index to the
   0-based position of the correct one ordered top-to-bottom:
   - 0 = first occurrence (top-most / leftmost)
   - 1 = second occurrence, etc.
   Use the page context (location in a form, wizard step, modal, table row)
   to decide which occurrence is the right one.
   Leave match_index as null if only one element matches.

5. Detect if the GOAL is FULLY ACHIEVED. Set is_done: true if ANY of:
   - A success/confirmation message is visible ("Store created", "Successfully saved")
   - We are now on a detail/view page AFTER completing a creation or edit flow
   - The wizard was on its last step AND the final submit button was just clicked
   - No meaningful next action exists to progress the goal further
   - An unrecoverable error state appeared

6. For nav elements (sidebar links, "+ New" buttons encountered before the main
   form/wizard): list them in nav_elements so they get highlighted screenshots.

Return ONLY this JSON — no explanation, no markdown fences:
{{
    "current_page_description": "what you see on this page right now in 1-2 sentences",
    "wizard_state": {{
        "is_wizard": true or false,
        "current_step": integer or null,
        "total_steps": integer or null,
        "step_title": "visible step name or null"
    }},
    "form_fields_on_this_page": [
        {{
            "label": "exact visible label text",
            "required": true or false,
            "type": "text | select | textarea | checkbox",
            "options": ["option1", "option2"] or [],
            "placeholder": "placeholder text or empty string"
        }}
    ],
    "nav_elements": [
        {{
            "label": "exact visible text",
            "type": "sidebar-link | action-button"
        }}
    ],
    "screenshot_label": "descriptive alt text for this screenshot (used in docs)",
    "screenshot_filename": "{doc_id}-descriptive-slug.png",
    "next_action": {{
        "type": "click | fill | select | hover | scroll",
        "locator_type": "role | label | text | placeholder",
        "locator_value": "button | link | textbox | combobox | etc",
        "locator_name": "exact visible text to locate the element",
        "fill_value": "value to type if action is fill, else null",
        "match_index": null or 0-based integer if multiple elements share this locator_name,
        "description": "human-readable: what this action does"
    }},
    "is_done": true or false,
    "done_reason": "reached_success_page | wizard_complete | goal_achieved | no_more_steps | error_state | null"
}}
"""


# ── Action executor (text-based locators only) ────────────────────────────────

async def execute_action(page: Page, action: ActionDecision) -> None:
    """Execute a single LLM-decided action using visible text locators only.

    Args:
        page: Active Playwright page.
        action: The action decided by the LLM.
    """
    lt = action.locator_type
    lv = action.locator_value
    ln = action.locator_name

    if not ln:
        raise ValueError(f"ActionDecision has empty locator_name — cannot execute '{action.description}'")

    if lt == "role":
        locator = page.get_by_role(lv, name=ln)
    elif lt == "label":
        locator = page.get_by_label(ln)
    elif lt == "text":
        locator = page.get_by_text(ln, exact=True)
    elif lt == "placeholder":
        locator = page.get_by_placeholder(ln)
    else:
        locator = page.get_by_text(ln)

    # If LLM specified which match to use, pick by index
    if action.match_index is not None:
        locator = locator.nth(action.match_index)

    async def _do(loc):
        if action.type == "click":
            await loc.click()
        elif action.type == "fill":
            await loc.fill(action.fill_value or "")
        elif action.type == "select":
            await loc.select_option(action.fill_value or "")
        elif action.type == "hover":
            await loc.hover()

    try:
        await _do(locator)
    except PlaywrightError as exc:
        if "strict mode violation" in str(exc):
            # Multiple matches — fallback to first visible match
            _console.print(f"  [yellow]  ⚠ Multiple matches — using .first()[/yellow]")
            await _do(locator.first)
        else:
            raise

    try:
        await page.wait_for_load_state("networkidle", timeout=5_000)
    except Exception:
        pass  # Some actions don't trigger navigation — fine


# ── Agentic loop ──────────────────────────────────────────────────────────────

async def run_agentic_loop(
    page: Page,
    goal: str,
    doc_id: str,
    model: str,
    output_dir: str,
    max_iterations: int = 15,
    api_base: Optional[str] = None,
    api_key: Optional[str] = None,
) -> List[StepResult]:
    """LLM-driven browser loop that documents a complete user flow.

    Each iteration:
      1. Extract visible text (no CSS classes)
      2. Ask LLM: what do you see, what's next, are we done?
      3. Screenshot current state
      4. Take highlighted screenshots for nav elements
      5. Execute next action
      6. Repeat until is_done or max_iterations

    Args:
        page: Active Playwright page at the starting URL.
        goal: Documentation goal.
        doc_id: Document ID used in screenshot filenames.
        model: LiteLLM model string or ``"claude-code:<alias>"``.
        output_dir: Directory to write screenshots into.
        max_iterations: Safety cap on loop iterations.
        api_base: Optional custom API base URL.
        api_key: Optional API key override.

    Returns:
        List of :class:`~docutrail.models.StepResult` — one per iteration.
    """
    from docutrail.core.analyzer import _complete  # reuse dispatch layer

    completed_steps: List[StepResult] = []
    already_highlighted: set[str] = set()
    os.makedirs(output_dir, exist_ok=True)

    for iteration in range(1, max_iterations + 1):
        _console.print(f"\n[cyan][{iteration}/{max_iterations}][/cyan] Reading page…")

        # 1. Extract visible text
        page_data = await extract_page_as_text(page)

        # 2. Build prompt
        prompt = LOOP_PROMPT.format(
            goal=goal,
            doc_id=doc_id,
            visible_text=page_data.get("visible_text", ""),
            buttons=json.dumps(page_data.get("buttons", []), indent=2),
            form_fields=json.dumps(page_data.get("form_fields", []), indent=2),
            links=json.dumps(page_data.get("links", [])[:25], indent=2),
            headings=json.dumps(page_data.get("headings", []), indent=2),
            alerts=json.dumps(page_data.get("alerts", []), indent=2),
            completed_steps=json.dumps(
                [s.action_taken.description for s in completed_steps if s.action_taken],
                indent=2,
            ),
            iteration=iteration,
            max_iterations=max_iterations,
        )

        # 3. Ask LLM
        raw = await _complete(prompt, model, api_base=api_base, api_key=api_key)
        raw = raw.strip()
        if raw.startswith("```"):
            parts = raw.split("```")
            raw = parts[1] if len(parts) > 1 else raw
            if raw.startswith("json"):
                raw = raw[4:]
        raw = raw.strip()

        try:
            decision = json.loads(raw)
        except json.JSONDecodeError:
            _console.print("[yellow]  ⚠ Could not parse LLM response — stopping loop[/yellow]")
            break

        _console.print(f"  [bold]{decision.get('current_page_description', '')}[/bold]")

        # 4. Screenshot current state
        screenshot_filename = decision.get(
            "screenshot_filename",
            make_screenshot_filename(doc_id, decision.get("screenshot_label", "page"), iteration),
        )
        screenshot_path = os.path.join(output_dir, screenshot_filename)
        await take_full_screenshot(page, screenshot_path)
        _console.print(f"  [dim]📸 {screenshot_filename}[/dim]")

        # 5. Highlighted screenshots for nav elements
        for nav_el in decision.get("nav_elements", []):
            label = nav_el.get("label", "")
            if label and label not in already_highlighted:
                hl_filename = make_screenshot_filename(doc_id, label)
                hl_path = os.path.join(output_dir, hl_filename)
                await screenshot_with_highlight(page, "text", label, hl_path)
                already_highlighted.add(label)
                _console.print(f"  [dim]🔦 highlight: {hl_filename}[/dim]")

        # 6. Parse wizard state
        ws_data = decision.get("wizard_state", {})
        wizard_state = WizardState(
            is_wizard=ws_data.get("is_wizard", False),
            current_step=ws_data.get("current_step"),
            total_steps=ws_data.get("total_steps"),
            step_title=ws_data.get("step_title"),
        )
        if wizard_state.is_wizard:
            _console.print(
                f"  [magenta]🧙 Wizard step {wizard_state.current_step}/"
                f"{wizard_state.total_steps} — {wizard_state.step_title}[/magenta]"
            )

        # 7. Build StepResult
        action_data = decision.get("next_action")
        action = ActionDecision(**action_data) if action_data else None

        step = StepResult(
            iteration=iteration,
            page_description=decision.get("current_page_description", ""),
            wizard_state=wizard_state,
            form_fields=[FormField(**f) for f in decision.get("form_fields_on_this_page", [])],
            nav_elements=[NavElement(**n) for n in decision.get("nav_elements", [])],
            screenshot_path=screenshot_path,
            screenshot_label=decision.get("screenshot_label", ""),
            screenshot_filename=screenshot_filename,
            action_taken=action,
            is_done=decision.get("is_done", False),
            done_reason=decision.get("done_reason"),
        )
        completed_steps.append(step)

        # 8. Done?
        if decision.get("is_done"):
            _console.print(
                f"\n[green bold]✅ Loop complete:[/green bold] "
                f"{decision.get('done_reason', 'done')}"
            )
            break

        # 9. Execute action
        if action:
            _console.print(f"  [cyan]▶ {action.description}[/cyan]")
            try:
                await execute_action(page, action)
            except (PlaywrightTimeout, PlaywrightError, Exception) as exc:
                _console.print(f"  [yellow]  ⚠ Action failed: {exc}[/yellow]")
                # Don't break — LLM may recover on next iteration
    else:
        _console.print(
            f"[yellow]⚠ Hit max {max_iterations} iterations — stopping[/yellow]"
        )
        if completed_steps:
            completed_steps[-1].done_reason = "loop_limit"

    return completed_steps


# ── Phase 3: Execute synthesised steps for screenshots ───────────────────────
# These functions run pre-generated DetectedStep objects against the browser
# for verification / screenshot capture after the agentic loop has explored.

def _fix_selector(selector: str) -> str:
    return re.sub(r":contains\(", ":has-text(", selector)


def _slug(text: str, max_len: int = 40) -> str:
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    text = re.sub(r"[^\w\s-]", "", text.lower())
    text = re.sub(r"[\s_-]+", "-", text).strip("-")
    return text[:max_len]


async def _execute_detected_step(page: Page, step: DetectedStep) -> None:
    action = step.action_type.lower()

    if action == "navigate":
        raw_target = step.input_value or step.selector or step.action or ""
        is_url = str(raw_target).startswith(("http://", "https://", "/"))
        if is_url:
            await page.goto(str(raw_target), wait_until="networkidle")
        elif step.selector:
            sel = _fix_selector(step.selector)
            await page.wait_for_selector(sel, timeout=_SELECTOR_TIMEOUT)
            await page.click(sel)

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
        pass

    else:
        raise ValueError(f"Step {step.step_number}: unknown action_type '{action}'")


async def run_flow(
    page: Page,
    steps: List[DetectedStep],
    take_screenshots: bool,
    output_dir: Path,
    *,
    model: Optional[str] = None,
    api_base: Optional[str] = None,
    api_key: Optional[str] = None,
    goal: str = "",
) -> List[FlowState]:
    """Execute synthesised DetectedSteps for screenshots and verification.

    This is the Phase 3 pass — the agentic loop already explored the flow;
    this re-runs the clean steps from the start URL to capture screenshots.
    """
    output_dir.mkdir(parents=True, exist_ok=True)
    states: List[FlowState] = []

    for step in steps:
        snapshot_before = await extract_page_snapshot(page)
        state = FlowState(step=step, snapshot_before=snapshot_before)

        try:
            await _execute_detected_step(page, step)
            await page.wait_for_load_state("networkidle")
            state.snapshot_after = await extract_page_snapshot(page)
            state.executed = True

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
    states: List[FlowState],
    step_numbers: List[int],
    take_screenshots: bool,
    output_dir: Path,
    *,
    model: Optional[str] = None,
    api_base: Optional[str] = None,
    api_key: Optional[str] = None,
    goal: str = "",
) -> List[FlowState]:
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
