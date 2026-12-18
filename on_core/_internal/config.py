"""Internal runtime configuration, defaults, constants, and user paths."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TypedDict

from .constants import (
    COMPACT_PERCENT_MAX,
    WINDOW_DEFAULT,
)
from .llm import ConnectionConfig, parse_connections, resolve_connection
from .persistence import write_json


class _CoreConfigValues(TypedDict, total=False):
    """Validated runtime fields lifted from a raw JSON mapping."""

    context_window: int
    compact_at_percent: int


@dataclass(frozen=True)
class CoreConfig:
    """Runtime config values shared by the app config loader and SessionOrchestrator."""

    connections: tuple[ConnectionConfig, ...] = ()
    default_connection: str = ""
    context_window: int = WINDOW_DEFAULT
    compact_at_percent: int = COMPACT_PERCENT_MAX

    def __post_init__(self) -> None:
        # Keep default_connection consistent with the saved connection list.
        if self.default_connection:
            names = {conn.name for conn in self.connections}
            if self.default_connection in names:
                return
        fallback = self.connections[0].name if self.connections else ""
        object.__setattr__(self, "default_connection", fallback)

    @property
    def default_connection_config(self) -> ConnectionConfig | None:
        """Return the active default connection, or None when unconfigured."""
        return self.resolve_connection()

    def resolve_connection(
        self,
        pinned_name: str = "",
    ) -> ConnectionConfig | None:
        """Resolve a pinned connection, falling back to the default/first."""
        return resolve_connection(
            self.connections,
            self.default_connection,
            pinned_name,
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


class ConfigStore:
    """App-scoped external config source with synchronous change listeners."""

    def __init__(
        self,
        path: Path | None = None,
        *,
        config: CoreConfig | None = None,
    ) -> None:
        self._path = path
        if config is not None:
            self._config = config
        elif path is not None:
            self._config = load_core_config(path)
        else:
            self._config = CoreConfig()
        self._listeners: list[
            Callable[[CoreConfig, tuple[str, str] | None], None]
        ] = []

    @property
    def config(self) -> CoreConfig:
        return self._config

    def subscribe(
        self, listener: Callable[[CoreConfig, tuple[str, str] | None], None]
    ) -> Callable[[], None]:
        self._listeners.append(listener)

        def unsubscribe() -> None:
            if listener in self._listeners:
                self._listeners.remove(listener)

        return unsubscribe

    def update(
        self,
        *,
        context_window: int | None = None,
        compact_at_percent: int | None = None,
    ) -> CoreConfig:
        updated = update_core_config(
            self._config,
            context_window=context_window,
            compact_at_percent=compact_at_percent,
        )
        self.replace(updated)
        return updated

    def replace(
        self,
        config: CoreConfig,
        *,
        renamed_connection: tuple[str, str] | None = None,
    ) -> None:
        if config == self._config:
            return
        if self._path is not None:
            save_core_config(self._path, config)
        self._config = config
        for listener in list(self._listeners):
            listener(config, renamed_connection)
