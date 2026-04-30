"""Shared Pydantic models used across CLI and API."""

from __future__ import annotations

from enum import Enum
from typing import Any, List, Optional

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


# ── Agentic loop models ───────────────────────────────────────────────────────

class FormField(BaseModel):
    label: str
    type: str                       # text | select | textarea | checkbox
    required: bool = False
    placeholder: str = ""
    options: List[str] = []         # for select fields
    description: str = ""


class WizardState(BaseModel):
    is_wizard: bool = False
    current_step: Optional[int] = None
    total_steps: Optional[int] = None
    step_title: Optional[str] = None


class NavElement(BaseModel):
    label: str
    type: str                       # sidebar-link | action-button


class ActionDecision(BaseModel):
    type: str                       # click | fill | select | hover | scroll
    locator_type: str = "text"      # role | label | text | placeholder
    locator_value: str = ""         # button | link | textbox | combobox
    locator_name: str = ""          # exact visible text
    fill_value: Optional[str] = None
    match_index: Optional[int] = None   # 0-based; set when multiple elements share the same locator_name
    description: str = ""


class StepResult(BaseModel):
    iteration: int
    page_description: str
    wizard_state: WizardState
    form_fields: List[FormField] = []
    nav_elements: List[NavElement] = []
    screenshot_path: str
    screenshot_label: str
    screenshot_filename: str
    action_taken: Optional[ActionDecision] = None
    is_done: bool = False
    done_reason: Optional[str] = None


class HighlightedScreenshot(BaseModel):
    element_label: str
    path: str


class DocSpec(BaseModel):
    doc_id: str
    title: str
    feature_group: str
    sidebar_position: int = 1
    category: str = "how-to"
    priority: int = 1
    entry_url: str = ""
    goal: str = ""
    pre_wizard_pages: List[str] = []
    pages_involved: List[str] = []
    related_docs: List[str] = []
    after_creation_links: List[dict] = []


class SiteMap(BaseModel):
    feature_groups: List[str]
    nav_structure: dict
    user_flows: List[dict]
    doc_plan: List[DocSpec]
    total_pages: int


# ── Module-based doc planning models ─────────────────────────────────────────

class ModuleDocSpec(BaseModel):
    """One document within a module documentation set."""
    doc_id: str                     # e.g. "overview", "create-store", "manage-access"
    title: str                      # e.g. "Create a Document Store"
    doc_type: str = "how-to"        # overview | how-to | reference
    goal: str = ""                  # agentic loop goal (empty for overview)
    entry_url: str = ""             # starting URL for browser automation
    order: int = 1                  # generation order within module
    related_docs: List[str] = []
    after_creation_links: List[dict] = []


class ModulePlan(BaseModel):
    """Complete doc plan for one feature module."""
    module_name: str                # human-readable: "Document Stores"
    module_slug: str                # folder name: "document-stores"
    description: str = ""           # what this module is about
    docs: List[ModuleDocSpec] = []  # ordered list of docs to generate


class PageSnapshot(BaseModel):
    url: str
    title: str
    markdown: str
    interactables: list[InteractableElement]
    headings: list[str]
    raw_html: str
    # Enriched by agentic extraction
    form_fields: List[FormField] = []
    wizard_state: Optional[WizardState] = None
    nav_elements: List[NavElement] = []
    highlighted_screenshots: List[HighlightedScreenshot] = []
    step_results: List[StepResult] = []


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
