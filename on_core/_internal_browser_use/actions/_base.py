"""Shared definitions and validation helpers for browser actions.

This module is pure data and validation logic: no Playwright, Flet, or Engine
imports. Each action module lives beside it in this package.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from urllib.parse import urlparse

from ..urls import normalize_browser_url

BROWSER_TOOL_NAME = "browser"

SNAPSHOT_DEFAULT_CHARS = 4_000
SNAPSHOT_MIN_CHARS = 1_000
SNAPSHOT_MAX_CHARS = 30_000
ACTION_PREVIEW_CHARS = 1_500
SCROLL_MAX_AMOUNT = 20
WAIT_DEFAULT_MS = 5_000
WAIT_MAX_MS = 30_000
TYPE_DELAY_MAX_MS = 500
_CLICK_MODIFIERS = ("Control", "Shift", "Alt", "Meta")

_REF_RE = re.compile(r"^[A-Za-z0-9_-]+$")

_DANGEROUS_SCHEMES = (
    "about:",
    "blob:",
    "chrome:",
    "chrome-extension:",
    "data:",
    "file:",
    "javascript:",
    "mailto:",
    "view-source:",
    "vbscript:",
)


def _normalize_ref(raw: object) -> str:
    if not isinstance(raw, str):
        raise ValueError("ref must be a string")
    value = raw.strip()
    if value.startswith("[") and value.endswith("]"):
        value = value[1:-1].strip()
    if value.startswith("ref="):
        value = value[4:].strip()
    if not value or not _REF_RE.fullmatch(value):
        raise ValueError(
            'ref must be an element reference from browser(action="snapshot") (for example e12)'
        )
    return value


def _str_arg(
    args: Mapping[str, object], key: str, *, allow_empty: bool = False
) -> str:
    value = args.get(key)
    if not isinstance(value, str):
        raise ValueError(f"{key} must be a string")
    if not allow_empty and not value.strip():
        raise ValueError(f"{key} must not be empty")
    return value


def _bool_arg(args: Mapping[str, object], key: str, default: bool) -> bool:
    value = args.get(key, default)
    if value is None:
        return default
    if not isinstance(value, bool):
        raise ValueError(f"{key} must be a boolean")
    return value


def _int_arg(
    args: Mapping[str, object],
    key: str,
    default: int | None,
    *,
    minimum: int | None = None,
    maximum: int | None = None,
) -> int | None:
    value = args.get(key, default)
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{key} must be an integer")
    if minimum is not None and value < minimum:
        raise ValueError(f"{key} must be >= {minimum}")
    if maximum is not None and value > maximum:
        raise ValueError(f"{key} must be <= {maximum}")
    return value


def _normalize_tool_url(raw: object) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("url must be a non-empty string")
    text = raw.strip()
    lower = text.lower()
    if lower == "about:blank":
        return lower
    if "://" in text:
        scheme = text.split("://", 1)[0].lower()
        if scheme not in ("http", "https"):
            raise ValueError("browser URLs must use http(s) or about:blank")
    elif lower.startswith(_DANGEROUS_SCHEMES):
        raise ValueError("browser URLs must use http(s) or about:blank")
    target = normalize_browser_url(text)
    parsed = urlparse(target)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("browser URLs must use http(s) or about:blank")
    return target



def _require_index(raw: Mapping[str, object], action: str) -> int:
    index = _int_arg(raw, "index", None, minimum=1)
    if index is None:
        raise ValueError(f"index is required for browser action '{action}'")
    return index


def _parse_page(raw: Mapping[str, object]) -> dict[str, object]:
    return {"include_snapshot": _bool_arg(raw, "include_snapshot", True)}


def _parse_empty(raw: Mapping[str, object]) -> dict[str, object]:
    return {}


def _modifiers_arg(raw: Mapping[str, object]) -> list[str]:
    value = raw.get("modifiers")
    if value is None:
        return []
    if not isinstance(value, list) or not all(
        isinstance(item, str) for item in value
    ):
        raise ValueError("modifiers must be an array of strings")
    unknown = [item for item in value if item not in _CLICK_MODIFIERS]
    if unknown:
        raise ValueError(
            "modifiers must use: " + ", ".join(_CLICK_MODIFIERS)
        )
    return list(dict.fromkeys(value))


@dataclass(frozen=True, slots=True)
class BrowserActionSpec:
    name: str
    description: str
    params: tuple[str, ...]
    required: tuple[str, ...]
    read_only: bool
    parse: Callable[[Mapping[str, object]], dict[str, object]]
    plain_target: bool = False
