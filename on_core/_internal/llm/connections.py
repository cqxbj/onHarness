"""Named LLM connections: presets, data model, resolution, and config edits.

This module owns everything about a connection. Its only boundaries:

Entry:
- ``parse_connections(data)`` reads ``connections`` / ``default_connection``
  from the raw ``config.json`` mapping (called by ``CoreConfig.from_mapping``).
- ``save_connection_config`` / ``delete_connection_config`` /
  ``set_default_connection_config`` are the edits the Engine applies.
- ``resolve_connection`` is the single lookup used by sessions and the factory.

Exit:
- ``client.LLMClient(connection)`` is the live remote-model connection used
  for chat; it owns the model name and rebuilds its provider client on
  endpoint changes.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from urllib.parse import urlparse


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

    def to_mapping(self) -> dict[str, str]:
        """Serialize one connection for ``config.json``."""
        return {
            "name": self.name,
            "provider": self.provider,
            "base_url": self.base_url,
            "model": self.model,
            "api_key": self.api_key,
        }


def parse_connection(data: Mapping[str, object]) -> ConnectionConfig:
    """Validate and normalize one raw connection mapping."""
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


def parse_connections(
    data: Mapping[str, object],
) -> tuple[tuple[ConnectionConfig, ...], str]:
    """Read validated connections and the effective default from a config mapping.

    Invalid entries are dropped; duplicate names keep the first; a default that
    is not listed falls back to the first connection.
    """
    conns: dict[str, ConnectionConfig] = {}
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
    default_connection = (
        requested_default if requested_default in conns else next(iter(conns), "")
    )
    return tuple(conns.values()), default_connection


def find_connection(
    connections: Sequence[ConnectionConfig], name: str
) -> ConnectionConfig | None:
    """Return the saved connection named ``name``, or None."""
    if not name:
        return None
    return next((conn for conn in connections if conn.name == name), None)


def resolve_connection(
    connections: Sequence[ConnectionConfig],
    default_name: str = "",
    pinned_name: str = "",
) -> ConnectionConfig | None:
    """Resolve pinned -> default -> first, or None when no connections exist."""
    if pinned_name:
        match = find_connection(connections, pinned_name)
        if match is not None:
            return match
    default = find_connection(connections, default_name)
    return default if default is not None else (connections[0] if connections else None)


_CONNECTION_FIELDS = ("name", "provider", "base_url", "model", "api_key")


def save_connection_config(
    connections: Sequence[ConnectionConfig],
    default_name: str,
    connection: Mapping[str, object],
    *,
    existing_name: str | None = None,
    set_default: bool = False,
) -> tuple[tuple[ConnectionConfig, ...], str, tuple[str, str] | None]:
    """Validate and add or update one named connection.

    Returns ``(connections, default_name, renamed)`` where ``renamed`` is
    ``(old_name, new_name)`` when an existing connection was renamed, else None.
    """
    if not isinstance(connection, Mapping):
        raise ValueError("connection spec must be a mapping")
    unknown = sorted(
        str(key) for key in connection if key not in _CONNECTION_FIELDS
    )
    if unknown:
        raise ValueError(f"unknown connection field(s): {', '.join(unknown)}")
    conn = parse_connection(connection)
    if not conn.model:
        raise ValueError("model is required")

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
    if conn.name != existing_name and any(c.name == conn.name for c in conns):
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
    connections: Sequence[ConnectionConfig], default_name: str, name: str
) -> tuple[tuple[ConnectionConfig, ...], str]:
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


def set_default_connection_config(
    connections: Sequence[ConnectionConfig], name: str
) -> str:
    """Validate and return ``name`` as the default connection."""
    if not any(c.name == name for c in connections):
        raise ValueError(f"unknown connection '{name}'")
    return name
