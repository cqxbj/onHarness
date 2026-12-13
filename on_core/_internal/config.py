"""Internal runtime configuration, defaults, constants, and user paths."""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TypedDict
from urllib.parse import urlparse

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


@dataclass(frozen=True, slots=True)
class ProviderPreset:
    """Built-in OpenAI-compatible provider preset for setup and host inference."""

    id: str
    label: str
    base_url: str
    model_hint: str
    host_suffix: str = ""


PROVIDER_PRESETS: tuple[ProviderPreset, ...] = (
    ProviderPreset(
        id="opencode",
        label="OpenCode Go",
        base_url="https://opencode.ai/inference/go/openai/v1",
        model_hint="deepseek-v4.1-flash",
        host_suffix="opencode.ai",
    ),
    ProviderPreset(
        id="deepseek",
        label="DeepSeek",
        base_url="https://api.deepseek.com",
        model_hint="deepseek-flash",
        host_suffix="deepseek.com",
    ),
    ProviderPreset(
        id="openai",
        label="OpenAI",
        base_url="",
        model_hint="gpt-5",
        host_suffix="openai.com",
    ),
    ProviderPreset(
        id="custom",
        label="Custom",
        base_url="",
        model_hint="model-name",
    ),
)
PROVIDER_LABELS: dict[str, str] = {p.id: p.label for p in PROVIDER_PRESETS}
PROVIDER_CHOICES: tuple[str, ...] = tuple(PROVIDER_LABELS)


def infer_provider_id(base_url: str) -> str:
    """Infer a provider preset id from a base URL (empty defaults to OpenAI)."""
    url = base_url.strip()
    if not url:
        return "openai"
    try:
        host = (urlparse(url).hostname or "").lower()
    except ValueError:
        return "custom"
    for preset in PROVIDER_PRESETS:
        suffix = preset.host_suffix
        if suffix and (host == suffix or host.endswith(f".{suffix}")):
            return preset.id
    return "custom"


@dataclass(frozen=True, slots=True)
class ConnectionConfig:
    """One named OpenAI-compatible LLM endpoint configuration."""

    name: str
    provider: str = "custom"
    base_url: str = ""
    model: str = ""
    api_key: str = ""

    def __post_init__(self) -> None:
        if not self.name.strip():
            raise ValueError("connection name is required")
        if self.provider not in PROVIDER_CHOICES:
            choices = ", ".join(PROVIDER_CHOICES)
            raise ValueError(
                f"unknown provider '{self.provider}'; expected: {choices}"
            )


def _parse_connection_spec(data: Mapping[str, object]) -> ConnectionConfig:
    """Validate and normalize a raw connection mapping into ConnectionConfig."""
    fields: dict[str, str] = {}
    for key in ("name", "provider", "base_url", "model", "api_key"):
        raw = data.get(key)
        if raw is None:
            fields[key] = ""
        elif isinstance(raw, str):
            fields[key] = raw.strip()
        else:
            raise ValueError(f"{key} must be a string")
    return ConnectionConfig(
        name=fields["name"],
        provider=fields["provider"].lower() or infer_provider_id(fields["base_url"]),
        base_url=fields["base_url"],
        model=fields["model"],
        api_key=fields["api_key"],
    )


class _CoreConfigValues(TypedDict, total=False):
    """Validated runtime fields lifted from a raw JSON mapping."""

    context_window: int
    compact_at_percent: int
    shell_backend_mode: str


@dataclass(frozen=True)
class CoreConfig:
    """Runtime config values shared by the app config loader and SessionRuntime."""

    connections: tuple[ConnectionConfig, ...] = ()
    default_connection: str = ""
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

        # Invalid or duplicate entries are dropped instead of failing the load.
        conns: dict[str, ConnectionConfig] = {}
        raw_connections = data.get("connections")
        for item in raw_connections if isinstance(raw_connections, list) else ():
            if not isinstance(item, Mapping):
                continue
            try:
                conn = _parse_connection_spec(item)
            except ValueError:
                continue
            conns.setdefault(conn.name, conn)

        raw_default = data.get("default_connection")
        requested_default = (
            raw_default.strip() if isinstance(raw_default, str) else ""
        )
        default_connection = (
            requested_default
            if requested_default in conns
            else next(iter(conns), "")
        )
        return cls(
            connections=tuple(conns.values()),
            default_connection=default_connection,
            **values,
        )

    def to_mapping(self) -> dict[str, object]:
        """Serialize the core fields for ``config.json``."""
        return {
            "connections": [
                {
                    "name": conn.name,
                    "provider": conn.provider,
                    "base_url": conn.base_url,
                    "model": conn.model,
                    "api_key": conn.api_key,
                }
                for conn in self.connections
            ],
            "default_connection": self.default_connection,
            "context_window": self.context_window,
            "compact_at_percent": self.compact_at_percent,
            "shell_backend_mode": self.shell_backend_mode,
        }


def find_connection(config: CoreConfig, name: str) -> ConnectionConfig | None:
    """Return the named saved connection, or None when absent/unset."""
    if not name:
        return None
    return next((conn for conn in config.connections if conn.name == name), None)


def resolve_connection(
    config: CoreConfig,
    connection_name: str = "",
) -> ConnectionConfig | None:
    """Resolve ``connection_name``, else the default connection, else None."""
    if not config.connections:
        return None
    if connection_name:
        match = find_connection(config, connection_name)
        if match is not None:
            return match
    default = find_connection(config, config.default_connection)
    return default if default is not None else config.connections[0]


def save_connection_config(
    current: CoreConfig,
    spec: Mapping[str, object],
    *,
    previous_name: str | None = None,
    set_default: bool = False,
) -> tuple[CoreConfig, tuple[str, str] | None]:
    """Validate and add or update one named connection.

    Returns ``(updated_config, renamed)`` where ``renamed`` is
    ``(old_name, new_name)`` when an existing connection was renamed, else None.
    """
    if not isinstance(spec, Mapping):
        raise ValueError("connection spec must be a mapping")
    conn = _parse_connection_spec(spec)
    if not conn.model:
        raise ValueError("model is required")

    conns = list(current.connections)
    index: int | None = None
    if previous_name is not None:
        if not isinstance(previous_name, str):
            raise ValueError("previous_name must be a string")
        index = next(
            (i for i, c in enumerate(conns) if c.name == previous_name),
            None,
        )
        if index is None:
            raise ValueError(f"unknown connection '{previous_name}'")
    if conn.name != previous_name and any(c.name == conn.name for c in conns):
        raise ValueError(f"connection '{conn.name}' already exists")

    if index is None:
        if not conn.api_key:
            raise ValueError("api_key is required")
        conns.append(conn)
    else:
        # Blank API key while editing preserves the stored secret.
        api_key = conn.api_key or conns[index].api_key
        if not api_key:
            raise ValueError("api_key is required")
        conns[index] = replace(conn, api_key=api_key)

    prev_default = current.default_connection
    next_default = (
        conn.name
        if set_default or not prev_default or prev_default == previous_name
        else prev_default
    )
    renamed = (
        (previous_name, conn.name)
        if previous_name is not None and previous_name != conn.name
        else None
    )
    return (
        replace(current, connections=tuple(conns), default_connection=next_default),
        renamed,
    )


def delete_connection_config(current: CoreConfig, name: str) -> CoreConfig:
    """Remove one named connection; a removed default falls back to the first."""
    remaining = tuple(c for c in current.connections if c.name != name)
    if len(remaining) == len(current.connections):
        raise ValueError(f"unknown connection '{name}'")
    next_default = (
        current.default_connection
        if any(c.name == current.default_connection for c in remaining)
        else (remaining[0].name if remaining else "")
    )
    return replace(current, connections=remaining, default_connection=next_default)


def set_default_connection_config(current: CoreConfig, name: str) -> CoreConfig:
    """Make an existing connection the default."""
    if not any(c.name == name for c in current.connections):
        raise ValueError(f"unknown connection '{name}'")
    return replace(current, default_connection=name)


def _positive_int(value: object) -> int | None:
    """Accept real positive ints only; JSON true/false must not pass as 1/0."""
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        return None
    return value


def update_core_config(
    current: CoreConfig,
    *,
    context_window: int | None = None,
    compact_at_percent: int | None = None,
    shell_backend_mode: str | None = None,
) -> CoreConfig:
    """Validate and apply partial runtime updates onto ``current``."""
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

    return replace(
        current,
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
    for obsolete in (
        "api_key",
        "base_url",
        "model",
        "reasoning_effort",
        "shell_sandbox",
    ):
        payload.pop(obsolete, None)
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
