"""In-memory, async-safe job store for the docutrail API."""

from __future__ import annotations

import asyncio
from typing import Optional

from docutrail.models import Job, JobProgressEvent, JobStatus

# Global job registry: job_id → Job
_jobs: dict[str, Job] = {}

# Per-job event queues: job_id → list of progress events
_events: dict[str, list[JobProgressEvent]] = {}

# Per-job locks prevent concurrent mutations of the same job
_locks: dict[str, asyncio.Lock] = {}


def _ensure_lock(job_id: str) -> asyncio.Lock:
    if job_id not in _locks:
        _locks[job_id] = asyncio.Lock()
    return _locks[job_id]


async def create_job(job: Job) -> None:
    """Register a new job in the store.

    Args:
        job: The :class:`~docutrail.models.Job` to persist.
    """
    async with _ensure_lock(job.job_id):
        _jobs[job.job_id] = job
        _events[job.job_id] = []


async def get_job(job_id: str) -> Optional[Job]:
    """Retrieve a job by ID.

    Args:
        job_id: UUID string.

    Returns:
        The :class:`~docutrail.models.Job` or ``None`` if not found.
    """
    return _jobs.get(job_id)


async def update_job(job_id: str, **fields) -> Optional[Job]:
    """Partially update a job's fields.

    Args:
        job_id: UUID string.
        **fields: Keyword arguments matching :class:`~docutrail.models.Job` fields.

    Returns:
        Updated job or ``None`` if not found.
    """
    async with _ensure_lock(job_id):
        job = _jobs.get(job_id)
        if job is None:
            return None
        updated = job.model_copy(update=fields)
        _jobs[job_id] = updated
        return updated


async def delete_job(job_id: str) -> bool:
    """Remove a job and its event history.

    Args:
        job_id: UUID string.

    Returns:
        ``True`` if the job existed and was removed.
    """
    async with _ensure_lock(job_id):
        existed = job_id in _jobs
        _jobs.pop(job_id, None)
        _events.pop(job_id, None)
        return existed


async def append_event(job_id: str, event: JobProgressEvent) -> None:
    """Append a progress event to the job's event log.

    Args:
        job_id: UUID string.
        event: The :class:`~docutrail.models.JobProgressEvent` to record.
    """
    async with _ensure_lock(job_id):
        if job_id in _events:
            _events[job_id].append(event)


async def get_events(job_id: str) -> list[JobProgressEvent]:
    """Return all recorded events for a job.

    Args:
        job_id: UUID string.

    Returns:
        List of :class:`~docutrail.models.JobProgressEvent` (may be empty).
    """
    return list(_events.get(job_id, []))


def list_jobs() -> list[Job]:
    """Return all jobs in the store (unordered)."""
    return list(_jobs.values())
