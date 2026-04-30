"""Feedback endpoint — applies user corrections to a job in AWAITING_FEEDBACK state."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, HTTPException

from docutrail.api import job_store
from docutrail.api.routes.jobs import _API_OUTPUT_DIR, _emit
from docutrail.api.schemas import FeedbackRequest, JobResponse
from docutrail.core.analyzer import analyze_steps, reanalyze_steps
from docutrail.core.docusaurus_writer import write_to_docusaurus
from docutrail.core.flow_runner import run_flow, rerun_steps
from docutrail.core.mdx_generator import generate_mdx
from docutrail.core.patch_engine import save_revision
from docutrail.models import DetectedStep, FlowState, JobStatus

router = APIRouter(tags=["feedback"])


def _now() -> str:
    return datetime.now(tz=timezone.utc).isoformat()


def _job_or_404(job):
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    return job


@router.post("/jobs/{job_id}/feedback", response_model=JobResponse)
async def submit_feedback(job_id: str, request: FeedbackRequest) -> JobResponse:
    """Apply feedback to a job that is awaiting review.

    Supported ``feedback_type`` values:

    - ``approve`` — mark complete and optionally write to Docusaurus.
    - ``Wrong steps detected`` — re-analyze with a new goal.
    - ``Step description is wrong`` — patch specific step titles/descriptions.
    - ``Missing steps`` — append manually supplied step data.
    - ``Wrong page`` — re-crawl a different URL.
    - ``Step order is wrong`` — reorder steps by new number list.
    - ``Screenshots are wrong`` — re-capture selected screenshots.
    """
    job = _job_or_404(await job_store.get_job(job_id))

    if job.status not in (JobStatus.AWAITING_FEEDBACK, JobStatus.APPLYING_FEEDBACK):
        raise HTTPException(
            status_code=409,
            detail=f"Job is in '{job.status}' state, not awaiting feedback",
        )

    await job_store.update_job(job_id, status=JobStatus.APPLYING_FEEDBACK, updated_at=_now())
    output_dir = _API_OUTPUT_DIR / job_id

    feedback_type = request.feedback_type.lower()

    try:
        if feedback_type == "approve":
            await _handle_approve(job_id, job, output_dir)

        elif "wrong steps" in feedback_type:
            await _handle_wrong_steps(job_id, job, request, output_dir)

        elif "description" in feedback_type:
            await _handle_wrong_description(job_id, job, request, output_dir)

        elif "missing" in feedback_type:
            await _handle_missing_steps(job_id, job, request, output_dir)

        elif "wrong page" in feedback_type:
            await _handle_wrong_page(job_id, job, request, output_dir)

        elif "order" in feedback_type:
            await _handle_wrong_order(job_id, job, request, output_dir)

        elif "screenshot" in feedback_type:
            await _handle_wrong_screenshots(job_id, job, request, output_dir)

        else:
            raise HTTPException(
                status_code=400,
                detail=f"Unknown feedback_type: '{request.feedback_type}'",
            )

    except HTTPException:
        raise
    except Exception as exc:
        await job_store.update_job(
            job_id, status=JobStatus.FAILED, error=str(exc), updated_at=_now()
        )
        raise HTTPException(status_code=500, detail=str(exc)) from exc

    updated = await job_store.get_job(job_id)
    return JobResponse(
        job_id=updated.job_id,
        status=updated.status.value,
        url=updated.url,
        goal=updated.goal,
        provider=updated.provider,
        model=updated.model,
        doc_id=updated.doc_id,
        error=updated.error,
    )


# ── Feedback handlers ────────────────────────────────────────────────────────

async def _handle_approve(job_id: str, job, output_dir: Path) -> None:
    screenshot_paths = [
        s.screenshot_path for s in job.states if s.screenshot_path
    ]

    if job.docusaurus_path and job.mdx and job.doc_id:
        write_to_docusaurus(
            root=Path(job.docusaurus_path),
            doc_id=job.doc_id,
            mdx=job.mdx,
            screenshot_paths=screenshot_paths,
        )

    if job.save_path and job.mdx:
        dest = Path(job.save_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(job.mdx, encoding="utf-8")

    await _emit(job_id, JobStatus.COMPLETE, "Documentation approved and finalized.")


async def _handle_wrong_steps(
    job_id: str, job, request: FeedbackRequest, output_dir: Path
) -> None:
    from playwright.async_api import async_playwright
    from docutrail.core.extractor import extract_page_snapshot

    new_goal = request.new_goal or job.goal
    feedback_text = request.user_input or "Steps are incorrect"

    await _emit(job_id, JobStatus.APPLYING_FEEDBACK, "Re-analyzing steps…")

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        page = await browser.new_page()
        await page.goto(job.url, wait_until="networkidle")
        snapshot = await extract_page_snapshot(page)

        new_steps = await reanalyze_steps(
            snapshot, new_goal, job.model, feedback_text, job.steps
        )
        new_states = await run_flow(page, new_steps, job.screenshots, output_dir)
        await browser.close()

    doc_id = job.doc_id or f"guide-{job_id[:8]}"
    new_mdx = generate_mdx(snapshot.title, new_goal, doc_id, new_states)

    save_revision(
        doc_id, output_dir,
        feedback_type="Wrong steps detected",
        changes_summary=f"Re-analyzed. New goal: {new_goal}",
        affected_steps=[s.step_number for s in new_steps],
        url=job.url,
        goal=new_goal,
        provider=job.provider,
    )

    await job_store.update_job(
        job_id,
        goal=new_goal,
        steps=new_steps,
        states=new_states,
        mdx=new_mdx,
        doc_id=doc_id,
        status=JobStatus.AWAITING_FEEDBACK,
        updated_at=_now(),
    )
    await _emit(job_id, JobStatus.AWAITING_FEEDBACK, "Steps re-analyzed. Ready for review.")


async def _handle_wrong_description(
    job_id: str, job, request: FeedbackRequest, output_dir: Path
) -> None:
    if not request.affected_step_numbers or not request.user_input:
        raise HTTPException(
            status_code=400,
            detail="Provide affected_step_numbers and user_input (new description)",
        )

    states = list(job.states)
    for state in states:
        if state.step.step_number in request.affected_step_numbers:
            state.step = DetectedStep(
                **{**state.step.model_dump(), "description": request.user_input}
            )

    snapshot = (states[-1].snapshot_after or states[-1].snapshot_before) if states else None
    title = snapshot.title if snapshot else "Guide"
    doc_id = job.doc_id or f"guide-{job_id[:8]}"
    new_mdx = generate_mdx(title, job.goal, doc_id, states)

    save_revision(
        doc_id, output_dir,
        feedback_type="Step description patched",
        changes_summary=f"Edited steps {request.affected_step_numbers}",
        affected_steps=request.affected_step_numbers,
        url=job.url,
        goal=job.goal,
        provider=job.provider,
    )

    await job_store.update_job(
        job_id,
        states=states,
        mdx=new_mdx,
        status=JobStatus.AWAITING_FEEDBACK,
        updated_at=_now(),
    )
    await _emit(job_id, JobStatus.AWAITING_FEEDBACK, "Step descriptions updated.")


async def _handle_missing_steps(
    job_id: str, job, request: FeedbackRequest, output_dir: Path
) -> None:
    if not request.user_input:
        raise HTTPException(
            status_code=400,
            detail="Provide user_input as JSON: {title, description, action, expected_outcome, insert_after}",
        )

    import json
    try:
        step_data = json.loads(request.user_input)
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=400, detail=f"Invalid JSON in user_input: {exc}") from exc

    insert_after = int(step_data.get("insert_after", len(job.states)))
    new_step = DetectedStep(
        step_number=insert_after + 1,
        title=step_data.get("title", "New step"),
        description=step_data.get("description", ""),
        action=step_data.get("action", ""),
        selector=step_data.get("selector"),
        input_value=step_data.get("input_value"),
        expected_outcome=step_data.get("expected_outcome", ""),
        action_type=step_data.get("action_type", "observe"),
    )

    states = list(job.states)
    states.insert(insert_after, FlowState(step=new_step, executed=False))
    for i, s in enumerate(states, start=1):
        s.step = DetectedStep(**{**s.step.model_dump(), "step_number": i})

    snapshot = (states[-1].snapshot_after or states[-1].snapshot_before) if states else None
    title = snapshot.title if snapshot else "Guide"
    doc_id = job.doc_id or f"guide-{job_id[:8]}"
    new_mdx = generate_mdx(title, job.goal, doc_id, states)

    save_revision(
        doc_id, output_dir,
        feedback_type="Missing step added",
        changes_summary=f"Inserted step after position {insert_after}",
        affected_steps=[new_step.step_number],
        url=job.url,
        goal=job.goal,
        provider=job.provider,
    )

    await job_store.update_job(
        job_id,
        states=states,
        steps=[s.step for s in states],
        mdx=new_mdx,
        status=JobStatus.AWAITING_FEEDBACK,
        updated_at=_now(),
    )
    await _emit(job_id, JobStatus.AWAITING_FEEDBACK, "Step inserted. Ready for review.")


async def _handle_wrong_page(
    job_id: str, job, request: FeedbackRequest, output_dir: Path
) -> None:
    from playwright.async_api import async_playwright
    from docutrail.core.extractor import extract_page_snapshot

    new_url = request.new_url
    if not new_url:
        raise HTTPException(status_code=400, detail="Provide new_url")

    await _emit(job_id, JobStatus.APPLYING_FEEDBACK, f"Re-crawling {new_url}…")

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        page = await browser.new_page()
        await page.goto(new_url, wait_until="networkidle")
        snapshot = await extract_page_snapshot(page)
        new_steps = await analyze_steps(snapshot, job.goal, job.model)
        new_states = await run_flow(page, new_steps, job.screenshots, output_dir)
        await browser.close()

    doc_id = job.doc_id or f"guide-{job_id[:8]}"
    new_mdx = generate_mdx(snapshot.title, job.goal, doc_id, new_states)

    save_revision(
        doc_id, output_dir,
        feedback_type="Wrong page re-crawled",
        changes_summary=f"Re-crawled {new_url}",
        affected_steps=[s.step_number for s in new_steps],
        url=new_url,
        goal=job.goal,
        provider=job.provider,
    )

    await job_store.update_job(
        job_id,
        url=new_url,
        steps=new_steps,
        states=new_states,
        mdx=new_mdx,
        status=JobStatus.AWAITING_FEEDBACK,
        updated_at=_now(),
    )
    await _emit(job_id, JobStatus.AWAITING_FEEDBACK, "Page re-crawled. Ready for review.")


async def _handle_wrong_order(
    job_id: str, job, request: FeedbackRequest, output_dir: Path
) -> None:
    if not request.affected_step_numbers:
        raise HTTPException(
            status_code=400,
            detail="Provide affected_step_numbers as the desired new order",
        )

    new_order = request.affected_step_numbers
    step_map = {s.step.step_number: s for s in job.states}
    reordered = [step_map[n] for n in new_order if n in step_map]
    for i, s in enumerate(reordered, start=1):
        s.step = DetectedStep(**{**s.step.model_dump(), "step_number": i})

    snapshot = (reordered[-1].snapshot_after or reordered[-1].snapshot_before) if reordered else None
    title = snapshot.title if snapshot else "Guide"
    doc_id = job.doc_id or f"guide-{job_id[:8]}"
    new_mdx = generate_mdx(title, job.goal, doc_id, reordered)

    save_revision(
        doc_id, output_dir,
        feedback_type="Step order changed",
        changes_summary=f"Reordered to {new_order}",
        affected_steps=new_order,
        url=job.url,
        goal=job.goal,
        provider=job.provider,
    )

    await job_store.update_job(
        job_id,
        states=reordered,
        steps=[s.step for s in reordered],
        mdx=new_mdx,
        status=JobStatus.AWAITING_FEEDBACK,
        updated_at=_now(),
    )
    await _emit(job_id, JobStatus.AWAITING_FEEDBACK, "Steps reordered. Ready for review.")


async def _handle_wrong_screenshots(
    job_id: str, job, request: FeedbackRequest, output_dir: Path
) -> None:
    from playwright.async_api import async_playwright

    step_numbers = request.affected_step_numbers
    if not step_numbers:
        raise HTTPException(status_code=400, detail="Provide affected_step_numbers")

    await _emit(job_id, JobStatus.APPLYING_FEEDBACK, "Re-capturing screenshots…")

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        page = await browser.new_page()
        await page.goto(job.url, wait_until="networkidle")
        updated_states = await rerun_steps(
            page, job.states, step_numbers, take_screenshots=True, output_dir=output_dir
        )
        await browser.close()

    snapshot = (updated_states[-1].snapshot_after or updated_states[-1].snapshot_before) if updated_states else None
    title = snapshot.title if snapshot else "Guide"
    doc_id = job.doc_id or f"guide-{job_id[:8]}"
    new_mdx = generate_mdx(title, job.goal, doc_id, updated_states)

    save_revision(
        doc_id, output_dir,
        feedback_type="Screenshots re-captured",
        changes_summary=f"Re-captured screenshots for steps {step_numbers}",
        affected_steps=step_numbers,
        url=job.url,
        goal=job.goal,
        provider=job.provider,
    )

    await job_store.update_job(
        job_id,
        states=updated_states,
        mdx=new_mdx,
        status=JobStatus.AWAITING_FEEDBACK,
        updated_at=_now(),
    )
    await _emit(job_id, JobStatus.AWAITING_FEEDBACK, "Screenshots updated. Ready for review.")
