"""shell tool: runs a command and formats its model-facing output.

The tool owns argument validation, execution through the tool layer's local
executor, output truncation/reporting, and formatting. Workspace and spill
paths are bound into the per-session tool function.
"""

from __future__ import annotations

from ....state.types import ToolCapability
from .._base import SessionToolView, Tool, ToolMode, absolute_path, spill_file_path
from ._shell.executor import ShellResult, run_local_shell

SHELL_TIMEOUT_MS = 120_000
SHELL_TIMEOUT_MAX_MS = 600_000
_JOB_LABEL_LIMIT = 100
_SHELL_MODES = (ToolMode.SERIAL, ToolMode.PARALLEL, ToolMode.BACKGROUND)
# Shell pages its own result so its single truncation marker fits under the
# shared model-facing budget (MAX_OUTPUT_CHARS = 60k): 40k + 18k + marker <
# 60k, so the dispatcher's generic truncation never cuts a shell result again.
SHELL_HEAD_CHARS = 40_000
SHELL_TAIL_CHARS = 18_000


def _shell_timeout_seconds(timeout: object) -> float:
    """Normalize a model-supplied timeout (ms) to bounded seconds.

    The JSON schema is advisory only, so clamp at runtime: missing, zero,
    negative, boolean, or non-integer values fall back to the default; anything
    above the cap is bounded. There is no unlimited option.
    """
    if isinstance(timeout, bool) or not isinstance(timeout, int) or timeout <= 0:
        timeout = SHELL_TIMEOUT_MS
    return min(timeout, SHELL_TIMEOUT_MAX_MS) / 1000


def format_shell_result(result: ShellResult, timeout_ms: int) -> str:
    """Format an executor's raw ``ShellResult`` into the model-facing text."""
    if result.timed_out:
        message = f"Error: command timed out after {timeout_ms} ms"
        partial = result.output.rstrip()
        if result.spill_path is not None:
            cap_note = " (truncated at spill cap)" if result.spill_capped else ""
            message += (
                f"\n... (partial output saved to {result.spill_path} "
                f"({result.spill_lines} lines){cap_note} — "
                "use read tool with offset/limit to inspect) ..."
            )
        return f"{message}\n{partial}" if partial else message
    output = result.output.rstrip()
    if result.truncated:
        # One honest marker: the executor counted the bytes it had to drop,
        # and head+tail+marker stays under MAX_OUTPUT_CHARS so the dispatcher
        # cap never truncates this a second time.
        if result.spill_path is not None:
            cap_note = " (truncated at spill cap)" if result.spill_capped else ""
            marker = (
                f"... (output truncated: {result.omitted_bytes} bytes omitted; "
                f"full output saved to {result.spill_path} "
                f"({result.spill_lines} lines){cap_note} — "
                "use read tool with offset/limit to inspect) ..."
            )
        else:
            marker = (
                f"... (output truncated: {result.omitted_bytes} bytes omitted; "
                f"head and tail kept) ..."
            )
        # rstrip() can shrink a whitespace-heavy tail below head+tail; slicing
        # then would overlap and duplicate text. Keep it whole in that case.
        if len(output) > SHELL_HEAD_CHARS + SHELL_TAIL_CHARS:
            output = f"{output[:SHELL_HEAD_CHARS]}\n{marker}\n{output[-SHELL_TAIL_CHARS:]}"
        else:
            output = f"{output}\n{marker}"
    if result.exit_code not in (None, 0):
        output += f"\n(exit code {result.exit_code})"
    return output or "(no output)"


def _short_command(command: str) -> str:
    single = " ".join(command.split())
    return single if len(single) <= _JOB_LABEL_LIMIT else single[: _JOB_LABEL_LIMIT - 1] + "…"


def _validate_shell_args(command: object, workdir: object, mode: object) -> None:
    if not isinstance(command, str):
        raise ValueError("command must be a string")
    if workdir is not None:
        absolute_path(workdir)
    if not isinstance(mode, str) or mode not in _SHELL_MODES:
        choices = ", ".join(item.value for item in _SHELL_MODES)
        raise ValueError(f"mode must be one of: {choices}")


async def run_shell(
    command: str,
    workdir: str | None = None,
    timeout: int = SHELL_TIMEOUT_MS,
    mode: str = "serial",
    *,
    view: SessionToolView,
) -> str:
    """Run one shell command in the session workspace.

    ``mode`` selects one of three mutually exclusive execution modes:
      * ``"serial"`` (default): run in emitted order and wait for completion.
      * ``"parallel"``: run concurrently with other parallel calls in the same
        reply and wait for the batch to finish.
      * ``"background"``: detach as a session background task, return its task id
        immediately, and deliver the result automatically when finished.
    """
    _validate_shell_args(command, workdir, mode)
    cwd = absolute_path(workdir) if workdir is not None else view.workspace
    if not cwd.is_dir():
        raise NotADirectoryError(f"Working directory does not exist: {cwd}")
    timeout_seconds = _shell_timeout_seconds(timeout)
    timeout_ms = int(timeout_seconds * 1000)
    spill_path = spill_file_path(view.outputs_dir)
    writable_roots = (view.workspace,)
    sandbox_on = view.sandbox_enabled() if view.sandbox_enabled is not None else True

    async def _exec() -> tuple[ShellResult, str]:
        result = await run_local_shell(
            command,
            cwd,
            timeout_seconds,
            spill_path=spill_path,
            writable_roots=writable_roots,
            sandbox_enabled=sandbox_on,
        )
        return result, format_shell_result(result, timeout_ms)

    if mode == "background":
        if view.tasks is None:
            raise ValueError("background tasks are not available in this session")

        async def _run_task() -> str:
            result, formatted = await _exec()
            if result.timed_out:
                raise TimeoutError(formatted)
            return formatted

        task = view.tasks.start(kind="shell", label=command, runner=_run_task)
        return (
            f"Started background task {task.id} (shell, timeout {timeout_ms} ms): "
            f"{_short_command(command)}\n"
            f'It will report automatically when finished; use tasks(id="{task.id}") '
            f'to check or tasks(id="{task.id}", cancel=true) to cancel.'
        )

    _result, formatted = await _exec()
    return formatted


SHELL_TOOL_NAME = "shell"

SHELL_TOOL = Tool(
    name=SHELL_TOOL_NAME,
    description=(
        "Run a shell command in the local shell and return output. Use "
        "absolute paths. Prefer dedicated tools; use for tests, builds, git, "
        "package managers, etc. `workdir` (default workspace) avoids `cd`; "
        f"`timeout` is ms (default {SHELL_TIMEOUT_MS}, max "
        f"{SHELL_TIMEOUT_MAX_MS}). Choose one `mode`: 'serial' (default, wait "
        "in order), 'parallel' (run with other parallel calls in this reply "
        "and wait for the batch — only for independent commands not sharing "
        "files, ports, or caches), or 'background' (return a task id "
        "immediately; result reports back automatically, or inspect/cancel "
        "with `tasks`)."
    ),
    parameters={
        "type": "object",
        "properties": {
            "command": {
                "type": "string",
                "minLength": 1,
                "description": (
                    "Command to execute; use workdir instead of 'cd' and "
                    "absolute paths for files you create, modify, or delete."
                ),
            },
            "workdir": {
                "type": "string",
                "description": (
                    "Absolute working directory (default workspace); preferred over cd."
                ),
            },
            "timeout": {
                "type": "integer",
                "minimum": 1,
                "maximum": SHELL_TIMEOUT_MAX_MS,
                "description": (
                    f"Timeout in ms (default {SHELL_TIMEOUT_MS}, max {SHELL_TIMEOUT_MAX_MS})"
                ),
            },
            "mode": {
                "type": "string",
                "enum": [item.value for item in _SHELL_MODES],
                "default": ToolMode.SERIAL.value,
                "description": (
                    "Execution mode: 'serial' (default), 'parallel' (same-reply "
                    "batch, waits for all), or 'background' (non-blocking task, "
                    "auto-reports on finish; check/cancel via `tasks`)."
                ),
            },
        },
        "required": ["command"],
    },
    func=run_shell,
    needs_view=True,
    capability=ToolCapability.EXEC,
    path_args=("workdir",),
    modes=_SHELL_MODES,
)
