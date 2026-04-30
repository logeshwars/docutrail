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

    from docutrail.core.auth import build_browser_context
    from docutrail.core.docusaurus_writer import write_to_docusaurus
    from docutrail.core.providers import get_model, validate_api_key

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

        # ── Load start URL ────────────────────────────────────────────────
        try:
            await page.goto(url, wait_until="networkidle", timeout=30_000)
        except Exception:
            await page.goto(url, wait_until="networkidle", timeout=30_000)

        page_title: str = await page.title()
        _console.print(f"[green]Loaded[/green] {page_title} ({url})")

        # ── Phase 1: Agentic loop — LLM drives the browser end-to-end ────
        # The LLM reads every page as visible text, decides each action,
        # screenshots every state, and stops when the full flow is complete.
        import uuid
        from docutrail.core.flow_runner import run_agentic_loop

        doc_id = f"guide-{uuid.uuid4().hex[:8]}"
        _console.print(f"\n[bold cyan]Starting agentic loop ({provider}/{resolved_model})…[/bold cyan]")

        step_results = await run_agentic_loop(
            page=page,
            goal=goal,
            doc_id=doc_id,
            model=resolved_model,
            output_dir=str(out_dir),
            max_iterations=20,
            api_base=api_base_url,
            api_key=custom_api_key,
        )

        # Print loop summary table
        _print_loop_summary(step_results)

        confirmed = typer.confirm(f"\nGenerate MDX from these {len(step_results)} steps?", default=True)
        if not confirmed:
            _console.print("[yellow]Aborted.[/yellow]")
            await browser.close()
            return

        # ── Phase 2: Generate MDX from StepResults ────────────────────────
        from docutrail.core.mdx_generator import generate_mdx_from_steps

        with _console.status("[cyan]Generating MDX with AI…[/cyan]"):
            mdx = await generate_mdx_from_steps(
                title=page_title,
                goal=goal,
                doc_id=doc_id,
                step_results=step_results,
                model=resolved_model,
                url=url,
                api_base=api_base_url,
                api_key=custom_api_key,
            )

        # ── Phase 3: Write output ─────────────────────────────────────────
        final_mdx = mdx
        await browser.close()

    if not step_results:
        _console.print("[yellow]No steps captured. No output written.[/yellow]")
        return

    # ── Output ───────────────────────────────────────────────────────────
    if output_only:
        _console.print(final_mdx)
        return

    if docusaurus_path:
        screenshot_paths = [sr.screenshot_path for sr in step_results if sr.screenshot_path]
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


def _print_loop_summary(step_results) -> None:
    """Print a Rich table summarising the agentic loop iterations."""
    table = Table(title="Agentic Loop Summary", header_style="bold cyan", show_lines=True)
    table.add_column("#", width=4)
    table.add_column("Page Description", min_width=30)
    table.add_column("Wizard Step", width=20)
    table.add_column("Action", min_width=20)
    table.add_column("Done", width=6)

    for sr in step_results:
        wizard_step = ""
        if sr.wizard_state.is_wizard and sr.wizard_state.step_title:
            wizard_step = (
                f"{sr.wizard_state.current_step}/{sr.wizard_state.total_steps} "
                f"— {sr.wizard_state.step_title}"
            )
        action_desc = sr.action_taken.description if sr.action_taken else "—"
        done_str = "[green]✓[/green]" if sr.is_done else ""
        table.add_row(
            str(sr.iteration),
            sr.page_description[:60],
            wizard_step or "—",
            action_desc[:40],
            done_str,
        )

    _console.print(table)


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


# ── crawl ────────────────────────────────────────────────────────────────────

@app.command()
def crawl(
    url: str = typer.Argument(..., help="Base URL of the site to fully document"),
    provider: str = typer.Option("gemini", "--provider", "-p", help="AI provider"),
    model: Optional[str] = typer.Option(None, "--model", "-m", help="Override model"),
    max_depth: int = typer.Option(3, "--max-depth", help="BFS depth limit"),
    max_pages: int = typer.Option(100, "--max-pages", help="Hard page cap for crawl"),
    docusaurus: Optional[str] = typer.Option(
        None, "--docusaurus", "-d", help="Path to Docusaurus root"
    ),
    output_dir: str = typer.Option(
        "./docutrail-output", "--output-dir", help="Directory for screenshots and MDX"
    ),
    # Auth
    session: Optional[str] = typer.Option(None, "--session"),
    storage_state: Optional[str] = typer.Option(None, "--storage-state"),
    header: Optional[List[str]] = typer.Option(None, "--header"),
    cookies: Optional[str] = typer.Option(None, "--cookies"),
    # Custom model
    base_url: Optional[str] = typer.Option(None, "--base-url"),
    api_key: Optional[str] = typer.Option(None, "--api-key"),
) -> None:
    """Full-site documentation mode: crawl every page, plan docs, generate MDX for each flow."""
    import os
    from docutrail.core.auth import parse_header_strings, resolve_storage_state

    resolved_state = resolve_storage_state(url, session, storage_state)
    parsed_headers = parse_header_strings(header or [])
    resolved_api_key = api_key or os.environ.get("CUSTOM_API_KEY") or None

    asyncio.run(
        _crawl_async(
            url=url,
            provider=provider,
            model_override=model,
            max_depth=max_depth,
            max_pages=max_pages,
            docusaurus_path=docusaurus,
            out_dir=Path(output_dir),
            storage_state=resolved_state,
            extra_headers=parsed_headers or None,
            cookies_path=cookies,
            api_base_url=base_url,
            custom_api_key=resolved_api_key,
        )
    )


async def _crawl_async(
    url: str,
    provider: str,
    model_override: Optional[str],
    max_depth: int,
    max_pages: int,
    docusaurus_path: Optional[str],
    out_dir: Path,
    storage_state: Optional[str] = None,
    extra_headers: Optional[dict] = None,
    cookies_path: Optional[str] = None,
    api_base_url: Optional[str] = None,
    custom_api_key: Optional[str] = None,
) -> None:
    from playwright.async_api import async_playwright

    from docutrail.core.auth import build_browser_context
    from docutrail.core.crawler import crawl_site
    from docutrail.core.docusaurus_writer import write_sidebars, write_to_docusaurus
    from docutrail.core.flow_runner import run_agentic_loop
    from docutrail.core.mdx_generator import generate_mdx_from_steps
    from docutrail.core.providers import get_model, validate_api_key
    from docutrail.core.site_intelligence import build_site_map

    _print_banner()
    validate_api_key(provider)
    resolved_model = get_model(provider, model_override)
    out_dir.mkdir(parents=True, exist_ok=True)

    # ── Phase 1: Crawl all pages ──────────────────────────────────────────
    _console.print(f"\n[bold cyan]Phase 1: Crawling {url}…[/bold cyan]")
    pages = await crawl_site(
        base_url=url,
        session_path=storage_state,
        max_depth=max_depth,
        max_pages=max_pages,
    )
    if not pages:
        _console.print("[red]No pages crawled. Exiting.[/red]")
        return
    _console.print(f"[green]Crawled {len(pages)} pages.[/green]")

    # ── Phase 2: Site intelligence → SiteMap + DocPlan ────────────────────
    _console.print("\n[bold cyan]Phase 2: Analysing site structure…[/bold cyan]")
    with _console.status("[cyan]Building site map…[/cyan]"):
        site_map = await build_site_map(
            pages=pages,
            model=resolved_model,
            api_base=api_base_url,
            api_key=custom_api_key,
        )

    import json as _json
    _console.print("\n[bold]Site Map:[/bold]")
    _console.print_json(_json.dumps({
        "feature_groups": site_map.feature_groups,
        "nav_structure": site_map.nav_structure,
        "doc_plan_count": len(site_map.doc_plan),
        "docs": [{"id": d.doc_id, "title": d.title, "goal": d.goal} for d in site_map.doc_plan],
    }, indent=2))

    confirmed = typer.confirm(
        f"\nProceed with generating {len(site_map.doc_plan)} docs?", default=True
    )
    if not confirmed:
        _console.print("[yellow]Aborted.[/yellow]")
        return

    # ── Phase 3: Generate MDX per DocSpec ─────────────────────────────────
    _console.print("\n[bold cyan]Phase 3: Generating documentation…[/bold cyan]")

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        context = await build_browser_context(
            browser,
            storage_state=storage_state,
            extra_headers=extra_headers,
            cookies_path=cookies_path,
        )

        for idx, doc_spec in enumerate(site_map.doc_plan, start=1):
            _console.print(
                f"\n[bold cyan][{idx}/{len(site_map.doc_plan)}] {doc_spec.title}[/bold cyan]"
            )

            doc_out_dir = out_dir / doc_spec.doc_id
            doc_out_dir.mkdir(parents=True, exist_ok=True)

            entry = doc_spec.entry_url or url
            page = await context.new_page()

            try:
                await page.goto(entry, wait_until="networkidle", timeout=30_000)
            except Exception as exc:
                _console.print(f"[yellow]  Could not load {entry}: {exc}[/yellow]")
                await page.close()
                continue

            step_results = await run_agentic_loop(
                page=page,
                goal=doc_spec.goal or doc_spec.title,
                doc_id=doc_spec.doc_id,
                model=resolved_model,
                output_dir=str(doc_out_dir),
                max_iterations=20,
                api_base=api_base_url,
                api_key=custom_api_key,
            )
            await page.close()

            _print_loop_summary(step_results)

            if not step_results:
                _console.print("[yellow]  No steps — skipping MDX generation.[/yellow]")
                continue

            with _console.status("[cyan]  Generating MDX…[/cyan]"):
                mdx = await generate_mdx_from_steps(
                    title=doc_spec.title,
                    goal=doc_spec.goal or doc_spec.title,
                    doc_id=doc_spec.doc_id,
                    step_results=step_results,
                    model=resolved_model,
                    url=entry,
                    after_creation_links=doc_spec.after_creation_links,
                    related_docs=doc_spec.related_docs,
                    sidebar_position=idx,
                    api_base=api_base_url,
                    api_key=custom_api_key,
                )

            if docusaurus_path:
                screenshot_paths = [sr.screenshot_path for sr in step_results if sr.screenshot_path]
                try:
                    result = write_to_docusaurus(
                        root=Path(docusaurus_path),
                        doc_id=doc_spec.doc_id,
                        mdx=mdx,
                        screenshot_paths=screenshot_paths,
                    )
                    _console.print(f"  [green]Written:[/green] {result['mdx_path']}")
                except FileNotFoundError as exc:
                    _console.print(f"  [red]Docusaurus write failed:[/red] {exc}")
            else:
                mdx_path = doc_out_dir / f"{doc_spec.doc_id}.mdx"
                mdx_path.write_text(mdx, encoding="utf-8")
                _console.print(f"  [green]MDX written:[/green] {mdx_path}")

        await browser.close()

    # ── Phase 4: Write sidebars.js ────────────────────────────────────────
    if docusaurus_path:
        _console.print("\n[bold cyan]Phase 4: Updating sidebars.js…[/bold cyan]")
        write_sidebars(docusaurus_path, site_map)

    _console.print(f"\n[bold green]Done! {len(site_map.doc_plan)} docs generated.[/bold green]")


# ── module ───────────────────────────────────────────────────────────────────

@app.command()
def module(
    url: str = typer.Argument(..., help="Base URL of the site"),
    module_name: str = typer.Option(
        ..., "--module", "-M", help="Module name (e.g. 'Document Stores')"
    ),
    provider: str = typer.Option("gemini", "--provider", "-p", help="AI provider"),
    model: Optional[str] = typer.Option(None, "--model", "-m", help="Override model"),
    max_depth: int = typer.Option(3, "--max-depth", help="BFS depth limit"),
    max_pages: int = typer.Option(50, "--max-pages", help="Page cap for module crawl"),
    output_dir: str = typer.Option(
        "./docutrail-output", "--output-dir", help="Root output directory"
    ),
    # Auth
    session: Optional[str] = typer.Option(None, "--session"),
    storage_state: Optional[str] = typer.Option(None, "--storage-state"),
    header: Optional[List[str]] = typer.Option(None, "--header"),
    cookies: Optional[str] = typer.Option(None, "--cookies"),
    # Custom model
    base_url: Optional[str] = typer.Option(None, "--base-url"),
    api_key: Optional[str] = typer.Option(None, "--api-key"),
) -> None:
    """Generate a complete doc set for a single feature module: overview + how-to guides + references."""
    import os
    from docutrail.core.auth import parse_header_strings, resolve_storage_state

    resolved_state = resolve_storage_state(url, session, storage_state)
    parsed_headers = parse_header_strings(header or [])
    resolved_api_key = api_key or os.environ.get("CUSTOM_API_KEY") or None

    asyncio.run(
        _module_async(
            url=url,
            module_name=module_name,
            provider=provider,
            model_override=model,
            max_depth=max_depth,
            max_pages=max_pages,
            out_dir=Path(output_dir),
            storage_state=resolved_state,
            extra_headers=parsed_headers or None,
            cookies_path=cookies,
            api_base_url=base_url,
            custom_api_key=resolved_api_key,
        )
    )


async def _module_async(
    url: str,
    module_name: str,
    provider: str,
    model_override: Optional[str],
    max_depth: int,
    max_pages: int,
    out_dir: Path,
    storage_state: Optional[str] = None,
    extra_headers: Optional[dict] = None,
    cookies_path: Optional[str] = None,
    api_base_url: Optional[str] = None,
    custom_api_key: Optional[str] = None,
) -> None:
    import json as _json

    from playwright.async_api import async_playwright

    from docutrail.core.auth import build_browser_context
    from docutrail.core.crawler import crawl_site
    from docutrail.core.flow_runner import run_agentic_loop
    from docutrail.core.mdx_generator import generate_mdx_from_steps, generate_overview_mdx
    from docutrail.core.module_planner import plan_module
    from docutrail.core.providers import get_model, validate_api_key

    _print_banner()
    validate_api_key(provider)
    resolved_model = get_model(provider, model_override)

    # ── Phase 1: Crawl pages ──────────────────────────────────────────────
    _console.print(f"\n[bold cyan]Phase 1: Crawling {url} for module '{module_name}'…[/bold cyan]")
    pages = await crawl_site(
        base_url=url,
        session_path=storage_state,
        max_depth=max_depth,
        max_pages=max_pages,
    )
    if not pages:
        _console.print("[red]No pages crawled. Exiting.[/red]")
        return
    _console.print(f"[green]Crawled {len(pages)} pages.[/green]")

    # ── Phase 2: Plan module docs ─────────────────────────────────────────
    _console.print(f"\n[bold cyan]Phase 2: Planning docs for '{module_name}'…[/bold cyan]")
    with _console.status("[cyan]Building module plan…[/cyan]"):
        module_plan = await plan_module(
            module_name=module_name,
            pages=pages,
            model=resolved_model,
            api_base=api_base_url,
            api_key=custom_api_key,
        )

    _console.print(f"\n[bold]Module:[/bold] {module_plan.module_name}")
    _console.print(f"[bold]Folder:[/bold] {module_plan.module_slug}/")
    _console.print(f"[bold]Docs to generate:[/bold]")
    for d in module_plan.docs:
        _console.print(f"  {d.order}. [{d.doc_type}] {d.title}")

    confirmed = typer.confirm(
        f"\nGenerate {len(module_plan.docs)} docs for '{module_plan.module_name}'?",
        default=True,
    )
    if not confirmed:
        _console.print("[yellow]Aborted.[/yellow]")
        return

    # ── Create module folder ──────────────────────────────────────────────
    module_dir = out_dir / module_plan.module_slug
    images_dir = module_dir / "images"
    module_dir.mkdir(parents=True, exist_ok=True)
    images_dir.mkdir(parents=True, exist_ok=True)

    # Write _category_.json for Docusaurus sidebar
    category_json = {
        "label": module_plan.module_name,
        "position": 1,
        "link": {"type": "generated-index", "description": module_plan.description},
    }
    (module_dir / "_category_.json").write_text(
        _json.dumps(category_json, indent=2), encoding="utf-8"
    )
    _console.print(f"[green]Created:[/green] {module_dir}/_category_.json")

    # ── Phase 3: Generate each doc sequentially ───────────────────────────
    _console.print(f"\n[bold cyan]Phase 3: Generating documentation…[/bold cyan]")

    for idx, doc_spec in enumerate(module_plan.docs, start=1):
        _console.print(
            f"\n[bold cyan][{idx}/{len(module_plan.docs)}] "
            f"[{doc_spec.doc_type}] {doc_spec.title}[/bold cyan]"
        )

        # ── Overview: generated from page summaries, no browser ───────
        if doc_spec.doc_type == "overview":
            with _console.status("[cyan]Generating overview…[/cyan]"):
                mdx = await generate_overview_mdx(
                    module_plan=module_plan,
                    pages=pages,
                    model=resolved_model,
                    api_base=api_base_url,
                    api_key=custom_api_key,
                )
            mdx_path = module_dir / f"{doc_spec.doc_id}.mdx"
            mdx_path.write_text(mdx, encoding="utf-8")
            _console.print(f"  [green]Written:[/green] {mdx_path}")
            continue

        # ── How-to / Reference: browser automation ────────────────────
        entry = doc_spec.entry_url or url

        async with async_playwright() as pw:
            browser = await pw.chromium.launch(headless=True)
            context = await build_browser_context(
                browser,
                storage_state=storage_state,
                extra_headers=extra_headers,
                cookies_path=cookies_path,
            )
            page = await context.new_page()

            try:
                await page.goto(entry, wait_until="networkidle", timeout=30_000)
            except Exception as exc:
                _console.print(f"  [yellow]Could not load {entry}: {exc}[/yellow]")
                await browser.close()
                continue

            step_results = await run_agentic_loop(
                page=page,
                goal=doc_spec.goal or doc_spec.title,
                doc_id=doc_spec.doc_id,
                model=resolved_model,
                output_dir=str(images_dir),
                max_iterations=20,
                api_base=api_base_url,
                api_key=custom_api_key,
            )
            await browser.close()

        _print_loop_summary(step_results)

        if not step_results:
            _console.print("  [yellow]No steps — skipping MDX generation.[/yellow]")
            continue

        with _console.status("[cyan]Generating MDX…[/cyan]"):
            mdx = await generate_mdx_from_steps(
                title=doc_spec.title,
                goal=doc_spec.goal or doc_spec.title,
                doc_id=doc_spec.doc_id,
                step_results=step_results,
                model=resolved_model,
                url=entry,
                screenshot_base_path="./images",
                after_creation_links=doc_spec.after_creation_links,
                related_docs=doc_spec.related_docs,
                sidebar_position=idx,
                api_base=api_base_url,
                api_key=custom_api_key,
            )

        mdx_path = module_dir / f"{doc_spec.doc_id}.mdx"
        mdx_path.write_text(mdx, encoding="utf-8")
        _console.print(f"  [green]Written:[/green] {mdx_path}")

    # ── Summary ───────────────────────────────────────────────────────────
    _console.print(f"\n[bold green]Done! Module '{module_plan.module_name}' documentation complete.[/bold green]")
    _console.print(f"[dim]Output: {module_dir}/[/dim]")

    # Print folder structure
    _console.print("\n[bold]Output structure:[/bold]")
    _console.print(f"  {module_plan.module_slug}/")
    _console.print(f"    _category_.json")
    for d in module_plan.docs:
        _console.print(f"    {d.doc_id}.mdx")
    _console.print(f"    images/")
    _console.print(f"      *.png")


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
