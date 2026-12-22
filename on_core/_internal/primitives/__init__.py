"""Primitives layer: pure, domain-agnostic OS and filesystem primitives.

Zero business domain logic (Python standard library only):
- persistence.py: `.on-harness/` path layout (``DataPaths``) and atomic
  JSON/text read-write primitives shared by every domain store above
- shell_env.py: cached login-shell environment snapshot for subprocesses
"""
