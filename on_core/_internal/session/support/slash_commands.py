"""Session slash commands registered on the input interpreter."""

from __future__ import annotations

from collections.abc import Mapping
from functools import partial
from pathlib import Path
from typing import Protocol

from ...agent import AgentProfile
from ...constants import EFFORT_CHOICES
from ...input import CommandInfo, CommandSpec, InputInterpreter, InputOutcome
from ...prompts import INIT_PROMPT
from ...skills import discover_prompt_skills


class SlashCommandHost(Protocol):
    """Session operations the built-in commands invoke."""

    async def compact(self) -> object: ...

    def switch_agent(self, name: str) -> None: ...

    def set_reasoning_effort(self, effort: str) -> None: ...

    def clear_conversation(self) -> None: ...


async def _skill_reminder(name: str) -> InputOutcome:
    # Reminder, not content: the model loads the skill through its tool.
    return InputOutcome(
        prompt=(
            f"The user activated skill '{name}'. Load it with the skill "
            "tool and follow its instructions."
        )
    )


def build_input_interpreter(
    workspace: Path,
    host: SlashCommandHost,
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
            for skill in discover_prompt_skills(workspace)
        )

    async def switch_agent(name: str) -> InputOutcome:
        host.switch_agent(name)
        return InputOutcome(note=f"Switched to agent '{name}'")

    async def set_effort(level: str) -> InputOutcome:
        host.set_reasoning_effort(level)
        return InputOutcome(note=f"Reasoning effort set to '{level}'")

    async def clear() -> InputOutcome:
        host.clear_conversation()
        return InputOutcome(note="Conversation cleared")

    async def help_commands() -> InputOutcome:
        lines: list[str] = []

        def append_lines(infos: tuple[CommandInfo, ...]) -> None:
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
