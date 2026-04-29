"""API-specific request and response Pydantic schemas."""

from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, HttpUrl


class CreateJobRequest(BaseModel):
    url: HttpUrl
    goal: str
    provider: str = "gemini"
    model: Optional[str] = None
    screenshots: bool = False
    docusaurus_path: Optional[str] = None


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
