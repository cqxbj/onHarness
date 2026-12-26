"""Input interpretation: path commands and @file mentions for composer text.

``InputInterpreter`` owns the command tree, mention validation, prompt rendering,
and the file-completion index. Only leaf commands execute; intermediate nodes
exist to provide hierarchical completion. SessionOrchestrator injects no-argument
handlers and runs the resulting prompt, so this module never imports session.

@file and /skill are reminders: they point the model at files/skills to load
through the read/skill tools rather than stuffing their content into the prompt.
"""

from __future__ import annotations

import os
import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from functools import partial
from pathlib import Path

from ..state.constants import EFFORT_CHOICES
from .agent import AgentProfile
from .prompt import INIT_PROMPT

# ===========================================================================
# Commands
# ===========================================================================


@dataclass(frozen=True)
class CommandInternal:
    """One public command-tree node, projected without its handler."""

    name: str
    summary: str
    path: str
    executable: bool
    children: tuple[CommandInternal, ...] = ()


@dataclass(frozen=True)
class InputOutcome:
    """The effect of interpreting input or executing one of its commands.

    ``prompt`` is text for SessionOrchestrator to run as a turn, or None when no
    turn is needed. ``note`` is an optional message for the session bridge.
    """

    prompt: str | None = None
    note: str | None = None


@dataclass(frozen=True)
class CommandSpec:
    """One command-tree node; only nodes with handlers execute."""

    name: str
    summary: str
    handler: Callable[[], Awaitable[InputOutcome]] | None = None
    children: tuple[CommandSpec, ...] = ()
    children_factory: Callable[[], tuple[CommandSpec, ...]] | None = None


def _command_children(spec: CommandSpec) -> tuple[CommandSpec, ...]:
    if spec.children_factory is not None:
        return spec.children_factory()
    return spec.children


# ===========================================================================
# File mentions (project-level)
# ===========================================================================


_SUGGEST_LIMIT = 50
# Bound the cached file index so a huge tree cannot grow memory without limit;
# @ completion only ever shows the first few matches anyway.
_FILE_INDEX_LIMIT = 20_000
_MENTION_RE = re.compile(r"@([^\s@]+)")


def _parse_mentions(text: str) -> list[str]:
    """Extract whitespace-delimited @paths; completion inserts exact paths."""
    return [match.group(1) for match in _MENTION_RE.finditer(text)]


def _resolve_mention(path: str, workspace: Path) -> str:
    """Validate one workspace file and return its relative path.

    This is a reminder, not content: the model reads the referenced file itself
    through the read tool. Invalid paths raise ValueError for the interpreter
    to normalize into a note.
    """
    root = workspace.resolve()
    target = (root / path).resolve()
    if not target.is_relative_to(root):
        raise ValueError(f"@{path} is outside the workspace")
    rel = target.relative_to(root)
    if any(part.casefold() == ".git" for part in rel.parts):
        raise ValueError(f"@{path} targets a protected path")
    if not target.is_file():
        raise ValueError(f"@{path} is not a file")
    return str(rel)


def _render_prompt(text: str, refs: list[str]) -> str:
    """Keep the user's text intact and append the referenced-files reminder."""
    if not refs:
        return text
    listing = "\n".join(f"- {ref}" for ref in refs)
    return (
        f"{text}\n\n<referenced-files>\n"
        f"Read these workspace files with the read tool as needed:\n"
        f"{listing}\n</referenced-files>"
    )


def _build_file_index(workspace: Path) -> list[str]:
    """Walk the workspace once, returning a bounded relative-path index.

    Hidden entries (including ``.git``) are skipped. InputInterpreter caches the
    result so per-keystroke completion filters memory instead of walking disk.
    """
    root = workspace.resolve()
    index: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root):
        current_dir = Path(dirpath)
        dirnames[:] = sorted(name for name in dirnames if not name.startswith("."))
        rel_dir = current_dir.relative_to(root)
        for name in sorted(filenames):
            if name.startswith("."):
                continue
            index.append(name if str(rel_dir) == "." else str(rel_dir / name))
            if len(index) >= _FILE_INDEX_LIMIT:
                return index
    return index


# ===========================================================================
# Managing component
# ===========================================================================


def is_command(text: str) -> bool:
    """Whether ``text`` uses slash-command syntax."""
    return text.strip().startswith("/")


class InputInterpreter:
    """Interpret composer text and own its command tree and file index.

    Command handlers are injected by SessionOrchestrator; this object never calls
    session itself, keeping the dependency one-way.
    """

    def __init__(self, workspace: Path) -> None:
        self._workspace = workspace
        self._commands: dict[str, CommandSpec] = {}
        self._file_index: list[str] | None = None

    def register(self, spec: CommandSpec) -> None:
        self._commands[spec.name] = spec

    def command_infos(self) -> tuple[CommandInternal, ...]:
        def project(spec: CommandSpec, path: str) -> CommandInternal:
            return CommandInternal(
                name=spec.name,
                summary=spec.summary,
                path=path,
                executable=spec.handler is not None,
                children=tuple(
                    project(child, f"{path}/{child.name}") for child in _command_children(spec)
                ),
            )

        return tuple(project(spec, spec.name) for spec in self._commands.values())

    def suggest_files(self, partial: str) -> tuple[str, ...]:
        # Build the workspace index once, then filter in memory per keystroke.
        if self._file_index is None:
            self._file_index = _build_file_index(self._workspace)
        needle = partial.lstrip("@")
        matches = [path for path in self._file_index if needle in path]
        return tuple(matches[:_SUGGEST_LIMIT])

    def invalidate_files(self) -> None:
        """Refresh completion after a turn may have changed workspace files."""
        self._file_index = None

    def prepare_prompt(self, text: str) -> str:
        """Expand @file mentions in one non-command prompt.

        Raises ValueError for an invalid or out-of-workspace mention.
        """
        refs = [_resolve_mention(path, self._workspace) for path in _parse_mentions(text)]
        # A file mentioned twice is listed once, in first-seen order.
        refs = list(dict.fromkeys(refs))
        return _render_prompt(text, refs)

    async def handle(self, text: str) -> InputOutcome:
        text = text.strip()
        if is_command(text):
            spec: CommandSpec | None = None
            commands = self._commands
            for segment in text[1:].split("/"):
                spec = commands.get(segment) if segment else None
                if spec is None:
                    break
                commands = {child.name: child for child in _command_children(spec)}

            if spec is None:
                return InputOutcome(note=f"Error: unknown command '{text}'")
            if spec.handler is None:
                children = _command_children(spec)
                choices = ", ".join(child.name for child in children)
                detail = f"; choices: {choices}" if choices else ""
                return InputOutcome(note=f"Command '{text}' requires a subcommand{detail}")
            try:
                return await spec.handler()
            except Exception as exc:
                # Normalize handler failure into a note, like tool dispatch.
                return InputOutcome(note=f"Error: {type(exc).__name__}: {exc}")

        try:
            prompt = self.prepare_prompt(text)
        except ValueError as exc:
            return InputOutcome(note=f"Error: {exc}")
        return InputOutcome(prompt=prompt)


# ---- Slash command registration ----


async def _skill_reminder(name: str) -> InputOutcome:
    """Prompt the model to load an activated skill via the skill tool."""
    return InputOutcome(
        prompt=(
            f"The user activated skill '{name}'. Load it with the skill "
            "tool and follow its instructions."
        )
    )


def build_input_interpreter(
    workspace: Path,
    host,
    *,
    agent_profiles: Mapping[str, AgentProfile],
) -> InputInterpreter:
    """Build the composer input interpreter with the built-in command tree."""
    interpreter = InputInterpreter(workspace)
    register = interpreter.register

    async def compact() -> InputOutcome:
        await host.compact()
        return InputOutcome()

    async def init() -> InputOutcome:
        return InputOutcome(prompt=INIT_PROMPT)

    def skill_children() -> tuple[CommandSpec, ...]:
        return tuple(
            CommandSpec(
                skill.name,
                skill.description,
                partial(_skill_reminder, skill.name),
            )
            for skill in host.skills()
        )

    async def switch_agent(name: str) -> InputOutcome:
        host.switch_agent(name)
        return InputOutcome(note=f"Switched to agent '{name}'")

    async def set_effort(level: str) -> InputOutcome:
        host.set_reasoning_effort(level)
        return InputOutcome(note=f"Reasoning effort set to '{level}'")

    async def clear() -> InputOutcome:
        cancel_tasks = getattr(host, "cancel_background_tasks", None)
        if callable(cancel_tasks):
            await cancel_tasks()
        host.clear_conversation()
        return InputOutcome(note="Conversation cleared")

    async def help_commands() -> InputOutcome:
        lines: list[str] = []

        def append_lines(infos: tuple[CommandInternal, ...]) -> None:
            for info in infos:
                if info.executable:
                    lines.append(f"/{info.path} — {info.summary}")
                append_lines(info.children)

        append_lines(interpreter.command_infos())
        return InputOutcome(note="\n".join(lines))

    register(
        CommandSpec(
            "compact",
            "Summarize earlier history to free context",
            compact,
        )
    )
    register(
        CommandSpec(
            "init",
            "Create or update project instructions",
            init,
        )
    )
    register(
        CommandSpec(
            "skill",
            "Load a skill's instructions",
            children_factory=skill_children,
        )
    )
    register(
        CommandSpec(
            "agent",
            "Switch the active agent profile",
            children=tuple(
                CommandSpec(
                    name,
                    profile.description,
                    partial(switch_agent, name),
                )
                for name, profile in agent_profiles.items()
            ),
        )
    )
    register(
        CommandSpec(
            "effort",
            "Set the reasoning effort",
            children=tuple(
                CommandSpec(
                    level,
                    f"Set reasoning effort to {level}",
                    partial(set_effort, level),
                )
                for level in EFFORT_CHOICES
            ),
        )
    )
    register(CommandSpec("clear", "Clear conversation history", clear))
    register(CommandSpec("help", "List available commands", help_commands))
    return interpreter
