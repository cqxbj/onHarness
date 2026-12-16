"""Encode, decode, and validate the opaque core session archive."""

from __future__ import annotations

import copy
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TypedDict
from uuid import uuid4

from ..config import WEB_SEARCH_DEFAULT_ENABLED
from ..context import (
    ChatMessage,
    ToolCall,
    assistant_message,
    system_message,
    tool_call,
    tool_result_message,
    user_message,
)
from ..llm import EFFORT_CHOICES, EFFORT_DEFAULT

__all__ = [
    "ARCHIVE_VERSION",
    "ArchiveUsage",
    "SessionArchive",
    "SessionArchiveError",
    "decode_archive",
    "encode_archive",
    "is_valid_session_id",
    "new_session_archive",
]

ARCHIVE_VERSION = 1

# Session IDs become file names; allow only safe characters.
SESSION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")


def is_valid_session_id(value: object) -> bool:
    """Whether ``value`` is a safe, portable session ID."""
    return isinstance(value, str) and SESSION_ID_RE.fullmatch(value) is not None


class SessionArchiveError(ValueError):
    """The archive is malformed or comes from an unsupported version."""


class ArchiveUsage(TypedDict, total=False):
    """Token counters serialized inside a session archive."""

    last_prompt_tokens: int
    last_completion_tokens: int
    last_usage_available: bool
    total_cached_tokens: int
    total_cache_prompt_tokens: int


@dataclass(frozen=True, slots=True)
class SessionArchive:
    """Immutable assembly and persistence snapshot of one session."""

    session_id: str
    workspace: Path
    agent: str = ""
    reasoning_effort: str = EFFORT_DEFAULT
    web_search_enabled: bool = WEB_SEARCH_DEFAULT_ENABLED
    connection: str = ""
    messages: tuple[ChatMessage, ...] = ()
    usage: ArchiveUsage = field(default_factory=lambda: ArchiveUsage())


def new_session_archive(
    workspace: Path | str,
    *,
    agent: str = "",
    reasoning_effort: str = EFFORT_DEFAULT,
    web_search_enabled: bool = WEB_SEARCH_DEFAULT_ENABLED,
    connection: str = "",
    session_id: str | None = None,
) -> SessionArchive:
    """Build an empty archive snapshot for a brand-new session."""
    if workspace is None:
        raise TypeError("workspace is required")
    if reasoning_effort not in EFFORT_CHOICES:
        choices = ", ".join(EFFORT_CHOICES)
        raise ValueError(
            f"unknown reasoning effort '{reasoning_effort}'; expected: {choices}"
        )
    return SessionArchive(
        session_id=session_id or uuid4().hex,
        workspace=Path(workspace).expanduser(),
        agent=agent,
        reasoning_effort=reasoning_effort,
        web_search_enabled=bool(web_search_enabled),
        connection=connection,
    )


def encode_archive(archive: SessionArchive) -> dict[str, object]:
    """Return a deep-copied JSON archive for one session."""
    return {
        "archive_version": ARCHIVE_VERSION,
        "session_id": archive.session_id,
        "workspace": str(archive.workspace),
        "agent": archive.agent,
        "reasoning_effort": archive.reasoning_effort,
        "web_search_enabled": archive.web_search_enabled,
        "connection": archive.connection,
        "messages": copy.deepcopy(list(archive.messages)),
        "usage": dict(archive.usage),
    }


def decode_archive(raw: Mapping[str, object]) -> SessionArchive:
    """Validate and rebuild a ``SessionArchive`` from a raw archive mapping."""
    if not isinstance(raw, Mapping):
        raise SessionArchiveError("archive must be a JSON object")
    version = raw.get("archive_version")
    if isinstance(version, bool) or version != ARCHIVE_VERSION:
        raise SessionArchiveError(
            f"unsupported archive_version {version!r}; expected {ARCHIVE_VERSION}"
        )

    session_id = raw.get("session_id")
    if not is_valid_session_id(session_id):
        raise SessionArchiveError("session_id is not a safe session identifier")
    assert isinstance(session_id, str)

    workspace = raw.get("workspace")
    agent = raw.get("agent")
    effort = raw.get("reasoning_effort")
    web_search = raw.get("web_search_enabled")
    if not isinstance(workspace, str) or not workspace.strip():
        raise SessionArchiveError("workspace must be a non-empty string")
    if not isinstance(agent, str) or not agent:
        raise SessionArchiveError("agent must be a non-empty string")
    if not isinstance(effort, str) or not effort:
        raise SessionArchiveError("reasoning_effort must be a non-empty string")
    if not isinstance(web_search, bool):
        raise SessionArchiveError("web_search_enabled must be a boolean")
    connection = raw.get("connection", "")
    if not isinstance(connection, str):
        raise SessionArchiveError("connection must be a string")

    raw_messages = raw.get("messages")
    if not isinstance(raw_messages, list) or not raw_messages:
        raise SessionArchiveError("messages must be a non-empty list")
    messages = tuple(
        _decode_message(item, index) for index, item in enumerate(raw_messages)
    )
    if messages[0].get("role") != "system":
        raise SessionArchiveError("messages[0] must be the system prompt")
    _validate_message_sequence(messages)

    return SessionArchive(
        session_id=session_id,
        workspace=Path(workspace).expanduser(),
        agent=agent,
        reasoning_effort=effort,
        web_search_enabled=web_search,
        connection=connection,
        messages=messages,
        usage=_decode_usage(raw.get("usage")),
    )


def _decode_message(value: object, index: int) -> ChatMessage:
    where = f"messages[{index}]"
    if not isinstance(value, Mapping):
        raise SessionArchiveError(f"{where} must be a JSON object")
    role = value.get("role")
    content = value.get("content")

    if role in ("system", "user"):
        if not isinstance(content, str):
            raise SessionArchiveError(f"{where}.content must be a string")
        return system_message(content) if role == "system" else user_message(content)

    if role == "assistant":
        if content is not None and not isinstance(content, str):
            raise SessionArchiveError(
                f"{where}.content must be a string or null"
            )
        raw_calls = value.get("tool_calls")
        calls: list[ToolCall] | None = None
        if raw_calls is not None:
            if not isinstance(raw_calls, list):
                raise SessionArchiveError(f"{where}.tool_calls must be a list")
            calls = [
                _decode_tool_call(call, f"{where}.tool_calls[{i}]")
                for i, call in enumerate(raw_calls)
            ]
        reasoning = value.get("reasoning_content")
        if reasoning is not None and not isinstance(reasoning, str):
            raise SessionArchiveError(
                f"{where}.reasoning_content must be a string"
            )
        return assistant_message(
            content, tool_calls=calls, reasoning_content=reasoning
        )

    if role == "tool":
        call_id = value.get("tool_call_id")
        if call_id is not None and not isinstance(call_id, str):
            raise SessionArchiveError(
                f"{where}.tool_call_id must be a string or null"
            )
        if not isinstance(content, str):
            raise SessionArchiveError(f"{where}.content must be a string")
        return tool_result_message(call_id, content)

    raise SessionArchiveError(
        f"{where}.role must be one of system/user/assistant/tool"
    )


def _decode_tool_call(value: object, where: str) -> ToolCall:
    if not isinstance(value, Mapping):
        raise SessionArchiveError(f"{where} must be a JSON object")
    call_id = value.get("id")
    call_type = value.get("type", "function")
    function = value.get("function")
    if call_id is not None and not isinstance(call_id, str):
        raise SessionArchiveError(f"{where}.id must be a string or null")
    if not isinstance(call_type, str):
        raise SessionArchiveError(f"{where}.type must be a string")
    if not isinstance(function, Mapping):
        raise SessionArchiveError(f"{where}.function must be a JSON object")
    name = function.get("name")
    arguments = function.get("arguments")
    if not isinstance(name, str) or not isinstance(arguments, str):
        raise SessionArchiveError(
            f"{where}.function name and arguments must be strings"
        )
    return tool_call(call_id, name, arguments, call_type=call_type)


def _validate_message_sequence(messages: tuple[ChatMessage, ...]) -> None:
    """Reject history shapes the provider would refuse on the next request."""
    pending: list[str | None] = []
    for index, message in enumerate(messages[1:], start=1):
        role = message.get("role")
        where = f"messages[{index}]"
        if role == "system":
            raise SessionArchiveError(
                f"{where}: system prompt may only appear at index 0"
            )
        if role == "tool":
            if not pending:
                raise SessionArchiveError(
                    f"{where}: tool result has no preceding tool call"
                )
            try:
                pending.remove(message.get("tool_call_id"))
            except ValueError as exc:
                raise SessionArchiveError(
                    f"{where}: tool result does not match a pending tool call"
                ) from exc
            continue

        if pending:
            raise SessionArchiveError(
                f"{where}: assistant tool calls have no matching results"
            )
        if role == "assistant":
            calls = message.get("tool_calls") or []
            pending = [call.get("id") for call in calls]

    if pending:
        raise SessionArchiveError(
            "assistant tool calls at the end of history have no results"
        )


def _decode_usage(value: object) -> ArchiveUsage:
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise SessionArchiveError("usage must be a JSON object")
    available = value.get("last_usage_available", False)
    if not isinstance(available, bool):
        raise SessionArchiveError("usage.last_usage_available must be a boolean")

    result: ArchiveUsage = {"last_usage_available": available}
    for key in (
        "last_prompt_tokens",
        "last_completion_tokens",
        "total_cached_tokens",
        "total_cache_prompt_tokens",
    ):
        raw_num = value.get(key, 0)
        if raw_num is None:
            raw_num = 0
        if isinstance(raw_num, bool) or not isinstance(raw_num, int) or raw_num < 0:
            raise SessionArchiveError(f"usage.{key} must be a non-negative int")
        result[key] = raw_num
    return result
