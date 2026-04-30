"""API-specific request and response Pydantic schemas."""

from __future__ import annotations

from typing import Annotated, Optional

from pydantic import BaseModel, HttpUrl, StringConstraints

# Goal must be a non-empty, non-whitespace string of reasonable length
GoalStr = Annotated[str, StringConstraints(min_length=10, max_length=500, strip_whitespace=True)]


class CreateJobRequest(BaseModel):
    url: HttpUrl
    goal: GoalStr
    provider: str = "gemini"
    model: Optional[str] = None
    screenshots: bool = False
    docusaurus_path: Optional[str] = None
    save_path: Optional[str] = None
    # Auth
    storage_state_path: Optional[str] = None
    extra_headers: Optional[dict[str, str]] = None
    cookies_path: Optional[str] = None
    # Custom model
    api_base_url: Optional[str] = None
    custom_api_key: Optional[str] = None


class CreateJobResponse(BaseModel):
    job_id: str
    status: str


class FeedbackRequest(BaseModel):
    feedback_type: str
    affected_step_numbers: list[int] = []
    user_input: Optional[str] = None
    new_goal: Optional[str] = None
    new_url: Optional[str] = None


class JobResponse(BaseModel):
    job_id: str
    status: str
    url: str
    goal: str
    provider: str
    model: str
    doc_id: Optional[str] = None
    error: Optional[str] = None
