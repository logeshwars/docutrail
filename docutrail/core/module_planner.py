"""Module planner — breaks a feature module into an ordered set of docs to generate.

Given a module name and crawled page summaries, asks the LLM to produce a
ModulePlan with overview + how-to guides + reference docs.
"""

from __future__ import annotations

import json
import re
from typing import Optional

from docutrail.core.crawler import PageSummary
from docutrail.core.prompts import MODULE_PLANNING_PROMPT
from docutrail.models import ModuleDocSpec, ModulePlan


def _build_page_summaries_text(pages: list[PageSummary]) -> str:
    """Serialise PageSummary list into readable text for the LLM."""
    blocks: list[str] = []
    for i, page in enumerate(pages, start=1):
        headings_text = ", ".join(page.headings[:5]) if page.headings else "(none)"
        blocks.append(
            f"Page {i}:\n"
            f"  URL: {page.url}\n"
            f"  Title: {page.title}\n"
            f"  Headings: {headings_text}\n"
            f"  Content preview: {page.visible_text[:400]}\n"
        )
    return "\n".join(blocks)


async def plan_module(
    module_name: str,
    pages: list[PageSummary],
    model: str,
    api_base: Optional[str] = None,
    api_key: Optional[str] = None,
) -> ModulePlan:
    """Ask the LLM to plan all docs for a single feature module.

    Args:
        module_name: Human-readable module name (e.g. "Document Stores").
        pages: Crawled page summaries relevant to this module.
        model: LiteLLM model string.
        api_base: Optional custom API base URL.
        api_key: Optional API key override.

    Returns:
        :class:`~docutrail.models.ModulePlan` with ordered doc specs.
    """
    from docutrail.core.analyzer import _complete

    summaries_text = _build_page_summaries_text(pages)
    prompt = MODULE_PLANNING_PROMPT.format(
        module_name=module_name,
        page_summaries=summaries_text,
    )

    raw = await _complete(prompt, model, api_base=api_base, api_key=api_key)

    # Strip markdown fences if present
    cleaned = re.sub(r"```(?:json)?", "", raw).strip().strip("`")
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start == -1 or end == -1:
        raise ValueError("Could not parse module plan response as JSON")

    data = json.loads(cleaned[start : end + 1])

    docs = [ModuleDocSpec(**item) for item in data.get("docs", [])]

    return ModulePlan(
        module_name=data.get("module_name", module_name),
        module_slug=data.get("module_slug", module_name.lower().replace(" ", "-")),
        description=data.get("description", ""),
        docs=sorted(docs, key=lambda d: d.order),
    )
