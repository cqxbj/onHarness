"""Internal runtime configuration, defaults, constants, and user paths."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from urllib.parse import urlparse

from ..primitives.persistence import write_json
from .constants import (
    COMPACT_PERCENT_DEFAULT,
    COMPACT_PERCENT_MAX,
    WINDOW_DEFAULT,
)


@dataclass(frozen=True, slots=True)
class ProviderPresetInternal:
    """Built-in OpenAI-compatible provider preset for setup and host inference."""

    id: str
    label: str
    base_url: str
    model_hint: str
    host_suffix: str = ""


PROVIDER_PRESETS: tuple[ProviderPresetInternal, ...] = (
    ProviderPresetInternal(
        id="opencode",
        label="OpenCode Go",
        base_url="https://opencode.ai/inference/go/openai/v1",
        model_hint="deepseek-v4.1-flash",
        host_suffix="opencode.ai",
    ),
    ProviderPresetInternal(
        id="deepseek",
        label="DeepSeek",
        base_url="https://api.deepseek.com",
        model_hint="deepseek-flash",
        host_suffix="deepseek.com",
    ),
    ProviderPresetInternal(
        id="openai",
        label="OpenAI",
        base_url="",
        model_hint="gpt-5",
        host_suffix="openai.com",
    ),
    ProviderPresetInternal(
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


def validate_context_window(value: object) -> int:
    """Validate a positive integer context-window token limit.

    Models may report windows above ``WINDOW_MAX`` (e.g. DeepSeek 1,048,576 or
    2M models), so core only enforces a positive integer here; UI caps manual
    custom entries for unreported models at ``WINDOW_MAX``.
    """
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError("context_window must be a positive integer")
    return int(value)


@dataclass(frozen=True, slots=True)
class ConnectionInternal:
    """One named OpenAI-compatible LLM endpoint with its own default model and window."""

    name: str
    provider: str = "custom"
    base_url: str = ""
    api_key: str = ""
    default_model: str = ""
    default_context_window: int = WINDOW_DEFAULT

    def __post_init__(self) -> None:
        if not self.name.strip():
            raise ValueError("connection name is required")
        if self.provider not in PROVIDER_CHOICES:
            choices = ", ".join(PROVIDER_CHOICES)
            raise ValueError(f"unknown provider '{self.provider}'; expected: {choices}")
        validate_context_window(self.default_context_window)

    def to_mapping(self) -> dict[str, object]:
        """Serialize one connection for ``config.json``."""
        return {
            "name": self.name,
            "provider": self.provider,
            "base_url": self.base_url,
            "api_key": self.api_key,
            "default_model": self.default_model,
            "default_context_window": self.default_context_window,
        }


def parse_connection(data: Mapping[str, object]) -> ConnectionInternal:
    """Validate and normalize one raw connection mapping."""
    fields: dict[str, str] = {}
    for key in ("name", "provider", "base_url", "api_key", "default_model"):
        raw = data.get(key)
        if raw is None:
            fields[key] = ""
        elif isinstance(raw, str):
            fields[key] = raw.strip()
        else:
            raise ValueError(f"{key} must be a string")
    raw_window = data.get("default_context_window")
    default_window = WINDOW_DEFAULT if raw_window is None else validate_context_window(raw_window)
    return ConnectionInternal(
        name=fields["name"],
        provider=fields["provider"].lower() or infer_provider_id(fields["base_url"]),
        base_url=fields["base_url"],
        api_key=fields["api_key"],
        default_model=fields["default_model"],
        default_context_window=default_window,
    )


def parse_connections(
    data: Mapping[str, object],
) -> tuple[tuple[ConnectionInternal, ...], str]:
    """Read validated connections and the effective default from a config mapping.

    Invalid entries are dropped; duplicate names keep the first; a default that
    is not listed falls back to the first connection.
    """
    conns: dict[str, ConnectionInternal] = {}
    raw_connections = data.get("connections")
    for item in raw_connections if isinstance(raw_connections, list) else ():
        if not isinstance(item, Mapping):
            continue
        try:
            conn = parse_connection(item)
        except ValueError:
            continue
        conns.setdefault(conn.name, conn)

    raw_default = data.get("default_connection")
    requested_default = raw_default.strip() if isinstance(raw_default, str) else ""
    default_connection = requested_default if requested_default in conns else next(iter(conns), "")
    return tuple(conns.values()), default_connection


def find_connection(
    connections: Sequence[ConnectionInternal], name: str
) -> ConnectionInternal | None:
    """Return the saved connection named ``name``, or None."""
    if not name:
        return None
    return next((conn for conn in connections if conn.name == name), None)


def resolve_connection(
    connections: Sequence[ConnectionInternal],
    default_name: str = "",
    pinned_name: str = "",
) -> ConnectionInternal | None:
    """Resolve pinned -> default -> first, or None when no connections exist."""
    if pinned_name:
        match = find_connection(connections, pinned_name)
        if match is not None:
            return match
    default = find_connection(connections, default_name)
    return default if default is not None else (connections[0] if connections else None)


_CONNECTION_FIELDS = (
    "name",
    "provider",
    "base_url",
    "api_key",
    "default_model",
    "default_context_window",
)


def validate_connection_spec(
    connection: Mapping[str, object],
    *,
    require_api_key: bool = True,
) -> ConnectionInternal:
    """Validate one connection mapping into a complete ``ConnectionInternal``."""
    if not isinstance(connection, Mapping):
        raise ValueError("connection spec must be a mapping")
    unknown = sorted(str(key) for key in connection if key not in _CONNECTION_FIELDS)
    if unknown:
        raise ValueError(f"unknown connection field(s): {', '.join(unknown)}")
    conn = parse_connection(connection)
    if require_api_key and not conn.api_key:
        raise ValueError("api_key is required")
    return conn


def save_connection_config(
    connections: Sequence[ConnectionInternal],
    default_name: str,
    connection: Mapping[str, object],
    *,
    existing_name: str | None = None,
    set_default: bool = False,
) -> tuple[tuple[ConnectionInternal, ...], str, tuple[str, str] | None]:
    """Validate and add or update one named connection.

    On edit, omitted or ``None`` fields keep their stored values, and a blank
    ``api_key`` keeps the stored key. Returns ``(connections, default_name,
    renamed)`` where ``renamed`` is ``(old_name, new_name)`` when an existing
    connection was renamed, else None.
    """
    if not isinstance(connection, Mapping):
        raise ValueError("connection spec must be a mapping")
    unknown = sorted(str(key) for key in connection if key not in _CONNECTION_FIELDS)
    if unknown:
        raise ValueError(f"unknown connection field(s): {', '.join(unknown)}")

    conns = list(connections)
    index: int | None = None
    if existing_name is not None:
        if not isinstance(existing_name, str):
            raise ValueError("existing_name must be a string")
        index = next(
            (i for i, c in enumerate(conns) if c.name == existing_name),
            None,
        )
        if index is None:
            raise ValueError(f"unknown connection '{existing_name}'")

    if index is None:
        conn = validate_connection_spec(connection, require_api_key=True)
        if any(c.name == conn.name for c in conns):
            raise ValueError(f"connection '{conn.name}' already exists")
        conns.append(conn)
    else:
        if connection.get("name") is None:
            raise ValueError("connection name is required")
        merged = conns[index].to_mapping()
        for key, value in connection.items():
            if value is None:
                continue
            if key == "api_key" and value == "":
                continue
            merged[key] = value
        conn = validate_connection_spec(merged, require_api_key=True)
        if conn.name != existing_name and any(c.name == conn.name for c in conns):
            raise ValueError(f"connection '{conn.name}' already exists")
        conns[index] = conn

    next_default = (
        conn.name
        if set_default or not default_name or default_name == existing_name
        else default_name
    )
    renamed = (
        (existing_name, conn.name)
        if existing_name is not None and existing_name != conn.name
        else None
    )
    return tuple(conns), next_default, renamed


def delete_connection_config(
    connections: Sequence[ConnectionInternal], default_name: str, name: str
) -> tuple[tuple[ConnectionInternal, ...], str]:
    """Remove one named connection; a removed default falls back to the first."""
    remaining = tuple(c for c in connections if c.name != name)
    if len(remaining) == len(connections):
        raise ValueError(f"unknown connection '{name}'")
    next_default = (
        default_name
        if any(c.name == default_name for c in remaining)
        else (remaining[0].name if remaining else "")
    )
    return remaining, next_default


def set_default_connection_config(connections: Sequence[ConnectionInternal], name: str) -> str:
    """Validate and return ``name`` as the default connection."""
    if not any(c.name == name for c in connections):
        raise ValueError(f"unknown connection '{name}'")
    return name


@dataclass(frozen=True)
class CoreInternal:
    """Runtime config values shared by the app config loader and SessionOrchestrator."""

    connections: tuple[ConnectionInternal, ...] = ()
    default_connection: str = ""
    compact_at_percent: int = COMPACT_PERCENT_DEFAULT

    def __post_init__(self) -> None:
        # Keep default_connection consistent with the saved connection list.
        if self.default_connection:
            names = {conn.name for conn in self.connections}
            if self.default_connection in names:
                return
        fallback = self.connections[0].name if self.connections else ""
        object.__setattr__(self, "default_connection", fallback)

    @property
    def default_connection_config(self) -> ConnectionInternal | None:
        """Return the active default connection, or None when unconfigured."""
        return self.resolve_connection()

    def resolve_connection(
        self,
        pinned_name: str = "",
    ) -> ConnectionInternal | None:
        """Resolve a pinned connection, falling back to the default/first."""
        return resolve_connection(
            self.connections,
            self.default_connection,
            pinned_name,
        )

    @classmethod
    def from_mapping(cls, data: Mapping[str, object]) -> CoreInternal:
        """Build core config from a raw JSON mapping, keeping valid values."""
        conns, default_connection = parse_connections(data)
        raw_compact = _positive_int(data.get("compact_at_percent"))
        compact_at_percent = (
            raw_compact
            if raw_compact is not None and raw_compact <= COMPACT_PERCENT_MAX
            else COMPACT_PERCENT_DEFAULT
        )
        return cls(
            connections=conns,
            default_connection=default_connection,
            compact_at_percent=compact_at_percent,
        )

    def to_mapping(self) -> dict[str, object]:
        """Serialize the core fields for ``config.json``."""
        return {
            "connections": [conn.to_mapping() for conn in self.connections],
            "default_connection": self.default_connection,
            "compact_at_percent": self.compact_at_percent,
        }


def _positive_int(value: object) -> int | None:
    """Accept real positive ints only; JSON true/false must not pass as 1/0."""
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        return None
    return value


def update_core_config(
    current: CoreInternal,
    *,
    compact_at_percent: int | None = None,
) -> CoreInternal:
    """Validate and apply partial runtime updates onto ``current``."""
    next_compact = current.compact_at_percent
    if compact_at_percent is not None:
        if isinstance(compact_at_percent, bool) or not (
            1 <= compact_at_percent <= COMPACT_PERCENT_MAX
        ):
            raise ValueError(f"compact_at_percent must be between 1 and {COMPACT_PERCENT_MAX}")
        next_compact = int(compact_at_percent)

    return replace(current, compact_at_percent=next_compact)


def load_core_config(path: Path) -> CoreInternal:
    """Load core config from the user JSON file, falling back to defaults."""
    try:
        data: object = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return CoreInternal()
    if not isinstance(data, dict):
        return CoreInternal()
    return CoreInternal.from_mapping(data)


def save_core_config(path: Path, config: CoreInternal) -> None:
    """Write core fields to the user JSON file, preserving unrelated keys."""
    write_json(path, config.to_mapping(), mode="merge")


def build_ephemeral_config(
    *,
    connections: Sequence[Mapping[str, object]] = (),
    default_connection: str | None = None,
    compact_at_percent: int | None = None,
) -> CoreInternal:
    """Validate and construct an in-memory CoreInternal for ephemeral engines."""
    parsed: list[ConnectionInternal] = []
    seen_names: set[str] = set()
    for item in connections:
        conn = validate_connection_spec(item)
        if conn.name in seen_names:
            raise ValueError(f"duplicate connection name '{conn.name}'")
        seen_names.add(conn.name)
        parsed.append(conn)

    base = update_core_config(CoreInternal(), compact_at_percent=compact_at_percent)

    resolved_default = ""
    if default_connection is not None:
        if not isinstance(default_connection, str):
            raise ValueError("default_connection must be a string")
        cleaned = default_connection.strip()
        if not cleaned:
            raise ValueError("default_connection must be a non-empty string")
        if cleaned not in seen_names:
            raise ValueError(f"unknown default_connection '{cleaned}'")
        resolved_default = cleaned

    return CoreInternal(
        connections=tuple(parsed),
        default_connection=resolved_default,
        compact_at_percent=base.compact_at_percent,
    )


class ConfigStore:
    """App-scoped external config source with synchronous change listeners.

    Either disk-backed (``path`` set) or pure in-memory (``path is None``).
    """

    def __init__(
        self,
        path: Path | None = None,
        *,
        config: CoreInternal | None = None,
    ) -> None:
        self._path = path
        if config is not None:
            self._config = config
        elif path is not None:
            self._config = load_core_config(path)
        else:
            self._config = CoreInternal()
        self._listeners: list[Callable[[CoreInternal, tuple[str, str] | None], None]] = []

    @property
    def config(self) -> CoreInternal:
        return self._config

    def subscribe(
        self, listener: Callable[[CoreInternal, tuple[str, str] | None], None]
    ) -> Callable[[], None]:
        self._listeners.append(listener)

        def unsubscribe() -> None:
            if listener in self._listeners:
                self._listeners.remove(listener)

        return unsubscribe

    def _notify(
        self,
        previous: CoreInternal,
        renamed_connection: tuple[str, str] | None = None,
    ) -> None:
        if self._config == previous:
            return
        for listener in list(self._listeners):
            try:
                listener(self._config, renamed_connection)
            except Exception:  # noqa: BLE001 - isolate subscriber errors
                pass

    def _commit(
        self,
        updated: CoreInternal,
        *,
        renamed_connection: tuple[str, str] | None = None,
    ) -> CoreInternal:
        previous = self._config
        if updated == previous:
            return self._config
        if self._path is not None:
            save_core_config(self._path, updated)
        self._config = updated
        self._notify(previous, renamed_connection=renamed_connection)
        return self._config

    def update(
        self,
        *,
        compact_at_percent: int | None = None,
    ) -> CoreInternal:
        updated = update_core_config(
            self._config,
            compact_at_percent=compact_at_percent,
        )
        return self._commit(updated)

    def set_connection_default_model(
        self,
        name: str,
        model: str,
        *,
        context_window: int | None = None,
    ) -> CoreInternal:
        """Update one saved connection's default model (and optional context window)."""
        if not isinstance(model, str):
            raise ValueError("model must be a string")
        cleaned_model = model.strip()
        next_window = (
            validate_context_window(context_window) if context_window is not None else None
        )
        conns = list(self._config.connections)
        index = next((i for i, c in enumerate(conns) if c.name == name), None)
        if index is None:
            raise ValueError(f"unknown connection '{name}'")
        existing = conns[index]
        conns[index] = replace(
            existing,
            default_model=cleaned_model,
            default_context_window=(
                next_window if next_window is not None else existing.default_context_window
            ),
        )
        return self._commit(replace(self._config, connections=tuple(conns)))

    def save_connection(
        self,
        spec: Mapping[str, object],
        *,
        existing_name: str | None = None,
        set_default: bool = False,
    ) -> CoreInternal:
        conns, default, renamed = save_connection_config(
            self._config.connections,
            self._config.default_connection,
            spec,
            existing_name=existing_name,
            set_default=set_default,
        )
        updated = replace(self._config, connections=conns, default_connection=default)
        return self._commit(updated, renamed_connection=renamed)

    def delete_connection(self, connection_name: str) -> CoreInternal:
        conns, default = delete_connection_config(
            self._config.connections,
            self._config.default_connection,
            connection_name,
        )
        updated = replace(self._config, connections=conns, default_connection=default)
        return self._commit(updated)

    def set_default_connection(self, connection_name: str) -> CoreInternal:
        default = set_default_connection_config(self._config.connections, connection_name)
        updated = replace(self._config, default_connection=default)
        return self._commit(updated)

    def replace(
        self,
        config: CoreInternal,
        *,
        renamed_connection: tuple[str, str] | None = None,
    ) -> None:
        self._commit(config, renamed_connection=renamed_connection)
