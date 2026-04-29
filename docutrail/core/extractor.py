"""Playwright-based DOM extractor that produces a PageSnapshot."""

from __future__ import annotations

from bs4 import BeautifulSoup
from markdownify import markdownify
from playwright.async_api import Page

from docutrail.models import InteractableElement, PageSnapshot

# CSS selectors for noise elements to strip before markdown conversion
_NOISE_SELECTORS = [
    "script",
    "style",
    "nav",
    "footer",
    "header",
    "aside",
    "[class*='cookie']",
    "[class*='banner']",
    "[class*='ad-']",
    "[id*='ad-']",
]

# JavaScript run inside the browser to collect visible interactable elements
_INTERACTABLES_JS = """
() => {
    const QUERY = [
        'button', 'input', 'select', 'textarea',
        'a[href]', '[role="button"]', '[role="link"]'
    ].join(',');

    function isVisible(el) {
        if (!el.offsetParent) return false;
        const style = window.getComputedStyle(el);
        return style.visibility !== 'hidden' && style.display !== 'none';
    }

    function buildSelector(el) {
        if (el.id) return '#' + CSS.escape(el.id);
        const label = el.getAttribute('aria-label');
        if (label) return `[aria-label="${label.replace(/"/g, '\\"')}"]`;
        const tag = el.tagName.toLowerCase();
        const type = el.getAttribute('type');
        if (type) return `${tag}[type="${type}"]`;
        // nth-of-type fallback
        const siblings = Array.from(el.parentElement
            ? el.parentElement.querySelectorAll(tag)
            : [el]);
        const idx = siblings.indexOf(el) + 1;
        return `${tag}:nth-of-type(${idx})`;
    }

    return Array.from(document.querySelectorAll(QUERY))
        .filter(isVisible)
        .map(el => ({
            tag: el.tagName.toLowerCase(),
            text: (el.innerText || '').trim().slice(0, 100) || null,
            aria_label: el.getAttribute('aria-label'),
            type: el.getAttribute('type'),
            placeholder: el.getAttribute('placeholder'),
            href: el.getAttribute('href'),
            role: el.getAttribute('role'),
            selector: buildSelector(el),
        }));
}
"""

# JavaScript to extract visible headings
_HEADINGS_JS = """
() => Array.from(document.querySelectorAll('h1,h2,h3,h4,h5,h6'))
    .map(h => `H${h.tagName[1]}: ${h.innerText.trim()}`)
    .filter(t => t.length > 4)
"""


async def extract_page_snapshot(page: Page) -> PageSnapshot:
    """Extract a structured snapshot of the current page.

    Args:
        page: An active Playwright Page object pointing at the target URL.

    Returns:
        A :class:`~docutrail.models.PageSnapshot` with markdown, interactables,
        headings, and raw HTML.
    """
    await page.wait_for_load_state("networkidle")

    raw_html: str = await page.content()
    title: str = await page.title()
    url: str = page.url

    # Strip noise and convert to markdown
    soup = BeautifulSoup(raw_html, "lxml")
    for selector in _NOISE_SELECTORS:
        for tag in soup.select(selector):
            tag.decompose()

    body = soup.find("body")
    cleaned_html = str(body) if body else str(soup)

    markdown = markdownify(
        cleaned_html,
        heading_style="ATX",
        bullets="-",
        code_language="",
    )

    # Collect interactable elements and headings via in-browser JS
    raw_interactables: list[dict] = await page.evaluate(_INTERACTABLES_JS)
    raw_headings: list[str] = await page.evaluate(_HEADINGS_JS)

    interactables = [InteractableElement(**item) for item in raw_interactables]

    return PageSnapshot(
        url=url,
        title=title,
        markdown=markdown,
        interactables=interactables,
        headings=raw_headings,
        raw_html=raw_html,
    )
