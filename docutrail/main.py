"""CLI entry point for docutrail using Typer."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Optional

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


# ── run ──────────────────────────────────────────────────────────────────────

@app.command()
def run(
    url: str = typer.Argument(..., help="URL of the page to document"),
    goal: str = typer.Option(..., "--goal", "-g", help="What this guide should explain"),
    provider: str = typer.Option("gemini", "--provider", "-p", help="AI provider"),
    model: Optional[str] = typer.Option(None, "--model", "-m", help="Override model"),
    screenshots: bool = typer.Option(False, "--screenshots", "-s", help="Capture screenshots"),
    docusaurus: Optional[str] = typer.Option(
        None, "--docusaurus", "-d", help="Path to Docusaurus root"
    ),
    output_only: bool = typer.Option(
        False, "--output-only", help="Print MDX to stdout instead of writing files"
    ),
    output_dir: str = typer.Option(
        "./docutrail-output", "--output-dir", help="Directory for screenshots and history"
    ),
) -> None:
    """Crawl a URL, detect steps, generate docs, and enter an interactive review loop."""
    asyncio.run(
        _run_async(
            url=url,
            goal=goal,
            provider=provider,
            model_override=model,
            screenshots=screenshots,
            docusaurus_path=docusaurus,
            output_only=output_only,
            out_dir=Path(output_dir),
        )
    )


async def _run_async(
    url: str,
    goal: str,
    provider: str,
    model_override: Optional[str],
    screenshots: bool,
    docusaurus_path: Optional[str],
    output_only: bool,
    out_dir: Path,
) -> None:
    from playwright.async_api import async_playwright

    from docutrail.core.analyzer import analyze_steps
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

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        page = await browser.new_page()

        # ── Extract ──────────────────────────────────────────────────────
        with _console.status("[cyan]Extracting DOM…[/cyan]"):
            try:
                await page.goto(url, wait_until="networkidle", timeout=30_000)
            except Exception:
                await page.goto(url, wait_until="networkidle", timeout=30_000)
            snapshot = await extract_page_snapshot(page)

        _console.print(f"[green]Extracted[/green] {snapshot.title} ({snapshot.url})")

        # ── Analyze ──────────────────────────────────────────────────────
        with _console.status(f"[cyan]Detecting steps with {provider}/{resolved_model}…[/cyan]"):
            steps = await analyze_steps(snapshot, goal, resolved_model)

        _print_steps_table(steps)

        confirmed = typer.confirm(f"Proceed with these {len(steps)} steps?", default=True)
        if not confirmed:
            _console.print("[yellow]Aborted.[/yellow]")
            return

        # ── Run flow ─────────────────────────────────────────────────────
        states = await _run_flow_with_progress(page, steps, screenshots, out_dir)

        # ── Generate MDX ─────────────────────────────────────────────────
        import uuid
        doc_id = f"guide-{uuid.uuid4().hex[:8]}"

        with _console.status("[cyan]Generating MDX…[/cyan]"):
            mdx = generate_mdx(snapshot.title, goal, doc_id, states)

        # ── Interactive review loop ───────────────────────────────────────
        final_states, final_mdx = await run_review_loop(
            states=states,
            mdx=mdx,
            doc_id=doc_id,
            goal=goal,
            snapshot=snapshot,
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
    else:
        # Write MDX to output dir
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


async def _run_flow_with_progress(page, steps, screenshots, out_dir):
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
            partial = await run_flow(page, [step], screenshots, out_dir)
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
) -> None:
    """Extract a page and print detected steps without running the full flow."""
    asyncio.run(_preview_async(url, goal, provider, model))


async def _preview_async(url, goal, provider, model_override):
    from playwright.async_api import async_playwright

    from docutrail.core.analyzer import analyze_steps
    from docutrail.core.extractor import extract_page_snapshot
    from docutrail.core.providers import get_model, validate_api_key

    validate_api_key(provider)
    resolved_model = get_model(provider, model_override)

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        page = await browser.new_page()

        with _console.status("[cyan]Extracting…[/cyan]"):
            await page.goto(url, wait_until="networkidle", timeout=30_000)
            snapshot = await extract_page_snapshot(page)

        with _console.status("[cyan]Analyzing…[/cyan]"):
            steps = await analyze_steps(snapshot, goal, resolved_model)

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
