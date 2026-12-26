"""macOS Seatbelt shell sandbox backend (``/usr/bin/sandbox-exec``).

Pure stdlib, macOS-only. Kept separate from the Linux Bubblewrap and Windows
MXC backends so each platform's probing, profile syntax, and path rules stay
self-contained.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from collections.abc import Sequence
from pathlib import Path

_PROBE_TIMEOUT_S = 3.0
_FIXED_SANDBOX_EXEC = Path("/usr/bin/sandbox-exec")
_FIXED_TRUE = Path("/usr/bin/true")
_PROBE_PROFILE = "(version 1)(allow default)(deny file-write*)"

_PROFILE_HEADER: tuple[str, ...] = (
    "(version 1)",
    "(allow default)",
    "(deny file-write*)",
    "(allow file-write*",
    '  (literal "/dev/null")',
    '  (literal "/dev/zero")',
    '  (literal "/dev/tty")',
    '  (literal "/dev/dtracehelper")',
    '  (regex #"^/dev/fd/")',
)


# ---------------------------------------------------------------------------
# Path & binary discovery
# ---------------------------------------------------------------------------


def _escape_sbpl_string(value: str) -> str:
    if any(ch in value for ch in ("\0", "\n", "\r")):
        raise ValueError(f"unsupported control character in sandbox path: {value!r}")
    return value.replace("\\", "\\\\").replace('"', '\\"')


def _dedupe_resolved(paths: Sequence[Path | str]) -> tuple[Path, ...]:
    seen: set[str] = set()
    result: list[Path] = []
    for raw in paths:
        text = str(raw).strip()
        if any(ch in text for ch in ("\0", "\n", "\r")):
            raise ValueError(f"unsupported control character in sandbox path: {raw!r}")
        if not text:
            continue
        try:
            resolved = Path(text).expanduser().resolve()
        except OSError:
            continue
        key = str(resolved)
        if key not in seen:
            seen.add(key)
            result.append(resolved)
    return tuple(result)


def resolve_sandbox_exec() -> str | None:
    """Locate ``sandbox-exec`` at its fixed macOS path or in ``PATH``."""
    if _FIXED_SANDBOX_EXEC.is_file():
        return str(_FIXED_SANDBOX_EXEC)
    return shutil.which("sandbox-exec")


def macos_temp_writable_dirs() -> tuple[Path, ...]:
    """Canonical POSIX temp directories commonly needed by macOS shells/tools."""
    candidates: list[Path | str] = ["/tmp", "/private/tmp", tempfile.gettempdir()]
    tmpdir = os.environ.get("TMPDIR", "").strip()
    if tmpdir:
        candidates.append(tmpdir)
    return _dedupe_resolved(candidates)


# ---------------------------------------------------------------------------
# Profile builder, probe, and command wrap
# ---------------------------------------------------------------------------


def seatbelt_profile(writable_dirs: Sequence[Path | str]) -> str:
    """Build an SBPL profile allowing reads/network and limiting writes."""
    subpaths = [
        f'  (subpath "{_escape_sbpl_string(str(d))}")' for d in _dedupe_resolved(writable_dirs)
    ]
    return "\n".join((*_PROFILE_HEADER, *subpaths, ")"))


def probe_seatbelt() -> tuple[bool, str, str | None]:
    """Probe macOS Seatbelt availability: ``(enabled, reason, executable)``."""
    exe = resolve_sandbox_exec()
    if exe is None:
        return False, "sandbox-exec not found", None
    true_bin = str(_FIXED_TRUE) if _FIXED_TRUE.is_file() else (shutil.which("true") or "true")
    try:
        completed = subprocess.run(
            [exe, "-p", _PROBE_PROFILE, true_bin],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=_PROBE_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False, "sandbox-exec unavailable", None
    if completed.returncode != 0:
        return False, "sandbox-exec unavailable", None
    return True, "", exe


def wrap_seatbelt(
    executable: str,
    argv: Sequence[str],
    writable_dirs: Sequence[Path | str],
) -> tuple[str, ...]:
    """Wrap a POSIX command argv with ``sandbox-exec -p <profile>``."""
    roots = (*macos_temp_writable_dirs(), *writable_dirs)
    return (executable, "-p", seatbelt_profile(roots), *argv)
