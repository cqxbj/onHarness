"""Private session implementation behind :class:`on_core.Session`."""

from __future__ import annotations

import asyncio
import platform
import shutil
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Protocol

from ..agent import AgentProfile, ApprovalMode
from ..callbacks import UIBridge, silent_ui
from ..config import (
    EFFORT_CHOICES,
    EFFORT_DEFAULT,
    SUBAGENT_TIMEOUT_S,
    ConnectionConfig,
    CoreConfig,
    find_connection,
    resolve_connection,
)
from ..context import (
    CompactionResult,
    UsageSnapshot,
    clear_context,
    format_compaction_result,
    get_context_system_prompt,
    new_context,
    restore_context,
    set_context_system_prompt,
    summarize_context,
    update_limits,
    usage,
)
from ..input import CommandInfo, CommandSpec, InputInterpreter, InputOutcome
from ..llm import LLMClient, build_llm_client
from ..policy.engine import merge_rule_sets
from ..policy.hook import (
    HookDispatcher,
    PreToolUseEvent,
    SessionStartEvent,
    SessionStopEvent,
)
from ..policy.rules import (
    EMPTY_RULES,
    CommandPolicyRule,
    PolicyRuleSet,
    default_rules,
    default_strict_command_rules,
    load_permissions_cached,
)
from ..policy.tool_policy import enforce_tool_policy, validate_tool_call
from ..prompts import COMPACTION_PROMPT, INIT_PROMPT, render_system_prompt
from ..skills import SkillInfo, SkillMeta
from ..tools import ToolManager
from .archive import (
    SessionArchive,
    encode_archive,
    new_session_archive,
)
from .turn import run_turn

__all__ = [
    "SessionRuntime",
    "SessionSnapshot",
]


class ChildSessionFactory(Protocol):
    """Factory callback for spawning an isolated child SessionRuntime."""

    def __call__(
        self,
        core_config: CoreConfig,
        archive: SessionArchive,
        *,
        parent_id: str | None = None,
        agents: dict[str, AgentProfile] | None = None,
        llm_client: LLMClient | None = None,
        skills: list[SkillMeta] | None = None,
        project_instructions: str | None = None,
        command_rules: tuple[CommandPolicyRule, ...] | None = None,
    ) -> SessionRuntime: ...


@dataclass(frozen=True, slots=True)
class SessionSnapshot:
    """A point-in-time session state snapshot, never a live reference."""

    agent_names: tuple[str, ...]
    agent_name: str
    approval: ApprovalMode
    model_name: str
    reasoning_effort: str
    workspace: Path
    # Per-session opt-in; when false the web tools are hidden from model schemas.
    web_search_enabled: bool = False
    connection_name: str = ""


class SessionRuntime:
    """Private implementation coordinated by the public Session facade."""

    def __init__(
        self,
        *,
        core_config: CoreConfig,
        archive: SessionArchive,
        llm_client: LLMClient,
        tool_manager: ToolManager,
        input_interpreter: InputInterpreter | None,
        skills: list[SkillMeta],
        project_instructions: str,
        agents: dict[str, AgentProfile],
        parent_id: str | None = None,
        subagent_profiles: dict[str, AgentProfile] | None = None,
        child_factory: ChildSessionFactory | None = None,
        mcp_status: Callable[[], str] | None = None,
        command_rules: tuple[CommandPolicyRule, ...] | None = None,
        permissions_path: Path | None = None,
        outputs_dir: Path | None = None,
        owns_llm_client: bool = True,
    ):
        self.session_id = archive.session_id
        self.parent_id = parent_id

        # Independent roster; profiles are frozen, so only the mapping is copied.
        self._agents = dict(agents)
        if archive.agent and archive.agent in self._agents:
            self._agent_name = archive.agent
        elif "build" in self._agents:
            self._agent_name = "build"
        else:
            self._agent_name = next(iter(self._agents))
        self._core_config = core_config
        # Empty means follow the default connection; a non-empty name pins this
        # session to one saved connection across restarts. Drop a pin whose
        # connection no longer exists (deleted or renamed while this archive
        # was not saved) instead of silently jumping to a future same-named one.
        self._connection_name = (
            archive.connection
            if archive.connection
            and find_connection(core_config, archive.connection) is not None
            else ""
        )
        # A restored effort may no longer be valid after an upgrade; fall back
        # instead of discarding the conversation.
        self._reasoning_effort = (
            archive.reasoning_effort
            if archive.reasoning_effort in EFFORT_CHOICES
            else EFFORT_DEFAULT
        )

        # Injected collaborators, assembled by the internal factory.
        self._llm_client = llm_client
        self._owns_llm_client = owns_llm_client
        self._tool_manager = tool_manager
        # Web search is opt-in per session; the pre_tool_use hook gates calls.
        self._web_search_enabled = bool(archive.web_search_enabled)
        self._input = input_interpreter
        self._skills = skills
        self._project_instructions = project_instructions
        self._child_factory = child_factory
        self._mcp_status = mcp_status
        self._subagent_profiles = (
            dict(subagent_profiles) if subagent_profiles else {}
        )
        if parent_id is None and child_factory is not None:
            self._tool_manager.set_subagent_runner(self._run_subagent)

        # The context owns the final prompt text; switching agents re-renders it
        # from the same skills/instructions, so the provider prefix stays stable.
        if archive.messages:
            # Restored: decode_archive already rebuilt fresh message objects
            # (including the archived system prompt verbatim, even when empty);
            # the context takes ownership of them and the archive is discarded.
            self._context = restore_context(
                archive.messages,
                core_config.context_window,
                core_config.compact_at_percent,
                **archive.usage,
            )
        else:
            self._context = new_context(
                self._render_system_prompt(),
                core_config.context_window,
                core_config.compact_at_percent,
            )

        self._ui_bridge = silent_ui()
        self._ui_bound = False
        self._session_allows: PolicyRuleSet = EMPTY_RULES
        self._command_rules: tuple[CommandPolicyRule, ...] | None = command_rules
        self._permissions_path = permissions_path
        self._outputs_dir = (
            outputs_dir.expanduser().resolve() if outputs_dir is not None else None
        )
        self.hooks = HookDispatcher()
        self._register_hooks()
        self._opened = False
        # Operations that mutate conversation state or drive a turn. Export is
        # allowed only at depth zero, i.e. at an idle boundary.
        self._operation_depth = 0
        if self._input is not None:
            self._register_commands()

    # ------------------------------------------------------------------
    # Runtime: lifecycle
    # ------------------------------------------------------------------

    def bind_ui_bridge(self, ui: UIBridge) -> None:
        """Bind the UI bridge exactly once, before the first run_prompt()."""
        if self._ui_bound:
            raise RuntimeError("SessionRuntime UI bridge is already bound")
        self._ui_bridge = ui
        self._ui_bound = True

    def unbind_ui_bridge(self) -> None:
        """Detach UI callbacks and revert to a silent bridge."""
        self._ui_bridge = silent_ui()
        self._ui_bound = False

    async def open(self) -> None:
        """Warm the shell environment, then emit session_start once.

        The tool layer owns the login-shell snapshot; warming it here keeps the
        first shell command fast. A failed read falls back to the inherited
        environment and does not prevent the session from opening.
        """
        if self._opened:
            return
        await self._tool_manager.warm_shell_environment()
        await self.hooks.emit(
            SessionStartEvent(str(self._tool_manager.workspace)),
        )
        self._opened = True

    async def close(self) -> None:
        """Emit session_stop once (if opened), release provider client, and unbind UI."""
        try:
            if self._opened:
                self._opened = False
                await self.hooks.emit(SessionStopEvent("shutdown"))
        finally:
            if self.parent_id is not None and self._outputs_dir is not None:
                shutil.rmtree(self._outputs_dir, ignore_errors=True)
            try:
                if self._owns_llm_client:
                    await self._llm_client.close()
            finally:
                self.unbind_ui_bridge()

    # ------------------------------------------------------------------
    # Runtime: persistence
    # ------------------------------------------------------------------

    def export_archive(self) -> dict[str, object]:
        """Return an opaque archive of this session's stable state.

        Only a primary session can be exported, and only while idle: a host
        must wait until ``submit()``/``run_prompt()``/``compact()`` returns.
        The returned mapping is a deep copy; mutating it cannot affect the
        live context.
        """
        if self.parent_id is not None:
            raise RuntimeError("child sessions cannot be exported")
        if self._operation_depth:
            raise RuntimeError(
                "session is busy; export after the current operation completes"
            )
        # Project the live runtime onto SessionArchive; encode_archive owns the
        # deep copy that makes the returned archive safe to mutate.
        archive = SessionArchive(
            session_id=self.session_id,
            workspace=self._tool_manager.workspace,
            agent=self._agent_name,
            reasoning_effort=self._reasoning_effort,
            web_search_enabled=self._web_search_enabled,
            connection=self._connection_name,
            messages=tuple(self._context.messages),
            usage={
                "last_prompt_tokens": self._context.last_prompt_tokens,
                "last_completion_tokens": self._context.last_completion_tokens,
                "last_usage_available": self._context.last_usage_available,
                "total_cached_tokens": self._context.total_cached_tokens,
                "total_cache_prompt_tokens": self._context.total_cache_prompt_tokens,
            },
        )
        return encode_archive(archive)

    @property
    def busy(self) -> bool:
        """Whether a turn or compaction operation is currently active."""
        return self._operation_depth > 0

    def cache_usage_totals(self) -> tuple[int, int]:
        """Return cumulative ``(cached_tokens, cache_prompt_tokens)``."""
        return (
            self._context.total_cached_tokens,
            self._context.total_cache_prompt_tokens,
        )

    def latest_assistant_text(self, limit: int = 2_000) -> str:
        """Return the latest non-empty assistant text produced so far."""
        for message in reversed(self._context.messages):
            if message.get("role") != "assistant":
                continue
            content = message.get("content")
            if isinstance(content, str) and content.strip():
                text = content.strip()
                return text if len(text) <= limit else text[:limit] + "…"
        return ""

    @contextmanager
    def _operation(self) -> Iterator[None]:
        """Mark a state-mutating operation; export requires depth zero."""
        self._operation_depth += 1
        try:
            yield
        finally:
            self._operation_depth -= 1

    # ------------------------------------------------------------------
    # Runtime: commands
    # ------------------------------------------------------------------

    async def run_prompt(self, text: str) -> str:
        """Run one task in this session and return the final answer."""
        if not self._ui_bound:
            raise RuntimeError(
                "SessionRuntime UI bridge is not bound; "
                "call bind_ui_bridge() first"
            )
        conn = self._active_connection()
        with self._operation():
            return await run_turn(
                text,
                context=self._context,
                llm_client=self._llm_client,
                tool_manager=self._tool_manager,
                hooks=self.hooks,
                ui_bridge=self._ui_bridge,
                agent=self._agent,
                model=conn.model if conn is not None else "",
                reasoning_effort=self._reasoning_effort,
                agent_status=self._render_agent_status(),
            )

    async def compact(self) -> CompactionResult:
        """Manual compaction, regardless of threshold.

        Emits the result note via on_notice (same channel as automatic compaction),
        so the host displays a string and never formats the result itself.
        """
        conn = self._active_connection()
        with self._operation():
            result = await summarize_context(
                self._context,
                self._llm_client,
                conn.model if conn is not None else "",
                COMPACTION_PROMPT,
            )
            note = format_compaction_result(result) or "Nothing to compact"
            if self._ui_bridge.on_notice is not None:
                self._ui_bridge.on_notice(note)
            return result

    def switch_agent(self, name: str) -> None:
        """Switch the active profile; every built-in agent shares one template."""
        if name not in self._agents:
            available = ", ".join(self._agents)
            raise ValueError(f"unknown agent '{name}'; available: {available}")
        self._agent_name = name
        self._refresh_system_prompt()

    def set_reasoning_effort(self, effort: str) -> None:
        """Change the dynamic reasoning effort for this session."""
        if effort not in EFFORT_CHOICES:
            choices = ", ".join(EFFORT_CHOICES)
            raise ValueError(
                f"unknown reasoning effort '{effort}'; expected: {choices}"
            )
        self._reasoning_effort = effort

    def set_web_search_enabled(self, enabled: bool) -> None:
        """Enable/disable web tool calls for this session (opt-in).

        The tools stay in the model schema; a pre_tool_use hook rejects calls
        while disabled. Takes effect on the next tool call. Hosts should call
        this only when idle.
        """
        if not isinstance(enabled, bool):
            raise ValueError("enabled must be a boolean")
        self._web_search_enabled = enabled

    def set_connection(self, connection_name: str) -> None:
        """Pin this session to one saved connection, or ``""`` to follow default."""
        if connection_name == "":
            if self._connection_name == "":
                return
            previous = self._active_connection()
            self._connection_name = ""
            self._rebind_llm_client(previous)
            return
        target = find_connection(self._core_config, connection_name)
        if target is None:
            available = ", ".join(
                conn.name for conn in self._core_config.connections
            ) or "(none)"
            raise ValueError(
                f"unknown connection '{connection_name}'; available: {available}"
            )
        previous = self._active_connection()
        self._connection_name = target.name
        self._rebind_llm_client(previous)

    def _rebind_llm_client(self, previous: ConnectionConfig | None) -> None:
        """Swap the client when the active transport endpoint changed.

        The conversation itself is unchanged, so the latest measured usage is
        kept until the next provider report replaces it.
        """
        current = self._active_connection()
        prev_endpoint = (
            (previous.api_key, previous.base_url, previous.provider)
            if previous is not None and previous.api_key
            else None
        )
        curr_endpoint = (
            (current.api_key, current.base_url, current.provider)
            if current is not None and current.api_key
            else None
        )
        if prev_endpoint == curr_endpoint:
            return
        old_client = self._llm_client
        self._llm_client = build_llm_client(current)
        old_client.close_soon()

    def apply_config(
        self,
        core_config: CoreConfig,
        *,
        renamed_connection: tuple[str, str] | None = None,
    ) -> None:
        """Apply one core config snapshot; an identical config is a no-op."""
        if core_config == self._core_config:
            return

        previous = self._active_connection()
        if (
            renamed_connection is not None
            and self._connection_name == renamed_connection[0]
        ):
            self._connection_name = renamed_connection[1]
        self._core_config = core_config
        # If the pinned connection was deleted, fall back to the default.
        if (
            self._connection_name
            and find_connection(core_config, self._connection_name) is None
        ):
            self._connection_name = ""
        self._rebind_llm_client(previous)
        update_limits(
            self._context,
            core_config.context_window,
            core_config.compact_at_percent,
        )
        # Clear session-scoped temporary allows whenever core config changes.
        self._session_allows = EMPTY_RULES

    # ------------------------------------------------------------------
    # Runtime: queries
    # ------------------------------------------------------------------

    def _active_connection(self) -> ConnectionConfig | None:
        """Resolve the connection currently bound to this session."""
        return resolve_connection(self._core_config, self._connection_name)

    def snapshot(self) -> SessionSnapshot:
        """Return a fresh read-only snapshot for UI rendering."""
        conn = self._active_connection()
        return SessionSnapshot(
            agent_names=tuple(self._agents),
            agent_name=self._agent_name,
            approval=self._agent.approval,
            model_name=conn.model if conn is not None else "",
            reasoning_effort=self._reasoning_effort,
            workspace=self._tool_manager.workspace,
            web_search_enabled=self._web_search_enabled,
            connection_name=conn.name if conn is not None else "",
        )

    def context_usage(self) -> UsageSnapshot:
        """Return the latest context usage (measured, or estimated fallback)."""
        return usage(self._context)

    # ------------------------------------------------------------------
    # Runtime: input interpretation
    # ------------------------------------------------------------------

    async def submit(self, text: str) -> str | None:
        """Unified composer entry: route /commands and @file, then run a turn.

        A command is handled internally (its note emitted) and returns None;
        ordinary text (with @file expanded) runs as a prompt and returns the
        final answer. The UI calls only this, never individual command methods.
        """
        with self._operation():
            if self._input is None:
                return await self.run_prompt(text)
            outcome = await self._input.handle(text)
            if outcome.note and self._ui_bridge.on_notice is not None:
                self._ui_bridge.on_notice(outcome.note)
            if outcome.prompt is None:
                return None
            try:
                return await self.run_prompt(outcome.prompt)
            finally:
                # The turn's tools may have created/moved/deleted files; refresh
                # the @ completion index for the next composition.
                self._input.invalidate_files()

    def commands(self) -> tuple[CommandInfo, ...]:
        """Available command tree for the UI's hierarchical / menu and /help."""
        if self._input is None:
            return ()
        return self._input.command_infos()

    def suggest_files(self, partial: str) -> tuple[str, ...]:
        """Project-level file candidates for @ completion."""
        if self._input is None:
            return ()
        return self._input.suggest_files(partial)

    def skills(self) -> tuple[SkillInfo, ...]:
        """Discovered skill metadata, with project entries shadowing user ones."""
        return tuple(
            SkillInfo(skill.name, skill.description, skill.scope)
            for skill in self._skills
        )

    # ------------------------------------------------------------------
    # Internal: accessors
    # ------------------------------------------------------------------

    @property
    def _agent(self) -> AgentProfile:
        return self._agents[self._agent_name]

    def _render_system_prompt(self) -> str:
        """Compose the active profile with the discovered project context."""
        return render_system_prompt(
            self._agent.prompt_template,
            self._skills,
            self._project_instructions,
        )

    def _refresh_system_prompt(self) -> None:
        """Store the composed prompt while preserving conversation history."""
        composed = self._render_system_prompt()
        if composed != get_context_system_prompt(self._context):
            set_context_system_prompt(self._context, composed)

    def _render_agent_status(self) -> str:
        """Environment and policy metadata injected before each request."""
        lines = [
            f"cwd: {self._tool_manager.workspace}",
            f"os: {platform.system()}",
            f"approval_mode: {self._agent.approval.value}",
            f"web_search: {'on' if self._web_search_enabled else 'off'}",
        ]
        if self._mcp_status is not None:
            mcp_summary = self._mcp_status()
            if mcp_summary:
                lines.append(f"mcp_servers: {mcp_summary}")
        if self._agent.description:
            lines.append(f"description: {self._agent.description}")
        return "\n".join(lines)

    # ------------------------------------------------------------------
    # Internal: input interpretation
    # ------------------------------------------------------------------

    def _register_commands(self) -> None:
        """Register the built-in command tree with concrete no-arg handlers."""
        assert self._input is not None
        register = self._input.register
        register(CommandSpec(
            "compact", "Summarize earlier history to free context",
            self._cmd_compact,
        ))
        register(CommandSpec(
            "init", "Create or update project instructions",
            self._cmd_init,
        ))
        register(CommandSpec(
            "skill",
            "Load a skill's instructions",
            children=tuple(
                CommandSpec(
                    skill.name,
                    skill.description,
                    partial(self._cmd_skill, skill.name),
                )
                for skill in self._skills
            ),
        ))
        register(CommandSpec(
            "agent",
            "Switch the active agent profile",
            children=tuple(
                CommandSpec(
                    name,
                    profile.description,
                    partial(self._cmd_agent, name),
                )
                for name, profile in self._agents.items()
            ),
        ))
        register(CommandSpec(
            "effort",
            "Set the reasoning effort",
            children=tuple(
                CommandSpec(
                    level,
                    f"Set reasoning effort to {level}",
                    partial(self._cmd_effort, level),
                )
                for level in EFFORT_CHOICES
            ),
        ))
        register(CommandSpec(
            "clear", "Clear conversation history", self._cmd_clear,
        ))
        register(CommandSpec(
            "help", "List available commands", self._cmd_help,
        ))

    async def _cmd_compact(self) -> InputOutcome:
        await self.compact()
        return InputOutcome()

    async def _cmd_init(self) -> InputOutcome:
        return InputOutcome(prompt=INIT_PROMPT)

    async def _cmd_skill(self, name: str) -> InputOutcome:
        # Reminder, not content: the model loads the skill through its tool.
        return InputOutcome(
            prompt=(
                f"The user activated skill '{name}'. Load it with the skill "
                "tool and follow its instructions."
            )
        )

    async def _cmd_agent(self, name: str) -> InputOutcome:
        self.switch_agent(name)
        return InputOutcome(note=f"Switched to agent '{name}'")

    async def _cmd_effort(self, level: str) -> InputOutcome:
        self.set_reasoning_effort(level)
        return InputOutcome(note=f"Reasoning effort set to '{level}'")

    async def _cmd_clear(self) -> InputOutcome:
        clear_context(self._context)
        self._session_allows = EMPTY_RULES
        if self._outputs_dir is not None:
            shutil.rmtree(self._outputs_dir, ignore_errors=True)
        return InputOutcome(note="Conversation cleared")

    async def _cmd_help(self) -> InputOutcome:
        lines: list[str] = []

        def append_lines(infos: tuple[CommandInfo, ...]) -> None:
            for info in infos:
                if info.executable:
                    lines.append(f"/{info.path} — {info.summary}")
                append_lines(info.children)

        append_lines(self._input.command_infos())
        return InputOutcome(note="\n".join(lines))

    # ------------------------------------------------------------------
    # Internal: policy registration and subagent sessions
    # ------------------------------------------------------------------

    def _register_hooks(self) -> None:
        """Register the built-in validation and policy hooks."""
        self.hooks.on(PreToolUseEvent, self._validate_tool_call)
        self.hooks.on(PreToolUseEvent, self._enforce_tool_policy)

    def _validate_tool_call(self, event: PreToolUseEvent) -> str | None:
        return validate_tool_call(
            self._tool_manager.get(event.name),
            event.name,
            event.args,
            self._tool_manager.workspace,
        )

    def clear_session_allows(self) -> None:
        """Reset session-scoped temporary approvals after permissions change."""
        self._session_allows = EMPTY_RULES

    def _remember_session_allows(self, added: PolicyRuleSet) -> None:
        self._session_allows = merge_rule_sets(self._session_allows, added)

    def _active_command_rules(self) -> tuple[CommandPolicyRule, ...]:
        if self._command_rules is not None:
            return self._command_rules
        if self._permissions_path is not None:
            loaded = load_permissions_cached(self._permissions_path)
            if loaded is not None:
                return loaded
            if self._agent.approval is ApprovalMode.AUTO:
                return default_strict_command_rules()
        return ()

    async def _enforce_tool_policy(self, event: PreToolUseEvent) -> str | None:
        tool = self._tool_manager.get(event.name)
        if tool is None:
            return None  # _validate_tool_call already rejected unknown tools
        default_ruleset = (
            default_rules(read_only_roots=(self._outputs_dir,))
            if self._outputs_dir is not None
            else None
        )
        return await enforce_tool_policy(
            tool,
            event.args,
            workspace=self._tool_manager.workspace,
            approval=self._agent.approval,
            confirm=self._ui_bridge.on_confirm,
            web_search_enabled=self._web_search_enabled,
            session_allows=self._session_allows,
            command_rules=self._active_command_rules(),
            default_ruleset=default_ruleset,
            mcp_auto_approve=self._tool_manager.mcp_auto_approve,
            on_session_allow=(
                self._remember_session_allows if self.parent_id is None else None
            ),
        )

    async def _run_subagent(
        self,
        *,
        agent: str | None,
        prompt: str,
    ) -> str:
        """Run one isolated child session for a delegated subagent call."""
        if self._child_factory is None or not self._subagent_profiles:
            raise ValueError("subagent runner is not available; cannot delegate")
        name = agent or next(iter(self._subagent_profiles))
        profile = self._subagent_profiles.get(name)
        if profile is None:
            available = ", ".join(self._subagent_profiles)
            raise ValueError(
                f"unknown subagent '{name}'; available: {available}"
            )
        child_archive = new_session_archive(
            self._tool_manager.workspace,
            agent=name,
            reasoning_effort=self._reasoning_effort,
            web_search_enabled=self._web_search_enabled,
            connection=self._connection_name,
        )
        child = self._child_factory(
            self._core_config,
            child_archive,
            parent_id=self.session_id,
            agents={name: profile},
            llm_client=self._llm_client,
            skills=self._skills,
            project_instructions=self._project_instructions,
            command_rules=self._active_command_rules(),
        )
        child.bind_ui_bridge(silent_ui())
        try:
            await child.open()
            # Wall-clock cap: a hung child must not block the parent turn.
            return await asyncio.wait_for(
                child.run_prompt(prompt), timeout=SUBAGENT_TIMEOUT_S
            )
        except asyncio.TimeoutError:
            partial = child.latest_assistant_text()
            if partial:
                return (
                    f"Error: subagent '{name}' timed out after "
                    f"{SUBAGENT_TIMEOUT_S}s and was cancelled. "
                    f"Partial findings before timeout:\n\n{partial}"
                )
            return (
                f"Error: subagent '{name}' timed out after "
                f"{SUBAGENT_TIMEOUT_S}s and was cancelled. "
                "Try a narrower task or split it up."
            )
        finally:
            cached, cache_prompt = child.cache_usage_totals()
            if cache_prompt > 0:
                self._context.total_cached_tokens += cached
                self._context.total_cache_prompt_tokens += cache_prompt
                if self._ui_bridge.on_usage is not None:
                    self._ui_bridge.on_usage()
            await child.close()
