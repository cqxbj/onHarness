"""onHarness core: minimal public entry point for all frontends and hosts.

Frontends depend on ``Engine`` (app coordinator), ``Session`` (one coding
conversation), ``BrowserSession`` (one standalone Browser Use conversation),
``events`` (typed event dataclasses used by frontends / hook handlers),
``views`` (read-only dataclasses returned by API methods), and
``__version__``. Query and configuration results are frozen dataclasses from
``on_core.views``; session events are frozen dataclasses from
``on_core.events``. Simple values (warnings, paths, counts) stay plain Python
built-ins.
"""

from . import events, views
from .browser_session import BrowserSession
from .engine import Engine
from .session import Session
from .version import __version__

__all__ = [
    "__version__",
    "BrowserSession",
    "Engine",
    "Session",
    "events",
    "views",
]
