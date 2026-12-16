"""ask_user tool: clarify with the user and block within the same turn."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable, Mapping

from ..agent import ToolCapability
from ..config import ASK_USER_TIMEOUT_S
from ._base import Tool, ToolSchedule

ASK_USER_TOOL_NAME = "ask_user"

# The UI shows the question, waits for a response, and resolves with an answer.
# Returning a plain string is accepted as a free-text answer for robustness.
AskUserHandler = Callable[[dict[str, object]], Awaitable[dict[str, object]]]


def _normalize_options(raw_options: object) -> list[dict[str, str]]:
    if raw_options is None:
        return []
    if not isinstance(raw_options, list):
        raise ValueError("options must be an array of {label, detail} objects")
    normalized: list[dict[str, str]] = []
    for index, item in enumerate(raw_options):
        if not isinstance(item, Mapping):
            raise ValueError(f"options[{index}] must be an object")
        label = item.get("label")
        if not isinstance(label, str) or not label.strip():
            raise ValueError(f"options[{index}].label must be a non-empty string")
        detail = item.get("detail", "")
        if detail is None:
            detail = ""
        if not isinstance(detail, str):
            raise ValueError(f"options[{index}].detail must be a string")
        normalized.append({"label": label.strip(), "detail": detail.strip()})
    return normalized


def _encode_result(
    answer: str, selected_option: str | None, timed_out: bool
) -> str:
    return json.dumps(
        {
            "answer": answer,
            "selected_option": selected_option,
            "timed_out": timed_out,
        },
        ensure_ascii=False,
    )


def _normalize_answer(
    raw: object,
    *,
    default: str,
    option_labels: list[str],
    allow_free_text: bool,
) -> tuple[str, str | None, bool]:
    """Coerce a UI response into (answer, selected_option, timed_out)."""
    if isinstance(raw, str):
        raw = {"answer": raw}
    if not isinstance(raw, Mapping):
        return default, None, True
    timed_out = raw.get("timed_out") is True
    answer_raw = raw.get("answer")
    selected_raw = raw.get("selected_option")
    selected = (
        selected_raw.strip()
        if isinstance(selected_raw, str) and selected_raw.strip()
        else None
    )
    answer = answer_raw.strip() if isinstance(answer_raw, str) else ""
    if not answer and selected is not None and not timed_out:
        answer = selected
    if not answer:
        return default, None, True
    if selected is None and answer in option_labels:
        selected = answer
    if not allow_free_text and selected is None:
        return default, None, True
    return answer, selected, timed_out


async def ask_user(
    question: str,
    default_if_no_answer: str,
    options: list[dict[str, object]] | None = None,
    allow_free_text: bool = True,
    ask_user_handler: AskUserHandler | None = None,
) -> str:
    """Ask the user a question and wait for an answer or the fallback timeout."""
    if not isinstance(question, str) or not question.strip():
        raise ValueError("question must be a non-empty string")
    if (
        not isinstance(default_if_no_answer, str)
        or not default_if_no_answer.strip()
    ):
        raise ValueError("default_if_no_answer must be a non-empty string")
    if not isinstance(allow_free_text, bool):
        raise ValueError("allow_free_text must be a boolean")
    normalized_options = _normalize_options(options)
    if not normalized_options:
        # Without options, free text is the only way to answer at all.
        allow_free_text = True
    default = default_if_no_answer.strip()
    question = question.strip()

    # No interactive UI: never hang; report the fallback as a timed-out answer.
    if ask_user_handler is None:
        return _encode_result(default, None, True)

    request: dict[str, object] = {
        "question": question,
        "options": normalized_options,
        "allow_free_text": allow_free_text,
        "default_if_no_answer": default,
    }
    try:
        raw = await asyncio.wait_for(
            ask_user_handler(request), timeout=ASK_USER_TIMEOUT_S
        )
    except asyncio.TimeoutError:
        return _encode_result(default, None, True)
    answer, selected, timed_out = _normalize_answer(
        raw,
        default=default,
        option_labels=[option["label"] for option in normalized_options],
        allow_free_text=allow_free_text,
    )
    return _encode_result(answer, selected, timed_out)


ASK_USER_TOOL = Tool(
    name=ASK_USER_TOOL_NAME,
    description=(
        "Ask the user a blocking question during an already-started, concrete "
        "task, when you are mid-execution and a decision would change what "
        "you do next AND cannot be verified cheaply from the workspace (read, "
        "grep, configs): check the workspace first and do not ask if it can "
        "answer. The answer returns as this tool's result in the same turn so "
        "you can continue immediately. Do NOT use this tool to clarify "
        "initial intent or an unclear request before starting work: in that "
        "case, do not call ask_user or explore with other tools; instead "
        "reply directly to the user with your question. Do not ask when the "
        "answer will not change your "
        "actions. Prefer 2-3 concrete options whose detail explains what each "
        "choice means or costs instead of open-ended questions. Low-risk "
        "reversible actions (reading, running tests, temporary files) need no "
        "confirmation. When no interactive UI is available or the user does "
        "not answer before the timeout, returns default_if_no_answer with "
        "timed_out=true."
    ),
    parameters={
        "type": "object",
        "properties": {
            "question": {
                "type": "string",
                "minLength": 1,
                "description": "One concise question; no preamble.",
            },
            "options": {
                "type": "array",
                "description": (
                    "Optional concrete choices; each detail should explain "
                    "what happens or what it costs."
                ),
                "items": {
                    "type": "object",
                    "properties": {
                        "label": {
                            "type": "string",
                            "minLength": 1,
                            "description": "Short option name.",
                        },
                        "detail": {
                            "type": "string",
                            "description": (
                                "What selecting this option does or costs."
                            ),
                        },
                    },
                    "required": ["label"],
                },
            },
            "allow_free_text": {
                "type": "boolean",
                "default": True,
                "description": (
                    "Whether the user may answer with free text in addition "
                    "to the options (default true)."
                ),
            },
            "default_if_no_answer": {
                "type": "string",
                "minLength": 1,
                "description": (
                    "Fallback answer used when the user does not answer or no "
                    "interactive UI is available. Required."
                ),
            },
        },
        "required": ["question", "default_if_no_answer"],
    },
    func=ask_user,
    capability=ToolCapability.ASK_USER,
    inject=("ask_user_handler",),
    schedule=ToolSchedule.SERIAL,
)
