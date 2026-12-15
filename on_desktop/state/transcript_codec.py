"""JSON codec for the desktop transcript (completed items only)."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import cast

from .transcript import (
    AssistantItem,
    Item,
    NoteItem,
    Segment,
    ToolCall,
    ToolGroup,
    Transcript,
    UserItem,
)

__all__ = [
    "TRANSCRIPT_VERSION",
    "TranscriptCodecError",
    "decode_transcript",
    "encode_transcript",
]

TRANSCRIPT_VERSION = 1


class TranscriptCodecError(ValueError):
    """The stored transcript is malformed or from an unsupported version."""


def encode_transcript(transcript: Transcript) -> dict[str, object]:
    """Serialize a stable transcript; live/running state is rejected."""
    if not isinstance(transcript.next_id, int) or transcript.next_id < 1:
        raise TranscriptCodecError("next_id must be positive")
    return {
        "version": TRANSCRIPT_VERSION,
        "next_id": transcript.next_id,
        "items": [_encode_item(item) for item in transcript.items],
    }


def decode_transcript(data: object) -> Transcript:
    """Rebuild a transcript from stored JSON; mid-turn state is rejected."""
    if not isinstance(data, Mapping):
        raise TranscriptCodecError("transcript must be a JSON object")
    version = data.get("version")
    if isinstance(version, bool) or version != TRANSCRIPT_VERSION:
        raise TranscriptCodecError(f"unsupported transcript version: {version!r}")
    next_id = data.get("next_id")
    if isinstance(next_id, bool) or not isinstance(next_id, int) or next_id < 1:
        raise TranscriptCodecError("transcript.next_id must be a positive int")
    raw_items = data.get("items")
    if not isinstance(raw_items, list):
        raise TranscriptCodecError("transcript.items must be a list")

    items: list[Item] = []
    used_ids: set[int] = set()
    for index, raw in enumerate(raw_items):
        item, item_ids = _decode_item(raw, f"transcript.items[{index}]")
        duplicate = used_ids & item_ids
        if duplicate:
            raise TranscriptCodecError(
                f"duplicate transcript item id: {min(duplicate)}"
            )
        used_ids.update(item_ids)
        items.append(item)

    if used_ids and next_id <= max(used_ids):
        raise TranscriptCodecError(
            "transcript.next_id must be greater than every item id"
        )
    return Transcript(items=items, next_id=next_id)


def _encode_item(item: Item) -> dict[str, object]:
    if isinstance(item, (UserItem, NoteItem)):
        kind = "user" if isinstance(item, UserItem) else "note"
        return {"kind": kind, "id": item.id, "text": item.text}
    if isinstance(item, AssistantItem):
        if item.live is not None:
            raise TranscriptCodecError("cannot persist a streaming assistant segment")
        body: list[dict[str, object]] = []
        for part in item.body:
            if isinstance(part, Segment):
                if not part.done:
                    raise TranscriptCodecError("cannot persist an unfinished segment")
                body.append(
                    {
                        "kind": "segment",
                        "id": part.id,
                        "thinking": part.thinking,
                        "answer": part.answer,
                        "done": True,
                    }
                )
            elif isinstance(part, ToolGroup):
                if not part.calls:
                    raise TranscriptCodecError("empty tool group")
                calls = []
                for call in part.calls:
                    if call.output is None:
                        raise TranscriptCodecError("tool call is still running")
                    calls.append(
                        {
                            "id": call.id,
                            "name": call.name,
                            "args": _json_object(call.args, "call.args"),
                            "output": call.output,
                        }
                    )
                body.append({"kind": "tool_group", "calls": calls})
            else:
                raise TranscriptCodecError(f"unknown body part: {type(part).__name__}")
        encoded: dict[str, object] = {
            "kind": "assistant",
            "id": item.id,
            "loop": bool(item.loop),
            "body": body,
        }
        if item.duration_seconds is not None:
            if (
                isinstance(item.duration_seconds, bool)
                or not isinstance(item.duration_seconds, int)
                or item.duration_seconds < 0
            ):
                raise TranscriptCodecError(
                    "duration_seconds must be a non-negative int"
                )
            encoded["duration_seconds"] = item.duration_seconds
        return encoded
    raise TranscriptCodecError(f"unknown transcript item: {type(item).__name__}")


def _decode_item(value: object, where: str) -> tuple[Item, set[int]]:
    if not isinstance(value, Mapping):
        raise TranscriptCodecError(f"{where} must be a JSON object")
    kind = value.get("kind")
    item_id = _positive_int(value.get("id"), f"{where}.id")

    if kind in ("user", "note"):
        text = value.get("text")
        if not isinstance(text, str):
            raise TranscriptCodecError(f"{where}.text must be a string")
        cls = UserItem if kind == "user" else NoteItem
        return cls(item_id, text), {item_id}

    if kind == "assistant":
        if value.get("live") is not None:
            raise TranscriptCodecError(f"{where}.live must be null")
        loop = value.get("loop")
        raw_body = value.get("body")
        if not isinstance(loop, bool) or not isinstance(raw_body, list):
            raise TranscriptCodecError(f"{where} assistant fields are invalid")
        body: list[Segment | ToolGroup] = []
        ids = {item_id}
        for i, raw in enumerate(raw_body):
            part, part_ids = _decode_body(raw, f"{where}.body[{i}]")
            ids.update(part_ids)
            body.append(part)
        raw_duration = value.get("duration_seconds")
        duration_seconds: int | None = None
        if raw_duration is not None:
            if (
                isinstance(raw_duration, bool)
                or not isinstance(raw_duration, int)
                or raw_duration < 0
            ):
                raise TranscriptCodecError(
                    f"{where}.duration_seconds must be a non-negative int"
                )
            duration_seconds = raw_duration
        return (
            AssistantItem(
                id=item_id,
                body=body,
                live=None,
                loop=loop,
                duration_seconds=duration_seconds,
            ),
            ids,
        )

    raise TranscriptCodecError(f"{where}.kind is unknown: {kind!r}")


def _decode_body(
    value: object, where: str
) -> tuple[Segment | ToolGroup, set[int]]:
    if not isinstance(value, Mapping):
        raise TranscriptCodecError(f"{where} must be a JSON object")
    kind = value.get("kind")
    if kind == "segment":
        seg_id = _positive_int(value.get("id"), f"{where}.id")
        thinking = value.get("thinking")
        answer = value.get("answer")
        if value.get("done") is not True:
            raise TranscriptCodecError(f"{where}.done must be true")
        if not isinstance(thinking, str) or not isinstance(answer, str):
            raise TranscriptCodecError(f"{where} segment text must be strings")
        return Segment(id=seg_id, thinking=thinking, answer=answer, done=True), {seg_id}

    if kind == "tool_group":
        raw_calls = value.get("calls")
        if not isinstance(raw_calls, list) or not raw_calls:
            raise TranscriptCodecError(f"{where}.calls must be a non-empty list")
        calls: list[ToolCall] = []
        for i, raw in enumerate(raw_calls):
            if not isinstance(raw, Mapping):
                raise TranscriptCodecError(f"{where}.calls[{i}] must be a JSON object")
            call_id = raw.get("id")
            name = raw.get("name")
            output = raw.get("output")
            if (
                not isinstance(call_id, str)
                or not isinstance(name, str)
                or not isinstance(output, str)
            ):
                raise TranscriptCodecError(
                    f"{where}.calls[{i}] requires string id, name, and output"
                )
            calls.append(
                ToolCall(
                    id=call_id,
                    name=name,
                    args=_json_object(raw.get("args"), f"{where}.calls[{i}].args"),
                    output=output,
                )
            )
        return ToolGroup(calls), set()

    raise TranscriptCodecError(f"{where}.kind is unknown: {kind!r}")


def _positive_int(value: object, where: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise TranscriptCodecError(f"{where} must be a positive int")
    return value


def _json_object(value: object, where: str) -> dict[str, object]:
    if not isinstance(value, Mapping):
        raise TranscriptCodecError(f"{where} must be a JSON object")
    try:
        encoded = json.dumps(dict(value), ensure_ascii=False)
    except (TypeError, ValueError) as exc:
        raise TranscriptCodecError(f"{where} is not JSON-compatible: {exc}") from exc
    decoded = json.loads(encoded)
    if not isinstance(decoded, dict):
        raise TranscriptCodecError(f"{where} must be a JSON object")
    return cast(dict[str, object], decoded)
