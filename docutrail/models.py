"""Shared Pydantic models used across CLI and API."""

from __future__ import annotations

from enum import Enum
from typing import Any, Optional

from pydantic import BaseModel


class InteractableElement(BaseModel):
    tag: str
    text: Optional[str] = None
    aria_label: Optional[str] = None
    type: Optional[str] = None
    placeholder: Optional[str] = None
    href: Optional[str] = None
    role: Optional[str] = None
    selector: Optional[str] = None


class PageSnapshot(BaseModel):
    url: str
    title: str
    markdown: str
    interactables: list[InteractableElement]
    headings: list[str]
    raw_html: str


class DetectedStep(BaseModel):
    step_number: int
    title: str
    description: str
    action: str
    selector: Optional[str] = None
    input_value: Optional[str] = None
    expected_outcome: str
    action_type: str


class FlowState(BaseModel):
    step: DetectedStep
    snapshot_before: Optional[PageSnapshot] = None
    snapshot_after: Optional[PageSnapshot] = None
    # Snapshots captured while walking through a wizard (one per wizard page)
    wizard_snapshots: list[PageSnapshot] = []
    screenshot_path: Optional[str] = None
    executed: bool = False
    skipped: bool = False
    skip_reason: Optional[str] = None


class FeedbackPayload(BaseModel):
    feedback_type: str
    affected_step_numbers: list[int] = []
    user_input: Optional[str] = None
    new_goal: Optional[str] = None
    new_url: Optional[str] = None


class DocRevision(BaseModel):
    version: int
    timestamp: str
    feedback_type: str
    changes_summary: str
    affected_steps: list[int]


class RevisionHistory(BaseModel):
    doc_id: str
    url: str
    goal: str
    provider: str
    revisions: list[DocRevision]


class JobStatus(str, Enum):
    PENDING = "pending"
    EXTRACTING = "extracting"
    ANALYZING = "analyzing"
    RUNNING = "running"
    GENERATING = "generating"
    AWAITING_FEEDBACK = "awaiting_feedback"
    APPLYING_FEEDBACK = "applying_feedback"
    COMPLETE = "complete"
    FAILED = "failed"


class JobProgressEvent(BaseModel):
    job_id: str
    status: JobStatus
    message: str
    step_number: Optional[int] = None
    total_steps: Optional[int] = None
    percent: Optional[int] = None
    data: Optional[dict[str, Any]] = None


class Job(BaseModel):
    job_id: str
    url: str
    goal: str
    provider: str
    model: str
    screenshots: bool
    status: JobStatus = JobStatus.PENDING
    steps: list[DetectedStep] = []
    states: list[FlowState] = []
    mdx: Optional[str] = None
    doc_id: Optional[str] = None
    error: Optional[str] = None
    created_at: str
    updated_at: str
    revision_history_path: Optional[str] = None
    docusaurus_path: Optional[str] = None
    save_path: Optional[str] = None
    # Auth
    storage_state_path: Optional[str] = None
    extra_headers: Optional[dict[str, str]] = None
    cookies_path: Optional[str] = None
    # Custom model
    api_base_url: Optional[str] = None
    custom_api_key: Optional[str] = None
