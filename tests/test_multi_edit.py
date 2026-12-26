"""Tests for the multi_edit tool, nested arg validation, and desktop adaptation."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from conftest import FakeLLM

from on_core import Engine, views
from on_core._internal.actions.tools import PRIMARY_TOOLS, SUBAGENT_TOOLS
from on_core._internal.actions.tools.controlled.multi_edit import (
    MULTI_EDIT_TOOL,
    multi_edit_file,
)
from on_core._internal.guards.permissions import decide_permission
from on_core._internal.loop.tool_dispatch import validate_tool_args
from on_core._internal.state.types import ApprovalMode, ToolCapability, ToolPermission
from on_desktop.formatting import activity_headline, tool_summary
from on_desktop.state.transcript import AssistantItem, ToolGroup, Transcript, add_tool
from on_desktop.state.ui_state import ActivitySnapshot
from on_desktop.ui.approval import (
    _apply_multi_edit_preview,
    approval_title,
)


def test_multi_edit_applies_ordered_edits_and_preserves_crlf(tmp_path: Path) -> None:
    target = tmp_path / "multi.txt"
    target.write_bytes(b"alpha\r\nbeta\r\ngamma\r\n")

    result = multi_edit_file(
        str(target),
        [
            {"oldString": "alpha\nbeta", "newString": "alpha\nBETA"},
            {"oldString": "BETA", "newString": "BETA!"},
            {"oldString": "gamma", "newString": "gamma\nGAMMA"},
        ],
    )

    assert target.read_bytes() == b"alpha\r\nBETA!\r\ngamma\r\nGAMMA\r\n"
    assert "3 edits" in result and "3 replacements" in result


def test_multi_edit_supports_replace_all(tmp_path: Path) -> None:
    target = tmp_path / "replace.txt"
    target.write_text("foo bar foo\n", encoding="utf-8")

    result = multi_edit_file(
        str(target),
        [{"oldString": "foo", "newString": "baz", "replaceAll": True}],
    )

    assert target.read_text(encoding="utf-8") == "baz bar baz\n"
    assert "1 edit" in result and "2 replacements" in result


def test_multi_edit_is_atomic_on_failure(tmp_path: Path) -> None:
    target = tmp_path / "atomic.txt"
    target.write_text("one\ntwo\n", encoding="utf-8")

    with pytest.raises(ValueError, match=r"edits\[1\]"):
        multi_edit_file(
            str(target),
            [
                {"oldString": "one", "newString": "ONE"},
                {"oldString": "missing", "newString": "X"},
            ],
        )
    assert target.read_text(encoding="utf-8") == "one\ntwo\n"

    target.write_text("foo foo\n", encoding="utf-8")
    with pytest.raises(ValueError, match=r"edits\[0\].*2 matches"):
        multi_edit_file(str(target), [{"oldString": "foo", "newString": "bar"}])
    assert target.read_text(encoding="utf-8") == "foo foo\n"


@pytest.mark.parametrize(
    ("edits", "error"),
    [
        ([], "at least one edit"),
        (["not an object"], "must be an object"),
        ([{"oldString": "a"}], "newString must be a string"),
        ([{"oldString": "", "newString": "b"}], "must not be empty"),
        ([{"oldString": "a", "newString": "a"}], "identical"),
        ([{"oldString": "a", "newString": "b", "replaceAll": "yes"}], "boolean"),
        ([{"oldString": "a", "newString": "b", "extra": 1}], "unknown field"),
    ],
)
def test_multi_edit_rejects_invalid_edits(
    tmp_path: Path,
    edits: list[object],
    error: str,
) -> None:
    target = tmp_path / "invalid.txt"
    target.write_text("a\n", encoding="utf-8")

    with pytest.raises(ValueError, match=error):
        multi_edit_file(str(target), edits)  # type: ignore[arg-type]
    assert target.read_text(encoding="utf-8") == "a\n"


def test_validate_tool_args_checks_nested_multi_edit_entries(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    target = ws / "a.py"
    target.write_text("a\n", encoding="utf-8")

    bad_args = [
        {"path": str(target), "edits": "nope"},
        {"path": str(target), "edits": []},
        {"path": str(target), "edits": [{"oldString": "a"}]},
        {"path": str(target), "edits": [{"oldString": "a", "newString": 3}]},
        {"path": str(target), "edits": [{"oldString": "a", "newString": "b", "x": 1}]},
        {"path": str(target), "edits": [{"oldString": "a", "newString": "b", "replaceAll": "no"}]},
    ]
    for args in bad_args:
        assert validate_tool_args(MULTI_EDIT_TOOL, "multi_edit", args, ws) is not None

    good = {
        "path": str(target),
        "edits": [{"oldString": "a", "newString": "b", "replaceAll": True}],
    }
    assert validate_tool_args(MULTI_EDIT_TOOL, "multi_edit", good, ws) is None

    # Object schemas without additionalProperties=False still allow extra
    # keys inside nested items (e.g. ask_user option metadata).
    from on_core._internal.actions.tools import ASK_USER_TOOL

    ask_args = {
        "question": "Pick one",
        "default_if_no_answer": "A",
        "options": [{"label": "A", "detail": "first", "extra": "allowed"}],
    }
    assert validate_tool_args(ASK_USER_TOOL, "ask_user", ask_args, ws) is None


def test_multi_edit_tool_registration_and_permissions(tmp_path: Path) -> None:
    tools = {tool.name: tool for tool in PRIMARY_TOOLS}
    assert tools["multi_edit"] is MULTI_EDIT_TOOL
    assert MULTI_EDIT_TOOL.capability is ToolCapability.WRITE
    assert MULTI_EDIT_TOOL.path_args == ("path",)
    assert all(tool.name != "multi_edit" for tool in SUBAGENT_TOOLS)

    ws = tmp_path / "ws"
    ws.mkdir()
    inside = ws / "a.py"
    inside.write_text("a\n", encoding="utf-8")
    outside = tmp_path / "outside.py"
    outside.write_text("a\n", encoding="utf-8")
    edits = [{"oldString": "a", "newString": "b"}]

    assert (
        decide_permission(
            MULTI_EDIT_TOOL,
            {"path": str(inside), "edits": edits},
            workspace=ws,
            mode=ApprovalMode.PLAN,
        ).result
        is ToolPermission.DENY
    )
    assert (
        decide_permission(
            MULTI_EDIT_TOOL,
            {"path": str(inside), "edits": edits},
            workspace=ws,
            mode=ApprovalMode.CONFIRM,
        ).result
        is ToolPermission.ALLOW
    )
    for mode in (ApprovalMode.CONFIRM, ApprovalMode.TRUST):
        decision = decide_permission(
            MULTI_EDIT_TOOL,
            {"path": str(outside), "edits": edits},
            workspace=ws,
            mode=mode,
        )
        assert decision.result is ToolPermission.DENY
        assert decision.stage == "workspace_gate"


def test_desktop_multi_edit_helpers() -> None:
    args = {
        "path": "/ws/a.py",
        "edits": [
            {"oldString": "a\nb", "newString": "A\nB"},
            {"oldString": "c", "newString": "C"},
        ],
    }
    assert tool_summary("multi_edit", args) == "/ws/a.py · 2 edits · −3 +3"

    activity = ActivitySnapshot(stream_tool="multi_edit", stream_path="a.py", stream_chars=2048)
    assert activity_headline(activity) == ("Editing a.py", "2.0 KB")

    transcript = add_tool(Transcript([]), "read", {"path": "/ws/a.py"}, "c1")
    transcript = add_tool(transcript, "multi_edit", args, "c2")
    item = transcript.items[-1]
    assert isinstance(item, AssistantItem)
    groups = [group for group in item.body if isinstance(group, ToolGroup)]
    assert [call.name for group in groups for call in group.calls] == ["read", "multi_edit"]
    assert len(groups) == 2

    assert approval_title("multi_edit") == "Apply multiple edits to this file?"
    after, error = _apply_multi_edit_preview(
        "a\nb\n",
        [{"oldString": "a", "newString": "A"}, {"oldString": "A\nb", "newString": "AB"}],
    )
    assert error is None and after == "AB\n"
    _, error = _apply_multi_edit_preview("aa", [{"oldString": "a", "newString": "b"}])
    assert error is not None and "2 times" in error


def test_desktop_multi_edit_rendering_smoke(tmp_path: Path) -> None:
    from on_desktop.state.transcript import ToolCall
    from on_desktop.ui.approval import approval_content
    from on_desktop.ui.theme import build_palette
    from on_desktop.ui.transcript_view import _change_preview

    palette = build_palette("dark")
    target = tmp_path / "a.py"
    target.write_text("a\nb\n", encoding="utf-8")
    args = {
        "path": str(target),
        "edits": [
            {"oldString": "a", "newString": "A"},
            {"oldString": "b", "newString": "B"},
        ],
    }
    assert approval_content(palette, "multi_edit", args, tmp_path) is not None
    card = _change_preview(ToolCall("c1", "multi_edit", args), palette, preview_chars=200)
    assert card is not None


def test_approval_preview_matches_tool_validation_edges() -> None:
    cases = [
        ("aa", [{"oldString": "a", "newString": "b"}], "2 times"),
        (
            "ab",
            [{"oldString": "a", "newString": "A"}, {"oldString": "missing", "newString": "x"}],
            "Edit 2",
        ),
        ("ab", [{"oldString": "", "newString": "x"}], "empty oldString"),
        ("ab", [{"oldString": "a", "newString": "a"}], "makes no change"),
        ("ab", [{"oldString": "a", "newString": "b", "replaceAll": "yes"}], "non-boolean"),
    ]
    for file_text, edits, expected in cases:
        after, error = _apply_multi_edit_preview(file_text, edits)
        assert after is None
        assert error is not None and expected in error


async def test_multi_edit_through_session_turn(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    target = ws / "app.py"
    target.write_text("alpha = 1\nbeta = 2\n", encoding="utf-8")
    fake = FakeLLM(
        [
            (
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "call-1",
                            "type": "function",
                            "function": {
                                "name": "multi_edit",
                                "arguments": json.dumps(
                                    {
                                        "path": str(target),
                                        "edits": [
                                            {"oldString": "alpha = 1", "newString": "alpha = 3"},
                                            {"oldString": "beta = 2", "newString": "beta = 4"},
                                        ],
                                    }
                                ),
                            },
                        }
                    ],
                },
                {"prompt_tokens": 10, "completion_tokens": 5},
                "tool_calls",
            ),
            (
                {"role": "assistant", "content": "Updated both."},
                {"prompt_tokens": 20, "completion_tokens": 3},
                "stop",
            ),
        ]
    )
    async with Engine() as engine:
        engine.save_connection(
            views.ConnectionInput(name="c", api_key="k", default_model="m")
        )
        session = engine.create_session(ws)
        session._session_orchestrator.llm_client = fake
        await session.start()
        try:
            answer = await session.submit("Update both values")
        finally:
            await session.close()

    assert answer == "Updated both."
    assert target.read_text(encoding="utf-8") == "alpha = 3\nbeta = 4\n"
