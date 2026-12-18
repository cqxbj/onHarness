"""Live remote-model connection: resilient AsyncOpenAI wrapper with streaming,
retries, and endpoint adaptation. One client owns one saved connection's
endpoint, credentials, and model."""

from __future__ import annotations

import asyncio
import math
import random
import time
import uuid
from collections.abc import AsyncIterator, Callable, Mapping
from dataclasses import dataclass
from typing import Any

import httpx
from openai import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    AsyncOpenAI,
)
from openai.types.chat import ChatCompletionChunk

from ...version import DISPLAY_VERSION
from ..context import AssistantMessage, ChatMessage
from .connections import PROVIDER_CHOICES, ConnectionConfig, infer_provider_id

# The host may pass a versioned label such as "on-harness/preview-0.1.0".
DEFAULT_USER_AGENT = "on-harness"

# Segmented HTTP timeouts so wedged streams fail cleanly instead of hanging
# until the SDK's 10-minute default. read applies per chunk during streaming.
LLM_CONNECT_TIMEOUT_S = 15.0
LLM_READ_TIMEOUT_S = 120.0
LLM_WRITE_TIMEOUT_S = 30.0
LLM_POOL_TIMEOUT_S = 15.0

_DEFAULT_TIMEOUT = httpx.Timeout(
    connect=LLM_CONNECT_TIMEOUT_S,
    read=LLM_READ_TIMEOUT_S,
    write=LLM_WRITE_TIMEOUT_S,
    pool=LLM_POOL_TIMEOUT_S,
)

# While a model streams a tool call's JSON arguments (a large write can take
# many seconds), report accumulated progress at most this often.
_TOOL_STREAM_INTERVAL_S = 0.15

# Transient transport / rate-limit retry policy (only before any output token).
LLM_MAX_RETRIES = 3
LLM_RETRY_BASE_DELAY_S = 1.0
LLM_RETRY_MAX_DELAY_S = 30.0

# Strong refs to fire-and-forget close tasks; asyncio only keeps weak refs.
_RETIRED_CLIENT_TASKS: set[asyncio.Task[None]] = set()


# Error-text markers indicating a server rejected an optional request parameter.
_UNSUPPORTED_PARAM_MARKERS = (
    "unknown",
    "unsupported",
    "unrecognized",
    "not supported",
    "not allowed",
    "not permitted",
    "extra inputs",
    "extra_forbidden",
    "unexpected",
    "invalid",
    "does not support",
    "disallowed",
)


def _token_count(value: object) -> int:
    """Coerce a provider-reported token count; unknown shapes count as zero."""
    if isinstance(value, bool):
        return 0
    if isinstance(value, (int, float, str)):
        try:
            return int(value)
        except (TypeError, ValueError, OverflowError):
            # OverflowError covers non-finite floats such as inf.
            return 0
    return 0


def _transient_retry(exc: Exception, attempt: int) -> tuple[str, float] | None:
    """Return ``(reason, delay_s)`` for retryable transport/rate-limit errors."""
    reason: str | None = None
    # Timeouts must be checked before broader connection/transport base classes.
    if isinstance(exc, APIStatusError):
        status = exc.status_code
        if status == 429:
            reason = "Rate limited"
        elif status == 408:
            reason = "Request timed out"
        elif 500 <= status < 600:
            reason = f"Server error ({status})"
    elif isinstance(exc, (APITimeoutError, httpx.TimeoutException)):
        reason = "Request timed out"
    elif isinstance(exc, (APIConnectionError, httpx.TransportError)):
        reason = "Connection error"
    if reason is None:
        return None

    # Honor numeric Retry-After headers when present; else exponential backoff ±25%.
    delay: float | None = None
    if isinstance(exc, APIStatusError):
        for header, scale in (("retry-after-ms", 0.001), ("retry-after", 1.0)):
            raw = exc.response.headers.get(header)
            if raw is None:
                continue
            try:
                value = float(raw)
            except ValueError:
                continue
            if math.isfinite(value) and value >= 0:
                delay = min(value * scale, LLM_RETRY_MAX_DELAY_S)
                break
    if delay is None:
        base = LLM_RETRY_BASE_DELAY_S * (2 ** (attempt - 1))
        delay = min(LLM_RETRY_MAX_DELAY_S, base * random.uniform(0.75, 1.25))
    return reason, delay


async def _consume_stream(
    stream: AsyncIterator[ChatCompletionChunk],
    on_content: Callable[[str], None] | None = None,
    on_thinking: Callable[[str], None] | None = None,
    *,
    on_tool_stream: Callable[[str, str], None] | None = None,
    on_output: Callable[[], None] | None = None,
) -> tuple[AssistantMessage, dict[str, int] | None, str | None]:
    """Assemble a chunk stream into (message, usage, finish_reason).

    Rules:
    - accumulate delta.content fragments;
    - delta.reasoning_content (or reasoning) is forwarded to on_thinking for
      display and also kept as the assistant message's reasoning_content, so
      DeepSeek can receive it back when tools are present;
    - group tool_calls by index; arguments is a fragmented string that must be
      appended, never overwritten;
    - id / name normally appear once, so write them only when empty; this also
      tolerates servers that repeat them in every fragment;
    - finish_reason appears on the last chunk that carries a choice (None on
      every earlier chunk); the last non-None value wins. It is returned
      separately, never stored on the message: assistant messages are replayed
      to the provider, and an extra key would be rejected;
    - final chunks without choices carry no content but may carry usage
      (include_usage mode);
    - on_output is called as soon as any content, reasoning, or tool-call
      fragment arrives so the caller knows retrying is no longer safe;
    - on_tool_stream(name, arguments_so_far) is a throttled progress signal
      while a tool call's arguments are still being generated.
    """
    content_parts: list[str] = []
    reasoning_parts: list[str] = []
    slots: dict[int, dict[str, str]] = {}
    usage: dict[str, int] | None = None
    finish_reason: str | None = None
    stream_emitted_at: dict[int, float] = {}

    async for chunk in stream:
        raw_usage: object = getattr(chunk, "usage", None)
        if raw_usage is not None:
            usage = {
                "prompt_tokens": _token_count(
                    getattr(raw_usage, "prompt_tokens", 0)
                ),
                "completion_tokens": _token_count(
                    getattr(raw_usage, "completion_tokens", 0)
                ),
            }
            # Prompt-cache statistics are provider extensions. OpenAI-compatible
            # endpoints report them under prompt_tokens_details.cached_tokens;
            # DeepSeek reports prompt_cache_hit_tokens at the top level. Keep
            # the key absent when neither is present, so downstream code can
            # tell "not reported" from "zero tokens cached".
            details: object = getattr(raw_usage, "prompt_tokens_details", None)
            cached = getattr(details, "cached_tokens", None)
            if cached is None:
                cached = getattr(raw_usage, "prompt_cache_hit_tokens", None)
            if cached is not None:
                usage["cached_tokens"] = _token_count(cached)
        if not chunk.choices:  # usage-only chunk: nothing to assemble
            continue
        if chunk.choices[0].finish_reason:
            finish_reason = chunk.choices[0].finish_reason
        delta = chunk.choices[0].delta

        # Reasoning stream (DeepSeek: reasoning_content; some endpoints: reasoning):
        # show it and keep it for the next request. Both keys are extensions
        # outside the OpenAI chunk type, so they are narrowed at this boundary.
        reasoning: object = getattr(delta, "reasoning_content", None)
        if not isinstance(reasoning, str) or not reasoning:
            reasoning = getattr(delta, "reasoning", None)
        if isinstance(reasoning, str) and reasoning:
            if on_output is not None:
                on_output()
            reasoning_parts.append(reasoning)
            if on_thinking is not None:
                on_thinking(reasoning)

        if delta.content:
            if on_output is not None:
                on_output()
            # Accumulate for history and forward to the UI in real time.
            content_parts.append(delta.content)
            if on_content is not None:
                on_content(delta.content)

        for tc in delta.tool_calls or []:
            if on_output is not None:
                on_output()
            # One tool call arrives as multiple fragments; index identifies the slot:
            # setdefault creates it once, and later fragments land in the same slot.
            slot = slots.setdefault(tc.index, {"id": "", "name": "", "arguments": ""})
            # Keep the first id/name; arguments is the opposite: append every fragment.
            if tc.id and not slot["id"]:
                slot["id"] = tc.id
            if tc.function is not None:
                if tc.function.name and not slot["name"]:
                    slot["name"] = tc.function.name
                if tc.function.arguments:
                    slot["arguments"] += tc.function.arguments  # append, never overwrite
                    if on_tool_stream is not None and slot["name"]:
                        now = time.monotonic()
                        last = stream_emitted_at.get(tc.index)
                        if last is None or now - last >= _TOOL_STREAM_INTERVAL_S:
                            stream_emitted_at[tc.index] = now
                            on_tool_stream(slot["name"], slot["arguments"])

    message: AssistantMessage = {"role": "assistant", "content": "".join(content_parts)}
    if reasoning_parts:
        message["reasoning_content"] = "".join(reasoning_parts)
    if slots:
        # Sort by index to preserve the order the model emitted the calls.
        message["tool_calls"] = [
            {
                "id": slot["id"],
                "type": "function",
                "function": {"name": slot["name"], "arguments": slot["arguments"]},
            }
            for _, slot in sorted(slots.items())
        ]
        # OpenAI protocol: assistant messages with tool_calls use null content.
        message["content"] = message["content"] or None
    return message, usage, finish_reason


@dataclass(frozen=True, slots=True)
class _ProviderTransport:
    """Transport quirks for one OpenAI-compatible provider."""

    send_effort_none: bool = True
    build_headers: Callable[[], dict[str, str]] | None = None
    build_extra_body: Callable[[str], dict[str, object]] | None = None


_DEFAULT_TRANSPORT = _ProviderTransport(send_effort_none=False)
_PROVIDER_TRANSPORTS: dict[str, _ProviderTransport] = {
    "opencode": _ProviderTransport(
        build_headers=lambda: {
            "x-opencode-session": uuid.uuid4().hex,
        },
    ),
    "deepseek": _ProviderTransport(
        build_extra_body=lambda effort: {
            "thinking": {"type": "disabled" if effort == "none" else "enabled"}
        },
    ),
    "openai": _ProviderTransport(),
    "custom": _DEFAULT_TRANSPORT,
}


def _endpoint_key(
    connection: ConnectionConfig | None,
) -> tuple[str, str, str] | None:
    """The parts that define a provider endpoint; a keyless connection has none."""
    if connection is None or not connection.api_key:
        return None
    return (connection.api_key, connection.base_url, connection.provider)


def _retire_sdk_client(client: object | None) -> None:
    """Schedule best-effort cleanup for a replaced provider client (sync code)."""
    if client is None:
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        # No loop (sync host/tests): the client is collected with its owner.
        return

    async def _close() -> None:
        try:
            await client.close()  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001 - best-effort retirement cleanup
            pass

    task = loop.create_task(_close())
    _RETIRED_CLIENT_TASKS.add(task)
    task.add_done_callback(_RETIRED_CLIENT_TASKS.discard)


class LLMClient:
    """One active remote-model connection: saved config + provider client.

    The connection owns its endpoint, credentials, and model name, so ``chat``
    needs no model argument. ``rebind`` switches to another resolved connection
    in place: only an endpoint change rebuilds the provider client; a model or
    name change keeps the existing HTTP connection pool.
    """

    def __init__(
        self,
        connection: ConnectionConfig | None = None,
        *,
        user_agent: str = f"{DEFAULT_USER_AGENT}/{DISPLAY_VERSION}",
    ) -> None:
        self._connection = connection
        self._user_agent = user_agent
        self._transport = _DEFAULT_TRANSPORT
        # Adaptive capability cache for this connection: once an endpoint
        # rejects stream_options or reasoning_effort with 400/422, omit the
        # unsupported field on subsequent requests.
        self._supports_stream_options = True
        self._supports_reasoning_effort = True
        self._endpoint = _endpoint_key(connection)
        self._client = self._open_provider_client(connection)

    @property
    def connection(self) -> ConnectionConfig | None:
        """The saved connection currently bound to this client."""
        return self._connection

    @property
    def name(self) -> str:
        """The saved connection name ("" when no connection is configured)."""
        return self._connection.name if self._connection is not None else ""

    @property
    def model(self) -> str:
        """The model identifier this client sends ("" when unset)."""
        return self._connection.model if self._connection is not None else ""

    @property
    def configured(self) -> bool:
        """Whether this client can currently make a model request."""
        return self._client is not None and bool(self.model.strip())

    def _open_provider_client(
        self, connection: ConnectionConfig | None
    ) -> AsyncOpenAI | None:
        provider = connection.provider if connection is not None else ""
        base_url = connection.base_url if connection is not None else ""
        provider_id = (
            provider if provider in PROVIDER_CHOICES else infer_provider_id(base_url)
        )
        self._transport = _PROVIDER_TRANSPORTS.get(provider_id, _DEFAULT_TRANSPORT)

        headers = {"User-Agent": self._user_agent}
        if self._transport.build_headers is not None:
            headers.update(self._transport.build_headers())

        # Stay constructible before first-run setup: no key means no client.
        # Disable SDK retries (max_retries=0) so chat() owns backoff, on_note
        # notifications, cancellation, and pre-token stream retry in one place.
        if connection is None or not connection.api_key:
            return None
        return AsyncOpenAI(
            api_key=connection.api_key,
            base_url=base_url or None,
            default_headers=headers,
            timeout=_DEFAULT_TIMEOUT,
            max_retries=0,
        )

    def rebind(self, connection: ConnectionConfig | None) -> None:
        """Switch this client to another connection.

        Only an endpoint change (key/base URL/provider) rebuilds the provider
        client and resets its capability cache; a model or name change keeps
        the existing HTTP pool.
        """
        endpoint = _endpoint_key(connection)
        if endpoint == self._endpoint:
            self._connection = connection
            return
        old_client = self._client
        self._connection = connection
        self._endpoint = endpoint
        self._supports_stream_options = True
        self._supports_reasoning_effort = True
        self._client = self._open_provider_client(connection)
        _retire_sdk_client(old_client)

    async def close(self) -> None:
        """Release the provider connection; safe to call more than once."""
        client = self._client
        self._client = None
        if client is not None:
            await client.close()

    def close_soon(self) -> None:
        """Schedule cleanup for a client replaced from synchronous code."""
        client = self._client
        self._client = None
        _retire_sdk_client(client)

    def _try_downgrade_request(
        self,
        exc: Exception,
        kwargs: Mapping[str, object],
    ) -> bool:
        """Remember and disable optional fields rejected with 400/422."""
        if not (isinstance(exc, APIStatusError) and exc.status_code in (400, 422)):
            return False
        param: object = getattr(exc, "param", None)
        body: object = getattr(exc, "body", None)
        if not isinstance(param, str) and isinstance(body, Mapping):
            param = body.get("param")
            if not isinstance(param, str):
                nested = body.get("error")
                if isinstance(nested, Mapping):
                    param = nested.get("param")
        param_text = param.lower() if isinstance(param, str) else ""
        text = f"{exc.message} {body or ''}".lower()
        has_marker = any(m in text for m in _UNSUPPORTED_PARAM_MARKERS)

        downgraded = False
        if "stream_options" in kwargs and (
            param_text == "stream_options"
            or param_text.startswith("stream_options.")
            or (
                has_marker
                and ("stream_options" in text or "include_usage" in text)
            )
        ):
            self._supports_stream_options = False
            downgraded = True
        if "reasoning_effort" in kwargs and (
            param_text == "reasoning_effort"
            or (has_marker and "reasoning_effort" in text)
        ):
            self._supports_reasoning_effort = False
            downgraded = True
        return downgraded

    async def chat(
        self,
        reasoning_effort: str,
        messages: list[ChatMessage],
        tools: list[dict[str, object]] | None = None,
        on_content: Callable[[str], None] | None = None,
        on_thinking: Callable[[str], None] | None = None,
        on_note: Callable[[str], None] | None = None,
        on_tool_stream: Callable[[str, str], None] | None = None,
    ) -> tuple[AssistantMessage, dict[str, int] | None, str | None]:
        """Call the bound connection's model once.

        Returns (assistant message, usage, finish_reason). usage is
        {"prompt_tokens", "completion_tokens"}, plus "cached_tokens" when the
        provider reports prompt-cache hits; None when the endpoint does not
        return usage at all. finish_reason is the provider's stop reason
        (``stop``, ``tool_calls``, ``length``, ``content_filter``; None when
        omitted). While streaming, content deltas go to on_content and
        reasoning deltas (reasoning_content, e.g. DeepSeek reasoner) go to
        on_thinking. Reasoning is also stored on the assistant message as
        reasoning_content so it can be replayed when tools are present.
        While tool-call arguments are being generated (before the tool runs),
        on_tool_stream(tool_name, arguments_so_far) reports throttled progress.

        Transient errors (429, 408, 5xx, connection/timeout failures) occurring
        before any output token is emitted are retried with bounded exponential
        backoff (honoring numeric ``Retry-After``) and reported via ``on_note``.
        When an endpoint rejects ``reasoning_effort`` or ``stream_options`` with
        400/422, this client remembers the downgrade and retries without the
        unsupported field.
        """
        client = self._client
        if client is None:
            raise RuntimeError(
                "API key is not configured; open Settings and add an API key."
            )
        model = self.model

        # Once any token or tool-call delta is emitted we must not retry:
        # replaying would duplicate partial output in the UI.
        emitted_output = False

        def mark_output() -> None:
            nonlocal emitted_output
            emitted_output = True

        transient_retries = 0
        while True:
            # The SDK's create() has a large overload set of keyword-only
            # parameters, while this request is assembled incrementally
            # (effort/tools/stream_options are conditional). Keep this one
            # dynamic boundary rather than falsifying types.
            kwargs: dict[str, Any] = {
                "model": model,
                "messages": messages,
                "stream": True,
            }
            if self._supports_stream_options:
                kwargs["stream_options"] = {"include_usage": True}
            if self._transport.build_extra_body is not None:
                kwargs["extra_body"] = self._transport.build_extra_body(
                    reasoning_effort
                )
            if self._supports_reasoning_effort and (
                reasoning_effort != "none" or self._transport.send_effort_none
            ):
                kwargs["reasoning_effort"] = reasoning_effort
            if tools:
                kwargs["tools"] = tools

            try:
                stream = await client.chat.completions.create(**kwargs)
                try:
                    return await _consume_stream(
                        stream,
                        on_content,
                        on_thinking,
                        on_tool_stream=on_tool_stream,
                        on_output=mark_output,
                    )
                finally:
                    # Defensive close. The SDK's AsyncStream already closes the
                    # response when iteration ends or raises, cancellation
                    # included, so this is normally a no-op; keeping it means
                    # cleanup does not depend on the provider stream's
                    # internals. A close failure must not mask the
                    # CancelledError already propagating.
                    try:
                        await stream.close()
                    except Exception:  # noqa: BLE001 - cleanup must not replace the outcome
                        pass
            except Exception as exc:
                if emitted_output:
                    raise
                if self._try_downgrade_request(exc, kwargs):
                    continue
                if transient_retries >= LLM_MAX_RETRIES:
                    raise
                retry = _transient_retry(exc, transient_retries + 1)
                if retry is None:
                    raise
                transient_retries += 1
                reason, delay = retry
                if on_note is not None:
                    delay_text = (
                        f"{delay:.1f}s" if 0 < delay < 1 else f"{round(delay)}s"
                    )
                    on_note(
                        f"{reason}, retrying in {delay_text} "
                        f"({transient_retries}/{LLM_MAX_RETRIES})…"
                    )
                await asyncio.sleep(delay)
