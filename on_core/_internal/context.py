"""Context: saved conversation state and compaction policy.

The module has two sections:

1. Context data and the small helpers that read or mutate it.
2. Compaction policy, kept as independent functions that take a Context.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Awaitable, Literal, NotRequired, Protocol, TypedDict

# ===========================================================================
# Context data
# ===========================================================================

# Prefix marking the per-turn environment/policy metadata injected by the turn loop.
AGENT_STATUS_HEADER = "<agent status>"
AGENT_STATUS_FOOTER = "</agent status>"


# The message shapes below mirror the OpenAI chat-completions wire format.
# History only ever contains these four roles; anything else is a bug in the
# code that builds the request, so the union keeps the shape checkable.
class ToolCallFunction(TypedDict):
    name: str
    arguments: str


class ToolCall(TypedDict):
    id: str | None
    type: str
    function: ToolCallFunction


class SystemMessage(TypedDict):
    role: Literal["system"]
    content: str


class UserMessage(TypedDict):
    role: Literal["user"]
    content: str


class AssistantMessage(TypedDict):
    role: Literal["assistant"]
    content: str | None
    tool_calls: NotRequired[list[ToolCall]]
    reasoning_content: NotRequired[str]


class ToolMessage(TypedDict):
    role: Literal["tool"]
    tool_call_id: str | None
    content: str


ChatMessage = SystemMessage | UserMessage | AssistantMessage | ToolMessage


@dataclass
class Context:
    """One conversation's saved state. It owns no policy."""

    messages: list[ChatMessage]
    # Caller-supplied limits; config.py owns their defaults and allowed range.
    context_window: int
    compact_at_percent: int
    last_prompt_tokens: int = 0
    last_completion_tokens: int = 0
    last_usage_available: bool = False
    # Cumulative prompt-cache stats over requests that reported them. They
    # survive compaction and connection switches; /clear starts a new
    # conversation and resets them. The denominator only counts requests that
    # actually reported cache stats, so endpoints that omit them never
    # dilute the ratio.
    total_cached_tokens: int = 0
    total_cache_prompt_tokens: int = 0


def new_context(
    system_prompt: str,
    context_window: int,
    compact_at_percent: int,
) -> Context:
    """Build a context with its initial system prompt and caller-supplied limits."""
    return Context(
        messages=[system_message(system_prompt)],
        context_window=context_window,
        compact_at_percent=compact_at_percent,
    )


def restore_context(
    messages: Sequence[ChatMessage],
    context_window: int,
    compact_at_percent: int,
    *,
    last_prompt_tokens: int = 0,
    last_completion_tokens: int = 0,
    last_usage_available: bool = False,
    total_cached_tokens: int = 0,
    total_cache_prompt_tokens: int = 0,
) -> Context:
    """Rebuild a context from archived messages, usage counters, and limits."""
    return Context(
        messages=list(messages),
        context_window=context_window,
        compact_at_percent=compact_at_percent,
        last_prompt_tokens=last_prompt_tokens,
        last_completion_tokens=last_completion_tokens,
        last_usage_available=last_usage_available,
        total_cached_tokens=total_cached_tokens,
        total_cache_prompt_tokens=total_cache_prompt_tokens,
    )


def get_context_system_prompt(context: Context) -> str:
    content = context.messages[0].get("content")
    return content if isinstance(content, str) else ""


def set_context_system_prompt(context: Context, prompt: str) -> None:
    """Replace the system prompt while keeping the conversation history."""
    context.messages[0] = system_message(prompt)


def clear_context(context: Context) -> None:
    """Clear conversation history while preserving the system prompt and limits."""
    context.messages[:] = context.messages[:1]
    clear_usage(context)
    # /clear starts a fresh conversation; session-cumulative cache stats reset
    # with it. Compaction calls clear_usage directly and deliberately keeps
    # them; connection switches do not touch usage at all.
    context.total_cached_tokens = 0
    context.total_cache_prompt_tokens = 0


def system_message(text: str) -> SystemMessage:
    return {"role": "system", "content": text}


def user_message(text: str) -> UserMessage:
    return {"role": "user", "content": text}


def tool_call(
    call_id: str | None,
    name: str,
    arguments: str,
    *,
    call_type: str = "function",
) -> ToolCall:
    return {
        "id": call_id,
        "type": call_type,
        "function": {"name": name, "arguments": arguments},
    }


def assistant_message(
    content: str | None,
    *,
    tool_calls: list[ToolCall] | None = None,
    reasoning_content: str | None = None,
) -> AssistantMessage:
    message: AssistantMessage = {"role": "assistant", "content": content}
    if tool_calls is not None:
        message["tool_calls"] = tool_calls
    if reasoning_content is not None:
        message["reasoning_content"] = reasoning_content
    return message


def tool_result_message(
    tool_call_id: str | None,
    content: str,
) -> ToolMessage:
    return {
        "role": "tool",
        "tool_call_id": tool_call_id,
        "content": content,
    }


def agent_status_message(body: str) -> UserMessage:
    return {
        "role": "user",
        "content": f"{AGENT_STATUS_HEADER}\n{body}\n{AGENT_STATUS_FOOTER}",
    }


def _is_agent_status_message(message: ChatMessage) -> bool:
    """Whether a message is the per-turn environment/policy metadata."""
    content = message.get("content")
    return (
        message.get("role") == "user"
        and isinstance(content, str)
        and content.startswith(f"{AGENT_STATUS_HEADER}\n")
        and content.endswith(f"\n{AGENT_STATUS_FOOTER}")
    )


def has_agent_status(context: Context) -> bool:
    return any(
        _is_agent_status_message(message) for message in context.messages
    )


# History writes go through these named operations. Callers describe the turn
# event; this module owns message ordering and wire-format invariants.
def append_user_turn(
    context: Context,
    texts: str | Sequence[str],
    status_body: str,
) -> None:
    """Append one or more user messages, then one environment/policy status."""
    user_texts = (texts,) if isinstance(texts, str) else tuple(texts)
    for text in user_texts:
        context.messages.append(user_message(text))
    context.messages.append(agent_status_message(status_body))


def ensure_agent_status(context: Context, status_body: str) -> None:
    """Re-inject status after compaction removed the current turn's copy."""
    if not has_agent_status(context):
        context.messages.append(agent_status_message(status_body))


def append_assistant_message(
    context: Context,
    message: AssistantMessage,
) -> None:
    context.messages.append(message)


def append_interrupted_assistant(
    context: Context,
    message: AssistantMessage,
) -> str:
    """Store a cut-short reply and return its visible text.

    Drop half-emitted tool calls: their arguments may be invalid JSON, and
    orphan calls without results would poison the next request. A string
    content is required because the reply is replayed to the provider.
    """
    message.pop("tool_calls", None)
    if message.get("content") is None:
        message["content"] = ""
    append_assistant_message(context, message)
    return message.get("content") or ""


def append_tool_result(
    context: Context,
    tool_call_id: str | None,
    content: str,
) -> None:
    context.messages.append(tool_result_message(tool_call_id, content))


def update_limits(
    context: Context,
    context_window: int,
    compact_at_percent: int,
) -> None:
    """Update context limits without taking a whole settings object.

    The caller owns the allowed range (config validates compact_at_percent
    against its maximum); only positive values are applied here.
    """
    if context_window > 0:
        context.context_window = context_window
    if compact_at_percent >= 1:
        context.compact_at_percent = compact_at_percent


# ===========================================================================
# Token accounting
# ===========================================================================
#
# _effective_context_tokens is the single number policy (needs_compaction /
# hard stop) and the UI (usage) act on: measured usage (input + output) when
# the provider reports it, else the _estimate_* character-heuristic fallback.


def record_usage(context: Context, usage: dict[str, int] | None) -> None:
    """Record real token usage; stay unavailable when the endpoint omits it."""
    if usage is None:
        clear_usage(context)
        return
    context.last_prompt_tokens = usage["prompt_tokens"]
    context.last_completion_tokens = usage["completion_tokens"]
    # Cache statistics are optional; only some providers expose them. Requests
    # that report none are left out of the cumulative ratio entirely.
    cached = usage.get("cached_tokens")
    if cached is not None:
        context.total_cached_tokens += cached
        context.total_cache_prompt_tokens += usage["prompt_tokens"]
    context.last_usage_available = True


def clear_usage(context: Context) -> None:
    """Forget the latest measurement after the history itself changed."""
    context.last_prompt_tokens = 0
    context.last_completion_tokens = 0
    context.last_usage_available = False


# --- Estimation ladder: string -> message -> whole history (pure, no state) ---


def _estimate_tokens(text: str) -> int:
    """Rough token count of one string: ASCII ~4 chars/token, the rest ~1.

    Only a floor for context management: whenever the provider reports usage,
    the measurement wins (see _effective_context_tokens).
    """
    ascii_chars = sum(1 for char in text if ord(char) < 128)
    return (ascii_chars + 3) // 4 + (len(text) - ascii_chars)


# Per-message protocol overhead (role tags, separators) that content length
# does not capture. Conservative; only used when usage is unavailable.
MESSAGE_OVERHEAD_TOKENS = 4


def _effective_context_tokens(context: Context) -> int:
    """The token count policy and UI act on: measured usage, else the estimate.

    Measured always wins (input + output of the latest request). Without it
    (an endpoint that omits usage, or the state right after compaction or
    /clear), fall back to a message-length estimate so compaction and the
    hard stop stay alive. Each message contributes its
    content, tool-call name/arguments, and reasoning, plus a fixed protocol
    overhead; _estimate_tokens is the shared string heuristic.
    """
    # Measured: the provider's own count for the latest request always wins.
    if context.last_usage_available:
        return context.last_prompt_tokens + context.last_completion_tokens

    # Estimated fallback: sum every message in the history.
    total = 0
    for message in context.messages:
        # Fixed per-message protocol overhead (role tags, separators).
        total += MESSAGE_OVERHEAD_TOKENS

        # Text content (None for a tool_calls-only reply).
        content = message.get("content")
        if isinstance(content, str):
            total += _estimate_tokens(content)

        # Tool calls: both the function name and its JSON arguments.
        for call in message.get("tool_calls") or []:
            function = call.get("function") or {}
            total += _estimate_tokens(function.get("name") or "")
            total += _estimate_tokens(function.get("arguments") or "")

        # Reasoning trace, when the endpoint replays it (e.g. DeepSeek).
        reasoning = message.get("reasoning_content")
        if isinstance(reasoning, str):
            total += _estimate_tokens(reasoning)
    return total


def format_context_capacity(context: Context) -> str:
    """Model-facing capacity snapshot injected into the per-turn agent status.

    Only the approximate ratio of the context window used is reported, rounded
    to the nearest whole percent to match the usage display. It is computed
    once per user turn and deliberately carries no advice or thresholds: the
    model decides what to do with it.
    """
    snapshot = usage(context)
    ratio = snapshot.ratio
    percent = max(1, min(100, round(ratio * 100)))
    return f"context_usage: ~{percent}%"


@dataclass(frozen=True, slots=True)
class UsageSnapshot:
    """Context usage snapshot: measured when the provider reports it.

    ``cached_tokens`` and ``cache_hit_ratio`` are session-cumulative: hits over
    prompt tokens across every request that reported cache statistics (cached
    tokens are a subset of prompt tokens on both OpenAI and DeepSeek). The
    ratio is None until such a request, so the UI can hide the row instead of
    claiming a 0% hit rate.
    """

    prompt_tokens: int
    completion_tokens: int
    cached_tokens: int
    cache_hit_ratio: float | None
    context_tokens: int
    window: int
    ratio: float
    estimated: bool


def usage(context: Context) -> UsageSnapshot:
    """Usage snapshot; reuses _effective_context_tokens."""
    used = _effective_context_tokens(context)
    ratio = used / context.context_window if context.context_window > 0 else 0.0
    cache_hit_ratio = (
        context.total_cached_tokens / context.total_cache_prompt_tokens
        if context.total_cache_prompt_tokens > 0
        else None
    )
    return UsageSnapshot(
        prompt_tokens=context.last_prompt_tokens,
        completion_tokens=context.last_completion_tokens,
        cached_tokens=context.total_cached_tokens,
        cache_hit_ratio=cache_hit_ratio,
        context_tokens=used,
        window=context.context_window,
        ratio=ratio,
        estimated=not context.last_usage_available,
    )


def usage_payload(context: Context) -> dict[str, object]:
    """Public plain-data usage payload shared by views and callbacks."""
    snapshot = usage(context)
    return {
        "last_prompt_tokens": snapshot.prompt_tokens,
        "last_completion_tokens": snapshot.completion_tokens,
        "total_cached_tokens": snapshot.cached_tokens,
        "cache_hit_ratio": snapshot.cache_hit_ratio,
        "context_tokens": snapshot.context_tokens,
        "context_window": snapshot.window,
        "context_ratio": snapshot.ratio,
        "estimated": snapshot.estimated,
    }


# ===========================================================================
# Compaction policy
# ===========================================================================

class SummaryClient(Protocol):
    """The narrow chat capability needed for one compaction request."""

    def chat(
        self,
        reasoning_effort: str,
        messages: list[ChatMessage],
        tools: list[dict[str, object]] | None = None,
    ) -> Awaitable[
        tuple[AssistantMessage, dict[str, int] | None, str | None]
    ]: ...


# The chat client and summary system prompt are caller-injected: this module
# owns no provider configuration or prompt text, only compaction policy.

# Prefix marking the synthetic summary message, so it is never re-summarized.
SUMMARY_HEADER = "[Summary of earlier conversation — compacted to save context]"
# Per-tool-message char cap in compaction transcripts so high-water summaries
# stay well below the provider window.
SUMMARY_TOOL_MAX_CHARS = 4_000

_OVERFLOW_ERROR_MARKERS = (
    "context_length_exceeded",
    "maximum context length",
    "context window",
    "prompt is too long",
    "input is too long",
    "too many tokens",
    "exceeds the context",
    "token limit",
)


def is_context_overflow_error(exc: Exception) -> bool:
    """Whether an exception looks like a provider context-length rejection."""
    status = getattr(exc, "status_code", None)
    if status is not None and status not in (400, 413):
        return False
    code = getattr(exc, "code", None)
    body = getattr(exc, "body", None)
    text = f"{code or ''} {exc} {body or ''}".lower()
    return any(marker in text for marker in _OVERFLOW_ERROR_MARKERS)


@dataclass
class CompactionResult:
    """What one compaction pass changed."""

    summarized_messages: int = 0
    error: str | None = None
    # The generated summary text on success, so the host can display what the
    # earlier conversation was compacted into (None on failure / no-op).
    summary: str | None = None

    @property
    def changed(self) -> bool:
        return self.summarized_messages > 0


def format_compaction_result(result: CompactionResult) -> str:
    """The full note for the frontend; empty when nothing changed.

    On success the headline is followed by the summary body (multi-line, so the
    UI renders it as a block); callers emit this string as-is.
    """
    if result.error:
        return f"Context compaction failed: {result.error}"
    if not result.summarized_messages:
        return ""
    label = "message" if result.summarized_messages == 1 else "messages"
    headline = f"Context compacted: summarized {result.summarized_messages} earlier {label}"
    if result.summary:
        return f"{headline}\n\n{result.summary}"
    return headline


def _over(context: Context, tokens: int, percent: int) -> bool:
    """Whether a token count reaches the given percentage of the window."""
    return (
        context.context_window > 0
        and tokens * 100 >= context.context_window * percent
    )


def needs_compaction(context: Context) -> bool:
    """Whether effective usage crossed the compaction threshold.

    Effective usage is the provider's measurement when available and the
    message-length estimate otherwise, so endpoints that never report usage
    still compact.
    """
    return _over(
        context,
        _effective_context_tokens(context),
        context.compact_at_percent,
    )


async def summarize_context(
    context: Context,
    client: SummaryClient,
    compaction_prompt: str,
) -> CompactionResult:
    """Summarize earlier history and keep the smallest valid tail.

    ``client`` supplies one summary-only chat request (it owns the model).
    ``compaction_prompt`` is the system prompt; the caller owns the text, while
    this module builds the request around it.

    The tail is the newest message, or the whole newest tool round when the
    newest message is a tool result (splitting a call from its results would
    break the next request). If the newest message is an agent status message,
    the user message immediately before it is kept too. Everything before the
    tail is summarized, including full tool outputs and earlier `<agent status>`
    metadata. The history is replaced only after a successful summary, so a
    failed/empty summary leaves it untouched.
    """
    messages = context.messages
    if len(messages) <= 1:
        return CompactionResult()

    start = len(messages) - 1
    # A status belongs to the user message immediately before it. Keep the
    # pair together so compaction cannot drop the policy metadata.
    if _is_agent_status_message(messages[start]) and start > 0:
        previous = messages[start - 1]
        if previous.get("role") == "user" and not _is_agent_status_message(previous):
            start -= 1

    if messages[start].get("role") == "tool":
        while start > 0 and messages[start].get("role") == "tool":
            start -= 1
        head = messages[start]
        if not (head["role"] == "assistant" and head.get("tool_calls")):
            # Malformed history: summarize everything rather than orphan results.
            start = len(messages)

    old = messages[1:start]
    if not old or all(_is_summary_message(message) for message in old):
        return CompactionResult()

    system = messages[0]
    kept = list(messages[start:])

    candidates = old
    tool_limit = SUMMARY_TOOL_MAX_CHARS
    summary = ""
    for attempt in range(3):
        try:
            # Utility request: no tools and no thinking. The prompt controls
            # length; a fixed max_tokens could silently truncate the summary.
            assistant_message, _, _ = await client.chat(
                "none",
                [
                    {"role": "system", "content": compaction_prompt},
                    {
                        "role": "user",
                        "content": _summary_transcript(
                            candidates, tool_char_limit=tool_limit
                        ),
                    },
                ],
                tools=None,
            )
            summary = (assistant_message.get("content") or "").strip()
            break
        except Exception as exc:
            if attempt < 2 and is_context_overflow_error(exc):
                tool_limit = max(400, tool_limit // 4)
                if len(candidates) > 1:
                    candidates = candidates[len(candidates) // 2 :]
                continue
            return CompactionResult(error=f"{type(exc).__name__}: {exc}")

    if not summary:
        return CompactionResult(error="the model returned an empty summary")

    messages[:] = [system, _summary_message(summary), *kept]
    # The measurement described the old history; discard it until the next request.
    clear_usage(context)
    return CompactionResult(summarized_messages=len(old), summary=summary)


def _trim_tool_content(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    head = int(limit * 0.7)
    tail = max(0, limit - head)
    omitted = len(text) - head - tail
    suffix = text[-tail:] if tail else ""
    return f"{text[:head]}\n... ({omitted} chars omitted) ...\n{suffix}"


def _summary_transcript(
    messages: list[ChatMessage],
    *,
    tool_char_limit: int = SUMMARY_TOOL_MAX_CHARS,
) -> str:
    """Serialize messages for compaction as compact JSON without bulky noise."""
    slim: list[dict[str, object]] = []
    for msg in messages:
        if _is_agent_status_message(msg):
            continue
        item: dict[str, object] = {
            k: v for k, v in msg.items() if k != "reasoning_content"
        }
        if item.get("role") == "tool" and isinstance(item.get("content"), str):
            item["content"] = _trim_tool_content(item["content"], tool_char_limit)
        slim.append(item)
    return json.dumps(slim, ensure_ascii=False, separators=(",", ":"))


def _summary_message(summary: str) -> UserMessage:
    return {
        "role": "user",
        "content": f"{SUMMARY_HEADER}\n\n{summary.strip()}",
    }


def _is_summary_message(message: ChatMessage) -> bool:
    """Whether a message is the synthetic summary from an earlier compaction."""
    content = message.get("content")
    return (
        message.get("role") == "user"
        and isinstance(content, str)
        and content.startswith(SUMMARY_HEADER)
    )
