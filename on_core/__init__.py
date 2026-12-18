"""onHarness core: minimal public entry point for all frontends and hosts.

Frontends depend on only two classes — ``Engine`` (app coordinator) and
``Session`` (one conversation) — plus ``__version__``. Every option, status,
and data payload crosses this boundary through ``Engine`` / ``Session`` methods
as plain Python built-in data (dicts / tuples / primitives).
"""

from .engine import Engine
from .session import Session
from .version import __version__

__all__ = [
    "__version__",
    "Engine",
    "Session",
]
