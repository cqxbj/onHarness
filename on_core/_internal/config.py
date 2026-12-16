"""Internal runtime configuration, defaults, constants, and user paths."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TypedDict

from .llm import ConnectionConfig, parse_connections
from .persistence import write_json

# ---------------------------------------------------------------------------
# Context window & compaction policy
# ---------------------------------------------------------------------------

WINDOW_DEFAULT = 300_000  # config.json can override context_window

# Soft trigger default and upper bound: leave >=20% free for compaction output.
COMPACT_PERCENT_MAX = 80

# ---------------------------------------------------------------------------
# Agent & tool defaults
# ---------------------------------------------------------------------------

DEFAULT_MAX_STEPS = 300
SUBAGENT_MAX_STEPS = 100
SUBAGENT_MAX_PARALLEL = 3
PARALLEL_TOOL_MAX = 4
SUBAGENT_TIMEOUT_S = 600
ASK_USER_TIMEOUT_S = 300
WEB_SEARCH_DEFAULT_ENABLED = False

# Shared model-facing output cap (head 70% + tail 30% plus a marker).
MAX_OUTPUT_CHARS = 60_000
READ_DEFAULT_LIMIT = 5_000


class _CoreConfigValues(TypedDict, total=False):
    """Validated runtime fields lifted from a raw JSON mapping."""

    context_window: int
    compact_at_percent: int


@dataclass(frozen=True)
class CoreConfig:
    """Runtime config values shared by the app config loader and SessionRuntime."""

    connections: tuple[ConnectionConfig, ...] = ()
    default_connection: str = ""
    context_window: int = WINDOW_DEFAULT
    compact_at_percent: int = COMPACT_PERCENT_MAX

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

        conns, default_connection = parse_connections(data)
        return cls(
            connections=conns,
            default_connection=default_connection,
            **values,
        )

    def to_mapping(self) -> dict[str, object]:
        """Serialize the core fields for ``config.json``."""
        return {
            "connections": [
                conn.to_mapping() for conn in self.connections
            ],
            "default_connection": self.default_connection,
            "context_window": self.context_window,
            "compact_at_percent": self.compact_at_percent,
        }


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
    write_json(path, config.to_mapping(), mode="merge")
