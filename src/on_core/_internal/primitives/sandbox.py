"""OS-level shell sandbox facade: dispatches to platform-specific backends.

Pure stdlib, zero domain logic. Platform implementations live in dedicated
sibling modules so macOS, Linux, and Windows logic never interleave:

- **macOS (`_sandbox_macos.py`)**: Seatbelt via ``/usr/bin/sandbox-exec``.
- **Linux (`_sandbox_linux.py`)**: Bubblewrap via ``bwrap``.
- **Windows (`_sandbox_windows.py`)**: MXC ProcessContainer via
  ``wxc-exec.exe --config-env``.
- **Other OSes**: explicit ``enabled=False`` fallback; commands run unchanged.

All enabled backends enforce the same contract: reads and network stay allowed,
while shell writes are restricted to the session workspace and temp
directories. Set ``ON_HARNESS_SANDBOX=off`` to disable globally.
"""

from __future__ import annotations

import os
import platform
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from . import _sandbox_linux as _linux
from . import _sandbox_macos as _macos
from . import _sandbox_windows as _windows
from ._sandbox_linux import bwrap_args
from ._sandbox_macos import seatbelt_profile
from ._sandbox_windows import MXC_CONFIG_ENV_VAR, WXC_EXEC_ENV_VAR, mxc_request

__all__ = [
    "MXC_CONFIG_ENV_VAR",
    "SANDBOX_ENV_VAR",
    "WXC_EXEC_ENV_VAR",
    "SandboxStatus",
    "bwrap_args",
    "clear_sandbox_cache",
    "install_windows_sandbox",
    "mxc_request",
    "sandbox_status",
    "seatbelt_profile",
    "wrap_command",
    "wrap_windows_shell",
]

SANDBOX_ENV_VAR = "ON_HARNESS_SANDBOX"
_DISABLE_VALUES = frozenset({"off", "0", "false", "no"})

_cached_status: SandboxStatus | None = None
_cached_executable: str | None = None


@dataclass(frozen=True, slots=True)
class SandboxStatus:
    """Point-in-time availability and active backend of the shell sandbox."""

    enabled: bool
    backend: str = ""
    reason: str = ""
    installable: bool = False


def _probe_platform() -> tuple[SandboxStatus, str | None]:
    """Probe the active OS backend once and return ``(status, executable)``."""
    if os.environ.get(SANDBOX_ENV_VAR, "").strip().lower() in _DISABLE_VALUES:
        return SandboxStatus(enabled=False, reason=f"Disabled by {SANDBOX_ENV_VAR}"), None

    # --- macOS: Seatbelt (/usr/bin/sandbox-exec) ---
    if sys.platform == "darwin":
        ok, reason, exe = _macos.probe_seatbelt()
        return SandboxStatus(enabled=ok, backend="seatbelt" if ok else "", reason=reason), exe

    # --- Linux: Bubblewrap (bwrap) ---
    if sys.platform.startswith("linux"):
        ok, reason, exe = _linux.probe_bwrap()
        return SandboxStatus(enabled=ok, backend="bwrap" if ok else "", reason=reason), exe

    # --- Windows: MXC ProcessContainer (wxc-exec.exe) ---
    if sys.platform == "win32":
        ok, reason, exe, installable = _windows.probe_mxc()
        return (
            SandboxStatus(
                enabled=ok,
                backend="mxc" if ok else "",
                reason=reason,
                installable=installable,
            ),
            exe,
        )

    # --- Other platforms: explicit unavailable fallback ---
    os_name = platform.system() or sys.platform
    return SandboxStatus(enabled=False, reason=f"Unsupported OS ({os_name})"), None


def sandbox_status() -> SandboxStatus:
    """Return the cached shell sandbox status, probing once on first call."""
    global _cached_status, _cached_executable
    if _cached_status is None:
        _cached_status, _cached_executable = _probe_platform()
    return _cached_status


def clear_sandbox_cache() -> None:
    """Clear the cached probe result (for tests)."""
    global _cached_status, _cached_executable
    _cached_status = None
    _cached_executable = None


def install_windows_sandbox(
    *,
    on_progress: Callable[[int, int], None] | None = None,
) -> SandboxStatus:
    """Install standalone ``wxc-exec.exe`` on Windows and re-probe availability."""
    if sys.platform != "win32":
        raise RuntimeError("MXC shell sandbox installation is only supported on Windows.")
    _windows.install_wxc_exec(on_progress=on_progress)
    clear_sandbox_cache()
    return sandbox_status()


# ---------------------------------------------------------------------------
# POSIX command wrapping (macOS Seatbelt / Linux Bubblewrap)
# ---------------------------------------------------------------------------


def wrap_command(
    argv: Sequence[str],
    writable_dirs: Sequence[Path | str],
    *,
    enabled: bool = True,
) -> tuple[str, ...]:
    """Wrap POSIX ``argv`` with the active sandbox, or return unchanged when off."""
    if not enabled:
        return tuple(argv)
    status = sandbox_status()
    if not status.enabled or not _cached_executable:
        return tuple(argv)
    if status.backend == "seatbelt":
        return _macos.wrap_seatbelt(_cached_executable, argv, writable_dirs)
    if status.backend == "bwrap":
        return _linux.wrap_bwrap(_cached_executable, argv, writable_dirs)
    return tuple(argv)


# ---------------------------------------------------------------------------
# Windows command wrapping (cmd command -> wxc-exec.exe --config-env + env)
# ---------------------------------------------------------------------------


def wrap_windows_shell(
    command: str,
    cwd: Path | str,
    writable_dirs: Sequence[Path | str],
    *,
    enabled: bool = True,
    comspec: str | None = None,
) -> tuple[tuple[str, ...], dict[str, str]] | None:
    """Return ``(argv, extra_env)`` for Windows MXC, or ``None`` when off/unavailable."""
    if not enabled:
        return None
    status = sandbox_status()
    if not status.enabled or status.backend != "mxc" or not _cached_executable:
        return None
    return _windows.wrap_mxc(
        _cached_executable,
        command,
        cwd,
        writable_dirs,
        comspec=comspec,
    )
