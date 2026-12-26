"""Linux Bubblewrap shell sandbox backend (``bwrap``).

Pure stdlib, Linux-only. Kept separate from the macOS Seatbelt and Windows MXC
backends so each platform's probing, mount flags, and path rules stay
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
_FIXED_BWRAP = Path("/usr/bin/bwrap")
_TRUE_CANDIDATES = (Path("/usr/bin/true"), Path("/bin/true"))

# Read-only host root with minimal writable devices/proc and parent-death cleanup.
# Network is intentionally shared (no --unshare-net) to match macOS and Windows.
_BASE_ARGS: tuple[str, ...] = (
    "--ro-bind",
    "/",
    "/",
    "--dev",
    "/dev",
    "--tmpfs",
    "/dev/shm",
    "--unshare-pid",
    "--proc",
    "/proc",
    "--die-with-parent",
)

_USERNS_HINTS = (
    "permission denied",
    "operation not permitted",
    "uid map",
    "userns",
    "namespace",
)


# ---------------------------------------------------------------------------
# Path & binary discovery
# ---------------------------------------------------------------------------


def _validate_path(raw: Path | str) -> str:
    text = str(raw).strip()
    if any(ch in text for ch in ("\0", "\n", "\r")):
        raise ValueError(f"unsupported control character in sandbox path: {raw!r}")
    return text


def _dedupe_resolved(
    paths: Sequence[Path | str],
    *,
    existing_only: bool = False,
) -> tuple[Path, ...]:
    seen: set[str] = set()
    result: list[Path] = []
    for raw in paths:
        text = _validate_path(raw)
        if not text:
            continue
        try:
            resolved = Path(text).expanduser().resolve()
        except OSError:
            continue
        if existing_only and not resolved.is_dir():
            continue
        key = str(resolved)
        if key not in seen:
            seen.add(key)
            result.append(resolved)
    return tuple(result)


def resolve_bwrap() -> str | None:
    """Locate ``bwrap`` in ``PATH`` or at its standard ``/usr/bin/bwrap`` path."""
    return shutil.which("bwrap") or (str(_FIXED_BWRAP) if _FIXED_BWRAP.is_file() else None)


def _resolve_true() -> str:
    for candidate in _TRUE_CANDIDATES:
        if candidate.is_file():
            return str(candidate)
    return shutil.which("true") or "true"


def linux_temp_writable_dirs() -> tuple[Path, ...]:
    """Existing POSIX temp directories commonly needed by Linux shells and tools."""
    candidates: list[Path | str] = ["/tmp", tempfile.gettempdir()]
    tmpdir = os.environ.get("TMPDIR", "").strip()
    if tmpdir:
        candidates.append(tmpdir)
    return _dedupe_resolved(candidates, existing_only=True)


# ---------------------------------------------------------------------------
# Argument builder, probe, and command wrap
# ---------------------------------------------------------------------------


def bwrap_args(writable_dirs: Sequence[Path | str]) -> tuple[str, ...]:
    """Build ``bwrap`` arguments allowing reads/network and limiting writes."""
    args = list(_BASE_ARGS)
    for directory in _dedupe_resolved(writable_dirs):
        path_str = str(directory)
        args.extend(("--bind", path_str, path_str))
    return tuple(args)


def probe_bwrap() -> tuple[bool, str, str | None]:
    """Probe Linux Bubblewrap availability: ``(enabled, reason, executable)``."""
    exe = resolve_bwrap()
    if exe is None:
        return False, "bwrap not found (install bubblewrap)", None
    try:
        completed = subprocess.run(
            [exe, *_BASE_ARGS, "--", _resolve_true()],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            timeout=_PROBE_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False, "bwrap unavailable", None
    if completed.returncode != 0:
        err = (completed.stderr or "").lower()
        if any(hint in err for hint in _USERNS_HINTS):
            return False, "bwrap blocked by kernel/AppArmor user namespaces", None
        return False, "bwrap unavailable", None
    return True, "", exe


def wrap_bwrap(
    executable: str,
    argv: Sequence[str],
    writable_dirs: Sequence[Path | str],
) -> tuple[str, ...]:
    """Wrap a POSIX command argv with ``bwrap <args> -- <argv>``."""
    roots = (*linux_temp_writable_dirs(), *writable_dirs)
    return (executable, *bwrap_args(roots), "--", *argv)
