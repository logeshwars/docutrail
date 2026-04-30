"""Browser authentication helpers — session management and context factory."""

from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import urlparse

from playwright.async_api import Browser, BrowserContext

# Where Playwright storage-state files are persisted between runs
SESSIONS_DIR = Path.home() / ".docutrail" / "sessions"


# ── Domain helpers ────────────────────────────────────────────────────────────

def _domain_from_url(url: str) -> str:
    """Extract the netloc (host) from a URL string."""
    parsed = urlparse(url)
    return parsed.netloc or url


def session_path(domain: str) -> Path:
    """Return the expected storage-state file path for a domain."""
    return SESSIONS_DIR / f"{domain}.json"


# ── Session persistence ───────────────────────────────────────────────────────

def save_session_state(domain: str, state: dict) -> Path:
    """Write a Playwright storage-state dict to disk.

    Args:
        domain: Domain key used as the filename stem.
        state: Dict returned by ``context.storage_state()``.

    Returns:
        Path to the written JSON file.
    """
    SESSIONS_DIR.mkdir(parents=True, exist_ok=True)
    path = session_path(domain)
    path.write_text(json.dumps(state, indent=2), encoding="utf-8")
    return path


def load_session_path(domain_or_url: str) -> Path | None:
    """Return the storage-state file path if one exists for the domain.

    Args:
        domain_or_url: Either a bare domain (``"app.example.com"``) or full URL.

    Returns:
        :class:`pathlib.Path` if found, else ``None``.
    """
    domain = _domain_from_url(domain_or_url)
    path = session_path(domain)
    return path if path.exists() else None


def list_sessions() -> list[dict]:
    """Return metadata for all saved sessions.

    Returns:
        List of dicts with ``domain``, ``path``, and ``cookies`` (count).
    """
    if not SESSIONS_DIR.exists():
        return []

    sessions = []
    for f in sorted(SESSIONS_DIR.glob("*.json")):
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
            cookie_count = len(data.get("cookies", []))
        except (json.JSONDecodeError, OSError):
            cookie_count = "?"
        sessions.append({"domain": f.stem, "path": str(f), "cookies": cookie_count})
    return sessions


def remove_session(domain: str) -> bool:
    """Delete a saved session file.

    Args:
        domain: Domain key (filename stem, no ``.json``).

    Returns:
        ``True`` if the file existed and was deleted.
    """
    path = session_path(domain)
    if path.exists():
        path.unlink()
        return True
    return False


# ── Resolution ────────────────────────────────────────────────────────────────

def resolve_storage_state(
    url: str,
    session_override: str | None = None,
    storage_state_path: str | None = None,
) -> str | None:
    """Determine which storage-state file to use for a crawl.

    Priority order:
    1. Explicit ``--storage-state <path>`` (raw file path)
    2. Explicit ``--session <domain>`` (named saved session)
    3. Auto-detect by matching the URL's domain against saved sessions

    Args:
        url: Target URL being crawled.
        session_override: Domain name of a saved session to load.
        storage_state_path: Direct path to a Playwright storage-state JSON.

    Returns:
        Absolute path string, or ``None`` if no session found.
    """
    if storage_state_path:
        p = Path(storage_state_path).expanduser().resolve()
        return str(p) if p.exists() else None

    if session_override:
        p = session_path(session_override)
        return str(p) if p.exists() else None

    # Auto-detect from URL domain
    p = load_session_path(url)
    return str(p) if p else None


# ── Header parsing ────────────────────────────────────────────────────────────

def parse_header_strings(headers: list[str]) -> dict[str, str]:
    """Convert ``["Key: Value", ...]`` CLI strings to a header dict.

    Args:
        headers: List of raw ``"Key: Value"`` strings.

    Returns:
        Dict of header name → value. Malformed entries are skipped.
    """
    result: dict[str, str] = {}
    for h in headers:
        if ":" in h:
            key, _, value = h.partition(":")
            result[key.strip()] = value.strip()
    return result


# ── Browser context factory ───────────────────────────────────────────────────

async def build_browser_context(
    browser: Browser,
    *,
    storage_state: str | None = None,
    extra_headers: dict[str, str] | None = None,
    cookies_path: str | None = None,
) -> BrowserContext:
    """Create a Playwright BrowserContext pre-loaded with auth state.

    Args:
        browser: Active Playwright :class:`~playwright.async_api.Browser`.
        storage_state: Path to a Playwright storage-state JSON file (cookies +
            localStorage + sessionStorage).
        extra_headers: HTTP headers injected on every request in this context.
        cookies_path: Path to a cookies JSON file. Accepts either a plain list
            ``[{name, value, domain, path, ...}]`` or
            ``{"cookies": [...]}`` (Playwright native export format).

    Returns:
        Configured :class:`~playwright.async_api.BrowserContext`.
    """
    kwargs: dict = {}

    if storage_state:
        kwargs["storage_state"] = storage_state
    if extra_headers:
        kwargs["extra_http_headers"] = extra_headers

    context = await browser.new_context(**kwargs)

    if cookies_path:
        raw = json.loads(Path(cookies_path).expanduser().read_text(encoding="utf-8"))
        # Normalise: accept plain list or {"cookies": [...]}
        cookies: list[dict] = raw if isinstance(raw, list) else raw.get("cookies", [])
        if cookies:
            await context.add_cookies(cookies)

    return context
