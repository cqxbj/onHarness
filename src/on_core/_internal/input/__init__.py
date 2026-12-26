"""Input layer: user input parsing and full model input assembly.

Owns both user-side input normalization and the model's full context window:
- commands.py: slash-command tree and ``@file`` mention validation/completion
- messages.py: conversation message history (``Messages``), compaction, and
  token/cache accounting
- tool_schemas.py: static model-facing tool schemas derived directly from
  ``actions/tools`` (and schema token estimation)
- prompt.py: pure system-prompt and per-turn ``<agent status>`` templates
- agent.py: ``AgentProfile`` presets and workspace ``AGENTS.md`` loading
"""
