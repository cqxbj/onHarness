"""Guardrails layer.

Owns minimal security and lifecycle guardrails:
- permissions.py: mode table, shell wildcard matcher, and 6-step decision engine
- permissions_store.py: permissions.json I/O and stat cache
- hooks.py: app-global lifecycle hooks with veto and error isolation
"""
