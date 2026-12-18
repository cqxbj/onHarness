"""Remote-model module: named connections and the live LLM client.

Layout:
- ``connections.py``: connection record, provider presets, resolution, and
  ``config.json`` connection edits.
- ``client.py``: ``LLMClient`` — one resolved connection plus its provider
  client, streaming/retry logic, transport quirks.

``LLMClient`` is exported lazily so importing connection helpers (``config.py``)
does not load the OpenAI/httpx transport.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..constants import EFFORT_CHOICES, EFFORT_DEFAULT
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

if TYPE_CHECKING:
    from .client import LLMClient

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


def __getattr__(name: str) -> object:
    if name == "LLMClient":
        from .client import LLMClient

        return LLMClient
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
