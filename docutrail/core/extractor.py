"""Playwright-based DOM extractor.

Provides two extraction modes:
- ``extract_page_as_text`` — visible text + ARIA only, no class selectors.
  Used by the agentic loop — the LLM reads this like a human reads a page.
- ``extract_page_snapshot`` — full snapshot with markdown + interactables.
  Used by MDX generation and legacy flow.
"""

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


_VISIBLE_TEXT_JS = """() => {
    const result = {};

    result.visible_text = document.body.innerText.slice(0, 6000);

    result.buttons = [...document.querySelectorAll('button,[role="button"]')]
        .filter(el => el.offsetParent)
        .map(el => ({
            text: el.innerText.trim(),
            aria_label: el.getAttribute('aria-label') || '',
            disabled: el.disabled || false,
        }))
        .filter(b => b.text || b.aria_label);

    result.links = [...document.querySelectorAll('a')]
        .filter(el => el.offsetParent && el.innerText.trim())
        .map(el => ({
            text: el.innerText.trim(),
            href: el.href,
        })).slice(0, 40);

    result.form_fields = [...document.querySelectorAll('label')]
        .filter(el => el.offsetParent)
        .map(el => {
            const input = el.control ||
                (el.htmlFor ? document.getElementById(el.htmlFor) : null);
            return {
                label_text: el.innerText.trim(),
                input_type: input?.type || input?.tagName?.toLowerCase() || 'unknown',
                placeholder: input?.placeholder || '',
                required: input?.required || false,
                options: input?.tagName === 'SELECT'
                    ? [...input.options].map(o => o.text).filter(Boolean)
                    : [],
                aria_describedby: input?.getAttribute('aria-describedby')
                    ? (document.getElementById(
                          input.getAttribute('aria-describedby')
                       )?.innerText?.trim() || '')
                    : '',
            };
        }).filter(f => f.label_text);

    result.headings = [...document.querySelectorAll('h1,h2,h3,h4')]
        .filter(el => el.offsetParent)
        .map(el => ({ level: el.tagName, text: el.innerText.trim() }));

    result.aria_landmarks = [...document.querySelectorAll('[role]')]
        .filter(el => el.offsetParent)
        .map(el => ({
            role: el.getAttribute('role'),
            label: el.getAttribute('aria-label') ||
                   el.innerText?.trim()?.slice(0, 80),
        }))
        .filter(l => l.role);

    result.alerts = [...document.querySelectorAll('[role="alert"],[role="status"]')]
        .filter(el => el.offsetParent && el.innerText.trim())
        .map(el => el.innerText.trim());

    return result;
}"""


async def extract_page_as_text(page: Page) -> dict:
    """Extract everything the user can visually see — no class selectors.

    Uses visible text, ARIA roles, labels, and placeholders only.
    Output is sent directly to the LLM so it can 'read' the page as a human would.

    Args:
        page: Active Playwright page.

    Returns:
        Dict with keys: visible_text, buttons, links, form_fields, headings,
        aria_landmarks, alerts.
    """
    await page.wait_for_load_state("networkidle")
    return await page.evaluate(_VISIBLE_TEXT_JS)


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
