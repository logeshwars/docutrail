"""Screenshot utilities for docutrail.

Provides full-page screenshots and element-highlighted screenshots.
All element location uses visible text — never CSS classes.
"""

from __future__ import annotations

import re

from playwright.async_api import Page


async def take_full_screenshot(page: Page, path: str) -> None:
    """Full viewport screenshot — used for wizard steps and form pages."""
    await page.screenshot(path=path, full_page=False)


async def screenshot_with_highlight(
    page: Page,
    locator_type: str,
    locator_name: str,
    path: str,
) -> None:
    """Highlight a specific visible element with a red border, then screenshot.

    Used for nav steps (sidebar links, + buttons) so docs show exactly what
    to click.  Locates the element by visible text only — never by class.

    Args:
        page: Active Playwright page.
        locator_type: Unused — kept for API symmetry (always uses text walk).
        locator_name: Exact visible text of the element to highlight.
        path: Output path for the screenshot PNG.
    """
    try:
        await page.evaluate(
            """(name) => {
                const walker = document.createTreeWalker(
                    document.body, NodeFilter.SHOW_TEXT
                );
                let el = null;
                let node;
                while (node = walker.nextNode()) {
                    if (node.textContent.trim() === name &&
                            node.parentElement.offsetParent) {
                        el = node.parentElement;
                        break;
                    }
                }
                if (!el) return;
                const rect = el.getBoundingClientRect();
                const box = document.createElement('div');
                box.id = '__docutrail_highlight__';
                box.style.cssText = `
                    position: fixed;
                    left: ${rect.left - 4}px;
                    top: ${rect.top - 4}px;
                    width: ${rect.width + 8}px;
                    height: ${rect.height + 8}px;
                    border: 3px solid #FF4444;
                    border-radius: 4px;
                    z-index: 999999;
                    pointer-events: none;
                    box-shadow: 0 0 0 2000px rgba(0,0,0,0.12);
                `;
                document.body.appendChild(box);
            }""",
            locator_name,
        )
        await page.screenshot(path=path, full_page=False)
    finally:
        await page.evaluate("""() => {
            const box = document.getElementById('__docutrail_highlight__');
            if (box) box.remove();
        }""")


def make_screenshot_filename(
    doc_id: str,
    label: str,
    step_num: int | None = None,
) -> str:
    """Generate a consistent, descriptive screenshot filename.

    Args:
        doc_id: Document identifier (e.g. ``"create-store"``).
        label: Human label of the step or element (e.g. ``"Click Create Store"``).
        step_num: Optional step number prefix.

    Returns:
        Filename string ending in ``.png``.
    """
    slug = label.lower().strip()
    slug = re.sub(r"[^a-z0-9]+", "-", slug).strip("-")[:40]
    if step_num is not None:
        return f"{doc_id}-step{step_num}-{slug}.png"
    return f"{doc_id}-{slug}.png"
