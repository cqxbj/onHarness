"""Cross-cutting constants, limits, timeouts, and default bounds.

Leaf module: imports only the standard library so tools, skills, permissions,
and session code can read limits without pulling in config I/O or providers.
"""

from __future__ import annotations

# ---------------------------------------------------------------------------
# Context window & compaction policy
# ---------------------------------------------------------------------------

WINDOW_DEFAULT = 300_000
WINDOW_MAX = 1_000_000

# Soft trigger default and upper bound: leave >=10% free for compaction output.
COMPACT_PERCENT_DEFAULT = 80
COMPACT_PERCENT_MAX = 90

# ---------------------------------------------------------------------------
# Agent & tool defaults
# ---------------------------------------------------------------------------

DEFAULT_MAX_STEPS = 300
SUBAGENT_MAX_STEPS = 100
BACKGROUND_TASK_MAX_RUNNING = 5
PARALLEL_TOOL_MAX = 4
SUBAGENT_TIMEOUT_S = 600
ASK_USER_TIMEOUT_S = 300
WEB_SEARCH_DEFAULT_ENABLED = False

# Shared model-facing output cap (head 70% + tail 30% plus a marker).
MAX_OUTPUT_CHARS = 60_000
READ_DEFAULT_LIMIT = 5_000

# Hook handler failures retained by HookDispatcher (oldest dropped first).
HOOK_ERROR_MAX = 50

# Reasoning-effort values accepted by chat() (also exposed on Engine).
EFFORT_DEFAULT = "medium"
EFFORT_CHOICES = ("none", "low", "medium", "high", "xhigh", "max")

# ---------------------------------------------------------------------------
# Long-term user memories
# ---------------------------------------------------------------------------

MEMORY_CONTENT_MAX_CHARS = 1000
MEMORY_TAGS_MAX = 8
MEMORY_TAG_MAX_CHARS = 32
MEMORY_ENTRIES_MAX = 500
MEMORY_PROMPT_MAX_ITEMS = 10
MEMORY_PROMPT_MAX_CHARS = 6000
MEMORY_SEARCH_MAX_RESULTS = 20
