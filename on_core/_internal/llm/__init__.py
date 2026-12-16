"""Remote-model module: named connections and the live LLM client.

Layout:
- ``connections.py``: connection record, provider presets, resolution, and
  ``config.json`` connection edits.
- ``client.py``: ``LLMClient`` — one resolved connection plus its provider
  client, streaming/retry logic, transport quirks, and effort choices.

Other ``_internal`` modules import the remote-model surface from this package.
"""

from __future__ import annotations

from .client import (
    EFFORT_CHOICES,
    EFFORT_DEFAULT,
    LLMClient,
)
from .connections import (
    PROVIDER_LABELS,
    PROVIDER_PRESETS,
    ConnectionConfig,
    delete_connection_config,
    find_connection,
    parse_connections,
    resolve_connection,
    save_connection_config,
    set_default_connection_config,
)

__all__ = [
    "ConnectionConfig",
    "EFFORT_CHOICES",
    "EFFORT_DEFAULT",
    "LLMClient",
    "PROVIDER_LABELS",
    "PROVIDER_PRESETS",
    "delete_connection_config",
    "find_connection",
    "parse_connections",
    "resolve_connection",
    "save_connection_config",
    "set_default_connection_config",
]
