"""Internal runtime configuration, defaults, constants, and user paths."""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TypedDict

APP_DIR = ".on-harness"  # user-level directory on every platform
CONFIG_NAME = "config.json"
PERMISSIONS_NAME = "permissions.json"

# ---------------------------------------------------------------------------
# Context window & compaction policy
# ---------------------------------------------------------------------------

WINDOW_DEFAULT = 300_000  # config.json can override context_window

# Soft trigger default and upper bound: leave >=20% free for compaction output.
COMPACT_PERCENT_MAX = 80
# Hard stop: refuse the next request at or above this share of context_window.
CONTEXT_STOP_PERCENT = 90

# ---------------------------------------------------------------------------
# Agent & tool defaults
# ---------------------------------------------------------------------------

DEFAULT_MAX_STEPS = 100
SUBAGENT_MAX_PARALLEL = 3
PARALLEL_TOOL_MAX = 4
SUBAGENT_TIMEOUT_S = 600
WEB_SEARCH_DEFAULT_ENABLED = False

# Shared model-facing output cap (head 70% + tail 30% plus a marker).
MAX_OUTPUT_CHARS = 60_000
READ_DEFAULT_LIMIT = 5_000

# ---------------------------------------------------------------------------
# Public option choices
# ---------------------------------------------------------------------------

SHELL_MODE_CHOICES = ("auto", "off", "require")
SHELL_MODE_DEFAULT = "require"

EFFORT_DEFAULT = "medium"
EFFORT_CHOICES = ("none", "low", "medium", "high", "xhigh", "max")


class _CoreConfigValues(TypedDict, total=False):
    """Validated fields lifted from a raw JSON mapping."""

    api_key: str
    base_url: str
    model: str
    context_window: int
    compact_at_percent: int
    shell_backend_mode: str


@dataclass(frozen=True)
class CoreConfig:
    """Runtime config values shared by the app config loader and SessionRuntime."""

    api_key: str = ""
    base_url: str = ""
    model: str = ""
    context_window: int = WINDOW_DEFAULT
    compact_at_percent: int = COMPACT_PERCENT_MAX
    shell_backend_mode: str = SHELL_MODE_DEFAULT

    def __post_init__(self) -> None:
        if self.shell_backend_mode not in SHELL_MODE_CHOICES:
            choices = ", ".join(SHELL_MODE_CHOICES)
            raise ValueError(
                f"unknown shell backend mode '{self.shell_backend_mode}'; "
                f"expected: {choices}"
            )

    @classmethod
    def from_mapping(cls, data: Mapping[str, object]) -> "CoreConfig":
        """Build core config from a raw JSON mapping, keeping valid values."""
        values: _CoreConfigValues = {}

        api_key = data.get("api_key")
        if isinstance(api_key, str):
            values["api_key"] = api_key.strip()

        base_url = data.get("base_url")
        if isinstance(base_url, str):
            values["base_url"] = base_url.strip()

        model = data.get("model")
        if isinstance(model, str):
            values["model"] = model.strip()

        context_window = _positive_int(data.get("context_window"))
        if context_window is not None:
            values["context_window"] = context_window

        compact_at_percent = _positive_int(data.get("compact_at_percent"))
        if (
            compact_at_percent is not None
            and compact_at_percent <= COMPACT_PERCENT_MAX
        ):
            values["compact_at_percent"] = compact_at_percent

        backend_mode = data.get("shell_backend_mode")
        if not (
            isinstance(backend_mode, str)
            and backend_mode in SHELL_MODE_CHOICES
        ):
            backend_mode = data.get("shell_sandbox")
        if (
            isinstance(backend_mode, str)
            and backend_mode in SHELL_MODE_CHOICES
        ):
            values["shell_backend_mode"] = backend_mode

        return cls(**values)

    def to_mapping(self) -> dict[str, str | int]:
        """Serialize the core fields for ``config.json``."""
        return {
            "api_key": self.api_key,
            "base_url": self.base_url,
            "model": self.model,
            "context_window": self.context_window,
            "compact_at_percent": self.compact_at_percent,
            "shell_backend_mode": self.shell_backend_mode,
        }


def _positive_int(value: object) -> int | None:
    """Accept real positive ints only; JSON true/false must not pass as 1/0."""
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        return None
    return value


def update_core_config(
    current: CoreConfig,
    *,
    model: str | None = None,
    base_url: str | None = None,
    api_key: str | None = None,
    context_window: int | None = None,
    compact_at_percent: int | None = None,
    shell_backend_mode: str | None = None,
) -> CoreConfig:
    """Validate and apply partial updates onto ``current``."""
    next_window = current.context_window
    if context_window is not None:
        if isinstance(context_window, bool) or context_window <= 0:
            raise ValueError("context_window must be a positive integer")
        next_window = int(context_window)

    next_compact = current.compact_at_percent
    if compact_at_percent is not None:
        if (
            isinstance(compact_at_percent, bool)
            or not (1 <= compact_at_percent <= COMPACT_PERCENT_MAX)
        ):
            raise ValueError(
                f"compact_at_percent must be between 1 and {COMPACT_PERCENT_MAX}"
            )
        next_compact = int(compact_at_percent)

    return CoreConfig(
        api_key=current.api_key if api_key is None else api_key.strip(),
        base_url=current.base_url if base_url is None else base_url.strip(),
        model=current.model if model is None else model.strip(),
        context_window=next_window,
        compact_at_percent=next_compact,
        shell_backend_mode=(
            current.shell_backend_mode
            if shell_backend_mode is None
            else shell_backend_mode
        ),
    )


def load_core_config(path: Path) -> CoreConfig:
    """Load core config from the user JSON file, falling back to defaults."""
    try:
        data: object = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return CoreConfig()
    if not isinstance(data, dict):
        return CoreConfig()
    return CoreConfig.from_mapping(data)


def save_core_config(path: Path, config: CoreConfig) -> None:
    """Write core fields to the user JSON file, preserving unrelated keys."""
    payload: dict[str, object] = {}
    try:
        data: object = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = None
    if isinstance(data, dict):
        payload.update(data)
    payload.pop("reasoning_effort", None)
    payload.pop("shell_sandbox", None)
    payload.update(config.to_mapping())

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    try:
        path.chmod(0o600)
    except OSError:
        pass


def _is_windows() -> bool:
    return os.name == "nt"


def _is_packaged() -> bool:
    """Whether this process runs from a packaged build, not a source checkout.

    ``flet build`` embeds CPython through the Flet runtime, which marks the
    process with ``FLET_PLATFORM``; PyInstaller-based builds (``flet pack``)
    set ``sys.frozen`` and ``sys._MEIPASS``.
    """
    return (
        bool(getattr(sys, "frozen", False))
        or hasattr(sys, "_MEIPASS")
        or "FLET_PLATFORM" in os.environ
    )


def user_dir() -> Path:
    """Return the active application data directory.

    Anything that is not a packaged build is a development run
    (``python -m on_desktop``, ``python main.py``, tests, scripts) and keeps
    its files in ``<repo>/.on-harness``. Packaged builds use the platform
    user directory: ``~/.on-harness`` on macOS/Linux,
    ``%APPDATA%\\.on-harness`` on Windows.
    """
    if not _is_packaged():
        return Path(__file__).resolve().parents[2] / APP_DIR
    if _is_windows():
        appdata = os.environ.get("APPDATA")
        base = Path(appdata) if appdata else Path.home() / "AppData" / "Roaming"
    else:
        base = Path.home()
    return base / APP_DIR


def user_config_path() -> Path:
    return user_dir() / CONFIG_NAME


def user_mcp_path() -> Path:
    return user_dir() / "mcp.json"


def user_permissions_path() -> Path:
    return user_dir() / PERMISSIONS_NAME


def user_skills_dir() -> Path:
    return user_dir() / "skills"


def user_sessions_dir() -> Path:
    return user_dir() / "sessions"
