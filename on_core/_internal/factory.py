"""Session assembly: build core collaborators and wire a SessionRuntime."""

from __future__ import annotations

from pathlib import Path

from . import config as _config
from .agent import AgentProfile, default_agent_profiles, default_subagent_profiles
from .config import (
    DEFAULT_MAX_STEPS,
    SUBAGENT_MAX_PARALLEL,
    CoreConfig,
    resolve_connection,
)
from .input import InputInterpreter
from .llm import build_llm_client
from .mcp import McpManager
from .policy.rules import load_permissions_config, sandbox_denied_paths
from .prompts import AGENTS_FILENAME, EXPLORE_SUBAGENT_SYSTEM_PROMPT, SYSTEM_PROMPT
from .session.archive import SessionArchive
from .session.runtime import SessionRuntime
from .skills import discover_prompt_skills
from .tools import (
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
    EXPLORE_SUBAGENT_SYSTEM_PROMPT, DEFAULT_MAX_STEPS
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
) -> SessionRuntime:
    """Build a runtime from one ``SessionArchive``.

    The archive is the single source for the workspace, session ID, agent,
    reasoning effort, web-search flag, and (when present) persisted history.
    A primary session also gets the subagent roster and a child factory for
    isolated subagent runs.
    """
    workspace = archive.workspace
    llm_client = build_llm_client(
        resolve_connection(core_config, archive.connection)
    )
    tools = default_tools()
    if parent_id is None:
        tools.append(
            make_subagent_tool(
                DEFAULT_SUBAGENT_CHOICES, max_parallel=SUBAGENT_MAX_PARALLEL
            )
        )
        tools.extend((MCP_LIST_TOOL, MCP_CALL_TOOL))
    user_root = _config.user_skills_dir()
    overrides = load_permissions_config(_config.user_permissions_path())
    tool_manager = ToolManager(
        workspace,
        tools,
        user_skills_dir=user_root,
        shell_backend_mode=core_config.shell_backend_mode,
        mcp_manager=mcp if parent_id is None else None,
        sensitive_paths=sandbox_denied_paths(overrides=overrides),
    )
    skills = discover_prompt_skills(tool_manager.workspace, user_root)
    project_instructions = load_project_instructions(tool_manager.workspace)
    input_interpreter = InputInterpreter(
        tool_manager.workspace, rule_overrides=overrides
    )
    return SessionRuntime(
        core_config=core_config,
        archive=archive,
        llm_client=llm_client,
        tool_manager=tool_manager,
        input_interpreter=input_interpreter,
        skills=skills,
        project_instructions=project_instructions,
        agents=DEFAULT_AGENT_PROFILES if agents is None else agents,
        parent_id=parent_id,
        subagent_profiles=DEFAULT_SUBAGENT_PROFILES if parent_id is None else None,
        child_factory=build_session_runtime if parent_id is None else None,
        mcp_status=(
            mcp.status_summary if parent_id is None and mcp is not None else None
        ),
        rule_overrides=overrides,
    )
