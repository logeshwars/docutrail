"""CLI entry point for docutrail using Typer."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import List, Optional

import typer
import uvicorn
from dotenv import load_dotenv
from rich.console import Console
from rich.panel import Panel
from rich.progress import BarColumn, Progress, SpinnerColumn, TextColumn
from rich.table import Table

from docutrail import __version__

load_dotenv()

app = typer.Typer(
    name="docutrail",
    help="AI-powered trail mapper — turn any web flow into Docusaurus docs.",
    add_completion=False,
)

# Sub-app for session management commands
auth_app = typer.Typer(name="auth", help="Manage browser authentication sessions.")
app.add_typer(auth_app, name="auth")

_console = Console()


# ── Banner ───────────────────────────────────────────────────────────────────

def _print_banner() -> None:
    _console.print(
        Panel(
            f"[bold cyan]docutrail[/bold cyan] [dim]v{__version__}[/dim]\n"
            "[dim]AI-powered Docusaurus documentation generator[/dim]",
            border_style="cyan",
            padding=(0, 2),
        )
    )


# ── auth save ────────────────────────────────────────────────────────────────

@auth_app.command("save")
def auth_save(
    url: str = typer.Argument(..., help="URL of the site to log in to"),
) -> None:
    """Open a browser, let you log in, then save the session for future runs.

    After running this command a headed browser opens at the given URL.
    Log in as you normally would, then come back to this terminal and press
    Enter. docutrail saves the full browser auth state (cookies, localStorage,
    sessionStorage) and reuses it automatically on the next `docutrail run`
    for the same domain.
    """
    asyncio.run(_auth_save_async(url))


async def _auth_save_async(url: str) -> None:
    from playwright.async_api import async_playwright

    from docutrail.core.auth import _domain_from_url, save_session_state

    domain = _domain_from_url(url)
    _console.print(
        Panel(
            f"[bold cyan]Opening browser for:[/bold cyan] {url}\n\n"
            "Log in to the site, then return here and press [bold]Enter[/bold].",
            border_style="cyan",
        )
    )

    async with async_playwright() as pw:
        # Headed browser so the user can interact
        browser = await pw.chromium.launch(headless=False)
        context = await browser.new_context()
        page = await context.new_page()
        await page.goto(url)

        # Wait for user to finish logging in
        await asyncio.get_event_loop().run_in_executor(None, input, "")

        state = await context.storage_state()
        await browser.close()

    saved_path = save_session_state(domain, state)
    cookie_count = len(state.get("cookies", []))
    _console.print(
        f"[green]Session saved:[/green] {saved_path}\n"
        f"[dim]{cookie_count} cookie(s) stored for '{domain}'[/dim]"
    )


# ── auth list ────────────────────────────────────────────────────────────────

@auth_app.command("list")
def auth_list() -> None:
    """Show all saved browser sessions."""
    from docutrail.core.auth import list_sessions

    sessions = list_sessions()
    if not sessions:
        _console.print("[yellow]No saved sessions found.[/yellow]")
        _console.print("[dim]Run: docutrail auth save <url>[/dim]")
        return

    table = Table(title="Saved Sessions", header_style="bold cyan", show_lines=True)
    table.add_column("Domain")
    table.add_column("Cookies", width=8)
    table.add_column("File")

    for s in sessions:
        table.add_row(s["domain"], str(s["cookies"]), s["path"])

    _console.print(table)


# ── auth remove ──────────────────────────────────────────────────────────────

@auth_app.command("remove")
def auth_remove(
    domain: str = typer.Argument(..., help="Domain to remove (e.g. app.example.com)"),
) -> None:
    """Delete a saved browser session."""
    from docutrail.core.auth import remove_session

    removed = remove_session(domain)
    if removed:
        _console.print(f"[green]Removed session:[/green] {domain}")
    else:
        _console.print(f"[yellow]No session found for:[/yellow] {domain}")


# ── run ──────────────────────────────────────────────────────────────────────

@app.command()
def run(
    url: str = typer.Argument(..., help="URL of the page to document"),
    goal: str = typer.Option(..., "--goal", "-g", help="What this guide should explain"),
    provider: str = typer.Option("gemini", "--provider", "-p", help="AI provider"),
    model: Optional[str] = typer.Option(None, "--model", "-m", help="Override model"),
    screenshots: bool = typer.Option(False, "--screenshots", "-s", help="Capture screenshots"),
    # Output
    docusaurus: Optional[str] = typer.Option(
        None, "--docusaurus", "-d", help="Path to Docusaurus root"
    ),
    save_to: Optional[str] = typer.Option(
        None, "--save-to", help="Save MDX to an exact file path (e.g. ~/docs/guide.mdx)"
    ),
    output_only: bool = typer.Option(
        False, "--output-only", help="Print MDX to stdout instead of writing files"
    ),
    output_dir: str = typer.Option(
        "./docutrail-output", "--output-dir", help="Directory for screenshots and history"
    ),
    # Auth
    session: Optional[str] = typer.Option(
        None, "--session",
        help="Domain of a saved session to load (e.g. app.example.com). "
             "Auto-detected from URL if omitted.",
    ),
    storage_state: Optional[str] = typer.Option(
        None, "--storage-state",
        help="Path to a Playwright storage-state JSON file (overrides --session).",
    ),
    header: Optional[List[str]] = typer.Option(
        None, "--header",
        help='Inject an HTTP header on every request. Format: "Key: Value". '
             "Repeat for multiple headers.",
    ),
    cookies: Optional[str] = typer.Option(
        None, "--cookies",
        help="Path to a cookies JSON file (Playwright format or plain list).",
    ),
    # Custom model
    base_url: Optional[str] = typer.Option(
        None, "--base-url",
        help="Custom API base URL for self-hosted or third-party endpoints "
             "(e.g. http://localhost:11434 for Ollama, NVIDIA NIM endpoint, etc.).",
    ),
    api_key: Optional[str] = typer.Option(
        None, "--api-key",
        help="API key for the custom endpoint. Prefer setting CUSTOM_API_KEY "
             "env var to avoid leaking keys in shell history.",
    ),
) -> None:
    """Crawl a URL, detect steps, generate docs, and enter an interactive review loop."""
    from docutrail.core.auth import parse_header_strings, resolve_storage_state

    resolved_state = resolve_storage_state(url, session, storage_state)
    parsed_headers = parse_header_strings(header or [])

    if resolved_state:
        _console.print(f"[dim]Using session:[/dim] {resolved_state}")

    # Resolve api_key: flag > env var
    import os
    resolved_api_key = api_key or os.environ.get("CUSTOM_API_KEY") or None

    asyncio.run(
        _run_async(
            url=url,
            goal=goal,
            provider=provider,
            model_override=model,
            screenshots=screenshots,
            docusaurus_path=docusaurus,
            save_to=Path(save_to).expanduser().resolve() if save_to else None,
            output_only=output_only,
            out_dir=Path(output_dir),
            storage_state=resolved_state,
            extra_headers=parsed_headers or None,
            cookies_path=cookies,
            api_base_url=base_url,
            custom_api_key=resolved_api_key,
        )
    )


async def _run_async(
    url: str,
    goal: str,
    provider: str,
    model_override: Optional[str],
    screenshots: bool,
    docusaurus_path: Optional[str],
    save_to: Optional[Path],
    output_only: bool,
    out_dir: Path,
    storage_state: Optional[str] = None,
    extra_headers: Optional[dict] = None,
    cookies_path: Optional[str] = None,
    api_base_url: Optional[str] = None,
    custom_api_key: Optional[str] = None,
) -> None:
    from playwright.async_api import async_playwright

    from docutrail.core.analyzer import analyze_steps
    from docutrail.core.auth import build_browser_context
    from docutrail.core.docusaurus_writer import write_to_docusaurus
    from docutrail.core.extractor import extract_page_snapshot
    from docutrail.core.flow_runner import run_flow
    from docutrail.core.mdx_generator import generate_mdx
    from docutrail.core.patch_engine import save_revision
    from docutrail.core.providers import get_model, validate_api_key
    from docutrail.core.review_loop import run_review_loop

    _print_banner()
    validate_api_key(provider)
    resolved_model = get_model(provider, model_override)
    out_dir.mkdir(parents=True, exist_ok=True)

    # ── Validate goal ─────────────────────────────────────────────────────
    from docutrail.core.analyzer import validate_goal

    with _console.status("[cyan]Validating goal…[/cyan]"):
        goal_result = await validate_goal(
            goal, resolved_model,
            api_base=api_base_url,
            api_key=custom_api_key,
        )

    if not goal_result.valid:
        _console.print(f"[red]Invalid goal:[/red] {goal_result.reason}")
        if goal_result.suggestion:
            _console.print(f"[yellow]Suggestion:[/yellow] {goal_result.suggestion}")
        return

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        context = await build_browser_context(
            browser,
            storage_state=storage_state,
            extra_headers=extra_headers,
            cookies_path=cookies_path,
        )
        page = await context.new_page()

        # ── Extract ──────────────────────────────────────────────────────
        with _console.status("[cyan]Extracting DOM…[/cyan]"):
            try:
                await page.goto(url, wait_until="networkidle", timeout=30_000)
            except Exception:
                await page.goto(url, wait_until="networkidle", timeout=30_000)
            snapshot = await extract_page_snapshot(page)

        _console.print(f"[green]Extracted[/green] {snapshot.title} ({snapshot.url})")

        # ── Phase 1: Explore the full flow ───────────────────────────────
        # LLM agent navigates the app end-to-end, capturing every page state.
        # It opens forms, walks wizards, fills required fields with placeholders.
        # No steps are guessed yet — just raw exploration data.
        from docutrail.core.explorer import explore_flow, synthesise_steps

        _console.print(f"[cyan]Exploring flow with {provider}/{resolved_model}…[/cyan]")
        with _console.status("[cyan]Exploring… (LLM navigating the app)[/cyan]"):
            exploration = await explore_flow(
                page=page,
                goal=goal,
                start_url=url,
                model=resolved_model,
                api_base=api_base_url,
                api_key=custom_api_key,
            )

        _console.print(
            f"[green]Explored[/green] {len(exploration.pages)} pages"
            + (" — flow completed" if exploration.completed else " — partial exploration")
        )

        # ── Phase 2: Synthesise steps from full exploration context ───────
        # LLM now has seen every page. It generates accurate steps grounded
        # in real field names, wizard stage labels, and button text.
        with _console.status("[cyan]Synthesising steps from exploration…[/cyan]"):
            steps = await synthesise_steps(
                result=exploration,
                model=resolved_model,
                api_base=api_base_url,
                api_key=custom_api_key,
            )

        _print_steps_table(steps)

        confirmed = typer.confirm(f"Proceed with these {len(steps)} steps?", default=True)
        if not confirmed:
            _console.print("[yellow]Aborted.[/yellow]")
            return

        # ── Phase 3: Execute steps for screenshots / verification ─────────
        # Re-navigate to start URL because exploration left the browser at
        # an unknown state (wizard partially filled, form open, etc.)
        with _console.status("[cyan]Reloading start URL for clean execution…[/cyan]"):
            try:
                await page.goto(url, wait_until="networkidle", timeout=30_000)
            except Exception:
                await page.goto(url, wait_until="networkidle", timeout=30_000)

        states = await _run_flow_with_progress(
            page, steps, screenshots, out_dir,
            model=resolved_model, api_base=api_base_url, api_key=custom_api_key, goal=goal,
        )

        # ── Generate MDX ─────────────────────────────────────────────────
        import uuid
        from docutrail.core.analyzer import generate_doc_with_llm

        doc_id = f"guide-{uuid.uuid4().hex[:8]}"
        # Use first exploration page as the canonical snapshot for title/context
        page_title = exploration.pages[0].snapshot.title if exploration.pages else snapshot.title
        page_snapshot = exploration.pages[0].snapshot if exploration.pages else snapshot

        with _console.status("[cyan]Generating MDX with AI…[/cyan]"):
            mdx = await generate_doc_with_llm(
                page_title, goal, states, resolved_model,
                api_base=api_base_url, api_key=custom_api_key,
            )
            if mdx is None:
                _console.print("[yellow]LLM doc generation failed, using template.[/yellow]")
                mdx = generate_mdx(page_title, goal, doc_id, states)

        # ── Interactive review loop ───────────────────────────────────────
        final_states, final_mdx = await run_review_loop(
            states=states,
            mdx=mdx,
            doc_id=doc_id,
            goal=goal,
            snapshot=page_snapshot,
            model=resolved_model,
            take_screenshots=screenshots,
            output_dir=out_dir,
            page=page,
        )

        await browser.close()

    if not final_states:
        _console.print("[yellow]Discarded. No output written.[/yellow]")
        return

    # ── Output ───────────────────────────────────────────────────────────
    if output_only:
        _console.print(final_mdx)
        return

    if docusaurus_path:
        screenshot_paths = [s.screenshot_path for s in final_states if s.screenshot_path]
        try:
            result = write_to_docusaurus(
                root=Path(docusaurus_path),
                doc_id=doc_id,
                mdx=final_mdx,
                screenshot_paths=screenshot_paths,
            )
            _console.print(f"[green]Written:[/green] {result['mdx_path']}")
            if result["copied_screenshots"]:
                _console.print(f"[green]Screenshots:[/green] {result['copied_screenshots']}")
            if result["sidebar_updated"]:
                _console.print("[green]sidebars.js updated[/green]")
        except FileNotFoundError as exc:
            _console.print(f"[red]Docusaurus write failed:[/red] {exc}")

    if save_to:
        save_to.parent.mkdir(parents=True, exist_ok=True)
        save_to.write_text(final_mdx, encoding="utf-8")
        _console.print(f"[green]Saved:[/green] {save_to}")

    if not docusaurus_path and not save_to:
        # Default fallback — write to the output dir
        mdx_path = out_dir / f"{doc_id}.mdx"
        mdx_path.write_text(final_mdx, encoding="utf-8")
        _console.print(f"[green]MDX written:[/green] {mdx_path}")

    # ── Save revision history ─────────────────────────────────────────────
    save_revision(
        doc_id=doc_id,
        output_dir=out_dir,
        feedback_type="initial",
        changes_summary="Initial documentation generated",
        affected_steps=[s.step.step_number for s in final_states],
        url=url,
        goal=goal,
        provider=provider,
    )
    _console.print("[green]Revision history saved.[/green]")


async def _run_flow_with_progress(
    page, steps, screenshots, out_dir,
    *, model=None, api_base=None, api_key=None, goal="",
):
    from docutrail.core.flow_runner import run_flow

    states = []
    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        TextColumn("{task.completed}/{task.total}"),
        console=_console,
    ) as progress:
        task = progress.add_task("Executing steps…", total=len(steps))
        for i, step in enumerate(steps, start=1):
            progress.update(task, description=f"Step {i}: {step.title}", completed=i - 1)
            partial = await run_flow(
                page, [step], screenshots, out_dir,
                model=model, api_base=api_base, api_key=api_key, goal=goal,
            )
            states.extend(partial)
            progress.update(task, completed=i)

    return states


def _print_steps_table(steps) -> None:
    table = Table(title="Detected Steps", header_style="bold cyan", show_lines=True)
    table.add_column("#", width=4)
    table.add_column("Title", min_width=20)
    table.add_column("Action Type", width=12)
    table.add_column("Action")

    for step in steps:
        table.add_row(
            str(step.step_number),
            step.title,
            step.action_type,
            step.action,
        )

    _console.print(table)


# ── preview ──────────────────────────────────────────────────────────────────

@app.command()
def preview(
    url: str = typer.Argument(..., help="URL to extract and analyze"),
    goal: str = typer.Option(..., "--goal", "-g", help="Documentation goal"),
    provider: str = typer.Option("gemini", "--provider", "-p"),
    model: Optional[str] = typer.Option(None, "--model", "-m"),
    # Auth
    session: Optional[str] = typer.Option(None, "--session", help="Saved session domain"),
    storage_state: Optional[str] = typer.Option(None, "--storage-state"),
    header: Optional[List[str]] = typer.Option(None, "--header"),
    cookies: Optional[str] = typer.Option(None, "--cookies"),
    # Custom model
    base_url: Optional[str] = typer.Option(None, "--base-url", help="Custom API base URL"),
    api_key: Optional[str] = typer.Option(None, "--api-key", help="Custom API key"),
) -> None:
    """Extract a page and print detected steps without running the full flow."""
    import os
    from docutrail.core.auth import parse_header_strings, resolve_storage_state

    resolved_state = resolve_storage_state(url, session, storage_state)
    parsed_headers = parse_header_strings(header or [])
    resolved_api_key = api_key or os.environ.get("CUSTOM_API_KEY") or None
    asyncio.run(
        _preview_async(
            url, goal, provider, model,
            storage_state=resolved_state,
            extra_headers=parsed_headers or None,
            cookies_path=cookies,
            api_base_url=base_url,
            custom_api_key=resolved_api_key,
        )
    )


async def _preview_async(
    url, goal, provider, model_override,
    storage_state=None, extra_headers=None, cookies_path=None,
    api_base_url=None, custom_api_key=None,
):
    from playwright.async_api import async_playwright

    from docutrail.core.analyzer import analyze_steps
    from docutrail.core.auth import build_browser_context
    from docutrail.core.extractor import extract_page_snapshot
    from docutrail.core.providers import get_model, validate_api_key

    validate_api_key(provider)
    resolved_model = get_model(provider, model_override)

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        context = await build_browser_context(
            browser,
            storage_state=storage_state,
            extra_headers=extra_headers,
            cookies_path=cookies_path,
        )
        page = await context.new_page()

        with _console.status("[cyan]Extracting…[/cyan]"):
            await page.goto(url, wait_until="networkidle", timeout=30_000)
            snapshot = await extract_page_snapshot(page)

        with _console.status("[cyan]Analyzing…[/cyan]"):
            steps = await analyze_steps(
                snapshot, goal, resolved_model,
                api_base=api_base_url,
                api_key=custom_api_key,
            )

        await browser.close()

    _print_steps_table(steps)


# ── history ──────────────────────────────────────────────────────────────────

@app.command()
def history(
    doc_id: str = typer.Argument(..., help="Document ID"),
    output_dir: str = typer.Option("./docutrail-output", "--output-dir"),
) -> None:
    """Show the revision history table for a document."""
    from docutrail.core.patch_engine import show_revision_history

    show_revision_history(doc_id, Path(output_dir))


# ── serve ─────────────────────────────────────────────────────────────────────

@app.command()
def serve(
    host: str = typer.Option("0.0.0.0", "--host"),
    port: int = typer.Option(8000, "--port"),
) -> None:
    """Start the docutrail REST API server."""
    _console.print(
        Panel(
            f"[bold cyan]docutrail API[/bold cyan] running at "
            f"[link]http://localhost:{port}[/link]\n"
            f"[dim]Docs: http://localhost:{port}/docs[/dim]",
            border_style="cyan",
        )
    )
    uvicorn.run(
        "docutrail.api.server:app",
        host=host,
        port=port,
        reload=False,
    )


# ── version ───────────────────────────────────────────────────────────────────

@app.command()
def version() -> None:
    """Print the docutrail version."""
    _console.print(f"docutrail v{__version__}")


if __name__ == "__main__":
    app()
