"""Write generated MDX and screenshots into an existing Docusaurus project."""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

from rich.console import Console

_console = Console()


def write_to_docusaurus(
    root: Path,
    doc_id: str,
    mdx: str,
    screenshot_paths: list[str],
) -> dict[str, object]:
    """Write MDX and assets into a Docusaurus project tree.

    Args:
        root: Root directory of the Docusaurus project.
        doc_id: Document identifier used as the file stem and sidebar entry.
        mdx: MDX content to write.
        screenshot_paths: Absolute paths to screenshots to copy into
            ``static/img/``.

    Returns:
        Dict with keys ``mdx_path``, ``copied_screenshots``, and
        ``sidebar_updated``.

    Raises:
        FileNotFoundError: If ``root`` does not exist or lacks ``docs/`` /
            ``sidebars.js``.
    """
    docs_dir = root / "docs"
    static_img_dir = root / "static" / "img"
    sidebars_file = root / "sidebars.js"

    if not root.exists():
        raise FileNotFoundError(f"Docusaurus root not found: {root}")
    if not docs_dir.exists():
        raise FileNotFoundError(f"Missing docs/ directory in: {root}")
    if not sidebars_file.exists():
        raise FileNotFoundError(f"Missing sidebars.js in: {root}")

    # Write MDX
    mdx_path = docs_dir / f"{doc_id}.mdx"
    mdx_path.write_text(mdx, encoding="utf-8")

    # Copy screenshots
    static_img_dir.mkdir(parents=True, exist_ok=True)
    copied: list[str] = []
    for src in screenshot_paths:
        src_path = Path(src)
        if src_path.exists():
            dest = static_img_dir / src_path.name
            shutil.copy2(src_path, dest)
            copied.append(str(dest))

    # Update sidebars.js
    sidebar_updated = _update_sidebar(sidebars_file, doc_id)

    return {
        "mdx_path": str(mdx_path),
        "copied_screenshots": copied,
        "sidebar_updated": sidebar_updated,
    }


def write_sidebars(docusaurus_root: str, site_map: "SiteMap") -> None:
    """Generate a complete sidebars.js from a SiteMap.

    Overwrites the existing sidebars.js with a structured sidebar that
    reflects all feature groups and doc IDs from the site map.

    Args:
        docusaurus_root: Path to the Docusaurus project root.
        site_map: :class:`~docutrail.models.SiteMap` produced by site intelligence.
    """
    from docutrail.models import SiteMap  # local import to avoid circular

    sidebar: dict = {"docs": []}
    for feature_group, doc_ids in site_map.nav_structure.items():
        sidebar["docs"].append({
            "type": "category",
            "label": feature_group,
            "items": doc_ids,
        })

    path = Path(docusaurus_root) / "sidebars.js"
    content = f"module.exports = {json.dumps(sidebar, indent=2)};\n"
    path.write_text(content, encoding="utf-8")
    _console.print(f"[green]✅ sidebars.js written:[/green] {path}")


def _update_sidebar(sidebars_file: Path, doc_id: str) -> bool:
    """Append doc_id to the 'Generated Guides' category in sidebars.js.

    Creates the category if it does not exist yet.

    Args:
        sidebars_file: Path to ``sidebars.js``.
        doc_id: Document ID to add.

    Returns:
        ``True`` if the file was modified.
    """
    content = sidebars_file.read_text(encoding="utf-8")

    # If already present, nothing to do
    if f'"{doc_id}"' in content or f"'{doc_id}'" in content:
        return False

    category_label = "Generated Guides"

    if category_label in content:
        # Append inside the existing category's items array
        pattern = rf"(label:\s*['\"]Generated Guides['\"].*?items:\s*\[)(.*?)(\])"
        match = re.search(pattern, content, re.DOTALL)
        if match:
            existing_items = match.group(2).strip().rstrip(",")
            separator = ",\n            " if existing_items else "\n            "
            new_items = (
                f"{match.group(2)}{separator}\"{doc_id}\""
                if existing_items
                else f'\n            "{doc_id}"\n          '
            )
            updated = content[: match.start(2)] + new_items + content[match.end(2) :]
            sidebars_file.write_text(updated, encoding="utf-8")
            return True

    # No category yet — inject before the closing of the first items array
    new_category = (
        f',\n    {{\n'
        f'      type: "category",\n'
        f'      label: "{category_label}",\n'
        f'      items: ["{doc_id}"],\n'
        f'    }}'
    )

    # Insert before the last ]; in the file
    insert_pos = content.rfind("];")
    if insert_pos == -1:
        insert_pos = content.rfind("]")

    if insert_pos != -1:
        updated = content[:insert_pos] + new_category + content[insert_pos:]
        sidebars_file.write_text(updated, encoding="utf-8")
        return True

    return False
