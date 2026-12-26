"""Primitives layer: pure, domain-agnostic OS, filesystem, and async primitives.

Zero business domain logic (Python standard library only):
- persistence.py: `.on-harness/` path layout (``DataPaths``) and atomic
  JSON/text read-write primitives shared by every domain store above
- shell_env.py: cached login-shell environment snapshot for subprocesses
- sandbox.py: optional OS-level shell sandbox facade dispatching to
  `_sandbox_macos.py` (macOS Seatbelt) and `_sandbox_windows.py` (Windows MXC)
- tasks.py: generic in-memory background asyncio task registry
"""
