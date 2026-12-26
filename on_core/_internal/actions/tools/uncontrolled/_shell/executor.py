"""Local shell execution.

Call flow
---------
::

    turn.execute_tool(tools, "shell", args, outputs_dir=outputs_dir)
      -> bound shell function -> run_local_shell(...)
      -> ShellResult -> shell.format_shell_result(result, timeout_ms)

``session/turn.py`` decides *whether* a tool may run. This module decides *how*
a shell command runs.

The command environment comes from ``shell_env.shell_environment()``: a
one-time login-shell snapshot on POSIX, or the inherited environment on Windows
and when the probe is disabled. ``bash -c`` itself never reads rc files.
"""

from __future__ import annotations

import asyncio
import locale
import os
import shutil
import signal
import sys
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import BinaryIO

from .....primitives.sandbox import wrap_command, wrap_windows_shell
from .....primitives.shell_env import shell_environment

# Bound taskkill cleanup so a wedged process tree cannot stall the turn.
_TASKKILL_TIMEOUT_S = 5.0

# Shell output retention budgets, bytes per stream. The read loop keeps the
# first _HEAD_BYTES plus a rolling window of the last _TAIL_BYTES and discards
# the middle, so memory stays constant regardless of how much a command
# prints. Sized to cover the model-facing character slice even in the worst
# case of 4 bytes per UTF-8 char (40k chars -> 160KB, 18k -> 72KB).
_HEAD_BYTES = 192 * 1024
_TAIL_BYTES = 96 * 1024
# Smaller than _TAIL_BYTES so no single chunk can exceed the tail budget.
_READ_CHUNK = 16 * 1024
# Hard cap on a single spilled shell output file so a runaway command (e.g. yes)
# cannot exhaust local disk space.
SHELL_SPILL_MAX_BYTES = 50 * 1024 * 1024
# Output written after the command exits (by processes it left running) is not
# part of its result; bound the wait for pipe EOF so a background process
# holding the pipe cannot stall the turn.
_EXIT_DRAIN_GRACE_S = 2.0


# ===========================================================================
# Public data types
# ===========================================================================


@dataclass(frozen=True)
class ShellResult:
    """Outcome of one shell command.

    ``output`` is combined stdout+stderr, already decoded and bounded: when a
    stream exceeds the retention budget its middle bytes are read (to keep the
    pipe flowing) and discarded. ``truncated`` says that happened and
    ``omitted_bytes`` counts the discarded bytes. ``exit_code`` is the shell's
    status, or None when the command was killed by timeout. Backends do not
    format this for the model; the shell tool's ``format_shell_result()`` does
    that so every backend returns the same shape.
    """

    output: str
    exit_code: int | None
    timed_out: bool = False
    truncated: bool = False
    omitted_bytes: int = 0
    spill_path: Path | None = None
    spill_lines: int = 0
    spill_capped: bool = False


# ===========================================================================
# Output decoding and process lifecycle
# ===========================================================================


def _decode_output(data: bytes) -> str:
    """Decode command output as UTF-8, falling back to the locale encoding.

    Many tools emit UTF-8 regardless of locale, while native Windows commands
    emit the ANSI code page (for example GBK on Chinese Windows). Trying
    strict UTF-8 first keeps both readable; the fallback replaces any bytes
    the locale encoding cannot map.
    """
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode(
            locale.getpreferredencoding(False) or "utf-8",
            errors="replace",
        )


async def _kill_process_group(proc: asyncio.subprocess.Process) -> None:
    """Kill the command's whole process group, including grandchildren.

    A shell command such as ``pytest`` or ``npm`` runs as a child/grandchild of
    the process started here. Killing only the direct child orphans the real
    command. On POSIX the child leads a new session, so ``killpg`` reaps the
    tree. On Windows, ``taskkill /T`` walks the process tree and is bounded so
    cleanup cannot stall the turn.

    No early return on ``proc.returncode``: the leader may have exited while
    grandchildren still hold the pipes (post-exit drain). The group id stays
    valid until every member dies, so killpg must still run; an empty group
    raises ProcessLookupError, which is swallowed below.
    """
    try:
        if sys.platform == "win32":
            killer = await asyncio.create_subprocess_exec(
                "taskkill",
                "/F",
                "/T",
                "/PID",
                str(proc.pid),
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            try:
                await asyncio.wait_for(killer.wait(), _TASKKILL_TIMEOUT_S)
            except asyncio.TimeoutError:
                killer.kill()
                await killer.wait()
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        pass


@dataclass
class _StreamCapture:
    """Bounded collector for one pipe: the first head bytes plus a rolling tail."""

    head: bytearray = field(default_factory=bytearray)
    tail: deque[bytes] = field(default_factory=deque)
    tail_bytes: int = 0
    total: int = 0

    def feed(self, chunk: bytes) -> None:
        self.total += len(chunk)
        if len(self.head) < _HEAD_BYTES:
            self.head += chunk[: _HEAD_BYTES - len(self.head)]
        self.tail.append(chunk)
        self.tail_bytes += len(chunk)
        while self.tail_bytes > _TAIL_BYTES and len(self.tail) > 1:
            self.tail_bytes -= len(self.tail.popleft())

    def snapshot(self) -> tuple[bytes, bytes, int]:
        return bytes(self.head), b"".join(self.tail), self.total

    def lossless_bytes(self) -> bytes:
        """All captured bytes while ``total <= _HEAD_BYTES + _TAIL_BYTES``."""
        head, tail, total = self.snapshot()
        overlap = max(0, len(head) + len(tail) - total)
        return head + tail[overlap:]


async def _drain_stream(
    stream: asyncio.StreamReader,
    capture: _StreamCapture,
    on_chunk: Callable[[_StreamCapture, bytes], None] | None = None,
) -> None:
    """Read one pipe to EOF, keeping only the bounded windows.

    Every byte must be read: a full pipe blocks the child on write. Reading
    and retaining are separate concerns here - the middle bytes are consumed
    and dropped immediately (or streamed to a spill file when configured).
    """
    while chunk := await stream.read(_READ_CHUNK):
        if on_chunk is not None:
            on_chunk(capture, chunk)
        capture.feed(chunk)


async def _drain_after_exit(readers: list[asyncio.Task[None]]) -> None:
    """Reap the pipe readers once the command has exited.

    Pipes close when the process group is gone, so this is normally instant.
    A background process the command left behind may still hold a pipe; the
    bounded grace turns that into "report what the command itself produced"
    instead of waiting forever for EOF.
    """
    try:
        await asyncio.wait_for(asyncio.gather(*readers), _EXIT_DRAIN_GRACE_S)
    except TimeoutError:
        # wait_for cancelled the gather, which cancelled the readers.
        await asyncio.gather(*readers, return_exceptions=True)


def _compose_result(
    out: _StreamCapture,
    err: _StreamCapture,
    *,
    exit_code: int | None,
    timed_out: bool = False,
    spill_path: Path | None = None,
    spill_lines: int = 0,
    spill_capped: bool = False,
) -> ShellResult:
    """Rebuild the retained output from the head/tail views of each stream.

    The views overlap when a stream is shorter than their combined budget.
    Both describe known offsets of the same byte stream, so the duplicated
    prefix is removed by length arithmetic - never by comparing content, since
    legitimate repeated output must survive.
    """
    parts: list[str] = []
    omitted = 0
    truncated = False
    for capture in (out, err):
        head, tail, total = capture.snapshot()
        overlap = max(0, len(head) + len(tail) - total)
        kept = head + tail[overlap:]
        truncated = truncated or total > _HEAD_BYTES + _TAIL_BYTES
        omitted += total - len(kept)
        # Decode after the byte-level splice: a character cut by the head/tail
        # junction is whole again; only real truncation splits one in half.
        parts.append(_decode_output(kept))
    return ShellResult(
        output=parts[0] + parts[1],
        exit_code=exit_code,
        timed_out=timed_out,
        truncated=truncated,
        omitted_bytes=omitted,
        spill_path=spill_path,
        spill_lines=spill_lines,
        spill_capped=spill_capped,
    )


async def _wait_for_process(
    proc: asyncio.subprocess.Process,
    timeout_s: float,
    *,
    spill_path: Path | None = None,
) -> ShellResult:
    """Wait for a spawned command and normalize timeout/cancellation.

    - normal exit -> bounded combined output plus exit code;
    - timeout -> kill the process group, reap it, and return the output
      captured so far with ``timed_out`` set;
    - cancellation (desktop Stop) -> kill/reap and re-raise ``CancelledError``
      so the turn loop can propagate the stop.

    Pipes are drained concurrently while the command runs. The timeout wraps
    only ``proc.wait()``: cancelling it must not cancel the readers, or the
    output captured so far would be lost with the timeout. When ``spill_path``
    is supplied and either stream exceeds the in-memory retention window, the
    full byte stream is lazily spilled to disk (0600, capped at
    ``SHELL_SPILL_MAX_BYTES``) right before any middle bytes would be dropped.
    """
    if proc.stdout is None or proc.stderr is None:
        raise RuntimeError("shell process was started without pipes")
    out = _StreamCapture()
    err = _StreamCapture()

    active_spill_path = spill_path
    spill_handle: BinaryIO | None = None
    spill_bytes = 0
    spill_newlines = 0
    spill_last_byte = b""
    spill_capped = False

    def _write_spill(chunk: bytes) -> None:
        nonlocal spill_bytes, spill_newlines, spill_last_byte, spill_capped
        if spill_handle is None or not chunk or spill_capped:
            return
        remaining = SHELL_SPILL_MAX_BYTES - spill_bytes
        if len(chunk) > remaining:
            chunk = chunk[:remaining]
            spill_capped = True
        if not chunk:
            return
        spill_handle.write(chunk)
        spill_bytes += len(chunk)
        spill_newlines += chunk.count(b"\n")
        spill_last_byte = chunk[-1:]

    def _on_chunk(capture: _StreamCapture, chunk: bytes) -> None:
        nonlocal active_spill_path, spill_handle
        if active_spill_path is None:
            return
        try:
            if spill_handle is not None:
                _write_spill(chunk)
                return
            if capture.total + len(chunk) <= _HEAD_BYTES + _TAIL_BYTES:
                return
            # Lazily open the spill file right before the first byte would be
            # dropped; flush both lossless buffers first so nothing is lost.
            active_spill_path.parent.mkdir(parents=True, exist_ok=True)
            try:
                active_spill_path.parent.chmod(0o700)
            except OSError:
                pass
            fd = os.open(
                active_spill_path,
                os.O_WRONLY | os.O_CREAT | os.O_TRUNC,
                0o600,
            )
            spill_handle = os.fdopen(fd, "wb")
            _write_spill(out.lossless_bytes())
            _write_spill(err.lossless_bytes())
            _write_spill(chunk)
        except OSError:
            # Best-effort spill: a disk error must not abort the shell command.
            if spill_handle is not None:
                try:
                    spill_handle.close()
                except OSError:
                    pass
                spill_handle = None
            try:
                active_spill_path.unlink(missing_ok=True)
            except OSError:
                pass
            active_spill_path = None

    def _close_spill(*, unlink: bool = False) -> tuple[Path | None, int, bool]:
        nonlocal spill_handle
        opened = spill_handle is not None
        if spill_handle is not None:
            try:
                spill_handle.close()
            except OSError:
                pass
            spill_handle = None
        if unlink and opened and active_spill_path is not None:
            try:
                active_spill_path.unlink(missing_ok=True)
            except OSError:
                pass
            return None, 0, False
        if not opened or active_spill_path is None:
            return None, 0, False
        total_lines = spill_newlines + (1 if spill_bytes > 0 and spill_last_byte != b"\n" else 0)
        return active_spill_path, total_lines, spill_capped

    readers = [
        asyncio.create_task(_drain_stream(proc.stdout, out, _on_chunk)),
        asyncio.create_task(_drain_stream(proc.stderr, err, _on_chunk)),
    ]
    try:
        await asyncio.wait_for(proc.wait(), timeout_s)
        # Inside the try on purpose: a Stop arriving during this post-exit
        # drain must still kill the leftover process group, exactly as it did
        # when communicate() (which also waits for EOF) sat inside the try.
        # _drain_after_exit swallows its own grace timeout, so only the
        # proc.wait() timeout reaches the TimeoutError branch below.
        await _drain_after_exit(readers)
    except TimeoutError:
        # The child is still alive. Kill the whole group before reaping so
        # grandchildren are not orphaned.
        await _kill_process_group(proc)
        await proc.wait()
        await _drain_after_exit(readers)
        spilled, lines, capped = _close_spill()
        return _compose_result(
            out,
            err,
            exit_code=None,
            timed_out=True,
            spill_path=spilled,
            spill_lines=lines,
            spill_capped=capped,
        )
    except asyncio.CancelledError:
        # Stop must actually stop the command, not just abandon the await.
        await _kill_process_group(proc)
        await proc.wait()
        for reader in readers:
            reader.cancel()
        await asyncio.gather(*readers, return_exceptions=True)
        _close_spill(unlink=True)
        raise
    # stdout and stderr are concatenated in exit order; decoding tolerates
    # UTF-8 tools and native Windows code pages.
    spilled, lines, capped = _close_spill()
    return _compose_result(
        out,
        err,
        exit_code=proc.returncode,
        spill_path=spilled,
        spill_lines=lines,
        spill_capped=capped,
    )


# ===========================================================================
# Command shell: non-interactive bash
# ===========================================================================

# The project deliberately executes commands with bash only. There is no
# /bin/sh or zsh fallback: if bash is missing, failing loudly is safer than
# silently changing shell semantics.
#
# bash is resolved lazily on the first command, not at import: the login-shell
# environment snapshot (which may add the directory holding bash to PATH) is
# only ready once a session starts. The result is cached for the process
# because the snapshot PATH is fixed (BUG-009).
_FIXED_BASH = Path("/bin/bash")
_resolved_bash: str | None = None


def _resolve_bash(env: dict[str, str]) -> str:
    """Return the bash executable, resolving once from the snapshot PATH.

    ``/bin/bash`` wins when present (macOS and most Linux), so those systems
    never depend on PATH. Otherwise bash is searched in the snapshot's PATH,
    which covers setups where bash lives only in a login-profile directory
    (NixOS, FreeBSD). The first successful resolution is cached; a failure
    raises and is not cached, so a later call can retry.
    """
    global _resolved_bash
    if _resolved_bash is not None:
        return _resolved_bash
    if _FIXED_BASH.is_file():
        _resolved_bash = str(_FIXED_BASH)
        return _resolved_bash
    found = shutil.which("bash", path=env.get("PATH"))
    if found is None:
        raise RuntimeError(
            "bash is required for shell commands but was not found; install bash or add it to PATH"
        )
    _resolved_bash = found
    return found


def _shell_argv(command: str, env: dict[str, str]) -> tuple[str, ...]:
    """Argv for one command in a non-interactive bash process.

    ``-c`` runs one command and exits. We intentionally do not use ``-i`` or
    ``-l``: loading the user's interactive rc files would execute aliases,
    functions, plugins, and other personal setup for every command. Commands
    stay predictable and the app stays simple.

    ``env`` is the cached login-shell snapshot from ``shell_environment()``;
    its PATH is used to locate bash. ``bash`` itself still does not read rc
    files or expand aliases.
    """
    return (_resolve_bash(env), "-c", command)


# ===========================================================================
# Local backend
# ===========================================================================


async def run_local_shell(
    command: str,
    cwd: Path,
    timeout_s: float,
    *,
    spill_path: Path | None = None,
    writable_roots: Sequence[Path] | None = None,
    sandbox_enabled: bool = True,
) -> ShellResult:
    """Run one command in the local shell (wrapped with the shell sandbox when active).

    ``writable_roots`` defaults to ``(cwd,)``; callers pass the session
    workspace so a custom ``workdir`` cannot widen sandbox writes.

    - **Windows**: wrapped with MXC (``wxc-exec.exe --config-env``) when
      available and ``sandbox_enabled`` is true, otherwise runs via COMSPEC.
    - **POSIX**: runs non-interactive ``bash -c`` via ``_shell_argv()``,
      wrapped with macOS Seatbelt (``sandbox-exec``) or Linux Bubblewrap
      (``bwrap``) when available and enabled.
    """
    # start_new_session makes the shell a session leader, so timeout/Stop
    # can kill the whole process group; on Windows, _kill_process_group
    # uses taskkill /T instead. The environment is the cached login-shell
    # snapshot (or the inherited environment on Windows / when disabled).
    env = await shell_environment()
    roots = writable_roots or (cwd,)
    kwargs = {
        "cwd": cwd,
        "stdout": asyncio.subprocess.PIPE,
        "stderr": asyncio.subprocess.PIPE,
        "env": env,
        "start_new_session": (sys.platform != "win32"),
    }

    # --- Windows shell execution (optional MXC ProcessContainer sandbox) ---
    if sys.platform == "win32":
        wrapped = wrap_windows_shell(command, cwd, roots, enabled=sandbox_enabled)
        if wrapped is not None:
            argv, extra_env = wrapped
            kwargs["env"] = {**env, **extra_env}
            proc = await asyncio.create_subprocess_exec(*argv, **kwargs)
        else:
            proc = await asyncio.create_subprocess_shell(command, **kwargs)
    # --- POSIX shell execution (optional macOS Seatbelt / Linux bwrap sandbox) ---
    else:
        argv = wrap_command(
            _shell_argv(command, env),
            roots,
            enabled=sandbox_enabled,
        )
        proc = await asyncio.create_subprocess_exec(*argv, **kwargs)
    return await _wait_for_process(proc, timeout_s, spill_path=spill_path)
