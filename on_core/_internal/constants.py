"""Cross-cutting constants, limits, timeouts, and default bounds.

Leaf module: imports only the standard library so tools, skills, permissions,
and session code can read limits without pulling in config I/O or providers.
"""

from __future__ import annotations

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

# Reasoning-effort values accepted by chat() (also exposed on Engine).
EFFORT_DEFAULT = "medium"
EFFORT_CHOICES = ("none", "low", "medium", "high", "xhigh", "max")
