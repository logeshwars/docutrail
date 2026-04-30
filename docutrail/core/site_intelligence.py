"""Site intelligence — turns a list of PageSummary into a SiteMap + DocPlan.

Takes the output of the crawler and asks the LLM to understand the app's
structure, identify user flows, and produce a documentation plan.
"""

from __future__ import annotations

import json
import re
from typing import Optional

from docutrail.core.crawler import PageSummary
from docutrail.core.prompts import SITE_INTELLIGENCE_PROMPT
from docutrail.models import DocSpec, SiteMap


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


async def build_site_map(
    pages: list[PageSummary],
    model: str,
    api_base: Optional[str] = None,
    api_key: Optional[str] = None,
) -> SiteMap:
    """Analyse crawled pages and produce a SiteMap with a full documentation plan.

    Args:
        pages: PageSummary list from the crawler.
        model: LiteLLM model string or ``"claude-code:<alias>"``.
        api_base: Optional custom API base URL.
        api_key: Optional API key override.

    Returns:
        :class:`~docutrail.models.SiteMap` with feature groups, nav structure,
        user flows, and doc plan.

    Raises:
        ValueError: If the LLM response cannot be parsed.
    """
    from docutrail.core.analyzer import _complete

    summaries_text = _build_page_summaries_text(pages)
    prompt = SITE_INTELLIGENCE_PROMPT.format(page_summaries=summaries_text)

    raw = await _complete(prompt, model, api_base=api_base, api_key=api_key)

    # Strip markdown fences if present
    cleaned = re.sub(r"```(?:json)?", "", raw).strip().strip("`")
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start == -1 or end == -1:
        raise ValueError("Could not parse site intelligence response as JSON")

    data = json.loads(cleaned[start:end + 1])

    doc_plan = [DocSpec(**item) for item in data.get("doc_plan", [])]

    return SiteMap(
        feature_groups=data.get("feature_groups", []),
        nav_structure=data.get("nav_structure", {}),
        user_flows=data.get("user_flows", []),
        doc_plan=doc_plan,
        total_pages=len(pages),
    )
