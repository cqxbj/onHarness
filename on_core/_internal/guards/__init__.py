"""Guardrails layer.

Owns pure security and lifecycle guardrails:
- permissions_decision.py: pure tool permission decision engine
- permissions_rules.py: rule model, defaults, and shell pattern compiler
- permissions_store.py: permissions.json I/O, cache, and session-allow codec
- hooks.py: app-global lifecycle hooks with veto and error isolation
"""
