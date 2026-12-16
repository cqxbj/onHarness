"""Session assembly: build core collaborators and wire a SessionRuntime."""

from __future__ import annotations

import tempfile
from pathlib import Path

from . import persistence as _persistence
from .agent import AgentProfile, default_agent_profiles, default_subagent_profiles
from .config import (
    DEFAULT_MAX_STEPS,
    SUBAGENT_MAX_PARALLEL,
    SUBAGENT_MAX_STEPS,
    CoreConfig,
)
from .input import InputInterpreter
from .llm import LLMClient, resolve_connection
from .mcp import McpManager
from .policy.rules import CommandPolicyRule
from .prompts import AGENTS_FILENAME, EXPLORE_SUBAGENT_SYSTEM_PROMPT, SYSTEM_PROMPT
from .session.archive import SessionArchive
from .session.runtime import SessionRuntime
from .session.store import OUTPUTS_DIR_NAME
from .skills import SkillMeta, discover_prompt_skills
from .tools import (
    ASK_USER_TOOL_NAME,
    MCP_CALL_TOOL,
    MCP_LIST_TOOL,
    ToolManager,
    default_tools,
    make_subagent_tool,
)

# Built-in roster: agent.py only provides the factory; prompt text and step
# limit are injected here. Insertion order sets the default agent (build).
DEFAULT_AGENT_PROFILES = default_agent_profiles(SYSTEM_PROMPT, DEFAULT_MAX_STEPS)

# Built-in subagent roster: the runtime owns profile resolution, so the tool
# layer only needs the names and descriptions that shape its schema.
DEFAULT_SUBAGENT_PROFILES = default_subagent_profiles(
    EXPLORE_SUBAGENT_SYSTEM_PROMPT, SUBAGENT_MAX_STEPS
)
DEFAULT_SUBAGENT_CHOICES = {
    name: profile.description
    for name, profile in DEFAULT_SUBAGENT_PROFILES.items()
}

AGENTS_MAX_CHARS = 32_000


def load_project_instructions(workspace: Path) -> str:
    """Read the workspace AGENTS.md once; return empty text when unavailable.

    The file must resolve inside the workspace, so a symlink cannot pull in an
    outside tree. Unreadable or non-UTF-8 files are ignored rather than failing
    the session.
    """
    root = Path(workspace).expanduser().resolve()
    try:
        path = (root / AGENTS_FILENAME).resolve()
    except OSError:
        return ""
    if not path.is_relative_to(root) or not path.is_file():
        return ""

    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return ""
    if not text.strip():
        return ""

    if len(text) > AGENTS_MAX_CHARS:
        # Bound prompt size; keep the beginning, where setup/commands live.
        return (
            text[:AGENTS_MAX_CHARS].rstrip()
            + f"\n\n... (truncated at {AGENTS_MAX_CHARS} characters)"
        )
    return text.strip()


def build_session_runtime(
    core_config: CoreConfig,
    archive: SessionArchive,
    *,
    parent_id: str | None = None,
    agents: dict[str, AgentProfile] | None = None,
    mcp: McpManager | None = None,
    llm_client: LLMClient | None = None,
    skills: list[SkillMeta] | None = None,
    project_instructions: str | None = None,
    command_rules: tuple[CommandPolicyRule, ...] | None = None,
) -> SessionRuntime:
    """Build a runtime from one ``SessionArchive``.

    The archive is the single source for the workspace, session ID, agent,
    reasoning effort, web-search flag, and (when present) persisted history.
    A primary session also gets the subagent roster and a child factory for
    isolated subagent runs. Child sessions reuse parent-supplied static data
    and HTTP client pool and skip shell backend probing / command parsing.
    """
    is_child = parent_id is not None
    workspace = archive.workspace
    owns_llm_client = llm_client is None
    if llm_client is None:
        llm_client = LLMClient(
            resolve_connection(
                core_config.connections,
                core_config.default_connection,
                archive.connection,
            )
        )
    tools = default_tools()
    if not is_child:
        tools.append(
            make_subagent_tool(
                DEFAULT_SUBAGENT_CHOICES, max_parallel=SUBAGENT_MAX_PARALLEL
            )
        )
        tools.extend((MCP_LIST_TOOL, MCP_CALL_TOOL))
    else:
        # Subagents run unattended; only the primary conversation can ask the user.
        tools = [tool for tool in tools if tool.name != ASK_USER_TOOL_NAME]
    user_root = _persistence.skills_dir()
    permissions_path = (
        None if command_rules is not None else _persistence.permissions_path()
    )
    outputs_dir = (
        _persistence.sessions_dir() / archive.session_id / OUTPUTS_DIR_NAME
        if not is_child
        else Path(tempfile.gettempdir()) / f"on-harness-subagent-{archive.session_id}"
    )
    tool_manager = ToolManager(
        workspace,
        tools,
        user_skills_dir=user_root,
        mcp_manager=mcp if not is_child else None,
        outputs_dir=outputs_dir,
    )
    resolved_skills = (
        skills
        if skills is not None
        else discover_prompt_skills(tool_manager.workspace, user_root)
    )
    resolved_instructions = (
        project_instructions
        if project_instructions is not None
        else load_project_instructions(tool_manager.workspace)
    )
    input_interpreter = (
        None
        if is_child
        else InputInterpreter(tool_manager.workspace)
    )
    return SessionRuntime(
        core_config=core_config,
        archive=archive,
        llm_client=llm_client,
        tool_manager=tool_manager,
        input_interpreter=input_interpreter,
        skills=resolved_skills,
        project_instructions=resolved_instructions,
        agents=DEFAULT_AGENT_PROFILES if agents is None else agents,
        parent_id=parent_id,
        subagent_profiles=DEFAULT_SUBAGENT_PROFILES if not is_child else None,
        child_factory=build_session_runtime if not is_child else None,
        mcp_status=(
            mcp.status_summary if not is_child and mcp is not None else None
        ),
        command_rules=command_rules,
        permissions_path=permissions_path,
        outputs_dir=outputs_dir,
        owns_llm_client=owns_llm_client,
    )
