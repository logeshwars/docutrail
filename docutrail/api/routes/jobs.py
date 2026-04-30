"""Job CRUD endpoints and background processing pipeline."""

from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, HTTPException

from docutrail.api import job_store
from docutrail.api.schemas import CreateJobRequest, CreateJobResponse, JobResponse
from docutrail.core.analyzer import analyze_steps, generate_doc_with_llm
from docutrail.core.extractor import extract_page_snapshot
from docutrail.core.flow_runner import run_flow
from docutrail.core.mdx_generator import generate_mdx
from docutrail.core.providers import get_model, validate_api_key
from docutrail.models import Job, JobProgressEvent, JobStatus

router = APIRouter(tags=["jobs"])

# Temporary output directory for screenshots produced by API jobs
_API_OUTPUT_DIR = Path("/tmp/docutrail-api")


def _now() -> str:
    return datetime.now(tz=timezone.utc).isoformat()


async def _emit(job_id: str, status: JobStatus, message: str, **extra) -> None:
    """Update job status and append a progress event atomically."""
    await job_store.update_job(job_id, status=status, updated_at=_now())
    event = JobProgressEvent(job_id=job_id, status=status, message=message, **extra)
    await job_store.append_event(job_id, event)


# ── Background pipeline ──────────────────────────────────────────────────────

async def process_job(job_id: str) -> None:
    """Full extraction → analysis → flow → MDX pipeline run as a background task.

    The job pauses at ``AWAITING_FEEDBACK`` so the client can review steps and
    submit feedback via ``POST /jobs/{job_id}/feedback``.

    Args:
        job_id: UUID string referencing an existing job in the store.
    """
    from playwright.async_api import async_playwright

    job = await job_store.get_job(job_id)
    if job is None:
        return

    output_dir = _API_OUTPUT_DIR / job_id
    output_dir.mkdir(parents=True, exist_ok=True)

    try:
        # ── 0. Validate goal ──────────────────────────────────────────────
        from docutrail.core.analyzer import validate_goal

        goal_result = await validate_goal(
            job.goal, job.model,
            api_base=job.api_base_url,
            api_key=job.custom_api_key,
        )
        if not goal_result.valid:
            msg = f"Invalid goal: {goal_result.reason}"
            if goal_result.suggestion:
                msg += f" Suggestion: {goal_result.suggestion}"
            await _emit(job_id, JobStatus.FAILED, msg)
            await job_store.update_job(job_id, error=msg, updated_at=_now())
            return

        # ── 1. Extract ────────────────────────────────────────────────────
        await _emit(job_id, JobStatus.EXTRACTING, "Launching browser and extracting DOM…")

        async with async_playwright() as pw:
            from docutrail.core.auth import build_browser_context

            browser = await pw.chromium.launch(headless=True)
            context = await build_browser_context(
                browser,
                storage_state=job.storage_state_path,
                extra_headers=job.extra_headers,
                cookies_path=job.cookies_path,
            )
            page = await context.new_page()

            try:
                await page.goto(job.url, wait_until="networkidle", timeout=30_000)
            except Exception:
                # Retry once on page-load failure
                await page.goto(job.url, wait_until="networkidle", timeout=30_000)

            snapshot = await extract_page_snapshot(page)

            # ── 2. Analyze ────────────────────────────────────────────────
            await _emit(job_id, JobStatus.ANALYZING, "Detecting steps with AI…")
            steps = await analyze_steps(
                snapshot, job.goal, job.model,
                api_base=job.api_base_url,
                api_key=job.custom_api_key,
            )
            await job_store.update_job(job_id, steps=steps, updated_at=_now())
            await _emit(
                job_id,
                JobStatus.ANALYZING,
                f"Detected {len(steps)} steps.",
                total_steps=len(steps),
                data={"steps": [s.model_dump() for s in steps]},
            )

            # ── 3. Run flow ───────────────────────────────────────────────
            await _emit(job_id, JobStatus.RUNNING, "Executing steps in browser…")
            states = await run_flow(page, steps, job.screenshots, output_dir)

            for i, state in enumerate(states, start=1):
                await _emit(
                    job_id,
                    JobStatus.RUNNING,
                    f"Step {i}/{len(steps)}: {state.step.title}",
                    step_number=i,
                    total_steps=len(steps),
                    percent=int(i / len(steps) * 100),
                )

            # ── 4. Generate MDX ───────────────────────────────────────────
            await _emit(job_id, JobStatus.GENERATING, "Generating MDX documentation with AI…")
            doc_id = f"guide-{job_id[:8]}"
            mdx = await generate_doc_with_llm(
                snapshot.title, job.goal, states, job.model,
                api_base=job.api_base_url, api_key=job.custom_api_key,
            )
            if mdx is None:
                mdx = generate_mdx(snapshot.title, job.goal, doc_id, states)

            await job_store.update_job(
                job_id,
                states=states,
                mdx=mdx,
                doc_id=doc_id,
                updated_at=_now(),
            )

            # ── 5. Await feedback ─────────────────────────────────────────
            await _emit(
                job_id,
                JobStatus.AWAITING_FEEDBACK,
                "Documentation ready. Submit feedback or approve via POST /feedback.",
                data={"doc_id": doc_id},
            )

            await browser.close()

    except Exception as exc:
        await _emit(
            job_id,
            JobStatus.FAILED,
            f"Job failed: {exc}",
            data={"error": str(exc)},
        )
        await job_store.update_job(job_id, error=str(exc), updated_at=_now())


# ── Route handlers ───────────────────────────────────────────────────────────

@router.post("/jobs", response_model=CreateJobResponse, status_code=201)
async def create_job(request: CreateJobRequest) -> CreateJobResponse:
    """Create a new docutrail job and start processing in the background."""
    provider = request.provider

    # Fail fast on missing API key before spawning any background work
    try:
        validate_api_key(provider)
        model = get_model(provider, request.model)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    job_id = str(uuid.uuid4())
    now = _now()

    job = Job(
        job_id=job_id,
        url=str(request.url),
        goal=request.goal,
        provider=provider,
        model=model,
        screenshots=request.screenshots,
        created_at=now,
        updated_at=now,
        docusaurus_path=request.docusaurus_path,
        save_path=request.save_path,
        storage_state_path=request.storage_state_path,
        extra_headers=request.extra_headers,
        cookies_path=request.cookies_path,
        api_base_url=request.api_base_url,
        custom_api_key=request.custom_api_key,
    )

    await job_store.create_job(job)
    asyncio.create_task(process_job(job_id))

    return CreateJobResponse(job_id=job_id, status=JobStatus.PENDING.value)


@router.get("/jobs/{job_id}", response_model=JobResponse)
async def get_job(job_id: str) -> JobResponse:
    """Return current state of a job."""
    job = await job_store.get_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    return JobResponse(
        job_id=job.job_id,
        status=job.status.value,
        url=job.url,
        goal=job.goal,
        provider=job.provider,
        model=job.model,
        doc_id=job.doc_id,
        error=job.error,
    )


@router.get("/jobs/{job_id}/steps")
async def get_steps(job_id: str) -> dict:
    """Return the detected steps for a job."""
    job = await job_store.get_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    return {"job_id": job_id, "steps": [s.model_dump() for s in job.steps]}


@router.get("/jobs/{job_id}/mdx")
async def get_mdx(job_id: str) -> dict:
    """Return the generated MDX string for a completed/feedback-ready job."""
    job = await job_store.get_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    if not job.mdx:
        raise HTTPException(status_code=409, detail="MDX not yet available")
    return {"job_id": job_id, "doc_id": job.doc_id, "mdx": job.mdx}


@router.delete("/jobs/{job_id}")
async def delete_job(job_id: str) -> dict:
    """Remove a job from the in-memory store."""
    deleted = await job_store.delete_job(job_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Job not found")
    return {"message": f"Job {job_id} deleted"}
