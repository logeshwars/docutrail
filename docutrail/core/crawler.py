"""Full-site crawler using Crawl4AI BFS.

Collects all page URLs and lightweight page summaries for site intelligence.
Does NOT run the agentic loop — that is done per-doc-spec in the crawl command.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional
from urllib.parse import urljoin, urlparse

from rich.console import Console
from rich.progress import BarColumn, Progress, SpinnerColumn, TextColumn

_console = Console()

# URL path fragments to skip — auth flows, destructive actions, etc.
_SKIP_PATH_FRAGMENTS = {
    "/logout", "/reset-password", "/register", "/auth/callback",
    "/oauth", "/sign-out", "/signout", "/forgot-password",
}


@dataclass
class PageSummary:
    """Lightweight summary of a crawled page for site intelligence."""
    url: str
    title: str
    visible_text: str           # first 2000 chars of body text
    headings: list[str] = field(default_factory=list)
    buttons: list[str] = field(default_factory=list)
    links: list[str] = field(default_factory=list)


def _should_skip(url: str, base_domain: str) -> bool:
    """Return True if this URL should be excluded from the crawl."""
    parsed = urlparse(url)
    # Skip external domains
    if parsed.netloc and parsed.netloc != base_domain:
        return True
    path = parsed.path.lower()
    return any(fragment in path for fragment in _SKIP_PATH_FRAGMENTS)


async def crawl_site(
    base_url: str,
    session_path: Optional[str] = None,
    max_depth: int = 3,
    max_pages: int = 100,
) -> list[PageSummary]:
    """BFS crawl of all pages under ``base_url``.

    Uses Crawl4AI for fast async crawling.  Each page is summarised with
    visible text and UI elements — no heavy DOM extraction.

    Args:
        base_url: Root URL to start crawling from.
        session_path: Path to a Playwright storage-state JSON (for auth).
        max_depth: BFS depth limit.
        max_pages: Hard cap on total pages visited.

    Returns:
        List of :class:`PageSummary` objects, one per crawled page.
    """
    try:
        from crawl4ai import AsyncWebCrawler, BrowserConfig, CrawlerRunConfig
        from crawl4ai.extraction_strategy import NoExtractionStrategy
    except ImportError:
        _console.print(
            "[red]crawl4ai not installed.[/red] Run: pip install crawl4ai"
        )
        return []

    base_parsed = urlparse(base_url)
    base_domain = base_parsed.netloc

    visited: set[str] = set()
    queue: list[tuple[str, int]] = [(base_url, 0)]
    summaries: list[PageSummary] = []

    browser_cfg = BrowserConfig(headless=True)
    if session_path:
        browser_cfg.storage_state = session_path

    async with AsyncWebCrawler(config=browser_cfg) as crawler:
        with Progress(
            SpinnerColumn(),
            TextColumn("[progress.description]{task.description}"),
            BarColumn(),
            TextColumn("{task.completed} pages"),
            console=_console,
        ) as progress:
            task = progress.add_task("Crawling…", total=max_pages)

            while queue and len(visited) < max_pages:
                url, depth = queue.pop(0)

                if url in visited or _should_skip(url, base_domain):
                    continue
                visited.add(url)

                progress.update(
                    task,
                    description=f"[cyan]{url[:60]}[/cyan]",
                    completed=len(visited),
                )

                try:
                    result = await crawler.arun(
                        url=url,
                        config=CrawlerRunConfig(
                            extraction_strategy=NoExtractionStrategy(),
                            wait_until="networkidle",
                        ),
                    )
                except Exception as exc:
                    _console.print(f"[yellow]  skip {url}: {exc}[/yellow]")
                    continue

                # Session expiry guard: redirect to login → skip
                if result.url and "/login" in result.url and url != result.url:
                    _console.print(f"[yellow]  session expired at {url} — skipping[/yellow]")
                    continue

                # Build PageSummary from crawl result
                md = result.markdown or ""
                summary = PageSummary(
                    url=url,
                    title=result.metadata.get("title", "") if result.metadata else "",
                    visible_text=md[:2000],
                    headings=[
                        line.lstrip("#").strip()
                        for line in md.splitlines()
                        if line.startswith("#")
                    ][:10],
                    buttons=[],   # populated by full extraction if needed
                    links=[
                        link.get("href", "")
                        for link in (result.links or {}).get("internal", [])
                        if link.get("href")
                    ][:20],
                )
                summaries.append(summary)

                # Enqueue linked pages at next depth
                if depth < max_depth:
                    for link in (result.links or {}).get("internal", []):
                        href = link.get("href", "")
                        if href:
                            abs_url = urljoin(base_url, href).split("#")[0]
                            if abs_url not in visited and not _should_skip(abs_url, base_domain):
                                queue.append((abs_url, depth + 1))

    _console.print(f"[green]Crawled {len(summaries)} pages[/green]")
    return summaries
