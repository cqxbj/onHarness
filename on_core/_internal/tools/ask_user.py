"""ask_user tool: validate a question and request a user answer from the UI."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass

from ..agent import ToolCapability
from ._base import SessionToolView, Tool, ToolSchedule

ASK_USER_TOOL_NAME = "ask_user"


@dataclass(frozen=True, slots=True)
class AskUserQuestion:
    """Request the session to ask the user a blocking question."""

    question: str
    options: tuple[dict[str, str], ...] = ()
    allow_free_text: bool = True
    default_if_no_answer: str = ""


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


def _build_question(
    question: object,
    default_if_no_answer: object,
    options: list[dict[str, object]] | None,
    allow_free_text: object,
) -> AskUserQuestion:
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
    return AskUserQuestion(
        question=question.strip(),
        options=tuple(normalized_options),
        allow_free_text=allow_free_text,
        default_if_no_answer=default_if_no_answer.strip(),
    )


async def ask_user(
    question: str,
    default_if_no_answer: str,
    options: list[dict[str, object]] | None = None,
    allow_free_text: bool = True,
    *,
    view: SessionToolView,
) -> str:
    """Ask the bound UI handler and format its answer."""
    built = _build_question(
        question, default_if_no_answer, options, allow_free_text
    )
    raw = await view.ask_user(ask_user_request(built))
    return format_ask_user_result(built, raw)


def ask_user_request(question: AskUserQuestion) -> dict[str, object]:
    """Build the UI callback payload for an ``AskUserQuestion``."""
    return {
        "question": question.question,
        "options": [dict(option) for option in question.options],
        "allow_free_text": question.allow_free_text,
        "default_if_no_answer": question.default_if_no_answer,
    }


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


def format_ask_user_result(question: AskUserQuestion, raw: object) -> str:
    """Encode the UI's raw answer (or ``None`` for timeout/no UI) as JSON text."""
    if raw is None:
        return _encode_result(question.default_if_no_answer, None, True)
    answer, selected, timed_out = _normalize_answer(
        raw,
        default=question.default_if_no_answer,
        option_labels=[option["label"] for option in question.options],
        allow_free_text=question.allow_free_text,
    )
    return _encode_result(answer, selected, timed_out)


ASK_USER_TOOL = Tool(
    name=ASK_USER_TOOL_NAME,
    description=(
        "Read-only. Ask the user a blocking question during an already-started, concrete "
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
    needs_view=True,
    capability=ToolCapability.ASK_USER,
    schedule=ToolSchedule.SERIAL,
)
