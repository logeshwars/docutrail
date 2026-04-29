"""SSE progress stream endpoint."""

from __future__ import annotations

import asyncio

from fastapi import APIRouter
from fastapi.responses import Response
from sse_starlette.sse import EventSourceResponse

from docutrail.api import job_store
from docutrail.models import JobStatus

router = APIRouter(tags=["stream"])

_TERMINAL_STATUSES = {JobStatus.COMPLETE, JobStatus.FAILED}
_POLL_INTERVAL = 0.5  # seconds between event-list checks


@router.get("/jobs/{job_id}/stream")
async def stream_job(job_id: str) -> Response:
    """Stream job progress as Server-Sent Events.

    Emits each :class:`~docutrail.models.JobProgressEvent` as a JSON payload.
    The stream closes automatically when the job reaches ``complete`` or
    ``failed`` status.
    """

    async def event_generator():
        last_sent_index = 0

        while True:
            job = await job_store.get_job(job_id)
            if job is None:
                yield {
                    "event": "error",
                    "data": '{"error": "Job not found"}',
                }
                return

            events = await job_store.get_events(job_id)
            new_events = events[last_sent_index:]

            for event in new_events:
                yield {
                    "event": "progress",
                    "data": event.model_dump_json(),
                }
                last_sent_index += 1

            if job.status in _TERMINAL_STATUSES:
                yield {
                    "event": "done",
                    "data": f'{{"status": "{job.status.value}"}}',
                }
                return

            await asyncio.sleep(_POLL_INTERVAL)

    return EventSourceResponse(event_generator())
