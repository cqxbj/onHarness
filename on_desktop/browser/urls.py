"""Pure URL and byte-formatting helpers shared by the browser subsystem.

No Playwright, Flet, or Engine imports belong here so ``actions.py`` and
``manager.py`` can both depend on this module cleanly.
"""

from __future__ import annotations

import re
from urllib.parse import quote_plus, urlparse

DEFAULT_BROWSER_URL = "https://www.bing.com"

_SCHEME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*://")
_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "0.0.0.0", "[::1]"})


def normalize_browser_url(raw: str) -> str:
    """Turn an omnibox entry into a navigable URL or search query."""
    text = (raw or "").strip()
    if not text:
        return DEFAULT_BROWSER_URL
    lower = text.lower()
    if _SCHEME_RE.match(text) or lower.startswith("about:"):
        return text
    if not any(ch.isspace() for ch in text):
        authority = text.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0]
        host = authority.split(":", 1)[0].lower()
        if host in _LOCAL_HOSTS or authority.lower().startswith("[::1]"):
            return f"http://{text}"
        if "." in host and not host.startswith(".") and not host.endswith("."):
            tld = host.rsplit(".", 1)[-1]
            if len(tld) >= 2 or tld.isdigit():
                return f"https://{text}"
    return f"https://www.bing.com/search?q={quote_plus(text)}"


def display_browser_host(url: str) -> str:
    """Short host label for the top bar subtitle."""
    parsed = urlparse(url or "")
    if parsed.netloc:
        return parsed.netloc.removeprefix("www.")
    if parsed.scheme == "file" and parsed.path:
        return parsed.path.rsplit("/", 1)[-1] or "local file"
    return url or "Chromium"


def format_bytes(size: int) -> str:
    """Compact byte size: ``0 B``, ``1.2 KB``, ``3.4 MB``, ``5.0 GB``."""
    count = max(0, int(size))
    if count < 1024:
        return f"{count} B"
    value = float(count)
    units = ("KB", "MB", "GB", "TB")
    for index, unit in enumerate(units):
        value /= 1024.0
        if value < 1024.0 or index == len(units) - 1:
            return f"{value:.1f} {unit}"
    return f"{count} B"
