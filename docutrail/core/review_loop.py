"""Interactive CLI feedback loop for reviewing and correcting generated docs."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

import questionary
from playwright.async_api import Page
from rich.console import Console

from docutrail.core.analyzer import analyze_steps, reanalyze_steps
from docutrail.core.flow_runner import rerun_steps, run_flow
from docutrail.core.mdx_generator import generate_mdx, preview_mdx_in_terminal
from docutrail.core.patch_engine import save_revision
from docutrail.models import DetectedStep, FlowState, PageSnapshot

_console = Console()

_FEEDBACK_CHOICES = [
    "Wrong steps detected — re-analyze with corrected goal",
    "Step description is wrong — edit a specific step",
    "Missing steps — add steps manually",
    "Wrong page was crawled — re-navigate to correct URL",
    "Step order is wrong — reorder steps",
    "Screenshots are wrong — re-capture specific steps",
    "Everything is wrong — start fresh",
]


async def run_review_loop(
    states: list[FlowState],
    mdx: str,
    doc_id: str,
    goal: str,
    snapshot: PageSnapshot,
    model: str,
    take_screenshots: bool,
    output_dir: Path,
    page: Page,
) -> tuple[list[FlowState], str]:
    """Run an interactive review loop until the user approves the docs.

    Args:
        states: Current execution states.
        mdx: Generated MDX string.
        doc_id: Document identifier used for revision history.
        goal: Original documentation goal.
        snapshot: Most recent page snapshot.
        model: LiteLLM model string.
        take_screenshots: Whether screenshots should be captured on re-runs.
        output_dir: Directory for screenshots and revision history.
        page: Active Playwright page for re-runs.

    Returns:
        Tuple of (final states, final MDX). Returns ([], "") to signal
        the caller that the user wants to discard everything.
    """
    preview_mdx_in_terminal(mdx)

    approved = await questionary.confirm(
        "Is the documentation correct?",
        default=False,
    ).ask_async()

    if approved:
        return states, mdx

    choice = await questionary.select(
        "What would you like to fix?",
        choices=_FEEDBACK_CHOICES,
    ).ask_async()

    if "Wrong steps detected" in choice:
        states, mdx = await _handle_wrong_steps(
            states, doc_id, goal, snapshot, model,
            take_screenshots, output_dir, page, mdx,
        )

    elif "Step description is wrong" in choice:
        states, mdx = await _handle_wrong_description(states, doc_id, mdx)

    elif "Missing steps" in choice:
        states, mdx = await _handle_missing_steps(states, doc_id, goal, snapshot, mdx)

    elif "Wrong page" in choice:
        states, mdx = await _handle_wrong_page(
            states, doc_id, goal, model, take_screenshots, output_dir, page, mdx
        )

    elif "Step order is wrong" in choice:
        states, mdx = await _handle_wrong_order(states, doc_id, goal, snapshot, mdx)

    elif "Screenshots are wrong" in choice:
        states, mdx = await _handle_wrong_screenshots(
            states, doc_id, goal, snapshot, take_screenshots, output_dir, page, mdx
        )

    elif "Everything is wrong" in choice:
        confirmed = await questionary.confirm(
            "Discard all current progress and start fresh?",
            default=False,
        ).ask_async()
        if confirmed:
            return [], ""
        # User backed out — recurse as if nothing happened
        return await run_review_loop(
            states, mdx, doc_id, goal, snapshot, model,
            take_screenshots, output_dir, page,
        )

    # Recurse until the user is satisfied
    return await run_review_loop(
        states, mdx, doc_id, goal, snapshot, model,
        take_screenshots, output_dir, page,
    )


# ── Feedback handlers ────────────────────────────────────────────────────────

async def _handle_wrong_steps(
    states: list[FlowState],
    doc_id: str,
    goal: str,
    snapshot: PageSnapshot,
    model: str,
    take_screenshots: bool,
    output_dir: Path,
    page: Page,
    mdx: str,
) -> tuple[list[FlowState], str]:
    corrected_goal = await questionary.text(
        "Enter the corrected goal / what should the steps describe:",
        default=goal,
    ).ask_async()

    feedback_text = await questionary.text(
        "Describe what is wrong with the current steps:",
    ).ask_async()

    existing_steps = [s.step for s in states]
    new_steps = await reanalyze_steps(snapshot, corrected_goal, model, feedback_text, existing_steps)
    new_states = await run_flow(page, new_steps, take_screenshots, output_dir)

    snapshot_now = new_states[-1].snapshot_after or snapshot
    new_mdx = generate_mdx(snapshot_now.title, corrected_goal, doc_id, new_states)

    save_revision(
        doc_id, output_dir,
        feedback_type="Wrong steps detected",
        changes_summary=f"Re-analyzed with goal: {corrected_goal}",
        affected_steps=[s.step_number for s in new_steps],
    )
    return new_states, new_mdx


async def _handle_wrong_description(
    states: list[FlowState],
    doc_id: str,
    mdx: str,
) -> tuple[list[FlowState], str]:
    step_numbers = await questionary.text(
        "Enter step number(s) to edit (comma-separated):",
    ).ask_async()

    targets = [int(n.strip()) for n in step_numbers.split(",") if n.strip().isdigit()]
    affected: list[int] = []

    for state in states:
        if state.step.step_number not in targets:
            continue
        _console.print(f"\n[bold]Step {state.step.step_number}:[/bold] {state.step.title}")

        new_title = await questionary.text(
            "New title (leave blank to keep):",
            default=state.step.title,
        ).ask_async()
        new_desc = await questionary.text(
            "New description (leave blank to keep):",
            default=state.step.description,
        ).ask_async()

        state.step = DetectedStep(
            **{**state.step.model_dump(), "title": new_title, "description": new_desc}
        )
        affected.append(state.step.step_number)

    snapshot = (states[-1].snapshot_after or states[-1].snapshot_before) if states else None
    title = snapshot.title if snapshot else "Guide"
    goal_text = mdx.split("\n")[1] if mdx else ""  # rough extraction

    # Rebuild MDX from updated states
    from docutrail.core.mdx_generator import generate_mdx as _gen
    new_mdx = _gen(title, goal_text, doc_id, states)

    save_revision(
        doc_id, Path("."),
        feedback_type="Step description is wrong",
        changes_summary=f"Edited descriptions for steps {affected}",
        affected_steps=affected,
    )
    return states, new_mdx


async def _handle_missing_steps(
    states: list[FlowState],
    doc_id: str,
    goal: str,
    snapshot: PageSnapshot,
    mdx: str,
) -> tuple[list[FlowState], str]:
    _console.print("[cyan]Adding missing steps manually.[/cyan]")

    new_steps: list[DetectedStep] = []
    while True:
        add_more = await questionary.confirm("Add a step?", default=True).ask_async()
        if not add_more:
            break

        title = await questionary.text("Step title:").ask_async()
        description = await questionary.text("Step description:").ask_async()
        action = await questionary.text("Action (human-readable):").ask_async()
        outcome = await questionary.text("Expected outcome:").ask_async()
        insert_after = await questionary.text(
            "Insert after step number (0 = beginning):", default="0"
        ).ask_async()

        placeholder_number = int(insert_after or "0") + 1
        new_steps.append(
            DetectedStep(
                step_number=placeholder_number,
                title=title,
                description=description,
                action=action,
                selector=None,
                input_value=None,
                expected_outcome=outcome,
                action_type="observe",
            )
        )

    if not new_steps:
        return states, mdx

    # Merge and renumber
    all_states = list(states)
    for ns in new_steps:
        insert_idx = ns.step_number  # after this index
        from docutrail.models import FlowState as FS
        all_states.insert(insert_idx, FS(step=ns, executed=False))

    for i, state in enumerate(all_states, start=1):
        state.step = DetectedStep(**{**state.step.model_dump(), "step_number": i})

    new_mdx = generate_mdx(snapshot.title, goal, doc_id, all_states)
    save_revision(
        doc_id, Path("."),
        feedback_type="Missing steps added",
        changes_summary=f"Manually added {len(new_steps)} step(s)",
        affected_steps=[ns.step_number for ns in new_steps],
    )
    return all_states, new_mdx


async def _handle_wrong_page(
    states: list[FlowState],
    doc_id: str,
    goal: str,
    model: str,
    take_screenshots: bool,
    output_dir: Path,
    page: Page,
    mdx: str,
) -> tuple[list[FlowState], str]:
    from docutrail.core.extractor import extract_page_snapshot
    from docutrail.core.analyzer import analyze_steps

    new_url = await questionary.text("Enter the correct URL:").ask_async()
    await page.goto(new_url, wait_until="networkidle")
    new_snapshot = await extract_page_snapshot(page)
    new_steps = await analyze_steps(new_snapshot, goal, model)
    new_states = await run_flow(page, new_steps, take_screenshots, output_dir)
    new_mdx = generate_mdx(new_snapshot.title, goal, doc_id, new_states)

    save_revision(
        doc_id, output_dir,
        feedback_type="Wrong page re-crawled",
        changes_summary=f"Re-crawled URL: {new_url}",
        affected_steps=[s.step.step_number for s in new_states],
    )
    return new_states, new_mdx


async def _handle_wrong_order(
    states: list[FlowState],
    doc_id: str,
    goal: str,
    snapshot: PageSnapshot,
    mdx: str,
) -> tuple[list[FlowState], str]:
    current_order = ", ".join(str(s.step.step_number) for s in states)
    _console.print(f"Current order: {current_order}")

    new_order_raw = await questionary.text(
        "Enter new step order (comma-separated numbers):",
        default=current_order,
    ).ask_async()

    new_order = [int(n.strip()) for n in new_order_raw.split(",") if n.strip().isdigit()]
    step_map = {s.step.step_number: s for s in states}

    reordered = [step_map[n] for n in new_order if n in step_map]
    for i, state in enumerate(reordered, start=1):
        state.step = DetectedStep(**{**state.step.model_dump(), "step_number": i})

    new_mdx = generate_mdx(snapshot.title, goal, doc_id, reordered)
    save_revision(
        doc_id, Path("."),
        feedback_type="Step order changed",
        changes_summary=f"Reordered to: {new_order}",
        affected_steps=new_order,
    )
    return reordered, new_mdx


async def _handle_wrong_screenshots(
    states: list[FlowState],
    doc_id: str,
    goal: str,
    snapshot: PageSnapshot,
    take_screenshots: bool,
    output_dir: Path,
    page: Page,
    mdx: str,
) -> tuple[list[FlowState], str]:
    step_numbers_raw = await questionary.text(
        "Enter step number(s) to re-capture (comma-separated):",
    ).ask_async()

    step_numbers = [
        int(n.strip()) for n in step_numbers_raw.split(",") if n.strip().isdigit()
    ]
    updated_states = await rerun_steps(page, states, step_numbers, True, output_dir)
    new_mdx = generate_mdx(snapshot.title, goal, doc_id, updated_states)

    save_revision(
        doc_id, output_dir,
        feedback_type="Screenshots re-captured",
        changes_summary=f"Re-captured screenshots for steps {step_numbers}",
        affected_steps=step_numbers,
    )
    return updated_states, new_mdx
