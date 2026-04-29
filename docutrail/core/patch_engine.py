"""Revision history tracker — saves and displays doc patch records."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from rich.console import Console
from rich.table import Table

from docutrail.models import DocRevision, RevisionHistory

_console = Console()


def _history_path(doc_id: str, output_dir: Path) -> Path:
    return output_dir / f"docutrail-{doc_id}-history.json"


def _load_raw(doc_id: str, output_dir: Path) -> dict:
    path = _history_path(doc_id, output_dir)
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return {}


def save_revision(
    doc_id: str,
    output_dir: Path,
    feedback_type: str,
    changes_summary: str,
    affected_steps: list[int],
    *,
    url: str = "",
    goal: str = "",
    provider: str = "",
) -> RevisionHistory:
    """Append a revision record to the doc's history file.

    Args:
        doc_id: Document identifier.
        output_dir: Directory where the history JSON is stored.
        feedback_type: Category of the change (mirrors CLI menu choice).
        changes_summary: Human-readable description of what changed.
        affected_steps: 1-based step numbers that were modified.
        url: Original page URL (used only when creating the history file).
        goal: Documentation goal (used only when creating the history file).
        provider: AI provider name (used only when creating the history file).

    Returns:
        Updated :class:`~docutrail.models.RevisionHistory`.
    """
    output_dir.mkdir(parents=True, exist_ok=True)
    raw = _load_raw(doc_id, output_dir)

    existing_revisions = [DocRevision(**r) for r in raw.get("revisions", [])]
    next_version = (existing_revisions[-1].version + 1) if existing_revisions else 1

    new_revision = DocRevision(
        version=next_version,
        timestamp=datetime.now(tz=timezone.utc).isoformat(),
        feedback_type=feedback_type,
        changes_summary=changes_summary,
        affected_steps=affected_steps,
    )

    history = RevisionHistory(
        doc_id=doc_id,
        url=raw.get("url", url),
        goal=raw.get("goal", goal),
        provider=raw.get("provider", provider),
        revisions=[*existing_revisions, new_revision],
    )

    path = _history_path(doc_id, output_dir)
    path.write_text(history.model_dump_json(indent=2), encoding="utf-8")
    return history


def load_revision_history(doc_id: str, output_dir: Path) -> RevisionHistory | None:
    """Load the revision history for a document.

    Args:
        doc_id: Document identifier.
        output_dir: Directory containing the history JSON.

    Returns:
        :class:`~docutrail.models.RevisionHistory` or ``None`` if not found.
    """
    raw = _load_raw(doc_id, output_dir)
    if not raw:
        return None
    return RevisionHistory(**raw)


def show_revision_history(doc_id: str, output_dir: Path) -> None:
    """Print the revision history for a document as a Rich table.

    Args:
        doc_id: Document identifier.
        output_dir: Directory containing the history JSON.
    """
    history = load_revision_history(doc_id, output_dir)
    if not history:
        _console.print(f"[yellow]No revision history found for '{doc_id}'[/yellow]")
        return

    table = Table(
        title=f"Revision History — {doc_id}",
        show_header=True,
        header_style="bold cyan",
    )
    table.add_column("Version", style="dim", width=8)
    table.add_column("Timestamp", width=28)
    table.add_column("Feedback Type", width=30)
    table.add_column("Affected Steps", width=16)
    table.add_column("Summary")

    for rev in history.revisions:
        table.add_row(
            str(rev.version),
            rev.timestamp,
            rev.feedback_type,
            ", ".join(str(n) for n in rev.affected_steps) or "—",
            rev.changes_summary,
        )

    _console.print(table)
