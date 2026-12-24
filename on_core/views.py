"""Read-only data views returned by the public Engine / Session API.

All views are plain frozen dataclasses built from stdlib types only (and other
views). They are constructed at the API boundary from internal state and never
reuse internal classes. Events are defined separately in ``on_core.events``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from .session import Session

# ---------------------------------------------------------------------------
# Engine views
# ---------------------------------------------------------------------------


EngineState = Literal["created", "running", "terminated"]
SessionState = Literal["created", "started", "closed"]
ApprovalMode = Literal["plan", "confirm", "auto"]
ReasoningEffort = Literal["none", "low", "medium", "high", "xhigh", "max"]
PermissionAction = Literal["allow", "confirm", "deny"]
SkillScope = Literal["user", "project"]
MemoryScope = Literal["user", "project"]
MemoryKind = Literal["preference", "fact", "decision"]
MemorySource = Literal["manual", "agent"]
McpTransport = Literal["stdio", "streamable_http", "sse"]
McpServerState = Literal["connected", "connecting", "disabled", "error"]
TodoStatus = Literal["pending", "in_progress", "completed"]

SettingsDomain = Literal[
    "config",
    "connections",
    "permissions",
    "skills",
    "memories",
    "mcp",
    "browser",
]


@dataclass(frozen=True, slots=True)
class EngineStatusOutput:
    """Lifecycle and readiness snapshot of one Engine."""

    state: EngineState
    model_configured: bool


@dataclass(frozen=True, slots=True)
class RuntimeOutput:
    """Active global runtime configuration."""

    default_connection: str
    compact_at_percent: int


@dataclass(frozen=True, slots=True)
class ProviderPresetOutput:
    """One built-in LLM provider preset for connection setup."""

    provider: str
    provider_label: str
    base_url: str
    model_hint: str


@dataclass(frozen=True, slots=True)
class ConnectionOutput:
    """One saved LLM endpoint connection with its own default model (no secrets)."""

    name: str
    provider: str
    provider_label: str
    base_url: str
    has_api_key: bool
    is_default: bool
    default_model: str = ""
    default_context_window: int = 300_000


@dataclass(frozen=True, slots=True)
class ModelOptionOutput:
    """One model discovered from a connection's ``/models`` endpoint."""

    id: str
    name: str
    context: int | None = None
    featured: bool = False


@dataclass(frozen=True, slots=True)
class QuotaWindowOutput:
    """One rolling quota bucket reported by a provider (e.g. 5h, wk, mo)."""

    label: str
    percent: float
    status: str = "ok"
    resets_at: str = ""


@dataclass(frozen=True, slots=True)
class ConnectionUsageOutput:
    """Provider quota/usage snapshot for one saved connection."""

    windows: tuple[QuotaWindowOutput, ...] = ()


@dataclass(frozen=True, slots=True)
class SettingsCapabilitiesOutput:
    """Read-only availability flags for settings groups."""

    runtime_config: bool
    connections: bool
    permissions: bool
    skills: bool
    mcp_servers: bool
    memories: bool


@dataclass(frozen=True, slots=True)
class BrowserTabOutput:
    """One open tab inside the managed Chromium browser."""

    index: int
    url: str
    title: str = ""
    active: bool = False


@dataclass(frozen=True, slots=True)
class BrowserStatusOutput:
    """Read-only state of the Engine-owned managed Chromium browser."""

    installed: bool = False
    installing: bool = False
    launching: bool = False
    running: bool = False
    navigating: bool = False
    clearing: bool = False
    chromium_version: str = ""
    download_progress: float | None = None
    download_detail: str = ""
    current_url: str = ""
    current_title: str = ""
    tabs: tuple[BrowserTabOutput, ...] = ()
    browsers_dir: str = ""
    browsers_bytes: int = 0
    profile_dir: str = ""
    profile_bytes: int = 0
    notice: str = ""
    notice_kind: str = "success"
    error: str = ""
    playwright_available: bool = True


@dataclass(frozen=True, slots=True)
class ShellRules:
    """Shell command rule lists grouped by action."""

    deny: tuple[str, ...]
    confirm: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class PermissionsOutput:
    """Current ``permissions.json`` shell-rule state."""

    path: str
    exists: bool
    is_default: bool
    shell_rules: ShellRules
    default_shell_rules: ShellRules
    warnings: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class PermissionDecisionOutput:
    """One permission evaluation outcome (preview only)."""

    action: PermissionAction
    stage: str
    reason: str
    rule_id: str


@dataclass(frozen=True, slots=True)
class ShellPermissionPreviewOutput:
    """Preview of one shell command across all three approval modes."""

    plan: PermissionDecisionOutput
    confirm: PermissionDecisionOutput
    auto: PermissionDecisionOutput


@dataclass(frozen=True, slots=True)
class RuleValidationOutput:
    """Inline validation result for one shell permission rule."""

    valid: bool
    pattern: str
    error: str


@dataclass(frozen=True, slots=True)
class SkillOutput:
    """One discovered user or project skill."""

    name: str
    description: str
    scope: SkillScope


@dataclass(frozen=True, slots=True)
class MemoryOutput:
    """One persisted long-term memory record."""

    id: str
    content: str
    scope: MemoryScope
    project: str
    kind: MemoryKind
    tags: tuple[str, ...]
    pinned: bool
    source: MemorySource
    source_session_id: str
    created_at: float
    updated_at: float


@dataclass(frozen=True, slots=True)
class McpServerOutput:
    """One configured MCP server merged with its live runtime status."""

    name: str
    transport: McpTransport
    command: str
    args: tuple[str, ...]
    env: tuple[tuple[str, str], ...]
    cwd: str | None
    url: str
    headers: tuple[tuple[str, str], ...]
    enabled: bool
    auto_approve: bool
    timeout_s: float
    state: McpServerState
    tools: tuple[str, ...]
    error: str


@dataclass(frozen=True, slots=True)
class HookEventOutput:
    """Metadata for one supported app-global hook event."""

    name: str
    description: str
    veto: bool
    fields: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class RestoredSessionOutput:
    """One persisted session loaded by ``Engine.restore_sessions``."""

    session: Session
    metadata: dict[str, object]


@dataclass(frozen=True, slots=True)
class RestoreSessionsOutput:
    """All sessions restored from disk plus any non-fatal store warnings."""

    sessions: tuple[RestoredSessionOutput, ...] = ()
    warnings: tuple[str, ...] = ()


# ---------------------------------------------------------------------------
# Session views
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class TodoItemOutput:
    """One item in the session task list."""

    content: str
    status: TodoStatus


@dataclass(frozen=True, slots=True)
class SessionStatusOutput:
    """Lifecycle and queue snapshot of one Session."""

    state: SessionState
    busy: bool
    pending_inputs: tuple[str, ...]
    settings_editable: bool
    model_configured: bool


@dataclass(frozen=True, slots=True)
class SessionSnapshotOutput:
    """Read-only snapshot of live session settings and state."""

    agent_names: tuple[str, ...]
    agent_name: str
    model: str
    connection_name: str
    reasoning_effort: ReasoningEffort
    workspace: str
    web_search_enabled: bool
    approval_mode: ApprovalMode
    todos: tuple[TodoItemOutput, ...]


@dataclass(frozen=True, slots=True)
class BrowserSessionSnapshotOutput:
    """Read-only live settings of a standalone Browser Use session."""

    connection_name: str
    model: str
    reasoning_effort: ReasoningEffort


@dataclass(frozen=True, slots=True)
class CompactionOutput:
    """Structured outcome of one ``Session.compact()`` operation."""

    changed: bool
    summarized_messages: int = 0
    summary: str | None = None
    error: str | None = None
    message: str = ""


@dataclass(frozen=True, slots=True)
class ContextUsageOutput:
    """Token usage and prompt-cache statistics for one session."""

    last_prompt_tokens: int
    last_completion_tokens: int
    total_cached_tokens: int
    cache_hit_ratio: float | None
    context_tokens: int
    context_window: int
    context_ratio: float
    estimated: bool


@dataclass(frozen=True, slots=True)
class CommandOutput:
    """One node in the slash-command tree."""

    name: str
    path: str
    description: str
    executable: bool
    children: tuple[CommandOutput, ...] = ()


# ---------------------------------------------------------------------------
# Public input specs & interactive request/response dataclasses
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ConnectionInput:
    """Input specification for creating or updating one saved LLM endpoint.

    ``None`` means "not supplied": on create the defaults are applied, while
    on edit the stored value is preserved. Passing ``api_key`` as ``""`` or
    ``None`` on edit also preserves the stored key.
    """

    name: str
    provider: str | None = None
    base_url: str | None = None
    api_key: str | None = None
    default_model: str | None = None
    default_context_window: int | None = None


@dataclass(frozen=True, slots=True)
class MemoryInput:
    """Input specification for creating one manual long-term memory."""

    content: str
    scope: MemoryScope = "user"
    project: str = ""
    kind: MemoryKind = "fact"
    tags: tuple[str, ...] = ()
    pinned: bool = False


@dataclass(frozen=True, slots=True)
class MemoryUpdateInput:
    """Partial update specification for an existing manual memory."""

    content: str | None = None
    kind: MemoryKind | None = None
    tags: tuple[str, ...] | None = None
    pinned: bool | None = None


@dataclass(frozen=True, slots=True)
class SkillInput:
    """Input specification for saving one ``SKILL.md`` document."""

    name: str
    description: str
    body: str
    scope: SkillScope = "user"


@dataclass(frozen=True, slots=True)
class McpServerInput:
    """Input specification for creating or updating one MCP server."""

    name: str
    transport: McpTransport
    command: str = ""
    args: tuple[str, ...] = ()
    env: tuple[tuple[str, str], ...] = ()
    cwd: str | None = None
    url: str = ""
    headers: tuple[tuple[str, str], ...] = ()
    enabled: bool = True
    auto_approve: bool = False
    timeout_s: float = 60.0


@dataclass(frozen=True, slots=True)
class AskUserOption:
    """One structured choice inside an ``AskUserRequest``."""

    label: str
    detail: str = ""


@dataclass(frozen=True, slots=True)
class AskUserRequest:
    """Typed blocking question passed to ``Session.start(on_ask_user=...)``."""

    question: str
    options: tuple[AskUserOption, ...] = ()
    allow_free_text: bool = True
    default_if_no_answer: str = ""


@dataclass(frozen=True, slots=True)
class AskUserResponse:
    """Typed answer returned from ``Session.start(on_ask_user=...)``."""

    answer: str
    selected_option: str | None = None
    timed_out: bool = False


ConfirmDecision = Literal["deny", "allow_once", "allow_session"]


@dataclass(frozen=True, slots=True)
class ConfirmRequest:
    """Typed permission confirmation request passed to ``Session.start(on_confirm=...)``."""

    tool_name: str
    args: dict[str, object]
    reason: str = ""
    stage: str = ""
    rule_id: str = ""
